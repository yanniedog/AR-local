#!/usr/bin/python3
"""Report monthly Pi recovery transfer health separately from restore approval."""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

MAX_AGE_DAYS = 35
STATUS = Path("/var/lib/pi-os-recovery-image/last-result.json")
TITLE = "Pi monthly OS recovery image needs attention"


def verdict(status=STATUS, *, now=None):
    try:
        row = json.loads(status.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "OS_IMAGE_NEVER_RAN"
    except (OSError, ValueError, RecursionError):
        return "OS_IMAGE_STATUS_UNREADABLE"
    if not isinstance(row, dict):
        return "OS_IMAGE_STATUS_UNREADABLE"
    if row.get("result") == "RUNNING":
        return "OS_IMAGE_INCOMPLETE"
    if row.get("result") == "FAILED":
        return "OS_IMAGE_RUN_FAILED"
    if "result" in row or row.get("credentials_on_drive") is not False:
        return "OS_IMAGE_STATUS_UNREADABLE"
    if row.get("scope") != "monthly-os-recovery-v2":
        return "OS_IMAGE_UNCONFIRMED_CAPTURE"
    if (row.get("tar_exit_zero") is not True or row.get("state_compared") is not True
            or row.get("verified") != "rclone check --download"):
        return "OS_IMAGE_UNCONFIRMED_CAPTURE"
    if not isinstance(row.get("sha256sums_sha256"), str) or not re.fullmatch(
        "[0-9a-f]{64}", row["sha256sums_sha256"]
    ):
        return "OS_IMAGE_STATUS_UNREADABLE"
    if type(row.get("compressed_bytes")) is not int or row["compressed_bytes"] <= 0:
        return "OS_IMAGE_STATUS_UNREADABLE"
    try:
        completed = datetime.fromisoformat(row.get("completed_at"))
        if completed.tzinfo is None:
            return "OS_IMAGE_STATUS_UNREADABLE"
        local = completed.astimezone(ZoneInfo("Australia/Hobart"))
        dates = {local.date().isoformat()}
        if local.hour == 0 and local.minute < 15:
            dates.add((local.date() - timedelta(days=1)).isoformat())
        age = (now or datetime.now(timezone.utc)) - completed
    except (TypeError, ValueError, OverflowError):
        return "OS_IMAGE_STATUS_UNREADABLE"
    host = row.get("host")
    remote = row.get("remote")
    date = row.get("date")
    if (not isinstance(date, str) or date not in dates or age < timedelta(0) or not isinstance(host, str) or not host
            or not isinstance(remote, str) or not remote.endswith(f"/monthly-os-recovery/{date}-{host}")):
        return "OS_IMAGE_STATUS_UNREADABLE"
    return "OS_IMAGE_STALE" if age > timedelta(days=MAX_AGE_DAYS) else None


def observe_transfer(store, status=STATUS):
    started = datetime.now(timezone.utc)
    problem = verdict(status)
    # Compare inside the incident store lock. A late reader may not clear a
    # newer failure or reopen a recovered incident with a stale sample.
    store.observe("os-recovery-image", TITLE, problem or "OS_IMAGE_RUN_FAILED",
                  healthy=problem is None, observation_at=started,
                  recovery_started_at=started if problem is None else None,
                  record_failure=problem is not None)
    return problem


def observe_when_idle(store, status=STATUS):
    # The daily check can overlap the six-hour service. Only report an
    # interrupted capture if the worker no longer owns its directory lock.
    import fcntl
    import os

    try:
        directory = os.open(status.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return observe_transfer(store, status)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return "OS_IMAGE_ACTIVE"
        return observe_transfer(store, status)
    finally:
        os.close(directory)


def main():
    for code in ("/srv/ar-local/AR-local", "/srv/ar-local/alert-component-cbb75df1-20261102/code"):
        if Path(code, "pi_github_alerts.py").is_file():
            sys.path.insert(0, code)
            break
    from pi_github_alerts import configured_store, deliver

    store = configured_store()
    problem = observe_when_idle(store)
    delivery = deliver(store)
    print(json.dumps({"problem": problem, "delivery": delivery}, default=str))
    return 0 if delivery.get("result") == "DELIVERED" else 1


if __name__ == "__main__":
    sys.exit(main())
