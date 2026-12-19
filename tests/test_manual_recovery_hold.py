"""Check both isolated installer bootstraps and the two live brokers."""
import hashlib
import json
import stat
from datetime import timedelta
from types import SimpleNamespace

import pytest

import pi_plain_backup_core as core
import pi_plain_backup_install as plain
import pi_plain_backup_linux as broker
import pi_system_guard_install as image
from tests.test_pi_plain_backup_host_control import packet, NONCE, NOW


DAILY = hashlib.sha256(b"ar-local-drive-state-v1:global-marker-and-intent-absent\n").hexdigest()
HELD = hashlib.sha256(b"legacy hold").hexdigest()
MARKER = "drive-write-hold.json"
INTENT = ".drive-write-hold-activation.lock"


@pytest.fixture(params=[plain, image, broker])
def check(request, monkeypatch):
    module = request.param
    entries = set()
    directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)

    class Root:
        parents = ()

        def lstat(self):
            return directory

        def __truediv__(self, name):
            if name == MARKER:
                return MARKER
            raise AssertionError(name)

        def iterdir(self):
            for name in entries:
                if name == "unreadable":
                    raise PermissionError("denied")
                yield SimpleNamespace(name=name)

    def read(path, **kwargs):
        assert path == MARKER
        if MARKER not in entries:
            raise FileNotFoundError
        return b"legacy hold"

    monkeypatch.setattr(module, "DRIVE_CONTROL", Root())
    if module is broker:
        monkeypatch.setattr(module, "digest", lambda path: hashlib.sha256(read(path)).hexdigest())
    else:
        monkeypatch.setattr(module, "protected", read)
    return module.check_drive_state, entries, directory


def test_daily_mode_requires_its_explicit_pin(check):
    verify, entries, _ = check
    entries.add("unrelated")
    verify(DAILY)
    for other in (HELD, "0" * 64, "", None):
        with pytest.raises((OSError, RuntimeError)):
            verify(other)


@pytest.mark.parametrize("entry", [MARKER, INTENT, "unreadable"])
def test_pending_or_held_even_dangling_marker_blocks_daily_mode(check, entry):
    verify, entries, _ = check
    entries.add(entry)
    with pytest.raises((OSError, RuntimeError)):
        verify(DAILY)


@pytest.mark.parametrize("mode,uid", [(stat.S_IFDIR | 0o775, 0), (stat.S_IFLNK, 0), (stat.S_IFDIR, 1000)])
def test_untrusted_control_directory_does_not_prove_absence(check, mode, uid):
    verify, _, directory = check
    directory.st_mode, directory.st_uid = mode, uid
    with pytest.raises(RuntimeError):
        verify(DAILY)


def test_legacy_scope_still_requires_identical_marker_bytes(check):
    verify, entries, _ = check
    entries.add(MARKER)
    verify(HELD)
    with pytest.raises(RuntimeError):
        verify("a" * 64)


def test_probe_cannot_cross_drive_policy():
    current = packet()
    current["global_hold_sha256"] = DAILY
    probe = dict(current, mode="PROBE", runtime_seconds=90, expires_at=(NOW + timedelta(seconds=120)).isoformat(),
                 global_hold_sha256=HELD)
    core.validate_commissioning_packet(dict(probe, global_hold_sha256=DAILY), NONCE, current)
    with pytest.raises(core.Blocked, match="current exact controls"):
        core.validate_commissioning_packet(probe, NONCE, current)


def test_clean_install_must_not_partly_overwrite_incumbent(monkeypatch, tmp_path):
    state, root, history = tmp_path / "state", tmp_path / "root", tmp_path / "history"
    state.mkdir()
    monkeypatch.setattr(plain, "STATE", state)
    monkeypatch.setattr(plain, "ROOT", root)
    monkeypatch.setattr(plain, "HISTORY", history)
    plain.require_new_installation()
    (state / "installation.json").write_bytes(b"")
    with pytest.raises(RuntimeError, match="reviewed migration"):
        plain.require_new_installation()
    (state / "installation.json").unlink()
    root.mkdir()
    with pytest.raises(RuntimeError, match="reviewed migration"):
        plain.require_new_installation()
    root.rmdir()
    history.mkdir()
    plain.require_new_installation()
    (history / ("a" * 64)).mkdir()
    with pytest.raises(RuntimeError, match="reviewed migration"):
        plain.require_new_installation()
    plain.require_new_installation(current_bundle="a" * 64)
    (history / ("b" * 64)).mkdir()
    with pytest.raises(RuntimeError, match="reviewed migration"):
        plain.require_new_installation(current_bundle="a" * 64)


def test_image_host_inherits_drive_guard():
    import pi_system_guard_host as image_host
    assert image_host.ImageHost.drive_guard is broker.Host.drive_guard


def test_image_plan_must_match_qualified_plain_installation(monkeypatch):
    controls = dict.fromkeys(image.PLAIN_FILES, "b" * 64)
    plan = dict(global_hold_sha256=DAILY, plain=controls)
    previous = dict(schema="ar-local-plain-backup-install-v1", manual_plaintext_backup_scope=True,
                    global_hold_sha256=DAILY, control=controls.copy())
    receipt = dict(schema="ar-local-plain-backup-installation-v1", plan=previous)
    monkeypatch.setattr(image, "protected", lambda *a, **kw: json.dumps(receipt).encode())
    states = []
    monkeypatch.setattr(image, "check_drive_state", states.append)
    image.check_plain_policy(plan)
    with pytest.raises(RuntimeError, match="policy differs"):
        image.check_plain_policy(dict(plan, global_hold_sha256=HELD))
    previous["control"]["pi_plain_backup_core.py"] = "e" * 64
    with pytest.raises(RuntimeError, match="policy differs"):
        image.check_plain_policy(plan)
    assert states == [DAILY]


@pytest.mark.parametrize("changed", [1, 2, 3])
def test_image_refuses_a_hold_before_during_or_after_work(monkeypatch, changed):
    import pi_system_guard_resources as resources
    from tests.test_pi_plain_backup_resource_monitor import monitor

    host, body, owner, state = monitor(monkeypatch)
    calls = []

    def guard(current):
        calls.append(current["global_hold_sha256"])
        if len(calls) == changed:
            raise core.Blocked("Drive hold pending")

    host.drive_guard = guard
    host.space_guard = lambda _: None
    host.trusted_observer = lambda *_: False
    host.allowed_worker = lambda *_: True
    body["phase"] = "upload"
    observer = SimpleNamespace(first=SimpleNamespace(wait=lambda _: True), check=lambda: None, close=lambda: None)
    monkeypatch.setattr(resources, "NativeObserver", lambda *_: observer)
    monkeypatch.setattr(resources, "sample_host", lambda: owner["resource_baseline"])
    monkeypatch.setattr(resources, "context", lambda *_: {"deadline_monotonic": 10**12})
    monkeypatch.setattr(resources, "sealed_context", lambda _: 999)
    monkeypatch.setattr(resources, "fork_worker", lambda *_: 444)
    monkeypatch.setattr(resources, "snapshot_member",
                        lambda h, pid, *a, **kw: (h.process_identity(pid), {"rss": 1, "swap": 0}))
    result = resources.supervise(host, body, owner)
    assert result["result"] == "FAIL" and "Drive hold pending" in result["reason"]
    assert calls == [body["global_hold_sha256"]] * changed
    assert bool(state["kills"]) == (changed == 2)
