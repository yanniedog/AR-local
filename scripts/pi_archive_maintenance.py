#!/usr/bin/python3 -ISB
"""Bounded, read-only day-archive login shell and hosted client. No repair authority."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from zoneinfo import ZoneInfo

ROLE = "ar-local-day-archive"
LOGIN = Path("/usr/local/libexec/ar-local-day-archive-login")
LEDGER = Path("/var/lib/ar-local-day-archives/meta/raw-progress.jsonl")
HOBART = ZoneInfo("Australia/Hobart")
FIRST = date(2026, 5, 13)
GAPS = frozenset({"2026-05-14", "2026-06-26", "2026-10-08", "2026-10-09", "2026-10-10"})
SCHEMA = "ar-local-daily-cdr-raw-record-v1"
SERIES = "daily-cdr-raw-records"
SHA = r"[0-9a-f]{64}"
DAY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
COMMAND = re.compile(
    rf"archive ({SHA}) (status|plan-backfill (?:[1-9]|[1-3][0-9]|40)|plan-dates {DAY}(?:,{DAY}){{0,39}})"
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def parse(command, today):
    match = COMMAND.fullmatch(command)
    if not match:
        raise ValueError
    digest, action = match.groups()
    mode, _, value = action.partition(" ")
    if mode == "plan-dates":
        dates = value.split(",")
        if sorted(set(dates)) != dates or any(
            d in GAPS or not FIRST <= date.fromisoformat(d) < today for d in dates
        ):
            raise ValueError
    return digest, mode, value


def budget(mode, now):
    """Upper bounds for a subsequent operator queue request, never an admission."""
    if mode not in ("status", "plan-dates", "plan-backfill") or now.utcoffset() is None:
        raise ValueError
    now = now.astimezone(HOBART)
    start = now.replace(hour=0, minute=30, second=0, microsecond=0)
    end = start.replace(hour=3)
    if start <= now < end:
        return 0, 0  # Inventory stays available without a maintenance budget.
    if now >= start:
        start += timedelta(days=1)
    available = int(start.timestamp() - now.timestamp()) - 120
    minimum, cap = (400, 600) if mode == "status" else (1200, 20400)
    if available < minimum + 60:
        return 0, 0
    wait = min(1800, max(60, available - max(minimum, available // 2)))
    return min(cap, available - wait), wait


def unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError
    return record


def validated_row(line, today):
    row = json.loads(line.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(row, dict) or row.get("schema") != SCHEMA:
        raise ValueError
    # Control and failure rows may omit the series, never name a foreign one.
    if "series" in row and row["series"] != SERIES:
        raise ValueError
    day = row["date"]
    if day == "CONTROL":
        if row.get("kind") != "control":
            raise ValueError
        return None
    if not re.fullmatch(DAY, day) or not FIRST <= date.fromisoformat(day) <= today:
        raise ValueError
    generation = row.get("generation_id")
    if "generation_id" in row and not re.fullmatch(rf"obs-{day}-[0-9a-f]{{16}}", generation):
        raise ValueError
    if row["result"] == "FAIL":
        return day, generation, None
    kind, suffix = ("gap", ".GAP.json") if day in GAPS else ("day", ".tar.zst")
    names = {day + suffix}
    if generation:
        names.add(f"{day}.{generation}{suffix}")
    if (row["series"] != SERIES or row["kind"] != kind
            or type(row["bytes"]) is not int or row["bytes"] <= 0
            or not re.fullmatch(SHA, row["sha256"])):
        raise ValueError
    if row["result"] == "DRY_RUN" and "remote_name" not in row and generation is None:
        return None  # Local build only. It never replaces a remote receipt.
    if row["result"] != "PASS" or row["remote_name"] not in names:
        raise ValueError
    return day, generation, (row["remote_name"], row["sha256"], row["bytes"])


def inventory(data, today):
    """Classify every completed day. Keep disputed receipts out of repair selection."""
    if not data or not data.endswith(b"\n") or today <= FIRST or (today - FIRST).days > 36525:
        raise ValueError
    prior, objects = {}, {}
    attempted, successful, disputed, failed_generations = set(), set(), set(), set()
    for line in data[:-1].split(b"\n"):
        if not line or len(line) > 65536:
            raise ValueError
        item = validated_row(line, today)
        if not item:
            continue
        day, generation, receipt = item
        if day == today.isoformat():
            continue
        attempted.add(day)
        if receipt:
            successful.add(day)
            failed_generations.discard((day, generation))
            if (prior.setdefault((day, generation), receipt) != receipt
                    or objects.setdefault(receipt[0], receipt[1:]) != receipt[1:]):
                disputed.add(day)
        else:
            if generation:
                failed_generations.add((day, generation))
            if day in successful:
                disputed.add(day)
    # A PASS for one capture cannot attest to an outstanding failed capture.
    disputed.update(day for day, _ in failed_generations if day in successful)
    gaps, gap_receipts, missing, failed, passed = [], [], [], [], 0
    for offset in range((today - FIRST).days):
        day = (FIRST + timedelta(days=offset)).isoformat()
        if day in GAPS:
            gaps.append(day)
            if day in successful and day not in disputed:
                gap_receipts.append(day)
        elif day in disputed:
            continue
        elif day not in attempted:
            missing.append(day)
        elif day not in successful:
            failed.append(day)
        else:
            passed += 1
    return dict(ledger_pass_days=passed, missing=missing, failed=failed,
                gaps=gaps, gap_receipts=gap_receipts, disputed=sorted(disputed))


def proposal(command, data, now):
    digest, mode, value = parse(command, now.date())
    runtime, wait = budget(mode, now)
    overview = inventory(data, now.date())
    eligible = sorted(overview["failed"] + overview["missing"])
    selected = []
    if mode == "plan-dates":
        selected = value.split(",")
        if not set(selected).issubset(eligible):
            raise ValueError
    elif mode == "plan-backfill":
        selected = eligible[:int(value)]
        if not selected:
            raise ValueError
    body = dict(schema="ar-local-archive-inventory-v1", mode=mode, login_sha256=digest,
                ledger_sha256=sha(data), as_of=now.isoformat(), through=(now.date() - timedelta(days=1)).isoformat(),
                selected=selected, max_runtime_seconds=runtime, wait_timeout_seconds=wait,
                result="INVENTORY" if mode == "status" else "PROPOSAL_ONLY", **overview)
    if mode == "plan-backfill":
        body["max_days"] = int(value)
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return encoded, sha(encoded.encode("ascii"))


def checked_bytes(path, owner, limit, *, source=False):
    """Walk from / using directory handles. Never follow a link or block on a FIFO."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory_flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", directory_flags)
    try:
        for position, part in enumerate(path.parts[1:], 1):
            directory = os.fstat(fd)
            if directory.st_uid not in (0, owner) or directory.st_mode & 0o022:
                raise ValueError
            if (path == LEDGER and position == len(path.parts) - 1
                    and (directory.st_uid != owner or directory.st_gid != os.getgid()
                         or stat.S_IMODE(directory.st_mode) != 0o710)):
                raise ValueError  # The reader may traverse meta, never enumerate it.
            successor = os.open(part, flags if position == len(path.parts) - 1 else directory_flags, dir_fd=fd)
            os.close(fd)
            fd = successor
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != owner or before.st_nlink != 1
                or not 0 < before.st_size <= limit
                or stat.S_IMODE(before.st_mode) != (0o755 if source else 0o640)
                or (not source and before.st_gid != os.getgid())):
            raise ValueError
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(before.st_size + 1)
        after = os.fstat(fd)
        if (len(data) != before.st_size or before.st_ctime_ns != after.st_ctime_ns
                or before.st_mtime_ns != after.st_mtime_ns or after.st_size != before.st_size
                or after.st_nlink != 1):
            raise ValueError
        return data
    finally:
        os.close(fd)


def identity():
    import grp
    import pwd
    uid = os.getuid()
    user = pwd.getpwuid(uid)
    if (not uid or os.geteuid() != uid or user.pw_name != ROLE or user.pw_shell != str(LOGIN)
            or not user.pw_gid or user.pw_gid != os.getgid() or os.getegid() != user.pw_gid
            or set(os.getgroups()) - {user.pw_gid} or Path(__file__) != LOGIN
            or not sys.flags.isolated or not sys.flags.no_site or not sys.flags.dont_write_bytecode):
        raise ValueError
    group = grp.getgrgid(user.pw_gid)
    if (group.gr_name != ROLE or set(group.gr_mem) - {ROLE}
            or any(p.pw_uid != uid and p.pw_gid == user.pw_gid for p in pwd.getpwall())):
        raise ValueError
    writer = pwd.getpwnam("pi")
    if not writer.pw_uid or user.pw_gid == writer.pw_gid or uid == writer.pw_uid:
        raise ValueError
    return writer.pw_uid


def require_session(argv, env, stream):
    if (len(argv) != 2 or argv[0] != "-c" or "SSH_ORIGINAL_COMMAND" in env or "SSH_TTY" in env
            or stream.isatty() or stream.read(1) != b""):
        raise ValueError


def serve(argv, env, stream):
    import resource
    import signal
    signal.alarm(30)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
    resource.setrlimit(resource.RLIMIT_AS, (256 << 20, 256 << 20))
    require_session(argv, env, stream)
    writer = identity()
    now = datetime.now(HOBART)
    digest, mode, _ = parse(argv[1], now.date())
    budget(mode, now)
    if sha(checked_bytes(LOGIN, 0, 256 << 10, source=True)) != digest:
        raise ValueError
    data = checked_bytes(LEDGER, writer, 16 << 20)
    encoded, checksum = proposal(argv[1], data, datetime.now(HOBART))
    print(encoded)
    print("INVENTORY_SHA256", checksum)


def client_command(env, digest, today):
    mode, days, limit = env["MODE"], env["DATES"], env["MAX_DAYS"]
    command = f"archive {digest} {mode}"
    if mode == "plan-dates":
        command += " " + ",".join(days.split(" "))
    elif days:
        raise ValueError
    if mode == "plan-backfill":
        command += " " + limit
    elif limit != "8":
        raise ValueError
    if parse(command, today)[1] != mode:
        raise ValueError
    return command


def main():
    try:
        if Path(__file__) == LOGIN:
            serve(sys.argv[1:], os.environ, sys.stdin.buffer)
        elif (Path(__file__).name == "pi_archive_maintenance.py" and sys.argv[1:] == ["--client"]
              and os.environ.get("GITHUB_ACTIONS") == "true"):
            now = datetime.now(HOBART)
            command = client_command(os.environ, sha(Path(__file__).read_bytes()), now.date())
            budget(os.environ["MODE"], now)
            subprocess.run(["ssh", "-n", "-T", "ar-local-pi5", command],
                           stdin=subprocess.DEVNULL, timeout=60, check=True)
        else:
            raise ValueError
    except (KeyError, ValueError, TypeError, OSError, OverflowError, RecursionError, subprocess.SubprocessError):
        print("ARCHIVE_INVENTORY_UNAVAILABLE", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
