"""Cheap, non-blocking Pi storage runway monitoring.

The monitor samples filesystem usage only; it never walks, prunes, moves, or
deletes retained CDR evidence.  Daily ingest has no dependency on this service.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import smtplib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from ar_local_email_notify import email_configured, send_email
from ar_local_pi_runtime import data_state_root
from cdr_atomic import atomic_write_json
from cdr_file_lock import FileLock

REPO_ROOT = Path(__file__).resolve().parent
GIB = 1024**3
MAX_SAMPLES = 45
WARNING_FREE_BYTES = 250 * GIB
CRITICAL_FREE_BYTES = 100 * GIB
WARNING_RUNWAY_DAYS = 180
CRITICAL_RUNWAY_DAYS = 60
ALERT_COOLDOWN_SECONDS = 24 * 60 * 60
ALERT_RETRY_SECONDS = 60 * 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _state_path() -> Path:
    return data_state_root(REPO_ROOT) / "capacity-monitor.json"


def _read_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_state(path: Path, value: dict[str, Any]) -> None:
    atomic_write_json(path, value)


def _valid_samples(values: Any) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        return []
    out: list[dict[str, Any]] = []
    for item in values:
        if not isinstance(item, dict):
            continue
        day = item.get("day")
        free = item.get("free_bytes")
        if isinstance(day, str) and len(day) == 10 and isinstance(free, int) and not isinstance(free, bool) and free >= 0:
            out.append({"day": day, "free_bytes": free})
    return sorted(out, key=lambda item: item["day"])[-MAX_SAMPLES:]


def _growth_per_day(samples: Iterable[dict[str, Any]]) -> list[int]:
    ordered = list(samples)
    growth: list[int] = []
    for previous, current in zip(ordered, ordered[1:]):
        try:
            days = (
                datetime.fromisoformat(current["day"])
                - datetime.fromisoformat(previous["day"])
            ).days
        except (TypeError, ValueError):
            continue
        delta = int(previous["free_bytes"]) - int(current["free_bytes"])
        if days > 0 and delta > 0:
            growth.append((delta + days - 1) // days)
    return growth


def _percentile90(values: list[int]) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[(len(ordered) * 9 - 1) // 10]


def capacity_report(
    *,
    total_bytes: int,
    used_bytes: int,
    free_bytes: int,
    prior_samples: Any,
    now: datetime,
) -> dict[str, Any]:
    samples = _valid_samples(prior_samples)
    today = now.date().isoformat()
    samples = [item for item in samples if item["day"] != today]
    samples.append({"day": today, "free_bytes": free_bytes})
    samples = samples[-MAX_SAMPLES:]
    growth = _percentile90(_growth_per_day(samples))
    runway = free_bytes // growth if growth else None
    reasons: list[str] = []
    status = "healthy"
    if free_bytes < CRITICAL_FREE_BYTES or (runway is not None and runway < CRITICAL_RUNWAY_DAYS):
        status = "critical"
    elif free_bytes < WARNING_FREE_BYTES or (runway is not None and runway < WARNING_RUNWAY_DAYS):
        status = "warning"
    if free_bytes < WARNING_FREE_BYTES:
        reasons.append("free_bytes")
    if runway is not None and runway < WARNING_RUNWAY_DAYS:
        reasons.append("runway_days")
    target = max(WARNING_FREE_BYTES, (growth or 0) * WARNING_RUNWAY_DAYS)
    return {
        "schema_version": 1,
        "checked_at": now.isoformat(),
        "warning_target_bytes": target,
        "shortfall_bytes": max(0, target - free_bytes),
        "status": status,
        "reasons": reasons,
        "filesystem": {
            "total_bytes": total_bytes,
            "used_bytes": used_bytes,
            "free_bytes": free_bytes,
        },
        "growth_bytes_per_day_p90": growth,
        "runway_days": runway,
        "samples": samples,
        "policy": {
            "warning_free_bytes": WARNING_FREE_BYTES,
            "critical_free_bytes": CRITICAL_FREE_BYTES,
            "warning_runway_days": WARNING_RUNWAY_DAYS,
            "critical_runway_days": CRITICAL_RUNWAY_DAYS,
            "retained_evidence_deleted": False,
            "blocks_daily_ingest": False,
        },
    }


def _timestamp(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        parsed = float(value)
    except OverflowError:
        return 0.0
    return parsed if math.isfinite(parsed) and parsed >= 0 else 0.0


def _carry_channels(report: dict[str, Any], state: dict[str, Any]) -> None:
    """Preserve the last attempt during suppression, never arbitrary response data."""
    if state.get("email_delivery") in ("SENT", "FAILED", "NOT_CONFIGURED"):
        report["email_delivery"] = state["email_delivery"]
        name = state.get("email_error_class")
        if state["email_delivery"] == "FAILED" and isinstance(name, str) and len(name) <= 80 and name.isidentifier():
            report["email_error_class"] = name
    if state.get("github_delivery_error") == "GITHUB_TOKEN_MISSING_OR_INVALID":
        report["github_delivery_error"] = state["github_delivery_error"]
    if _timestamp(state.get("github_delivered_at")):
        report["github_delivered_at"] = state["github_delivered_at"]
    revision = state.get("github_revision")
    if not isinstance(revision, dict):
        return
    required, delivered = revision.get("required"), revision.get("delivered")
    if type(required) is int and type(delivered) is int and 0 <= delivered <= required and required > 0:
        report["github_revision"] = {"required": required, "delivered": delivered}
        issue = revision.get("issue")
        if delivered == required and type(issue) is int and issue > 0:
            report["github_revision"]["issue"] = issue


def _carry_delivery(report: dict[str, Any], state: dict[str, Any]) -> None:
    if _timestamp(state.get("last_alert_at")):
        report["last_alert_at"] = state["last_alert_at"]
    if state.get("last_alert_status") in ("warning", "critical"):
        report["last_alert_status"] = state["last_alert_status"]
    if state.get("github_delivery") in ("DELIVERED", "QUEUED", "FAILED"):
        report["github_delivery"] = state["github_delivery"]
    _carry_channels(report, state)
    prior = state.get("notification")
    if isinstance(prior, dict):
        report["notification"] = {key: prior[key] for key in (
            "status", "capacity_status", "error_class", "channel"
        ) if isinstance(prior.get(key), str)}
        for key in ("attempted_at", "retry_after"):
            value = prior.get(key)
            if _timestamp(value) or (type(value) in (int, float) and value == 0):
                report["notification"][key] = value


def _reserve_attempt(
    report: dict[str, Any], now: datetime, channel: str,
    *, persist: Callable[[], None] | None,
) -> None:
    report["notification"] = {
        "status": "ATTEMPTING",
        "capacity_status": report["status"],
        "attempted_at": now.timestamp(),
        "retry_after": now.timestamp() + ALERT_RETRY_SECONDS,
        "channel": channel,
    }
    if persist:
        persist()


def _mark_alert_success(report: dict[str, Any], now: datetime, status: str) -> None:
    report["notification"]["status"] = status
    # An earlier GitHub receipt can be reconciled later by the monitor.
    # The read time must never restart the reminder clock.
    acknowledged = _timestamp(report.get("github_delivered_at")) if status == "SENT_GITHUB" else 0
    report["last_alert_at"] = acknowledged or now.timestamp()
    report["last_alert_status"] = report["status"]


def _attempt_email(report: dict[str, Any]) -> tuple[bool, str | None]:
    try:
        return bool(_send_alert(report)), None
    except (smtplib.SMTPException, OSError, ValueError, OverflowError) as error:
        return False, type(error).__name__


def _github_capacity_outcome(result: dict[str, Any], *, healthy: bool) -> str:
    """Return capacity-runway outcome, never an unrelated aggregate spool failure."""
    outcomes = result.get("outcomes")
    if isinstance(outcomes, list):
        matches = [row for row in outcomes if isinstance(row, dict) and row.get("incident") == "capacity-runway"]
        if matches:
            status = matches[-1].get("result")
            if status in {"DELIVERED", "QUEUED"}:
                return str(status)
            return "FAILED"
    aggregate = result.get("result")
    if aggregate == "DELIVERY_ALREADY_RUNNING":
        return "QUEUED"
    if healthy:
        # No pending capacity revision means the clear already landed or never opened.
        return "DELIVERED"
    if aggregate == "DELIVERED":
        return "DELIVERED"
    return "FAILED"


def _github_capacity_alert_status(report: dict[str, Any], *, healthy: bool) -> str:
    """Best-effort GitHub incident sync. Returns DELIVERED/QUEUED/FAILED. Never deletes evidence."""
    try:
        from pi_github_alerts import configured_store, deliver
    except ImportError:
        return "FAILED"
    title = "Pi storage runway " + ("healthy" if healthy else str(report.get("status") or "attention"))
    if len(title) > 160:
        title = title[:160]
    try:
        store = configured_store()
        store.observe(
            "capacity-runway",
            title,
            "CAPACITY_PRESSURE",
            healthy=healthy,
            reminder_seconds=ALERT_COOLDOWN_SECONDS,
        )
        outcome = deliver(store)
        # An unchanged alert is absent from the pending batch. An unrelated
        # failure must not invalidate an existing receipt for this revision.
        row = store.read()["incidents"].get("capacity-runway")
        if row is None:
            return "DELIVERED" if healthy else "FAILED"
        revision = row.get("revision")
        if row.get("active") is not (not healthy) or type(revision) is not int or revision <= 0:
            return "FAILED"
        number = row.get("issue_number")
        delivered = row.get("delivered_revision")
        if type(delivered) is not int or not 0 <= delivered <= revision:
            return "FAILED"
        report["github_revision"] = {"required": revision, "delivered": delivered}
        if delivered == revision and type(number) is int and number > 0:
            report["github_revision"]["issue"] = number
            receipt = datetime.fromisoformat(row["delivered_at"])
            if receipt.tzinfo is None:
                return "FAILED"
            report["github_delivered_at"] = receipt.timestamp()
            return "DELIVERED"
        if outcome.get("category") == "GITHUB_TOKEN_MISSING_OR_INVALID":
            report["github_delivery_error"] = "GITHUB_TOKEN_MISSING_OR_INVALID"
        # A concurrent transition can supersede a successful HTTP request.
        if _github_capacity_outcome(outcome, healthy=healthy) == "DELIVERED":
            return "QUEUED"
        return "QUEUED" if outcome.get("result") in {"DELIVERY_ALREADY_RUNNING", "QUEUED"} else "FAILED"
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return "FAILED"


def _github_capacity_alert(report: dict[str, Any], *, healthy: bool) -> bool:
    """A queued notification must remain retryable until its receipt arrives."""
    for key in ("github_revision", "github_delivery_error", "github_delivered_at"):
        report.pop(key, None)
    outcome = _github_capacity_alert_status(report, healthy=healthy)
    report["github_delivery"] = outcome
    return outcome == "DELIVERED"


def _record_github_failure(
    report: dict[str, Any], now: datetime, *, email_error: str | None,
) -> None:
    report["notification"] = {
        "status": "FAILED",
        "capacity_status": report["status"],
        "attempted_at": now.timestamp(),
        "retry_after": now.timestamp() + ALERT_RETRY_SECONDS,
        "channel": "github",
        "error_class": email_error or "GITHUB_DELIVERY_FAILED",
    }


def _maybe_notify(
    report: dict[str, Any], state: dict[str, Any], now: datetime,
    *, persist: Callable[[], None] | None = None,
) -> bool:
    _carry_delivery(report, state)
    last_value = state.get("last_alert_at")
    last_status = state.get("last_alert_status")
    last = _timestamp(last_value)
    if report["status"] == "healthy":
        report.pop("email_delivery", None)
        report.pop("email_error_class", None)
        recovered = _github_capacity_alert(report, healthy=True)
        # Clear reminder cooldown and retry reservation so a same-severity
        # recurrence after recovery can reopen the GitHub incident.
        report.pop("last_alert_at", None)
        report.pop("last_alert_status", None)
        report.pop("notification", None)
        if not recovered:
            _record_github_failure(report, now, email_error=None)
        return recovered
    if now.timestamp() - last < ALERT_COOLDOWN_SECONDS and last_status == report["status"]:
        # A sent email does not move the independent GitHub reminder deadline.
        acknowledged = _timestamp(state.get("github_delivered_at"))
        if (state.get("github_delivery") in {"QUEUED", "FAILED"}
                or (acknowledged and now.timestamp() - acknowledged >= ALERT_COOLDOWN_SECONDS)):
            return _github_capacity_alert(report, healthy=False)
        return True
    delivery = report.get("notification", {})
    # Same-severity retry window only; severity changes may update GitHub immediately.
    if (delivery.get("capacity_status") == report["status"]
            and now.timestamp() < _timestamp(delivery.get("retry_after"))):
        return False

    report.pop("email_error_class", None)
    report.pop("email_delivery", None)
    email_error: str | None = None
    try:
        configured = email_configured()
    except (OSError, ValueError, OverflowError) as error:
        configured = False
        email_error = type(error).__name__

    email_sent = False
    if configured:
        _reserve_attempt(report, now, "email", persist=persist)
        email_sent, send_error = _attempt_email(report)
        if send_error:
            email_error = send_error

    report["email_delivery"] = ("SENT" if email_sent else "FAILED" if configured or email_error else "NOT_CONFIGURED")
    if email_error:
        report["email_error_class"] = email_error

    # Always reconcile the durable GitHub incident on active capacity pressure,
    # including when SMTP succeeds, so prior fallback issues do not go stale.
    if not email_sent:
        _reserve_attempt(report, now, "github", persist=persist)
    github_ok = _github_capacity_alert(report, healthy=False)
    if email_sent:
        report["notification"]["channel"] = "email"
        _mark_alert_success(report, now, "SENT")
        # The reminder cooldown belongs to the sent email. A pending
        # GitHub revision remains independently visible and retryable.
        return github_ok
    if github_ok:
        report["notification"]["channel"] = "github"
        _mark_alert_success(report, now, "SENT_GITHUB")
        return True

    _record_github_failure(report, now, email_error=email_error)
    return False


def _send_alert(report: dict[str, Any]) -> bool:
    fs = report["filesystem"]
    body = (
        "AR-local storage runway needs attention. Daily ingest remains enabled and no evidence was deleted.\n\n"
        f"Status: {report['status']}\n"
        f"Free: {fs['free_bytes'] / GIB:.1f} GiB\n"
        f"Growth p90: {(report['growth_bytes_per_day_p90'] or 0) / GIB:.2f} GiB/day\n"
        f"Runway: {report['runway_days'] if report['runway_days'] is not None else 'collecting samples'} days\n"
        "Required response: add verified off-Pi capacity or expand storage; do not delete source evidence."
    )
    return send_email(f"AR-local Pi storage {report['status']}", body)


def _sample_and_notify(data_root: Path, state_path: Path, notify: bool) -> tuple[dict, bool]:
    # Serialize the entire read/assessment/reservation/outcome transaction.
    # The kernel releases ownership on exit/crash; this lock is monitor-only.
    with FileLock(state_path.with_name(state_path.name + ".lock")):
        usage = shutil.disk_usage(data_root)
        state = _read_state(state_path)
        now = _now()
        report = capacity_report(
            total_bytes=usage.total, used_bytes=usage.used, free_bytes=usage.free,
            prior_samples=state.get("samples"), now=now,
        )
        if hasattr(os, "statvfs"):
            report["filesystem"]["free_inodes"] = os.statvfs(data_root).f_favail
        _carry_delivery(report, state)
        _write_state(state_path, report)  # Assessment survives delivery failure.
        delivered = True
        if notify:
            delivered = _maybe_notify(report, state, now, persist=lambda: _write_state(state_path, report))
        _write_state(state_path, report)
        return report, delivered


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record Pi storage runway without deleting data.")
    parser.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("AR_LOCAL_DATA_ROOT", str(REPO_ROOT / "runs"))),
    )
    parser.add_argument("--state", type=Path, default=None)
    parser.add_argument("--notify", action="store_true")
    args = parser.parse_args(argv)
    data_root = args.data_root.expanduser().resolve()
    state_path = (args.state or _state_path()).expanduser().resolve()
    report, delivered = _sample_and_notify(data_root, state_path, args.notify)
    keys = ("status", "filesystem", "growth_bytes_per_day_p90", "runway_days", "policy",
            "warning_target_bytes", "shortfall_bytes", "notification", "github_delivery",
            "github_revision", "github_delivered_at", "github_delivery_error", "email_delivery", "email_error_class")
    print(json.dumps({key: report[key] for key in keys if key in report}, sort_keys=True))
    return 0 if delivered else 1


if __name__ == "__main__":
    raise SystemExit(main())
