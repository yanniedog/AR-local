"""Catch up the Pi daily ingest if the systemd daily timer misses its slot."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from ar_local_ingest_schedule import expected_run_date_for_due, latest_daily_due_utc
from ar_local_pi_runtime import (
    data_runs_root,
    data_state_root,
    ensure_runtime_data_writable,
)
from cdr_daily import marker_is_trustworthy, marker_path
from cdr_finalization import verified_pointer_marker_for_date
from pi_daily_sync import (
    _app_payload_enabled, payload_publication_pending, read_payload_publication_pending,
)
from pi_payload_retry_policy import (
    ATTEMPT_ID_ENV, CLEANUP_SECONDS, OUTLOOK_DEADLINE_SECONDS, PAYLOAD_TIMEOUT_SECONDS,
    SIDECAR_DEADLINE_SECONDS, classify_macro_sidecar, finish_retry, macro_sidecar_hold,
    publication_retry_candidates, publication_source_key, retry_admission, sidecar_window_reason,
)
from pi_payload_freshness import check_publication
from pi_payload_continuity import reconcile_missing_publication
from pi_process_group import run_process_group
from pi_cdr_recovery import (
    EXPECTED_GENERATION_ENV, HOBART, restore_dashboard_if_idle, run_same_day_recovery,
)

REPO_ROOT = Path(__file__).resolve().parent
GRACE_MINUTES = 30
SERVICE_NAME = "ar-local-daily.service"
SUBPROCESS_STATUS_TIMEOUT_SEC = 10
SUBPROCESS_INGEST_TIMEOUT_SEC = 6 * 60 * 60
SUBPROCESS_PAYLOAD_TIMEOUT_SEC = PAYLOAD_TIMEOUT_SECONDS
SUBPROCESS_TERMINATE_GRACE_SEC = 30
SUBPROCESS_KILL_WAIT_SEC = 10
PROCESS_GROUPS_SUPPORTED = os.name != "nt"
FORCE_KILL_SIGNAL = getattr(signal, "SIGKILL", signal.SIGTERM)


def export_root_for(date_text: str) -> Path:
    return data_runs_root(REPO_ROOT) / date_text / "_exports"


def run_complete(date_text: str) -> bool:
    export_root = export_root_for(date_text)
    state_dir = data_state_root(REPO_ROOT)
    selected_marker = verified_pointer_marker_for_date(state_dir, date_text)
    if selected_marker is not None:
        return True
    marker = marker_path(state_dir, date_text)
    # A markerless export can be a crash remnant copied just before finalization.
    # Treat only the transactionally verified completion marker as complete.
    return marker_is_trustworthy(marker, export_root, date_text)


def service_active() -> bool:
    try:
        result = subprocess.run(
            ["systemctl", "is-active", SERVICE_NAME, "ar-local-ingest-now.service"],
            check=False,
            shell=False,
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_STATUS_TIMEOUT_SEC,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return False
    return any(
        state.strip() in ("active", "activating")
        for state in (result.stdout or "").splitlines()
    )


def run_ingest_process_group(cmd: list[str], *, timeout_seconds: Optional[float] = None,
                             env: Optional[dict[str, str]] = None) -> None:
    """Fence and reap the entire catch-up tree if its long timeout expires."""
    run_process_group(
        cmd, cwd=REPO_ROOT,
        timeout_seconds=SUBPROCESS_INGEST_TIMEOUT_SEC if timeout_seconds is None else timeout_seconds,
        env=env, process_groups_supported=PROCESS_GROUPS_SUPPORTED,
        terminate_grace_seconds=SUBPROCESS_TERMINATE_GRACE_SEC,
        kill_wait_seconds=SUBPROCESS_KILL_WAIT_SEC,
    )


def catch_up_timeout(now_utc: datetime) -> float:
    """Do not let an evening catch-up hold the lease across the next natural run."""
    local = now_utc.astimezone(HOBART)
    from ar_local_ingest_schedule import maintenance_closes_at
    closing = maintenance_closes_at(local)
    return max(0.0, min(SUBPROCESS_INGEST_TIMEOUT_SEC,
                        (closing - local).total_seconds() - CLEANUP_SECONDS))


def run_daily_ingest(date_text: str, dry_run: bool, *, resume_same_day: bool = False,
                     timeout_seconds: Optional[float] = None,
                     expected_generation: Optional[str] = None, final_gaps: bool = False,
                     final_gap_reservation: Optional[str] = None) -> None:
    date_text = str(date_text)
    cmd = [
        sys.executable,
        str(REPO_ROOT / "pi_daily_sync.py"),
        "--banks-only",
        "--skip-git-sync",
        "--date",
        date_text,
    ]
    if resume_same_day:
        cmd.extend(["--force", "--resume-same-day"])
    if final_gaps:
        if not resume_same_day or not expected_generation or not final_gap_reservation:
            raise ValueError("final gap capture requires a same-day source generation and probe reservation")
        cmd.extend(["--final-gap-generation", expected_generation, "--final-gap-reservation", final_gap_reservation])
    if dry_run:
        print(f"DRY RUN: would run {shlex.join(cmd)}")
        return
    if not resume_same_day:
        run_ingest_process_group(cmd, timeout_seconds=timeout_seconds)
        return
    environment = dict(os.environ)
    if expected_generation:
        environment[EXPECTED_GENERATION_ENV] = expected_generation
    try:
        run_ingest_process_group(cmd, timeout_seconds=timeout_seconds, env=environment)
    except subprocess.TimeoutExpired:
        # A killed Python wrapper cannot execute its own finally block. The
        # watchdog remains alive to restore serving within the cleanup budget.
        restore_dashboard_if_idle(REPO_ROOT)
        raise
    except subprocess.CalledProcessError as error:
        if error.returncode < 0:
            restore_dashboard_if_idle(REPO_ROOT)
        raise


def run_recovery_ingest(date_text: str, timeout_seconds: float, generation: str) -> None:
    run_daily_ingest(date_text, False, resume_same_day=True,
                     timeout_seconds=timeout_seconds, expected_generation=generation)


def _hold_verified_pin(path: Path, receipt: dict, admission: dict, reason: str,
                       sidecar_status: str, message: str) -> dict:
    print(f"pi_daily_watchdog: dated publish remains verified; pin held reason={reason}",
          file=sys.stderr)
    try:
        from cdr_atomic import atomic_write_json
        # A competing attempt may already own this source's receipt. Never
        # write the stale proof back over a changed or unverified record.
        if reason not in {"settlement_changed", "production_lock_active"} and json.loads(path.read_bytes()) == receipt:
            atomic_write_json(path, {
                **receipt, "sidecar_status": sidecar_status, "sidecar_error": message or reason,
            })
    except (OSError, ValueError) as error:
        print(f"pi_daily_watchdog: sidecar receipt record failed reason={type(error).__name__}",
              file=sys.stderr)
    finish_retry(REPO_ROOT, admission, succeeded=False, held=True, reason=reason)
    return {"status": "held", "reason": reason, "dated_verified": True}


def _current_settlement(admission: dict) -> tuple[Path, dict] | None:
    import pi_daily_sync as sync
    path = sync.dated_settlement_path(REPO_ROOT, str(admission.get("source_key") or ""))
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    attempt = str(admission.get("attempt_id") or "")
    if (not isinstance(receipt, dict) or receipt.get("schema_version") != 1
            or receipt.get("dated_verified") is not True
            or receipt.get("source_key") != admission.get("source_key")
            or not attempt or receipt.get("attempt_id") != attempt):
        return None
    return path, receipt


def _deferred_outlook(receipt: dict) -> str:
    """Require an attempt-bound terminal receipt as well as a clean exit."""
    import pi_daily_sync as sync
    key = receipt["source_key"]
    try:
        run_ingest_process_group([
            sys.executable, "-B", str(REPO_ROOT / "pi_payload_outlook.py"), key, receipt["attempt_id"],
        ], timeout_seconds=OUTLOOK_DEADLINE_SECONDS)
        result = json.loads(sync.dated_settlement_path(REPO_ROOT, key).read_bytes())
    except subprocess.TimeoutExpired:
        return "sidecar_timeout"
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"pi_daily_watchdog: outlook isolated error={type(error).__name__}", file=sys.stderr)
        return "sidecar_outlook"
    if (isinstance(result, dict) and result.get("outlook_confirmed") is True
            and result == {**receipt, "outlook_confirmed": True}):
        return ""
    return "sidecar_v2_not_confirmed"


def _settle_locked_sidecar(path: Path, receipt: dict, admission: dict) -> dict | None:
    """Validate the exact handoff before any side effects or pin release."""
    import pi_daily_sync as sync
    from pi_payload_outlook import bound_source, pending_source
    if receipt.get("index_readback") is not True:
        return _hold_verified_pin(path, receipt, admission, "dates_index_readback_pending", "readback", "")
    try:
        source = bound_source(REPO_ROOT, receipt)
    except (KeyError, OSError, TypeError, ValueError) as error:
        return _hold_verified_pin(path, receipt, admission, "sidecar_source_unverified",
                                  "error", type(error).__name__)
    # A historical alias behind a newer rolling head has no outlook to
    # refresh. Never let today's macro outage strand the older dated proof.
    if source["v2_eligible"]:
        held = _run_sidecars(path, receipt, admission)
        if held is not None:
            return held
    match = pending_source(REPO_ROOT, admission["source_key"])
    if not match:
        return _hold_verified_pin(path, receipt, admission, "source_missing", "error", "source_missing")
    settled = match.get("pointer")
    sync.clear_payload_publication_pending(REPO_ROOT, settled)
    current = sync.current_publication_pointer(REPO_ROOT)
    if current and current != settled:
        sync.mark_payload_publication_pending(REPO_ROOT, "newer_capture", current)
    sync.queue_drive_backup("repair-publication")
    return None


def _run_sidecars(path: Path, receipt: dict, admission: dict) -> dict | None:
    import pi_daily_sync as sync
    needed = SIDECAR_DEADLINE_SECONDS + OUTLOOK_DEADLINE_SECONDS + CLEANUP_SECONDS
    window = sidecar_window_reason(needed_seconds=needed)
    if window:
        return _hold_verified_pin(path, receipt, admission, window, "deferred", window)
    caught = None
    try:
        raw = sync.refresh_economic_data(REPO_ROOT) or {}
    except (OSError, subprocess.SubprocessError) as error:
        raw = {}
        caught = error
    sidecar = classify_macro_sidecar(raw, caught)
    status = macro_sidecar_hold(sidecar)
    if status:
        reason = f"sidecar_{status}"
        return _hold_verified_pin(
            path, receipt, admission, reason, status or "readback",
            str(sidecar.get("message") or reason))
    outlook_window = sidecar_window_reason(needed_seconds=OUTLOOK_DEADLINE_SECONDS + CLEANUP_SECONDS)
    if outlook_window:
        return _hold_verified_pin(path, receipt, admission, outlook_window, "deferred", outlook_window)
    outlook = _deferred_outlook(receipt)
    if outlook:
        held = "timeout" if outlook == "sidecar_timeout" else "error"
        return _hold_verified_pin(path, receipt, admission, outlook, held, outlook)
    return None


def _sidecar_after_dated_proof(admission: dict) -> dict | None:
    """Run macro and v2 after a verified dated publish. Failure holds the pin.

    None means this attempt left no matching settlement. The parent holds
    daily-ingest.lock for the sidecar so another ingest cannot move v1 underneath it.
    """
    import pi_daily_sync as sync
    loaded = _current_settlement(admission)
    if loaded is None:
        return None
    path, receipt = loaded
    lock_path = sync.data_state_root(REPO_ROOT) / "daily-ingest.lock"
    try:
        with sync.DailyIngestLock(lock_path):
            confirmed = _current_settlement(admission)
            if confirmed != loaded:
                return _hold_verified_pin(
                    path, receipt, admission, "settlement_changed", "error", "settlement_changed")
            return _settle_locked_sidecar(confirmed[0], confirmed[1], admission)
    except RuntimeError as error:
        print(f"pi_daily_watchdog: sidecar left pending reason={type(error).__name__}",
              file=sys.stderr)
        return _hold_verified_pin(
            path, receipt, admission, "production_lock_active", "error", type(error).__name__)


def run_payload_retry(dry_run: bool, *, source_key: str | None = None) -> dict:
    if not _app_payload_enabled():
        return {"status": "deferred", "reason": "publication_disabled"}
    admission = {"status": "deferred", "reason": "no_pending_marker"}
    candidates = publication_retry_candidates(read_payload_publication_pending(REPO_ROOT))
    if source_key is not None:
        candidates = [item for item in candidates if publication_source_key(item) == source_key]
        if not candidates:
            return {"status": "deferred", "reason": "source_no_longer_pending"}
    candidates.sort(key=lambda item: str(item["pointer"].get("observation_date") or "")
                    if isinstance(item.get("pointer"), dict) else "", reverse=True)
    for candidate in candidates:
        admission = retry_admission(REPO_ROOT, candidate, reserve=not dry_run)
        if admission["status"] == "ready":
            break
    if admission["status"] != "ready":
        return admission
    cmd = [
        sys.executable,
        str(REPO_ROOT / "pi_daily_sync.py"),
        "--skip-git-sync",
        "--publish-existing-payload",
        "--publication-source-key",
        admission["source_key"],
    ]
    if dry_run:
        print(f"DRY RUN: would run {shlex.join(cmd)}")
        return {"status": "dry_run"}
    # Macro and the economic outlook stay outside this 1800s history budget.
    child_env = dict(os.environ)
    child_env["AR_LOCAL_DEFER_PAYLOAD_SIDECAR"] = "1"
    child_env[ATTEMPT_ID_ENV] = str(admission.get("attempt_id") or "")
    try:
        run_ingest_process_group(cmd, timeout_seconds=SUBPROCESS_PAYLOAD_TIMEOUT_SEC, env=child_env)
    except (OSError, subprocess.SubprocessError) as error:
        finish_retry(REPO_ROOT, admission, succeeded=False, reason=type(error).__name__)
        raise
    held = _sidecar_after_dated_proof(admission)
    if held is not None:
        return held
    pending = payload_publication_pending(REPO_ROOT)
    next_source = read_payload_publication_pending(REPO_ROOT) if pending else {}
    outstanding = {publication_source_key(item) for item in publication_retry_candidates(next_source)}
    same_source = pending and (not next_source or admission["source_key"] in outstanding)
    finish_retry(REPO_ROOT, admission, succeeded=not same_source,
                 reason="publication_still_pending" if same_source else "")
    return {"status": "failed" if same_source else "published",
            "reason": "publication_still_pending" if same_source else "",
            "more_pending": bool(pending)}


def send_missed_ingest_alert(run_date: str, details: str) -> None:
    alert = REPO_ROOT / "pi_ingest_alert.py"
    if not alert.is_file():
        return
    subprocess.run(
        [
            sys.executable,
            str(alert),
            "--reason",
            "missed-ingest",
            "--run-date",
            run_date,
            "--details",
            details,
        ],
        cwd=REPO_ROOT,
        check=False,
        shell=False,
        timeout=60,
    )


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Pi daily ingest if today's scheduled run is missing.")
    parser.add_argument("--dry-run", action="store_true", help="Report what would happen without running ingest.")
    parser.add_argument("--json", action="store_true", help="Print machine-readable status.")
    parser.add_argument("--grace-minutes", type=int, default=GRACE_MINUTES)
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    try:
        ensure_runtime_data_writable(REPO_ROOT)
        writable_error = ""
    except RuntimeError as exc:
        writable_error = str(exc)
        if not args.json:
            print(f"pi_daily_watchdog: {writable_error}", file=sys.stderr)
        if not args.dry_run:
            return 1
    now_utc = datetime.now(timezone.utc)
    due_utc = latest_daily_due_utc(now_utc)
    run_date = expected_run_date_for_due(due_utc)
    local_today = now_utc.astimezone(HOBART).date().isoformat()
    ready_at = due_utc + timedelta(minutes=max(0, args.grace_minutes))
    complete = run_complete(run_date)
    active = service_active()
    current_day_due = run_date == local_today
    capture_budget = catch_up_timeout(now_utc)
    should_start = (not writable_error and current_day_due and capture_budget >= 60
                    and now_utc >= ready_at and not complete and not active)
    if (not writable_error and _app_payload_enabled()
            and os.environ.get('AR_LOCAL_PUBLIC_RATES_PUBLISH', '0') == '1'):
        # Recover accepted source-status intent after a killed acquisition
        # callback, even when the deterministic collector budget is exhausted.
        # The ordinary retry admission still owns all publication scheduling.
        from cdr_public_rates_runtime import queue_source_warning
        try:
            queue_source_warning(Path(os.environ.get('AR_LOCAL_TERMS_ROOT', '')), repo_root=REPO_ROOT,
                                 dry_run=args.dry_run)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
            if not args.json:
                print(f'pi_daily_watchdog: public source-status publication deferred reason={error}', file=sys.stderr)
    payload_pending = not writable_error and payload_publication_pending(REPO_ROOT)
    should_retry_payload = payload_pending and complete and not active
    catch_up_failed = False
    payload_retry_failed = False
    payload_retry_attempted = False
    payload_retry = {"status": "not_due"}
    recovery = {"status": "not_due", "capture_attempted": False}
    if (not writable_error and complete and not active and current_day_due
            and now_utc >= ready_at):
        recovery = run_same_day_recovery(
            REPO_ROOT, now_utc=now_utc, dry_run=args.dry_run, launch=run_recovery_ingest,
        )
    if recovery.get("capture_attempted"):
        should_retry_payload = False  # The normal wrapper already publishes its selection.
    elif recovery.get("publication_required"):
        payload_pending = True
        should_retry_payload = True
    if should_start:
        if args.dry_run:
            run_daily_ingest(run_date, args.dry_run, timeout_seconds=capture_budget)
        else:
            try:
                run_daily_ingest(run_date, args.dry_run, timeout_seconds=capture_budget)
            except subprocess.SubprocessError as exc:
                catch_up_failed = True
                if isinstance(exc, subprocess.TimeoutExpired):
                    detail = f"watchdog catch-up timed out after {exc.timeout}s"
                elif isinstance(exc, subprocess.CalledProcessError):
                    detail = f"watchdog catch-up failed exit={exc.returncode}"
                else:
                    detail = f"watchdog catch-up failed: {exc}"
                if not args.json:
                    print(f"pi_daily_watchdog: {detail}", file=sys.stderr)
                send_missed_ingest_alert(run_date, detail)
    elif should_retry_payload:
        try:
            payload_retry = run_payload_retry(args.dry_run)
            payload_retry_attempted = not args.dry_run and payload_retry.get("status") != "deferred"
            payload_retry_failed = payload_retry.get("status") in {"failed", "held"}
        except (OSError, subprocess.SubprocessError) as exc:
            payload_retry_attempted = not args.dry_run
            payload_retry_failed = True
            if isinstance(exc, subprocess.TimeoutExpired):
                detail = f"payload retry timed out after {exc.timeout}s"
            elif isinstance(exc, subprocess.CalledProcessError):
                detail = f"payload retry failed exit={exc.returncode}"
            else:
                detail = f"payload retry failed: {exc}"
            payload_retry = {"status": "failed", "reason": detail}
            if not args.json:
                print(f"pi_daily_watchdog: {detail}", file=sys.stderr)
    elif (
        not args.dry_run
        and writable_error
        and now_utc >= ready_at
        and not complete
        and not active
    ):
        send_missed_ingest_alert(run_date, writable_error)
    publication = {"publication_current": None, "publication_issues": []}
    publication_state = "disabled"
    continuity = {"status": "not_due"}
    if _app_payload_enabled():
        publication_state = "not_checked"
        if complete and not active and not should_start and now_utc >= ready_at:
            publication = check_publication(run_date)
            publication_state = "current" if publication["publication_current"] else "stale_or_withheld"
            if publication["publication_current"] and publication.get("missing_dates"):
                publication_state = "incomplete_history"
            if not writable_error and not recovery.get("capture_attempted"):
                continuity = reconcile_missing_publication(
                    REPO_ROOT, publication, run_date, now_utc=now_utc, dry_run=args.dry_run,
                )
                payload_pending = payload_publication_pending(REPO_ROOT)
    publication_failed = (publication["publication_current"] is False
                          or publication.get("publication_continuous") is False)
    optional_evidence = {"status": "not_due"}
    if (not args.dry_run and complete and not active and not should_start and not writable_error
            and not payload_pending and not payload_retry_attempted and not recovery.get("capture_attempted")
            and publication.get("publication_current") is True and not publication_failed):
        try:
            from pi_product_evidence_dispatch import dispatch
            optional_evidence = dispatch(REPO_ROOT)
        except Exception as exc:  # Optional enrichment cannot replace financial pending.
            optional_evidence = {"status": "failed", "reason": type(exc).__name__}
    payload = {
        "now_utc": now_utc.isoformat(),
        "due_utc": due_utc.isoformat(),
        "ready_at_utc": ready_at.isoformat(),
        "run_date": run_date,
        "complete": complete,
        "capture_finalized": complete,
        "publication_state": publication_state,
        **publication,
        "service_active": active,
        "current_day_due": current_day_due,
        "catch_up_timeout_seconds": capture_budget,
        "runtime_writable": not bool(writable_error),
        "runtime_writable_error": writable_error,
        "started": should_start and not args.dry_run and not catch_up_failed,
        "catch_up_failed": catch_up_failed,
        "payload_pending": payload_pending,
        "payload_retry_attempted": payload_retry_attempted,
        "payload_retry_failed": payload_retry_failed,
        "payload_retry": payload_retry,
        "payload_continuity": continuity,
        "same_day_recovery": recovery,
        "optional_product_evidence": optional_evidence,
        "dry_run": bool(args.dry_run),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        status = "capture finalized" if complete else "capture missing"
        if payload["started"]:
            action = "started"
        elif payload["payload_retry_attempted"]:
            action = "payload retry attempted"
        else:
            action = "no action"
        print(
            f"pi_daily_watchdog: {run_date} {status}; publication={publication_state}; "
            f"service_active={active}; {action}"
        )
        if publication_failed:
            print("pi_daily_watchdog: " + ", ".join(publication["publication_issues"]), file=sys.stderr)
    if catch_up_failed or payload_retry_failed or publication_failed or recovery.get("status") in {
        "capture_failed", "recovery_evidence_unavailable", "unresolved_request_evidence_unavailable",
    }:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
