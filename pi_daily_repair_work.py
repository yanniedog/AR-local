"""One current-day repair pass inside the supervised, once-only service."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import subprocess
import time
from zoneinfo import ZoneInfo


def attempt_publication(watchdog, deadline, **kwargs):
    """Never consume a retry reservation in a service that will kill the publisher."""
    from pi_payload_retry_policy import RETRY_BUDGET_SECONDS
    if deadline is not None and deadline - time.monotonic() < RETRY_BUDGET_SECONDS:
        return {"status": "blocked", "reason": "insufficient_publication_runtime"}
    return {"status": "publication_attempted", "outcome": watchdog.run_payload_retry(False, **kwargs)}


def repair(watchdog, recovery, day, now, read_pending=None, *, execution_deadline=None):
    reason = recovery.recovery_block_reason(watchdog.REPO_ROOT, include_ingest_lock=False)
    if reason:
        return {"status": "blocked", "reason": reason}
    observation = recovery.selected_observation(recovery.data_state_root(watchdog.REPO_ROOT), day)
    if observation is None:
        return {"status": "blocked", "reason": "no_verified_current_day_capture; no blind full rerun"}
    pending = (read_pending or watchdog.read_payload_publication_pending)(watchdog.REPO_ROOT)
    if (pending and isinstance(observation,dict) and observation.get('pointer')
            and pending.get('pointer')!=observation['pointer']):
        from pi_population_publication import reconcile_selected_population_pending
        if reconcile_selected_population_pending(watchdog.REPO_ROOT,day):
            pending = (read_pending or watchdog.read_payload_publication_pending)(watchdog.REPO_ROOT)
    if pending:
        from cdr_population_recovery import population_pending_recovery_allowed
        from cdr_population_pending import only_historical, population_queue
        recovery_pending = (population_pending_recovery_allowed(pending, observation)
                            or only_historical(pending, day))
        pointer = pending.get("pointer", {})
        queued = pending.get("queued_pointers", [])
        if not recovery_pending and (not isinstance(pointer, dict) or pending.get("run_date") != day
                or pointer.get("observation_date") != day or not isinstance(queued, list)
                or queued or "selection_retry" in pending):
            scope = population_queue(pending, day)
            from app_payload_observation_gate import publication_allowed
            if (scope and scope[0] == observation.get('pointer')
                    and publication_allowed(observation['contract'])[0]):
                from pi_payload_retry_policy import publication_source_key
                return attempt_publication(watchdog, execution_deadline,
                                           source_key=publication_source_key({'pointer': scope[0]}))
            return {"status": "blocked", "reason": "publication_scope_not_exclusively_today"}
        if not recovery_pending:
            return attempt_publication(watchdog, execution_deadline)
    return recovery.run_same_day_recovery(watchdog.REPO_ROOT, now_utc=now,
                                         dry_run=False, launch=watchdog.run_recovery_ingest,
                                         daily_pass=True, execution_deadline=execution_deadline)


def service_deadline():
    # Start at ExecMainStart, earlier than queue admission/READY, so queue wait
    # and wrapper setup are charged too. The supervisor fixes runtime at 1100s.
    result = subprocess.run(["systemctl", "show", "ar-local-queue-task-daily-repair.service",
                             "--property=ExecMainStartTimestampMonotonic", "--value"],
                            check=True, capture_output=True, text=True, timeout=5)
    started = int(result.stdout.strip()) / 1_000_000
    if started <= 0:
        raise RuntimeError("daily repair service start timestamp unavailable")
    return started + 1100


def main():
    # No direct/manual worker execution outside the admission wrapper.
    receipt = Path(os.environ["AR_LOCAL_DAILY_REPAIR_RECEIPT"])
    now = datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo("Australia/Hobart")).date().isoformat()
    claim = json.loads(receipt.read_text())
    if (receipt != Path("/var/lib/ar-local-daily-repair") / (day + ".json")
            or claim["invocation"] != os.environ.get("INVOCATION_ID")
            or not any(line.endswith("/ar-local-queue-task-daily-repair.service")
                       for line in Path("/proc/self/cgroup").read_text().splitlines())):
        raise RuntimeError("worker is outside its claimed service invocation")
    repo = Path(os.environ.get("AR_LOCAL_CODE_ROOT", Path(__file__).resolve().parent))
    sys.path.insert(0, str(repo))
    import pi_daily_watchdog as watchdog
    import pi_cdr_recovery as recovery
    from pi_daily_sync import read_payload_publication_pending
    result = repair(watchdog, recovery, day, now, read_payload_publication_pending,
                    execution_deadline=service_deadline())
    with receipt.with_suffix(".result.json").open("x", encoding="utf-8") as stream:
        json.dump({"date": day, "result": result}, stream); stream.flush(); os.fsync(stream.fileno())
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
