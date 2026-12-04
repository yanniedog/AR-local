"""Process lifecycle fault tests, never simulated financial acceptance data."""
from __future__ import annotations

import errno
import os
import subprocess
import sys
from pathlib import Path

import pytest

import pi_cdr_quality_resources as resources


@pytest.fixture
def accounting(tmp_path, monkeypatch):
    group, proc = tmp_path / "group", tmp_path / "proc"
    group.mkdir()
    (group / "cgroup.procs").write_text("101\n")
    (proc / "101").mkdir(parents=True)
    (proc / "101/stat").write_text("101 (private process name) S " + "0 " * 18 + "987\n")
    (proc / "101/smaps_rollup").write_text("Rss: 100 kB\nSwap: 0 kB\n")
    closed = []
    monkeypatch.setattr(resources.os, "pidfd_open", lambda pid, _: pid + 1000, raising=False)
    monkeypatch.setattr(resources.os, "close", closed.append)
    monkeypatch.setattr(resources, "pidfd_exited", lambda *_: False)
    return group, proc, closed


def test_mm_teardown_requires_kernel_exit_proof_before_omission(accounting, monkeypatch):
    group, proc, closed = accounting
    (proc / "101/smaps_rollup").unlink()
    events = []
    def exited(descriptor, wait_ms=0):
        events.append((descriptor, wait_ms))
        (group / "cgroup.procs").write_text("")
        return True
    monkeypatch.setattr(resources, "pidfd_exited", exited)
    assert resources.aggregate(group, proc=proc) == {"rss_bytes": 0, "swap_bytes": 0, "processes": 0}
    assert len(events) == 1 and events[0][0] == 1101 and 0 <= events[0][1] <= 250
    assert closed == [1101]


@pytest.mark.parametrize("state", ["R", "S", "Z"])
def test_even_zombie_state_cannot_hide_unreadable_live_pidfd(accounting, monkeypatch, state):
    group, proc, closed = accounting
    (proc / "101/smaps_rollup").unlink()
    (proc / "101/stat").write_text(f"101 (hidden) {state} " + "0 " * 18 + "987\n")
    with pytest.raises(resources.MemoryAccountingError) as caught:
        resources.aggregate(group, proc=proc)
    assert caught.value.details == {"pid": 101, "state": state, "start_ticks": 987,
        "error": "FileNotFoundError", "errno": errno.ENOENT}
    assert "hidden" not in str(caught.value) and closed == [1101]


def test_recycled_numeric_pid_is_reopened_and_accounted(accounting, monkeypatch):
    group, proc, closed = accounting
    handles = iter([1101, 2101])
    monkeypatch.setattr(resources.os, "pidfd_open", lambda *_: next(handles))
    (proc / "101/smaps_rollup").unlink()
    def exited(descriptor, wait_ms=0):
        if descriptor == 1101:
            (proc / "101/smaps_rollup").write_text("Rss: 300 kB\nSwap: 16 kB\n")
            return True
        return False
    monkeypatch.setattr(resources, "pidfd_exited", exited)
    assert resources.aggregate(group, proc=proc) == {"rss_bytes": 300 * 1024, "swap_bytes": 16 * 1024, "processes": 1}
    assert closed == [1101, 2101]


def test_repeated_identity_churn_fails_instead_of_omitting_a_member(accounting, monkeypatch):
    group, proc, closed = accounting
    (proc / "101/smaps_rollup").unlink()
    monkeypatch.setattr(resources, "pidfd_exited", lambda *_: True)
    with pytest.raises(resources.MemoryAccountingError):
        resources.aggregate(group, proc=proc)
    assert closed == [1101, 1101]


def test_successful_high_rss_and_swap_observation_is_retained_after_exit(accounting, monkeypatch):
    group, proc, closed = accounting
    (proc / "101/smaps_rollup").write_text(f"Rss: {3 * resources.GIB // 1024} kB\nSwap: 16 kB\n")
    original = resources.numeric_fields
    def read_then_exit(path):
        observed = original(path)
        (group / "cgroup.procs").write_text("")
        return observed
    monkeypatch.setattr(resources, "numeric_fields", read_then_exit)
    monkeypatch.setattr(resources, "pidfd_exited", lambda *_: True)
    assert resources.aggregate(group, proc=proc) == {"rss_bytes": 3 * resources.GIB, "swap_bytes": 16384, "processes": 1}
    assert closed == [1101]


@pytest.mark.parametrize("failure", ["permission", "missing_rss", "missing_swap"])
def test_permission_and_malformed_accounting_fail_even_if_process_then_exits(accounting, monkeypatch, failure):
    group, proc, closed = accounting
    def invalid(_):
        if failure == "permission":
            raise PermissionError(errno.EACCES, "denied")
        return {"Rss": 1} if failure == "missing_swap" else {"Swap": 0}
    monkeypatch.setattr(resources, "numeric_fields", invalid)
    monkeypatch.setattr(resources, "pidfd_exited", lambda *_: pytest.fail("must not ignore malformed/forbidden accounting"))
    with pytest.raises(resources.MemoryAccountingError) as caught:
        resources.aggregate(group, proc=proc)
    assert caught.value.details["error"] == ("PermissionError" if failure == "permission" else "KeyError")
    assert closed == [1101]


def test_process_gone_before_pidfd_open_is_confirmed_absent(accounting, monkeypatch):
    group, proc, closed = accounting
    def gone(*_):
        (group / "cgroup.procs").write_text("")
        raise ProcessLookupError(errno.ESRCH, "gone")
    monkeypatch.setattr(resources.os, "pidfd_open", gone)
    assert resources.aggregate(group, proc=proc)["processes"] == 0
    assert closed == []


def test_failure_receipt_retains_pid_state_and_errno(accounting, monkeypatch, tmp_path):
    group, proc, _ = accounting
    error = resources.MemoryAccountingError(101, proc, PermissionError(errno.EACCES, "denied"))
    monkeypatch.setattr(resources, "own_cgroup", lambda: group)
    monkeypatch.setattr(resources, "members", lambda _: {os.getpid()})
    monkeypatch.setattr(resources, "preflight", lambda *_args, **_kwargs: (_ for _ in ()).throw(error))
    monkeypatch.setattr(resources, "terminate", lambda *_: True)
    receipt = resources.supervise(["never-started"], tmp_path / "receipt.json", resources.Limits())
    assert receipt["result"] == "BLOCKED" and receipt["accounting_error"] == error.details


@pytest.mark.skipif(sys.platform != "linux" or not hasattr(os, "pidfd_open"), reason="real Linux pidfd lifecycle")
@pytest.mark.parametrize("attempt", range(8))
def test_real_linux_exit_between_membership_and_accounting(monkeypatch, attempt):
    # The child holds no application data. Its actual kernel pidfd, procfs mm
    # teardown and exit are exercised; only the dedicated cgroup inventory is a
    # test stand-in so CI does not need privileged cgroup creation.
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read(1)"], stdin=subprocess.PIPE)
    proof = os.pidfd_open(child.pid, 0)
    original = resources.numeric_fields
    def exiting(path):
        if path.name == "smaps_rollup":
            child.stdin.write(b"x")
            child.stdin.flush()
            assert resources.pidfd_exited(proof, 1000)
        return original(path)
    monkeypatch.setattr(resources, "numeric_fields", exiting)
    monkeypatch.setattr(resources, "members", lambda _: set() if resources.pidfd_exited(proof) else {child.pid})
    try:
        assert resources.process_memory(child.pid, Path("unused"), Path("/proc")) is None
        assert child.wait(timeout=2) == 0
    finally:
        child.stdin.close()
        if child.poll() is None:
            child.kill()
            child.wait(timeout=2)
        os.close(proof)


@pytest.mark.skipif(sys.platform != "linux" or not hasattr(os, "pidfd_open"), reason="real Linux pidfd lifecycle")
def test_real_linux_live_handle_with_unreadable_accounting_fails(monkeypatch):
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read(1)"], stdin=subprocess.PIPE)
    def unreadable(_):
        raise ProcessLookupError(errno.ESRCH, "injected unavailable accounting on an actually live child")
    monkeypatch.setattr(resources, "numeric_fields", unreadable)
    monkeypatch.setattr(resources, "members", lambda _: {child.pid})
    try:
        with pytest.raises(resources.MemoryAccountingError) as caught:
            resources.process_memory(child.pid, Path("unused"), Path("/proc"))
        assert caught.value.details["pid"] == child.pid and caught.value.details["errno"] == errno.ESRCH
        assert child.poll() is None
    finally:
        child.stdin.close()
        child.wait(timeout=2)


@pytest.mark.skipif(sys.platform != "linux" or not hasattr(os, "pidfd_open"), reason="real Linux pidfd lifecycle")
def test_mm_teardown_longer_than_one_tick_requires_actual_delayed_exit(monkeypatch):
    # Reproduce ESRCH during mm teardown while the actual kernel exit handle
    # remains live longer than the former 5ms limit. No process is skipped until
    # its real exit is proven; the still-live negative control above also runs.
    child = subprocess.Popen([sys.executable, "-c",
        "import sys,time; print('ready',flush=True); sys.stdin.buffer.read(1); time.sleep(.05)"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    proof = os.pidfd_open(child.pid, 0)
    try:
        assert child.stdout.readline() == b"ready\n"
        def teardown(_):
            child.stdin.write(b"x")
            child.stdin.flush()
            raise ProcessLookupError(errno.ESRCH, "mm torn down before final kernel exit")
        monkeypatch.setattr(resources, "numeric_fields", teardown)
        monkeypatch.setattr(resources, "members", lambda _: set() if resources.pidfd_exited(proof) else {child.pid})
        assert resources.process_memory(child.pid, Path("unused"), Path("/proc")) is None
        assert child.wait(timeout=2) == 0
    finally:
        child.stdin.close()
        child.stdout.close()
        child.wait(timeout=2)
        os.close(proof)

@pytest.mark.parametrize('count', [8, 256])
@pytest.mark.parametrize('last_live', [False, True])
def test_exit_waits_share_one_deadline_for_entire_sample(tmp_path, monkeypatch, count, last_live):
    remaining = set(range(1000, 1000 + count))
    now, waits, closed = [0.0], [], []
    monkeypatch.setattr(resources.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(resources, 'members', lambda _: set(remaining))
    monkeypatch.setattr(resources.os, 'pidfd_open', lambda pid, _: pid, raising=False)
    monkeypatch.setattr(resources.os, 'close', closed.append)

    def exited(pid, wait_ms):
        waits.append(wait_ms)
        # Every task becomes readable only at its allowed deadline. Old code
        # waited count * 250ms; subsequent tasks must now receive zero waits.
        now[0] += wait_ms / 1000
        if last_live and len(remaining) == 1:
            return False
        remaining.remove(pid)
        return True

    monkeypatch.setattr(resources, 'pidfd_exited', exited)
    if last_live:
        with pytest.raises(resources.MemoryAccountingError):
            resources.aggregate(tmp_path, proc=tmp_path)
        assert len(remaining) == 1
    else:
        assert resources.aggregate(tmp_path, proc=tmp_path) == {
            'rss_bytes': 0, 'swap_bytes': 0, 'processes': 0}
        assert not remaining
    assert len(waits) == len(closed) == count
    assert sum(waits) <= 250 and now[0] <= 0.250
    assert waits[0] == 250 and all(value == 0 for value in waits[1:])


def test_unreadable_exit_handle_keeps_accounting_diagnostics(accounting, monkeypatch):
    group, proc, closed = accounting
    (proc / "101/smaps_rollup").unlink()

    def unreadable(*_):
        raise RuntimeError("process exit handle is not readable")

    monkeypatch.setattr(resources, "pidfd_exited", unreadable)
    with pytest.raises(resources.MemoryAccountingError) as caught:
        resources.aggregate(group, proc=proc)
    assert caught.value.details["pid"] == 101 and caught.value.details["error"] == "RuntimeError"
    assert closed == [1101]


def test_transient_execve_esrch_on_live_state_s_recovers_after_retry(accounting, monkeypatch):
    group, proc, closed = accounting
    original = resources.numeric_fields
    calls = 0

    def transient_esrch(path):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ProcessLookupError(errno.ESRCH, "No such process")
        return original(path)

    monkeypatch.setattr(resources, "numeric_fields", transient_esrch)
    assert resources.aggregate(group, proc=proc) == {"rss_bytes": 100 * 1024, "swap_bytes": 0, "processes": 1}
    assert calls == 2 and closed == [1101]


def test_transient_esrch_with_expired_deadline_recovers_within_bounded_retries(accounting, monkeypatch):
    group, proc, closed = accounting
    original = resources.numeric_fields
    calls = 0
    sleeps = []

    def transient_esrch(path):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise ProcessLookupError(errno.ESRCH, "No such process")
        return original(path)

    monkeypatch.setattr(resources, "numeric_fields", transient_esrch)
    monkeypatch.setattr(resources.time, "sleep", sleeps.append)
    assert resources.process_memory(101, group, proc, exit_deadline=0.0) == {"Rss": 100 * 1024, "Swap": 0}
    assert calls == 3 and sleeps == [0.005] and closed == [1101]


def test_persistent_esrch_on_live_state_s_still_raises_memory_accounting_error(accounting, monkeypatch):
    group, proc, closed = accounting
    calls = 0
    sleeps = []

    def persistent_esrch(_):
        nonlocal calls
        calls += 1
        raise ProcessLookupError(errno.ESRCH, "No such process")

    monkeypatch.setattr(resources, "numeric_fields", persistent_esrch)
    monkeypatch.setattr(resources.time, "sleep", sleeps.append)
    with pytest.raises(resources.MemoryAccountingError) as caught:
        resources.aggregate(group, proc=proc)
    assert caught.value.details == {
        "pid": 101,
        "state": "S",
        "start_ticks": 987,
        "error": "ProcessLookupError",
        "errno": errno.ESRCH,
    }
    assert calls == 5 and sleeps == [0.005, 0.005, 0.005] and closed == [1101]


@pytest.mark.parametrize("failure", ["permission", "missing_swap"])
def test_retry_malformed_or_forbidden_accounting_still_fails_closed(accounting, monkeypatch, failure):
    group, proc, closed = accounting
    calls = 0

    def esrch_then_invalid(_):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ProcessLookupError(errno.ESRCH, "No such process")
        if failure == "permission":
            raise PermissionError(errno.EACCES, "denied")
        return {"Rss": 100 * 1024}

    monkeypatch.setattr(resources, "numeric_fields", esrch_then_invalid)
    with pytest.raises(resources.MemoryAccountingError) as caught:
        resources.aggregate(group, proc=proc)
    expected_error = "PermissionError" if failure == "permission" else "KeyError"
    assert caught.value.details["error"] == expected_error
    assert calls == 2 and closed == [1101]


def test_pid_reused_during_retry_reopens_replacement_identity(accounting, monkeypatch):
    group, proc, closed = accounting
    handles = iter([1101, 2101])
    monkeypatch.setattr(resources.os, "pidfd_open", lambda *_: next(handles))
    original = resources.numeric_fields
    reads = []

    def esrch_then_replacement(path):
        reads.append(path)
        if len(reads) == 1:
            raise ProcessLookupError(errno.ESRCH, "No such process")
        if len(reads) == 2:
            (proc / "101/smaps_rollup").write_text("Rss: 300 kB\nSwap: 16 kB\n")
        return original(path)

    exit_checks = []

    def exited_on_retry_revalidation(descriptor, wait_ms=0):
        exit_checks.append((descriptor, wait_ms))
        return descriptor == 1101 and len(exit_checks) >= 2

    monkeypatch.setattr(resources, "numeric_fields", esrch_then_replacement)
    monkeypatch.setattr(resources, "pidfd_exited", exited_on_retry_revalidation)
    assert resources.aggregate(group, proc=proc) == {"rss_bytes": 300 * 1024, "swap_bytes": 16 * 1024, "processes": 1}
    assert closed == [1101, 2101]


def test_pid_exits_and_leaves_cgroup_during_retry_is_omitted(accounting, monkeypatch):
    group, proc, closed = accounting
    sleeps = []

    def always_esrch(_):
        raise ProcessLookupError(errno.ESRCH, "No such process")

    exit_checks = 0

    def exits_after_first_retry(descriptor, wait_ms=0):
        nonlocal exit_checks
        exit_checks += 1
        if exit_checks >= 2:
            (group / "cgroup.procs").write_text("")
            return True
        return False

    monkeypatch.setattr(resources, "numeric_fields", always_esrch)
    monkeypatch.setattr(resources, "pidfd_exited", exits_after_first_retry)
    monkeypatch.setattr(resources.time, "sleep", sleeps.append)
    assert resources.aggregate(group, proc=proc) == {"rss_bytes": 0, "swap_bytes": 0, "processes": 0}
    assert sleeps == [] and closed == [1101]


def test_sample_wide_retry_sleep_budget_bounds_total_delay_across_members(accounting, monkeypatch):
    group, proc, _ = accounting
    pids = list(range(101, 121))
    (group / "cgroup.procs").write_text("\n".join(str(pid) for pid in pids) + "\n")
    for pid in pids:
        (proc / str(pid)).mkdir(exist_ok=True)
        (proc / f"{pid}/stat").write_text(f"{pid} (worker) S " + "0 " * 18 + "987\n")
        (proc / f"{pid}/smaps_rollup").write_text("Rss: 100 kB\nSwap: 0 kB\n")
    original = resources.numeric_fields
    attempts_by_pid = {pid: 0 for pid in pids}
    sleeps = []

    def fail_twice_per_pid(path):
        pid = int(path.parent.name)
        attempts_by_pid[pid] += 1
        if attempts_by_pid[pid] <= 2:
            raise ProcessLookupError(errno.ESRCH, "No such process")
        return original(path)

    monkeypatch.setattr(resources, "numeric_fields", fail_twice_per_pid)
    monkeypatch.setattr(resources.time, "sleep", sleeps.append)
    with pytest.raises(resources.MemoryAccountingError):
        resources.aggregate(group, proc=proc)
    assert sum(sleeps) <= 0.050 + 1e-9
    assert len(sleeps) == 10


def test_unreadable_exit_handle_during_retry_revalidation_fails_closed(accounting, monkeypatch):
    group, proc, closed = accounting
    original = resources.numeric_fields
    calls = 0

    def esrch_then_ok(path):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ProcessLookupError(errno.ESRCH, "No such process")
        return original(path)

    checks = 0

    def unreadable_revalidation(descriptor, wait_ms=0):
        nonlocal checks
        checks += 1
        if checks >= 2:
            raise RuntimeError("broken pidfd")
        return False

    monkeypatch.setattr(resources, "numeric_fields", esrch_then_ok)
    monkeypatch.setattr(resources, "pidfd_exited", unreadable_revalidation)
    with pytest.raises(resources.MemoryAccountingError) as caught:
        resources.aggregate(group, proc=proc)
    assert caught.value.details["error"] == "RuntimeError"
    assert closed == [1101]
