"""One bounded recovery pass before an observation is finalized.

Successful same-run details are reused. Terminal failures are only removed
after positive recapture evidence; the first-pass failure journal is retained.
This module never reads a previous day's products or edits finalized exports.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Callable

from cdr_atomic import atomic_write_json
from cdr_compatibility import pagination_accounting_error, response_shape_error
from cdr_http_policy import DEFAULT_HTTP_POLICY
from cdr_ingest_support import extract_products
from cdr_retry_cooldown import recovery_authority, recovery_due, wait_fits_shared_budget

RECOVERY_SECONDS = 180.0
RECOVERY_PROVIDERS = 12
MAX_RETAINED_FAILURE_BYTES = 256 * 1024


def _read_failures(path: Path) -> list[dict]:
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("failure journal exceeds recovery limit")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if any(not isinstance(row, dict) or not row.get("bank") for row in rows):
        raise ValueError("failure journal has unattributed records")
    return rows


def _retryable(row: dict) -> bool:
    if isinstance(row.get("retryable"), bool):
        return row["retryable"]
    # Compatibility for old/control records. Explicit business/schema errors
    # from new fetchers carry retryable=False and never enter this fallback.
    return str(row.get("status")) in {"408", "429", "500", "502", "503", "504", "599", "circuit_open"}


def _captured_products(root: Path, provider: str) -> set[str]:
    result = set()
    for section in ("Mortgage", "Savings", "TD"):
        for path in (root / section / provider).glob("*/*/product-detail.json"):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                data = value.get("data")
                pid = path.with_name("product-id.txt").read_text(encoding="utf-8").strip()
                if isinstance(data, dict) and not value.get("errors") and data.get("productId") == pid:
                    result.add(pid)
            except (OSError, ValueError, AttributeError):
                continue
    return result


def _index_captured(root: Path, provider: str) -> bool:
    directory = root / "_holders" / provider / "_products-index"
    products = 0
    try:
        for number in range(1, DEFAULT_HTTP_POLICY.max_pages + 1):
            path = directory / f"page-{number:04d}.json"
            if path.stat().st_size > DEFAULT_HTTP_POLICY.max_body_bytes:
                return False
            value = json.loads(path.read_text(encoding="utf-8"))
            if response_shape_error(value, phase="products_index") or value.get("errors"):
                return False
            # Recovery must accept the same validated envelopes as ingestion.
            products += len(extract_products(value))
            has_next = bool((value.get("links") or {}).get("next"))
            if pagination_accounting_error(value, pages=number, products=products, has_next=has_next):
                return False
            # A recovered catalog can shrink. Files beyond its validated final
            # page are earlier request evidence, not pages of the current index.
            if not has_next:
                return True
    except (OSError, ValueError, AttributeError):
        return False
    return False


def _reconcile(root: Path, before: list[dict], after: list[dict], provider: str) -> list[dict]:
    fresh = after[len(before):]
    if after[:len(before)] != before or any(row.get("bank") != provider for row in fresh):
        raise ValueError("failure journal changed outside sequential recovery")
    captured = _captured_products(root, provider)
    # A new index failure cannot prove recovery of an old missing page. Even a
    # detail disappearing from the second index isn't proof of successful fetch.
    index_failed = (any(row.get("phase") in {"products_index", "holder"} for row in fresh)
                    or not _index_captured(root, provider))
    kept = []
    fresh_keys = {(row.get("phase"), row.get("product_id")) for row in fresh}
    for row in before:
        if row.get("bank") != provider:
            kept.append(row)
        elif row.get("phase") in {"product_detail", "classification_detail"}:
            if row.get("product_id") not in captured and (row.get("phase"), row.get("product_id")) not in fresh_keys:
                kept.append(row)
        elif row.get("phase") != "products_index" or index_failed:
            if (row.get("phase"), row.get("product_id")) not in fresh_keys:
                kept.append(row)
    return kept + fresh


def _write_failures(path: Path, rows: list[dict]) -> None:
    pending = path.with_suffix(".recovery.tmp")
    with pending.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, path)


def _record_unattempted(report: dict, eligible: set, scheduled: set, admitted: set) -> dict:
    report["eligible_providers"] = sorted(eligible)
    report["unattempted"] = [
        {"provider": provider, "reason": (
            "provider_not_scheduled" if provider not in scheduled else
            "provider_limit" if provider not in admitted else
            "recovery_disabled" if report["budget_seconds"] <= 0 else
            report.get("cooldown_holds", {}).get(provider, report["result"])
        )}
        for provider in sorted(eligible - set(report["attempted"]))
    ]
    return report


def _plan_ready_recovery(pending, holds, admission_due, now, deadline):
    ready = None
    future = []
    # Re-read the same current-session tracker: aliases share an origin and
    # actual responses from a prior holder can extend, not erase, its hold.
    for item in tuple(pending):
        due = now if admission_due is None else admission_due(item[0], now)
        if due is None:
            holds[item[1]] = "retry_cooldown_unknown"
            pending.remove(item)
        elif not wait_fits_shared_budget(due - now, deadline - now):
            holds[item[1]] = "retry_after_beyond_budget"
            pending.remove(item)
        elif due <= now and ready is None:
            ready = item
        elif due > now:
            future.append(due)
    return ready, future


def _wait_for_recovery(future, deadline, report, clock, sleep):
    # Re-sample elapsed time so planning overhead cannot expand the budget.
    before_sleep = clock()
    if before_sleep >= deadline:
        report["result"] = "budget_exhausted"
        return False
    wait = min(future) - before_sleep
    if wait <= 0:
        return True
    if not wait_fits_shared_budget(wait, deadline - before_sleep):
        report["result"] = "budget_exhausted"
        return False
    sleep(wait)
    if clock() <= before_sleep:
        report["result"] = "recovery_clock_not_advanced"
        return False
    return True


def _dispatch_recovery_item(root, path, item, pending, rows, report, run_one, now, deadline, log,
                            *, clock, dispatch_authority):
    receipt = None
    if dispatch_authority is not None:
        # Logging can block. Take the real launch decision sample after it,
        # then use one immutable authority snapshot for both the check and receipt.
        log(f"[banks] checking bounded recovery: {item[1]}")
        now = clock()
        if now >= deadline:
            report["result"] = "budget_exhausted"
            return False, rows
        checked_at = now
        authority = dispatch_authority(item[0], checked_at)
        now = clock()
        if not wait_fits_shared_budget(0, deadline - now):
            report["result"] = "budget_exhausted"
            return False, rows
        if now < checked_at:
            report["result"] = "recovery_clock_not_advanced"
            return False, rows
        if authority is None or (authority.not_before is not None and authority.not_before > now):
            return True, rows  # Re-plan; no slot, attempt or receipt consumed.
        receipt = {"kind": "holder_callback_admission", "provider": item[1],
                   **authority.receipt(), "dispatch_decision_monotonic": now,
                   "shared_deadline_monotonic": deadline}
    # Recompute share across remaining holders; retain all original in-fetch
    # delays. Never extend the global deadline or spend a slot before due.
    seconds = (deadline - now) / len(pending)
    provider_deadline = min(deadline, now + seconds)
    if dispatch_authority is not None and provider_deadline <= now:
        report["result"] = "budget_exhausted"
        return False, rows
    if dispatch_authority is None:
        log(f"[banks] bounded recovery: {item[1]}")
    pending.remove(item)
    report["attempted"].append(item[1])
    report["allocations"].append({"provider": item[1], "seconds": seconds})
    if receipt is not None:
        receipt["provider_deadline_monotonic"] = provider_deadline
        report["dispatch_decisions"].append(receipt)
    try:
        run_one(item, recovery_deadline=provider_deadline)
        after = _read_failures(path)
        rows = _reconcile(root, rows, after, item[1])
        _write_failures(path, rows)
    except Exception as exc:
        report.update(result="recovery_error", error=type(exc).__name__)
        return False, rows
    return True, rows


def _run_recovery_loop(
    root: Path,
    work: list,
    rows: list[dict],
    report: dict,
    run_one: Callable,
    *,
    budget_seconds: float,
    admission_due: Callable[[dict, float], float | None] | None,
    dispatch_authority: Callable | None,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    log: Callable[[str], None],
) -> None:
    deadline = clock() + budget_seconds
    sleep(min(5.0, max(0.0, budget_seconds / 10)))
    path = root / "failures.jsonl"
    pending = list(work)
    holds = report.setdefault("cooldown_holds", {})
    while pending:
        now = clock()
        if now >= deadline:
            report["result"] = "budget_exhausted"
            break
        ready, future = _plan_ready_recovery(pending, holds, admission_due, now, deadline)
        if ready is None:
            if not future:
                break
            if not _wait_for_recovery(future, deadline, report, clock, sleep):
                break
            continue
        item = ready
        completed, rows = _dispatch_recovery_item(root, path, item, pending, rows, report,
                                                  run_one, now, deadline, log, clock=clock,
                                                  dispatch_authority=dispatch_authority)
        if not completed:
            break


def _run_already_admitted_recovery_scheduler(
    root: Path,
    bank_work: list,
    run_one: Callable,
    *,
    log: Callable[[str], None],
    budget_seconds: float = RECOVERY_SECONDS,
    admission_due: Callable[[dict, float], float | None] | None = None,
    dispatch_authority: Callable | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Private scheduler mechanics; not a transport admission entrypoint.

    The no-resolver mode operates on already-admitted work only. Production
    must use recover_transient_providers, which always supplies a resolver.
    This separation allows offline replay of actual local capture evidence
    without manufacturing current-session transport authority.
    """
    path = root / "failures.jsonl"
    if (admission_due is None) != (dispatch_authority is None):
        raise ValueError("recovery admission and dispatch authority must be paired")
    report = {"attempted": [], "allocations": [], "budget_seconds": budget_seconds, "result": "not_needed"}
    if dispatch_authority is not None:
        report["dispatch_decisions"] = []
    try:
        rows = _read_failures(path)
    except (OSError, ValueError):
        return {**report, "result": "invalid_failure_evidence"}
    eligible = {str(row["bank"]) for row in rows if _retryable(row)}
    work = [item for item in bank_work if item[1] in eligible][:RECOVERY_PROVIDERS]
    scheduled = {item[1] for item in bank_work}
    admitted = {item[1] for item in work}
    if not work or budget_seconds <= 0:
        return _record_unattempted(report, eligible, scheduled, admitted)
    report.update(result="completed", initial_failures=len(rows))
    original = path.read_bytes()
    if len(original) > MAX_RETAINED_FAILURE_BYTES:
        report["result"] = "failure_evidence_budget_exhausted"
        return _record_unattempted(report, eligible, scheduled, admitted)
    digest = hashlib.sha256(original).hexdigest()
    archive = root / "_recovery" / f"failures-{digest}.jsonl"
    archive.parent.mkdir(exist_ok=True)
    if not archive.exists():
        with archive.open("xb") as stream:
            stream.write(original)
    report["initial_failure_sha256"] = digest
    # Embed the exact small journal in ingest-status.json before RAM cleanup.
    report["initial_failure_journal"] = original.decode("utf-8")
    _run_recovery_loop(
        root, work, rows, report, run_one,
        budget_seconds=budget_seconds, admission_due=admission_due,
        dispatch_authority=dispatch_authority, clock=clock, sleep=sleep, log=log,
    )
    try:
        report["remaining_failures"] = len(_read_failures(path))
    except (OSError, ValueError):
        report["result"] = "invalid_failure_evidence"
    _record_unattempted(report, eligible, scheduled, admitted)
    atomic_write_json(root / "_recovery" / "report.json", report)
    return report


def recover_transient_providers(
    root: Path,
    bank_work: list,
    run_one: Callable,
    *,
    log: Callable[[str], None],
    budget_seconds: float = RECOVERY_SECONDS,
    cooldown_tracker=None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Production-facing recovery: never dispatch without current-session authority."""
    def admission_due(brand, now):
        return recovery_due(cooldown_tracker, brand.get("endpoint_url"), now)

    def dispatch_authority(brand, now):
        return recovery_authority(cooldown_tracker, brand.get("endpoint_url"), now)

    return _run_already_admitted_recovery_scheduler(
        root, bank_work, run_one, log=log, budget_seconds=budget_seconds,
        admission_due=admission_due, dispatch_authority=dispatch_authority, clock=clock, sleep=sleep,
    )
