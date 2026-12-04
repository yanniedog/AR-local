"""Scheduled final gap recovery for one Australia/Hobart source date."""
import json
import os
import sys
import tempfile
import time
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from cdr_atomic import ImmutablePathError, atomic_write_bytes, atomic_write_json
from pi_daily_repair_queue import main as shared_queue

HOBART = ZoneInfo("Australia/Hobart")
UNIT = "ar-local-queue-task-evening-ingest.service"
STATE = Path("/var/lib/ar-local-evening-ingest")
RUNTIME = 3000
QUEUE_WAIT = 300


def claim(state, now, invocation):
    local = now.astimezone(HOBART)
    if (local.hour, local.minute) != (23, 0):
        return None, "outside_2300_minute"
    path = state / local.date().isoformat() / "claim.json"
    receipt = {"day": local.date().isoformat(), "started": now.isoformat(), "invocation": invocation}
    try:
        created = atomic_write_json(path, receipt, create_once=True)
    except ImmutablePathError:
        created = False
    if not created:
        return None, "already_attempted"
    atomic_write_json(state / 'active-claim.json', receipt)
    return path.parent, 'claimed'


def configure_local_archive(day):
    from pi_daily_cdr_day_archive_ingest import load_day_archive_env
    from pi_daily_cdr_day_archive_transport import CANARY_ROOT_PARENT, DayArchiveRclone
    root = Path(tempfile.mkdtemp(prefix=f"evening-gap-{day}-", dir=CANARY_ROOT_PARENT))
    config = root / "config"
    config.mkdir(mode=0o700)
    atomic_write_bytes(config / "rclone.conf", b"[evening]\ntype = local\n", create_once=True)
    env = config / "day-archive.env"
    atomic_write_bytes(env, (
        f"AR_LOCAL_DAY_ARCHIVE_REMOTE=evening:{root}/archive\n"
        f"AR_LOCAL_DAY_ARCHIVE_SPOOL={root}/spool\nRCLONE_CONFIG={config}/rclone.conf\n"
    ).encode(), create_once=True)
    os.environ["AR_LOCAL_DAY_ARCHIVE_ENV"] = str(env)
    load_day_archive_env()
    if not DayArchiveRclone(config / "rclone.conf", os.environ["AR_LOCAL_DAY_ARCHIVE_REMOTE"], "").local_backend:
        raise RuntimeError("evening archive requires its local backend")
    return root


def worker(root, day, now):
    from pi_cdr_recovery import run_same_day_recovery
    from pi_daily_watchdog import REPO_ROOT, run_daily_ingest

    midnight = (now.astimezone(HOBART) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    deadline = time.monotonic() + min(RUNTIME - 60, (midnight - now).total_seconds() - 90)

    def capture(date, timeout, generation, reservation_id):
        if date != day:
            raise ValueError("evening capture date changed")
        archive = configure_local_archive(day)
        atomic_write_json(root / "capture.json", {"generation": generation, "archive_root": str(archive),
                                                  "reservation_id": reservation_id},
                          create_once=True)
        run_daily_ingest(day, False, resume_same_day=True, final_gaps=True,
                         expected_generation=generation, timeout_seconds=timeout, final_gap_reservation=reservation_id)

    result = run_same_day_recovery(REPO_ROOT, now_utc=now, dry_run=False, launch=capture,
                                   daily_pass=True, execution_deadline=deadline, final_gaps=True)
    atomic_write_json(root / "result.json", result, create_once=True)
    print(json.dumps(result), flush=True)
    if result["status"] in {"complete", "upstream_gaps_remain", "capture_finished"}:
        # Publishing stays disabled here; durably queue the improved revision for the existing publisher.
        from pi_daily_sync import current_publication_pointer, mark_payload_publication_pending
        pointer = current_publication_pointer(REPO_ROOT)
        if pointer:
            mark_payload_publication_pending(REPO_ROOT, "evening_revision", pointer, allow_policy_supersession=True)
    return 0 if result["status"] in {
        "complete", "no_remaining_primary_gaps", "upstream_gaps_remain", "capture_finished",
    } else 1


def main(argv):
    if not any(line.endswith("/" + UNIT) for line in Path("/proc/self/cgroup").read_text().splitlines()):
        raise RuntimeError("evening ingest requires its dedicated systemd unit")
    now = datetime.now(timezone.utc)
    local = now.astimezone(HOBART)
    invocation = os.environ["INVOCATION_ID"]
    if argv == ["--claim"]:
        root, status = claim(STATE, now, invocation)
        print(json.dumps({"status": status}), flush=True)
        return 0 if root else 1  # ExecCondition skips late and duplicate starts.
    if argv == ["--queue"]:
        root = STATE / local.date().isoformat()
        if json.loads((root / "claim.json").read_bytes())["invocation"] != invocation:
            raise RuntimeError("queue invocation differs from scheduled claim")
        return shared_queue(UNIT, ["run", "--project", "ar-local", "--resource", "ar-local",
                            "--mode", "exclusive", "--cpu-slots", "3", "--wait-timeout", str(QUEUE_WAIT),
                            "--max-runtime", str(RUNTIME), "--", sys.executable, "-B",
                            str(Path(__file__).resolve()), "--work", root.name])
    if argv == ["--finish"]:
        active = STATE / 'active-claim.json'
        receipt = json.loads(active.read_bytes()) if active.is_file() else {}
        if receipt.get('invocation') == invocation:
            root = STATE / date.fromisoformat(receipt['day']).isoformat()
            if json.loads((root / 'claim.json').read_bytes()) != receipt:
                raise RuntimeError('evening stop invocation differs from scheduled claim')
            atomic_write_json(root / "finished.json", {"systemd_result": os.environ["SERVICE_RESULT"]},
                              create_once=True)
            if (root / "capture.json").is_file():
                return shared_queue(UNIT, ["--restore-dashboard"])
        return 0
    if argv == ["--work", local.date().isoformat()] and local.hour == 23 and local.minute < 7:
        root = STATE / argv[1]
        if json.loads((root / "claim.json").read_bytes())["invocation"] == invocation:
            return worker(root, argv[1], now)
    raise RuntimeError("evening work lacks its current scheduled claim")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
