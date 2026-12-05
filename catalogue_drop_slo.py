"""Catalogue drop SLO: unexplained product loss is an incident even when CURRENT.

Publication freshness only proves an edition exists. This module compares the
selected day's product inventory to T-1, applies absolute floors, and excludes
IDs listed in the withdrawn-ID ledger (AR-60 / ``cdr_withdrawn_id_ledger``).

Silent bank/product drops that are not ledger-accounted remain incidents.
"""

from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
# Absolute floors: a "current" edition below these is never healthy coverage.
MIN_PRODUCTS_FLOOR = 2500
MIN_NONEMPTY_PROVIDERS_FLOOR = 80
# After ledger exclusions, any unexplained missing product ID is an incident.
# Aggregate ratio is a second tripwire for mass loss when ID sets are truncated.
MAX_UNEXPLAINED_DROP_RATIO = 0.005
MAX_GAPS_IN_REPORT = 64
READ_BUDGET_SECONDS = 6.0
MAX_PRODUCT_ROWS = 200_000


class CatalogueSloError(ValueError):
    """Catalogue inventory could not be verified within policy bounds."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _deadline(seconds: float = READ_BUDGET_SECONDS) -> float:
    return time.monotonic() + seconds


def _budget(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise CatalogueSloError("catalogue_drop_slo_budget_exhausted")


def load_withdrawn_ledger(path: Optional[Path] = None) -> Optional[Mapping[str, Any]]:
    """Soft-load AR-60 ledger; absence is logged, not a ship blocker for this PR."""
    try:
        from cdr_withdrawn_id_ledger import load_ledger, ledger_path
    except ImportError:
        logger.warning(
            "catalogue_drop_slo: cdr_withdrawn_id_ledger unavailable; "
            "all product drops treated as unexplained until AR-60 merges"
        )
        return None
    target = path or ledger_path()
    try:
        return load_ledger(str(target) if path is not None else None)
    except Exception as exc:  # LedgerError or OSError — keep SLO running
        logger.warning("catalogue_drop_slo: withdrawn ledger unreadable (%s)", exc)
        return None


def annotate_missing(
    gaps: Sequence[Mapping[str, Any]],
    *,
    ledger: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Split gaps into expected (ledger) vs unexplained; soft-fail without ledger."""
    if ledger is not None:
        try:
            from cdr_withdrawn_id_ledger import annotate_gaps

            return annotate_gaps(gaps, ledger=ledger)
        except Exception as exc:
            logger.warning("catalogue_drop_slo: annotate_gaps failed (%s)", exc)
    unexplained = []
    for gap in gaps:
        unexplained.append(
            {
                "providerDir": str(gap.get("providerDir") or gap.get("provider") or ""),
                "productId": str(gap.get("productId") or gap.get("product_id") or ""),
                "expected": False,
                "disposition": "unexplained_catalogue_gap",
                "auditLabel": "bug_candidate",
                "input": dict(gap),
            }
        )
    return {
        "schemaVersion": 1,
        "expectedCount": 0,
        "unexplainedCount": len(unexplained),
        "expected": [],
        "unexplained": unexplained,
        "ledgerUnavailable": ledger is None,
    }


def read_product_inventory(
    db_path: Path,
    run_date: str,
    *,
    deadline: Optional[float] = None,
) -> dict[str, set[str]]:
    """Return provider_dir -> product_id set from an immutable local-cdr.sqlite."""
    deadline = deadline if deadline is not None else _deadline()
    _budget(deadline)
    if not db_path.is_file() or db_path.is_symlink():
        raise CatalogueSloError("catalogue_inventory_database_missing")
    for suffix in ("-wal", "-journal"):
        sidecar = db_path.with_name(db_path.name + suffix)
        if sidecar.is_file() and sidecar.stat().st_size > 0:
            raise CatalogueSloError("catalogue_inventory_requires_sealed_database")
    inventory: dict[str, set[str]] = {}
    with closing(
        sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as connection:
        connection.execute("pragma query_only=on")
        connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 10000)
        try:
            rows = connection.execute(
                "select provider, product_id from bank_products where run_date=?",
                (run_date,),
            )
        except sqlite3.Error as exc:
            raise CatalogueSloError("catalogue_inventory_query_failed") from exc
        total = 0
        for provider, product_id in rows:
            _budget(deadline)
            if not isinstance(provider, str) or not provider:
                continue
            if not isinstance(product_id, str) or not product_id:
                continue
            inventory.setdefault(provider, set()).add(product_id)
            total += 1
            if total > MAX_PRODUCT_ROWS:
                raise CatalogueSloError("catalogue_inventory_row_limit")
    return inventory


def inventory_totals(inventory: Mapping[str, set[str]]) -> dict[str, int]:
    products = sum(len(ids) for ids in inventory.values())
    nonempty = sum(1 for ids in inventory.values() if ids)
    return {
        "products": products,
        "providers": len(inventory),
        "nonempty_providers": nonempty,
    }


def missing_product_gaps(
    current: Mapping[str, set[str]],
    previous: Mapping[str, set[str]],
) -> list[dict[str, str]]:
    """Product IDs present at T-1 but absent today (per provider key)."""
    gaps: list[dict[str, str]] = []
    for provider, prior_ids in sorted(previous.items()):
        present = current.get(provider, set())
        for product_id in sorted(prior_ids - present):
            gaps.append({"providerDir": provider, "productId": product_id})
    return gaps


def floor_breaches(totals: Mapping[str, int]) -> list[dict[str, Any]]:
    breaches: list[dict[str, Any]] = []
    products = int(totals.get("products") or 0)
    nonempty = int(totals.get("nonempty_providers") or 0)
    if products < MIN_PRODUCTS_FLOOR:
        breaches.append(
            {
                "code": "products_below_floor",
                "observed": products,
                "floor": MIN_PRODUCTS_FLOOR,
            }
        )
    if nonempty < MIN_NONEMPTY_PROVIDERS_FLOOR:
        breaches.append(
            {
                "code": "nonempty_providers_below_floor",
                "observed": nonempty,
                "floor": MIN_NONEMPTY_PROVIDERS_FLOOR,
            }
        )
    return breaches


def provider_silent_drops(
    current: Mapping[str, set[str]],
    previous: Mapping[str, set[str]],
    *,
    annotated: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Banks that went nonempty→empty with remaining unexplained gaps."""
    unexplained_by_provider: dict[str, int] = {}
    for row in annotated.get("unexplained") or []:
        provider = str(row.get("providerDir") or "")
        if provider:
            unexplained_by_provider[provider] = unexplained_by_provider.get(provider, 0) + 1
    drops: list[dict[str, Any]] = []
    for provider, prior_ids in sorted(previous.items()):
        if not prior_ids:
            continue
        if current.get(provider):
            continue
        unexplained = unexplained_by_provider.get(provider, 0)
        if unexplained <= 0:
            continue
        drops.append(
            {
                "code": "silent_bank_drop",
                "providerDir": provider,
                "products_prev": len(prior_ids),
                "products_curr": 0,
                "unexplained_missing": unexplained,
            }
        )
    return drops


def evaluate_inventories(
    current: Mapping[str, set[str]],
    previous: Optional[Mapping[str, set[str]]],
    *,
    run_date: str,
    prior_date: Optional[str] = None,
    ledger: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Core SLO verdict from two in-memory inventories."""
    current_totals = inventory_totals(current)
    breaches = floor_breaches(current_totals)
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "checked_at": _utc_now(),
        "run_date": run_date,
        "prior_date": prior_date,
        "floors": {
            "min_products": MIN_PRODUCTS_FLOOR,
            "min_nonempty_providers": MIN_NONEMPTY_PROVIDERS_FLOOR,
            "max_unexplained_drop_ratio": MAX_UNEXPLAINED_DROP_RATIO,
        },
        "current": current_totals,
        "prior": None,
        "floor_breaches": breaches,
        "gaps": {"expectedCount": 0, "unexplainedCount": 0, "expected": [], "unexplained": []},
        "silent_bank_drops": [],
        "unexplained_drop_ratio": 0.0,
        "status": "PASS",
        "reasons": [],
        "incident": False,
    }
    if previous is None:
        report["status"] = "FAIL" if breaches else "SKIP"
        report["reasons"] = (
            [row["code"] for row in breaches] if breaches else ["prior_inventory_unavailable"]
        )
        report["incident"] = bool(breaches)
        return report

    prior_totals = inventory_totals(previous)
    report["prior"] = prior_totals
    gaps = missing_product_gaps(current, previous)
    annotated = annotate_missing(gaps, ledger=ledger)
    # Bound public/ops samples; counts remain exact.
    sample_expected = list(annotated.get("expected") or [])[:MAX_GAPS_IN_REPORT]
    sample_unexplained = list(annotated.get("unexplained") or [])[:MAX_GAPS_IN_REPORT]
    report["gaps"] = {
        "expectedCount": int(annotated.get("expectedCount") or 0),
        "unexplainedCount": int(annotated.get("unexplainedCount") or 0),
        "expected": sample_expected,
        "unexplained": sample_unexplained,
        "ledgerUnavailable": bool(annotated.get("ledgerUnavailable")),
        "samples_truncated": (
            len(annotated.get("expected") or []) > MAX_GAPS_IN_REPORT
            or len(annotated.get("unexplained") or []) > MAX_GAPS_IN_REPORT
        ),
    }
    silent = provider_silent_drops(current, previous, annotated=annotated)
    report["silent_bank_drops"] = silent
    prior_products = max(int(prior_totals.get("products") or 0), 1)
    unexplained = int(annotated.get("unexplainedCount") or 0)
    ratio = unexplained / prior_products
    report["unexplained_drop_ratio"] = ratio

    reasons: list[str] = [row["code"] for row in breaches]
    if unexplained > 0:
        reasons.append("unexplained_product_drop_vs_t_minus_1")
    if silent:
        reasons.append("silent_bank_drop")
    if ratio > MAX_UNEXPLAINED_DROP_RATIO and unexplained > 0:
        reasons.append("unexplained_drop_ratio_exceeded")

    incident = bool(breaches) or unexplained > 0 or bool(silent)
    report["reasons"] = reasons
    report["incident"] = incident
    report["status"] = "FAIL" if incident else "PASS"
    return report


def _safe_child(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if root.resolve() not in path.parents and path != root.resolve():
        raise CatalogueSloError("path_escaped_state_root")
    return path


def _read_json(path: Path, *, maximum: int) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise CatalogueSloError("json_missing")
    raw = path.read_bytes()
    if len(raw) > maximum:
        raise CatalogueSloError("json_too_large")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise CatalogueSloError("json_not_object")
    return value


def resolve_selected_export(
    state_root: Path,
    run_date: str,
    *,
    deadline: Optional[float] = None,
) -> tuple[Path, dict[str, Any]]:
    """Resolve the selected export root for ``run_date`` (latest or historical)."""
    deadline = deadline if deadline is not None else _deadline()
    _budget(deadline)
    state_root = Path(state_root)
    latest_path = state_root / "observation-pointers-v2" / "latest-observation.json"
    pointer = _read_json(latest_path, maximum=65536)
    if pointer.get("observation_date") == run_date:
        export_path = str(pointer.get("export_path") or "")
        if not export_path:
            raise CatalogueSloError("latest_pointer_missing_export_path")
        # export_path is relative to the data root (parent of state), matching
        # existing Pi layout: /srv/ar-local/data/runs/... and .../state.
        data_root = state_root.parent
        export_root = _safe_child(data_root, export_path)
        return export_root, pointer

    # Historical selection for T-1 (same bounded path as population history).
    try:
        from cdr_population_history import historical_pointer

        def budget() -> None:
            _budget(deadline)

        hist = historical_pointer(state_root, run_date, budget)
    except Exception as exc:
        raise CatalogueSloError("historical_pointer_unavailable") from exc
    if not hist:
        raise CatalogueSloError("historical_pointer_missing")
    export_path = str(hist.get("export_path") or "")
    if not export_path:
        raise CatalogueSloError("historical_pointer_missing_export_path")
    data_root = state_root.parent
    return _safe_child(data_root, export_path), hist


def evaluate_catalogue_drop_slo(
    state_root: Path,
    run_date: str,
    *,
    ledger: Optional[Mapping[str, Any]] = None,
    ledger_path: Optional[Path] = None,
    current_inventory: Optional[Mapping[str, set[str]]] = None,
    prior_inventory: Optional[Mapping[str, set[str]]] = None,
) -> dict[str, Any]:
    """Evaluate catalogue SLO for the selected observation date.

    When inventories are supplied (tests), filesystem/SQLite reads are skipped.
    """
    deadline = _deadline()
    if ledger is None:
        ledger = load_withdrawn_ledger(ledger_path)

    prior_date = (date.fromisoformat(run_date) - timedelta(days=1)).isoformat()
    try:
        if current_inventory is None:
            export_root, _pointer = resolve_selected_export(
                state_root, run_date, deadline=deadline
            )
            current_inventory = read_product_inventory(
                export_root / "local-cdr.sqlite", run_date, deadline=deadline
            )
        if prior_inventory is None:
            try:
                prior_root, _ = resolve_selected_export(
                    state_root, prior_date, deadline=deadline
                )
                prior_inventory = read_product_inventory(
                    prior_root / "local-cdr.sqlite", prior_date, deadline=deadline
                )
            except CatalogueSloError as exc:
                logger.warning(
                    "catalogue_drop_slo: prior inventory unavailable for %s (%s)",
                    prior_date,
                    exc,
                )
                prior_inventory = None

        report = evaluate_inventories(
            current_inventory,
            prior_inventory,
            run_date=run_date,
            prior_date=prior_date if prior_inventory is not None else None,
            ledger=ledger,
        )
    except CatalogueSloError as exc:
        # Current inventory unreadable on a finalized day is actionable; do not
        # page solely because T-1 selection history is incomplete (handled above).
        logger.error("catalogue_drop_slo: current inventory verification failed (%s)", exc)
        report = {
            "schema_version": SCHEMA_VERSION,
            "checked_at": _utc_now(),
            "run_date": run_date,
            "prior_date": None,
            "status": "UNKNOWN",
            "reasons": [str(exc)],
            "incident": True,
            "floor_breaches": [],
            "gaps": {"expectedCount": 0, "unexplainedCount": 0, "expected": [], "unexplained": []},
            "silent_bank_drops": [],
            "unexplained_drop_ratio": 0.0,
            "current": None,
            "prior": None,
        }
    log_report(report)
    return report


def log_report(report: Mapping[str, Any]) -> None:
    """Clear operational log line for journalctl / CI."""
    logger.info(
        "catalogue_drop_slo status=%s incident=%s run_date=%s prior_date=%s "
        "products=%s unexplained=%s silent_banks=%s reasons=%s",
        report.get("status"),
        report.get("incident"),
        report.get("run_date"),
        report.get("prior_date"),
        (report.get("current") or {}).get("products"),
        (report.get("gaps") or {}).get("unexplainedCount"),
        len(report.get("silent_bank_drops") or []),
        ",".join(report.get("reasons") or []) or "none",
    )


def write_report(path: Path, report: Mapping[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(dict(report), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def report_path(state_root: Path, run_date: str) -> Path:
    return Path(state_root) / "catalogue-drop-slo" / f"{run_date}.json"
