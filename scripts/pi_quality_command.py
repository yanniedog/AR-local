#!/usr/bin/python3 -I
"""Installed login and queue entry point for the Pi quality account."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import select
import sys
from zoneinfo import ZoneInfo

ACCOUNT = "ar-local-quality"
BASE = Path("/usr/local/libexec/ar-local-quality")
LOGIN = BASE / "command"
WORKER = BASE / "worker.sh"
POLICY = BASE / "approval.json"
QUEUE = "/usr/local/bin/pi-shared-task"
ROOT = Path("/srv/ar-local")
CONTROL = Path("/var/lib/ar-local-quality-ci")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8",
       "TZ": "Australia/Hobart", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
       "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
HOBART = ZoneInfo(ENV["TZ"])
HEX = re.compile("[0-9a-f]{64}")
OPERATION = re.compile("gh-[1-9][0-9]{0,19}-[1-9][0-9]{0,3}")
RUNTIME = re.compile("[0-9a-f]{12}-[0-9]{8}")
READ = frozenset(("preflight", "inspect", "discover"))
MAX_BYTES = 1024


def require(value):
    if not value:
        raise ValueError("invalid quality request")


@dataclass(frozen=True)
class Request:
    mode: str
    target: str
    bundle: str
    runtime: str
    operation: str
    profile: str
    minutes: str
    cache: str
    digest: str

    def wire(self):
        return " ".join(("quality-v1", self.mode, self.target, self.bundle, self.runtime,
                         self.operation, self.profile, self.minutes, self.cache, self.digest))

    def grant(self):
        start = replace(self, mode="canary") if self.mode == "stop" else self
        return sha256(start.wire().encode("ascii")).hexdigest()

    @property
    def python(self):
        return ROOT / ("quality-python-" + self.runtime) / "bin/python3"


def parse(command):
    require(isinstance(command, str) and command.isascii() and len(command) <= MAX_BYTES)
    version, *tokens = command.split(" ")
    require(version == "quality-v1" and len(tokens) == 9)
    r = Request(*tokens)
    require(r.mode in READ | {"canary", "stop", "seal-cache"})
    require(re.fullmatch("[0-9a-f]{40}", r.target) and HEX.fullmatch(r.bundle))
    require(RUNTIME.fullmatch(r.runtime))
    if r.mode in ("preflight", "discover"):
        require(r.operation == "-")
    else:
        require(OPERATION.fullmatch(r.operation))
    if r.mode in ("canary", "stop"):
        require(r.profile in ("legacy", "allocation-v1") and r.minutes in ("90", "150"))
        if r.cache != "-":
            require(OPERATION.fullmatch(r.cache) and r.cache != r.operation and HEX.fullmatch(r.digest))
        else:
            require(r.digest == "-")
    else:
        require((r.profile, r.minutes, r.cache, r.digest) == ("-",) * 4)
    require(r.wire() == command)
    return r


def trusted(path):
    for parent in reversed(path.parents):
        info = parent.lstat()
        require(info.st_uid == 0 and stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o022)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0)
        require(not info.st_mode & 0o022 and 0 < info.st_size <= 1024 * 1024)
        data = file.read(info.st_size + 1)
        after = os.fstat(fd)
        require(len(data) == info.st_size and os.path.samestat(info, path.lstat()))
        require(after.st_size == info.st_size and after.st_ctime_ns == info.st_ctime_ns)
        return data


def unique_fields(pairs):
    require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def fingerprint(files):
    return sha256("".join(sha256(data).hexdigest() + "\n" for data in files).encode("ascii")).hexdigest()


def authorise(r, bundle, policy, now):
    require(isinstance(policy, dict) and set(policy) == {
        "bundle", "target", "runtime", "read", "grants", "expires"})
    require(bundle == r.bundle == policy["bundle"] and r.target == policy["target"])
    require(r.runtime == policy["runtime"] and type(policy["expires"]) is int)
    read, grants = policy["read"], policy["grants"]
    require(isinstance(read, list) and all(x in READ for x in read))
    require(isinstance(grants, list) and all(HEX.fullmatch(x) for x in grants))
    require(r.mode in read if r.mode in READ else r.grant() in grants)
    # A cleanup request requires both the original grant and its private
    # per-run claim. Admission expiry must not strand a live child.
    if r.mode != "stop":
        require(0 < policy["expires"] - now.timestamp() <= 86400)
    return policy["expires"]


def admitted(r):
    bundle = fingerprint(trusted(path) for path in (LOGIN, WORKER))
    policy = json.loads(trusted(POLICY), object_pairs_hook=unique_fields)
    return authorise(r, bundle, policy, datetime.now(HOBART))


def limits(r):
    require(r.mode in ("seal-cache", "canary"))
    return (1800, 600) if r.mode == "seal-cache" else ((6000 if r.minutes == "90" else 9600), 1800)


def budget(r, now, expires, queued=False):
    require(r.mode in ("seal-cache", "canary"))
    now = now.astimezone(HOBART)
    close = now.replace(hour=0, minute=30, second=0, microsecond=0)
    require(now < close or now >= close.replace(hour=3))
    if now >= close:
        close += timedelta(days=1)
    seconds, wait = limits(r)
    # Reserve two minutes beyond the queue's complete budget, independently
    # of the helper's own deadline. Reject an insufficient window up front.
    require(now.timestamp() + seconds + (0 if queued else wait) + 120 <= min(close.timestamp(), expires))
    return seconds, wait


def queue_args(r):
    seconds, wait = limits(r)
    return [QUEUE, "--project", "ar-local", "--resource", "ar-local",
            "--cpu-slots", "2" if r.mode == "canary" else "1",
            "--max-runtime", str(seconds), "--wait-timeout", str(wait),
            "--", str(LOGIN), "--queued", *r.wire().split(" ")]


def worker_args(r):
    cache = (ROOT / ("quality-audit-cache-" + r.cache) / "manifest.json").as_posix() if r.cache != "-" else ""
    args = ["/bin/bash", str(WORKER), r.mode, r.target, r.python.as_posix(), r.profile, r.operation,
            r.minutes, cache, r.digest if cache else ""]
    if r.mode == "stop":
        args.append(replace(r, mode="canary").wire())
    return args


def claim_path(r):
    st = CONTROL.lstat()
    require(CONTROL.resolve(strict=True) == CONTROL and stat.S_ISDIR(st.st_mode))
    require(st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700)
    return CONTROL / r.operation


def owned_claim(r, token):
    return (r.grant() + " " + sha256(token.encode("ascii")).hexdigest() + "\n").encode("ascii")


def claim(r, token):
    # Retain completed and failed claims. A retry needs a new operation ID.
    path = claim_path(r)
    expected = owned_claim(r, token)
    if r.mode == "canary":
        op = ROOT / ("quality-operation-" + r.operation)
        require(not os.path.lexists(op))
        with path.open("xb") as out:
            out.write(expected)
            out.flush()
            os.fsync(out.fileno())
    elif r.mode == "stop":
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            st = os.fstat(f.fileno())
            require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid())
            require(f.read(len(expected) + 1) == expected)
    else:
        require(r.mode == "seal-cache")


def restricted_user(user):
    import grp
    require(user.pw_name == ACCOUNT and user.pw_shell == str(LOGIN))
    require(grp.getgrgid(user.pw_gid).gr_name == ACCOUNT and os.getgid() == user.pw_gid)
    require(not (set(os.getgroups()) - {user.pw_gid}))
    require(not any(os.isatty(fd) for fd in (0, 1, 2)))


def bounded_input():
    signal.alarm(10)
    try:
        data = sys.stdin.buffer.read(MAX_BYTES + 1)
        require(len(data) <= MAX_BYTES)
        return data.decode("ascii")
    finally:
        signal.alarm(0)


def forward(r):
    token = bounded_input()
    require(HEX.fullmatch(token) if r.mode in ("canary", "stop") else not token)
    data = (r.wire() + "\n" + token).encode("ascii")
    readfd, writefd = os.pipe()
    try:
        require(readfd > 2 and writefd > 2 and len(data) <= os.fpathconf(writefd, "PC_PIPE_BUF"))
        require(os.write(writefd, data) == len(data))
        os.dup2(readfd, 0, inheritable=True)
    finally:
        os.close(readfd)
        os.close(writefd)
    args = ["/usr/bin/sudo", "-n", "-u", "pi", "--", str(LOGIN), "--submit"]
    os.execve(args[0], args, ENV)


def cancellation_path(r):
    return claim_path(r).with_suffix(".cancelled")


def submit(r, expires, token):
    if r.mode in READ:
        return worker_args(r)
    require(HEX.fullmatch(token) if r.mode in ("canary", "stop") else not token)
    if r.mode == "stop":
        claim(r, token)
        cancellation_path(r).touch(mode=0o600, exist_ok=True)
        return worker_args(r)
    budget(r, datetime.now(HOBART), expires)
    args = queue_args(r)
    claim(r, token)
    return args


def queue_submission(r, args):
    # The queue wrapper only translates INT and TERM into systemd cleanup.
    # Keep a server-side parent to relay SSH hangups during wait and execution.
    require(parse(r.wire()) == r and args == queue_args(r))
    cancelled = False

    def mark_cancelled(*_):
        nonlocal cancelled
        cancelled = True

    previous = {s: signal.signal(s, mark_cancelled)
                for s in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)}
    try:
        if cancelled:
            return 143
        child = subprocess.Popen([QUEUE, *args[1:]], stdin=subprocess.DEVNULL, env=ENV,
                                 start_new_session=True, shell=False)
        try:
            if r.mode == "canary":
                with claim_path(r).with_suffix(".pid").open("x", encoding="ascii") as f:
                    f.write(str(child.pid) + "\n")
                require(not os.path.lexists(cancellation_path(r)))
            while not cancelled:
                try:
                    rc = child.wait(timeout=0.25)
                    return rc if rc >= 0 else 128 - rc
                except subprocess.TimeoutExpired:
                    continue
            return 143
        finally:
            if child.poll() is None:
                # Never send SIGKILL to the submitter. Its own cancellation
                # deadline supervises the monitored unit and descendants.
                try:
                    child.terminate()
                    rc = child.wait()
                    require(rc in (0, 130, 143, -signal.SIGTERM))
                finally:
                    if r.mode == "canary":
                        sweep_canary(replace(r, mode="stop"))
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def stop_submitter(r):
    # The installed pi-shared-task wrapper execs this exact interpreter and
    # argument vector. Hold the pidfd across verification, signal and wait.
    start = replace(r, mode="canary")
    pid_file = claim_path(r).with_suffix(".pid")
    try:
        raw = pid_file.read_text(encoding="ascii")
    except FileNotFoundError:
        return  # Submission may have ended before its pid file was created.
    require(re.fullmatch(r"[1-9][0-9]{0,8}\n", raw))
    pid = int(raw)
    require(pid > 1)
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    try:
        expected = ["/usr/bin/python3", "/usr/local/lib/shared-pi-queue/pi_shared_task.py"]
        args = queue_args(start)
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        if cmdline != ("\0".join(expected + args[1:]) + "\0").encode("ascii"):
            # Exited, replaced, or a different process. Never signal it.
            return
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        watcher = select.poll()
        watcher.register(fd, select.POLLIN)
        require(watcher.poll(150000))
    except (ProcessLookupError, FileNotFoundError):
        pass
    finally:
        os.close(fd)


def sweep_canary(r):
    require(r.mode == "stop" and parse(r.wire()) == r)
    cancellation_path(r).touch(mode=0o600, exist_ok=True)
    subprocess.run(["/bin/bash", str(WORKER), *worker_args(r)[2:]], check=True, shell=False,
                   stdin=subprocess.DEVNULL, env=ENV, timeout=150)


def stop_owned_canary(r):
    # Stop requests reach this function only after the owner proof is accepted.
    # Always check both units, even when submitter identity or liveness is lost.
    try:
        stop_submitter(r)
    finally:
        sweep_canary(r)
    return 0


def main(argv):
    import pwd
    require(sys.platform == "linux" and sys.flags.isolated and Path(__file__) == LOGIN)
    require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid())
    user = pwd.getpwuid(os.getuid())
    os.umask(0o077)
    os.chdir(BASE)
    if len(argv) == 2 and argv[0] == "-c":
        restricted_user(user)
        r = parse(argv[1])
        admitted(r)
        return forward(r)

    require(user.pw_name == "pi")
    if argv == ["--submit"]:
        wire, token = bounded_input().split("\n")
        r = parse(wire)
        args = submit(r, admitted(r), token)
        if r.mode in ("canary", "seal-cache"):
            return queue_submission(r, args)
        if r.mode == "stop":
            return stop_owned_canary(r)
    else:
        require(len(argv) == 11 and argv[0] == "--queued")
        r = parse(" ".join(argv[1:]))
        budget(r, datetime.now(HOBART), admitted(r), queued=True)
        if r.mode == "canary":
            require(not os.path.lexists(cancellation_path(r)))
        args = worker_args(r)
    os.execve(args[0], args, ENV)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (ValueError, TypeError, OSError, OverflowError, subprocess.SubprocessError):
        print("quality request or installation refused", file=sys.stderr)
        raise SystemExit(1)
