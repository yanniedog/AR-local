#!/usr/bin/python3 -I
"""Restricted payload backfill admission. No remote programs, paths or CLI options."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
from zoneinfo import ZoneInfo

HOBART = ZoneInfo("Australia/Hobart")
FIRST = "2026-10-29"
ACCOUNT = "ar-local-payload-backfill"
BASE = Path("/usr/local/libexec/ar-local-payload")
LOGIN = BASE / "command"
WORKER = BASE / "worker.sh"
RUNNER = BASE / "runner.py"
APPROVAL = BASE / "approval.json"
QUEUE = "/usr/local/bin/pi-shared-task"
REPO = Path("/srv/ar-local/AR-local")
HEX = re.compile("[0-9a-f]{64}")
MAX_BYTES = 4096
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "TZ": "Australia/Hobart"}


def require(value):
    if not value:
        raise ValueError("backfill request denied")


@dataclass(frozen=True)
class Request:
    mode: str
    policy: str
    dates: tuple[str, ...]
    bundle: str

    def wire(self):
        selection = ",".join(self.dates) if self.dates else "auto"
        return f"payload-v1 {self.mode} {self.policy} {selection} {self.bundle}"


def parse(command, today):
    require(isinstance(command, str) and command.isascii() and len(command) <= MAX_BYTES)
    version, mode, policy, selection, bundle = command.split(" ")
    require(version == "payload-v1" and mode in ("inventory", "report", "publish"))
    require(policy in ("population", "all") and HEX.fullmatch(bundle))
    dates = () if selection == "auto" else tuple(selection.split(","))
    require(dates or mode != "inventory")
    require(tuple(sorted(set(dates))) == dates)
    for value in dates:
        require(re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", value))
        require(FIRST <= value and date.fromisoformat(value) <= today)
    request = Request(mode, policy, dates, bundle)
    require(request.wire() == command)
    return request


def remaining(now):
    now = now.astimezone(HOBART)
    boundary = now.replace(hour=0, minute=30, second=0, microsecond=0)
    require(now < boundary or now >= boundary.replace(hour=3))
    if now >= boundary:
        boundary += timedelta(days=1)
    # Use elapsed seconds even if the civil clock changes.
    return int(boundary.timestamp() - now.timestamp()) - 120


def budget(mode, now):
    available = remaining(now)
    cap, minimum = (14400, 1200) if mode == "publish" else (1200, 1000)
    require(available >= minimum + 60)
    wait = min(1800, max(60, available - max(minimum, available // 2)))
    return min(cap, available - wait), wait


def trusted(path):
    # No symlink in the chain, no writable ancestors, no device or hard-link grants.
    for parent in reversed(path.parents):
        info = parent.lstat()
        require(info.st_uid == 0 and stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o022)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0)
        require(not info.st_mode & 0o022 and 0 < info.st_size <= 1024 * 1024)
        content = file.read(info.st_size + 1)
        current = os.fstat(fd)
        require(len(content) == info.st_size and os.path.samestat(info, path.lstat()))
        require(current.st_size == info.st_size and current.st_ctime_ns == info.st_ctime_ns)
        return content


def fingerprint(files):
    hashes = "".join(sha256(content).hexdigest() + "\n" for content in files)
    return sha256(hashes.encode("ascii")).hexdigest()


def unique_fields(pairs):
    require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def authorise(request, bundle, policy):
    require(isinstance(policy, dict) and set(policy) == {"bundle", "production", "modes", "publications"})
    require(request.bundle == bundle == policy["bundle"])
    require(re.fullmatch("[0-9a-f]{40}", policy["production"]))
    modes = policy["modes"]
    require(isinstance(modes, list) and all(m in ("inventory", "report") for m in modes))
    grants = policy["publications"]
    require(isinstance(grants, list) and all(HEX.fullmatch(x) for x in grants))
    if request.mode == "publish":
        # A read-only installation cannot be upgraded by a client confirmation,
        # a different waiver policy, or a wider date selection.
        require(sha256(request.wire().encode("ascii")).hexdigest() in grants)
    else:
        require(request.mode in modes)
    return policy["production"]


def admitted(request):
    code = fingerprint(trusted(path) for path in (LOGIN, WORKER, RUNNER))
    policy = json.loads(trusted(APPROVAL), object_pairs_hook=unique_fields)
    return authorise(request, code, policy)


def queue_args(request, now, commit):
    maximum, wait = budget(request.mode, now)
    return [QUEUE, "--project", "ar-local", "--resource", "ar-local", "--cpu-slots", "2",
            "--max-runtime", str(maximum), "--wait-timeout", str(wait), "--",
            str(LOGIN), "--queued", str(maximum), commit, request.wire()]


def worker_args(request, now, maximum, elapsed):
    cap = 14400 if request.mode == "publish" else 1200
    require(0 < maximum <= cap and elapsed >= 0)
    duration = min(maximum - elapsed, remaining(now))
    require(duration >= 990)
    return ["/bin/bash", str(WORKER), request.mode, request.policy,
            "-" if request.dates else FIRST, str(RUNNER), secrets.token_hex(12), FIRST,
            str(duration), *request.dates]


def check_ignored(files):
    """An ignored import, native extension or directory link can shadow the approved tree."""
    require(len(files) <= 8 * 1024 * 1024)
    for name in files.split(b"\0"):
        if not name:
            continue
        path = REPO / os.fsdecode(name)
        require(stat.S_ISREG(path.lstat().st_mode))
        # The worker runs isolated with -B -X pycache_prefix=/dev/null.
        # Ordinary interpreter caches are therefore inert. A legacy .pyc
        # beside the sources remains directly importable and is refused.
        if path.parent.name == "__pycache__" and re.fullmatch(
                r".+\.cpython-[0-9]+t?(?:\.opt-[0-9]+)?\.pyc", path.name):
            continue
        require(not name.endswith((b".py", b".pyc", b".pyo", b".so", b".pyd")))


def clean(expected):
    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "--no-optional-locks", "--no-replace-objects",
                                        "-c", "core.fsmonitor=false", *args],
                                       cwd=REPO, env=ENV, timeout=30, stderr=subprocess.DEVNULL)
    require(git("rev-parse", "HEAD") == (expected + "\n").encode("ascii"))
    require(not git("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none"))
    require(all(row.startswith(b"H ") for row in git("ls-files", "-v", "-z").split(b"\0") if row))
    check_ignored(git("ls-files", "--others", "--ignored", "--exclude-standard", "-z"))


def plan(report, request, today):
    """Accept a complete report before returning any per-day waiver."""
    require(request.mode == "publish" and len(report) <= 8 * 1024 * 1024)
    lines = report.splitlines()
    require(lines and lines[-1] == "REPORT_COMPLETE" and lines.count("REPORT_COMPLETE") == 1)
    selected = {}
    for line in lines[:-1]:
        if not line.startswith("WAIVER "):
            continue
        row = json.loads(line[7:], object_pairs_hook=unique_fields)
        require(isinstance(row, dict))
        decision = row.get("decision")
        if decision not in ("admitted", "waivable"):
            continue
        day, digest = row["date"], row["contract_digest"]
        require(re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", day))
        require(FIRST <= day and date.fromisoformat(day) <= today and day not in selected)
        require(not request.dates or day in request.dates)
        require(HEX.fullmatch(digest))
        selected[day] = f"{day} {decision} {digest}"
    return list(selected.values())


def check_request(command, production):
    request = parse(command, datetime.now(HOBART).date())
    require(admitted(request) == production)
    return request


def restricted_user(user):
    import grp

    require(user.pw_name == ACCOUNT and user.pw_shell == str(LOGIN))
    require(grp.getgrgid(user.pw_gid).gr_name == ACCOUNT and os.getgid() == user.pw_gid)
    require(not (set(os.getgroups()) - {user.pw_gid}))
    require(not any(os.isatty(fd) for fd in (0, 1, 2)))


def submit(request):
    """Keep the SSH session PID through sudo and relay cancellation to the queue."""
    # The only delegated argv is fixed. Replace network input with one
    # bounded message and EOF. Do not leave a waiting login process between
    # an SSH cancellation and the shared queue's signal handlers.
    data = request.wire().encode("ascii")
    reader, writer = os.pipe()
    try:
        require(reader > 2 and writer > 2)
        require(len(data) <= min(MAX_BYTES, os.fpathconf(writer, "PC_PIPE_BUF")))
        require(os.write(writer, data) == len(data))
        os.dup2(reader, 0, inheritable=True)
    finally:
        os.close(writer)
        os.close(reader)
    args = ["/usr/bin/sudo", "-n", "-u", "pi", "--", str(LOGIN), "--submit"]
    os.execve(args[0], args, ENV)


def main(argv):
    import pwd
    import time

    started = time.monotonic()
    require(sys.platform == "linux" and sys.flags.isolated and Path(__file__) == LOGIN)
    require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid())
    user = pwd.getpwuid(os.getuid())
    os.umask(0o077)
    os.chdir("/")
    environment = ENV.copy()
    if len(argv) == 2 and argv[0] == "-c":
        restricted_user(user)
        request = parse(argv[1], datetime.now(HOBART).date())
        admitted(request)
        # This is the entire delegation. No request bytes reach an argv slot
        # of sudo and the receiver repeats every check before queue submission.
        return submit(request)

    require(user.pw_name == "pi")
    if argv == ["--submit"]:
        command = sys.stdin.buffer.read(MAX_BYTES + 1).decode("ascii")
        request = parse(command, datetime.now(HOBART).date())
        commit = admitted(request)
        os.chdir(BASE)
        args = queue_args(request, datetime.now(HOBART), commit)
    elif len(argv) == 3 and argv[0] in ("--check", "--plan"):
        request = check_request(argv[2], argv[1])
        if argv[0] == "--plan":
            rows = plan(sys.stdin.buffer.read(8 * 1024 * 1024 + 1).decode("utf8"),
                        request, datetime.now(HOBART).date())
            for row in rows:
                print(row)
        else:
            clean(argv[1])
            require(remaining(datetime.now(HOBART)) > 0)
        return 0
    else:
        require(len(argv) == 4 and argv[0] == "--queued" and re.fullmatch("[1-9][0-9]{2,4}", argv[1]))
        request = check_request(argv[3], argv[2])
        environment.update(APPROVED_COMMIT=argv[2], APPROVED_REQUEST=request.wire())
        clean(argv[2])
        elapsed = int(time.monotonic() - started) + 1
        args = worker_args(request, datetime.now(HOBART), int(argv[1]), elapsed)
    os.execve(args[0], args, environment)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError, OverflowError):
        print("payload backfill request or installation refused", file=sys.stderr)
        raise SystemExit(1)
