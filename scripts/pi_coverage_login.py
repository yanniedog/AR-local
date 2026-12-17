#!/usr/bin/python3 -ISB
"""Read-only login shell for the dedicated hosted coverage identity on Linux."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

ROLE = "ar-local-coverage"
LOGIN = Path("/usr/local/libexec/ar-local-coverage-login")
REPORT = Path("/usr/local/libexec/ar-local-coverage-report.py")
DATA = "/srv/ar-local/data"
ENV = {"LANG": "C", "PATH": "/usr/bin:/bin", "SYSTEMD_COLORS": "0"}
UNITS = (
    "ar-local-daily", "ar-local-day-archive", "ar-local-drive-backup",
    "ar-local-payload-daily-archive", "ar-local-ingest-alert",
    "ar-local-daily-watchdog", "ar-local-issue-watchdog",
)
COMMAND = re.compile(r"coverage ([1-9]|[1-5][0-9]|60) ([0-9a-f]{64}) ([0-9a-f]{64})")


def parse(argv, env):
    if len(argv) != 2 or argv[0] != "-c" or "SSH_ORIGINAL_COMMAND" in env or "SSH_TTY" in env:
        raise ValueError
    match = COMMAND.fullmatch(argv[1])
    if not match:
        raise ValueError
    return match.groups()


def trusted_file(path, expected):
    for parent in path.parents:
        meta = parent.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022:
            raise ValueError
    meta = path.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_nlink != 1
            or meta.st_mode & 0o6022 or meta.st_size > 256 * 1024):
        raise ValueError
    source = path.read_bytes()
    if hashlib.sha256(source).hexdigest() != expected:
        raise ValueError
    return source


def check_identity():
    import grp
    import pwd
    # No general-purpose shell, second user, inherited administrative group or root.
    uid = os.getuid()
    account = pwd.getpwuid(uid)
    group = grp.getgrgid(account.pw_gid)
    # Primary membership is absent from gr_mem. Reject missing or shared NSS identities.
    owners = [(user.pw_name, user.pw_uid) for user in pwd.getpwall()
              if user.pw_gid == account.pw_gid or user.pw_uid == uid]
    if (uid == 0 or uid != os.geteuid() or account.pw_name != ROLE or account.pw_shell != str(LOGIN)
            or account.pw_gid == 0 or os.getgid() != account.pw_gid or os.getegid() != account.pw_gid
            or group.gr_name != ROLE or set(group.gr_mem) - {ROLE} or owners != [(ROLE, uid)]
            or set(os.getgroups()) - {account.pw_gid} or Path(__file__) != LOGIN
            or not sys.flags.isolated or not sys.flags.no_site or not sys.flags.dont_write_bytecode):
        raise ValueError


def host_summary():
    # No git invocation in the writable production tree and no raw journal messages.
    fs = os.statvfs(DATA)
    print("DISK_AVAILABLE_BYTES", fs.f_frsize * fs.f_bavail, flush=True)
    units = [name + ext for name in UNITS for ext in (".service", ".timer")]
    fields = "Id,LoadState,ActiveState,Result,ExecMainStatus,ExecMainExitTimestamp,LastTriggerUSec"
    result = subprocess.run(
        ["/usr/bin/systemctl", "--no-pager", "show", "--property=" + fields, *units],
        stdin=subprocess.DEVNULL, capture_output=True, env=ENV, cwd="/", timeout=12, check=False,
    )
    for line in result.stdout.decode("ascii", "replace").splitlines():
        key, sep, value = line.partition("=")
        if "::" in value or (key == "Id" and value not in units):
            continue
        if sep and key in fields.split(",") and re.fullmatch(r"[-+a-zA-Z0-9_. :]{0,100}", value):
            print("UNIT", key, value)
    if result.returncode or not result.stdout:
        print("HOST_STATE_INCOMPLETE")
    sys.stdout.flush()


def serve(argv, env, stream):
    days, login_sha, report_sha = parse(argv, env)
    check_identity()
    trusted_file(LOGIN, login_sha)
    report = trusted_file(REPORT, report_sha)
    if stream.isatty() or stream.read(1) != b"":
        raise ValueError
    host_summary()
    return subprocess.run(
        # Execute the sealed local bytes even if the installed path is replaced.
        ["/usr/bin/python3", "-ISB", "-", DATA, days],
        input=report, stderr=subprocess.DEVNULL, env=ENV, cwd="/",
        timeout=150, check=False,
    ).returncode


def main():
    import resource
    import signal
    signal.alarm(180)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    try:
        return serve(sys.argv[1:], os.environ, sys.stdin.buffer)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError):
        print("COVERAGE_UNAVAILABLE", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
