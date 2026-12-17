"""No host calls: prove durable child identity precedes even a failed launch."""
from datetime import datetime
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest
import pi_cdr_quality_activate as activate


@pytest.fixture
def canary_args(tmp_path, monkeypatch):
    for name in ("source", "production", "data"):
        (tmp_path / name).mkdir()
    args = SimpleNamespace(source=tmp_path / "source", production=tmp_path / "production",
        data_root=tmp_path / "data", operation=tmp_path / "operation", expected_commit="a" * 40,
        python="/reviewed/bin/python", dispositions=None, verified_cache=None, verified_cache_sha256=None)
    monkeypatch.setattr(activate, "guard", lambda *_: None)
    monkeypatch.setattr(activate, "clean_commit", lambda *_: args.expected_commit)
    monkeypatch.setattr(activate, "main_commit", lambda *_: args.expected_commit)
    class Daytime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 27, 12, tzinfo=tz)
    monkeypatch.setattr(activate, "datetime", Daytime)
    original = Path.read_text
    def read_text(path, *a, **kw):
        if path == Path("/sys/fs/cgroup/cgroup.controllers"):
            return "cpu memory pids"
        return original(path, *a, **kw)
    monkeypatch.setattr(Path, "read_text", read_text)
    return args


@pytest.mark.parametrize("hosted", [False, True])
def test_unit_receipt_is_complete_before_launch_and_survives_launcher_failure(canary_args, monkeypatch, hosted):
    args = canary_args
    args.hosted_quality = hosted
    owner = "ar-local-queue-task-" + "0" * 32 + ".service"
    monkeypatch.setattr(activate, "hosted_queue_unit", lambda: owner)
    observed = []
    def launch(command, **kwargs):
        receipt = json.loads((args.operation / "canary-unit.json").read_bytes())
        unit = next(arg.split("=", 1)[1] for arg in command if isinstance(arg, str) and arg.startswith("--unit="))
        assert re.fullmatch(r"ar-local-quality-canary-[0-9a-f]{12}\.service", unit)
        assert receipt == {"schema_version": 1, "unit": unit, "source": str(args.source),
                           "operation": str(args.operation), "expected_commit": args.expected_commit}
        for prop in ("PrivateNetwork=true", "ProtectSystem=strict", "ProtectHome=true",
                     "MemoryMax=3G", "MemorySwapMax=0", "KillMode=control-group",
                     f"ReadOnlyPaths={args.production}", f"ReadOnlyPaths={args.data_root}"):
            assert "--property=" + prop in command
        for dependency in ("BindsTo", "After"):
            assert (f"--property={dependency}={owner}" in command) == hosted
        assert kwargs["timeout"] == 5460
        assert not (args.operation / "canary-service.txt").exists()
        observed.append(receipt)
        raise RuntimeError("injected launch failure")
    monkeypatch.setattr(activate, "run", launch)
    with pytest.raises(RuntimeError, match="injected launch failure"):
        activate.canary(args)
    assert json.loads((args.operation / "canary-unit.json").read_bytes()) == observed[0]
    with pytest.raises(FileExistsError):
        activate.canary(args)
    assert len(observed) == 1


def test_hosted_parent_derived_only_from_our_transient_cgroup(monkeypatch):
    unit = "ar-local-queue-task-" + "a" * 32 + ".service"
    valid = "0::/system.slice/" + unit + "\n"
    def read(path, **kwargs):
        assert path == Path("/proc/self/cgroup")
        return group
    monkeypatch.setattr(Path, "read_text", read)
    group = valid
    assert activate.hosted_queue_unit() == unit
    for group in (valid + valid, valid.replace("system.slice", "user.slice"),
                  valid.replace(unit, "ar-local-daily.service"), valid.replace(unit, unit + "/child")):
        with pytest.raises(ValueError, match="queue unit"):
            activate.hosted_queue_unit()


def test_hosted_canary_rejects_verified_cache_from_another_commit(canary_args, monkeypatch):
    import cdr_quality_cache
    args = canary_args
    args.hosted_quality = True
    args.verified_cache = args.source.parent / "cache" / "manifest.json"
    args.verified_cache_sha256 = "c" * 64
    closed = []
    monkeypatch.setattr(activate, "hosted_queue_unit", lambda: "ar-local-queue-task-" + "a"*32 + ".service")
    monkeypatch.setattr(cdr_quality_cache, "VerifiedAuditCache", lambda *a, **kw:
                        SimpleNamespace(manifest={"origin": {"commit": "b"*40}}, close=lambda: closed.append(True)))
    with pytest.raises(ValueError, match="hosted cache origin"):
        activate.canary(args)
    assert closed == [True] and not args.operation.exists()


def test_unit_receipt_failure_prevents_any_host_launch(canary_args, monkeypatch):
    def fail_write(*_):
        raise OSError("injected durable write failure")
    monkeypatch.setattr(activate, "atomic_create_json", fail_write)
    monkeypatch.setattr(activate, "run", lambda *_a, **_k: pytest.fail("host launch preceded durable receipt"))
    with pytest.raises(OSError, match="durable write failure"):
        activate.canary(canary_args)


def test_pressure_companion_is_readonly_private_and_cleaned_after_failed_launch(canary_args, monkeypatch):
    import pi_cdr_quality_service as service
    args = canary_args; args.pressure_profile = 'allocation-v1'
    events = []
    monkeypatch.setattr(activate, 'sha', lambda _: 'd'*64)
    original = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda path, *a, **k:
        'cf36b73c-1111-4111-8111-111111111111' if path == Path('/proc/sys/kernel/random/boot_id')
        else original(path, *a, **k))
    class Companion:
        binding_sha256 = 'e'*64
        def __init__(self, directory, binding):
            assert directory == args.operation/'pressure'
            assert binding['source_commit'] == args.expected_commit
            receipt = json.loads((args.operation/'canary-unit.json').read_bytes())
            assert binding['unit'] == receipt['unit']
            events.append('created')
        def __enter__(self): events.append('ready'); return self
        def __exit__(self, *a): events.append('cleaned')
    monkeypatch.setattr(service, 'ServiceCompanion', Companion)
    def launch(command, **kwargs):
        assert events == ['created','ready']
        assert '--property=PrivateNetwork=true' in command
        assert '--property=ReadOnlyPaths='+str(args.operation/'pressure') in command
        assert command[command.index('--pressure-binding-sha256')+1] == 'e'*64
        events.append('launch')
        raise RuntimeError('injected unit failure')
    monkeypatch.setattr(activate, 'run', launch)
    with pytest.raises(RuntimeError, match='unit failure'): activate.canary(args)
    assert events == ['created','ready','launch','cleaned']


def test_pressure_startup_failure_prevents_workload_launch(canary_args, monkeypatch):
    import pi_cdr_quality_service as service
    args = canary_args; args.pressure_profile = 'allocation-v1'
    monkeypatch.setattr(activate, 'sha', lambda _: 'd'*64)
    original = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda path, *a, **k:
        'cf36b73c-1111-4111-8111-111111111111' if path == Path('/proc/sys/kernel/random/boot_id')
        else original(path, *a, **k))
    class Companion:
        def __init__(self, *a): pass
        def __enter__(self): raise ValueError('initial service failed')
        def __exit__(self, *a): pass
    monkeypatch.setattr(service, 'ServiceCompanion', Companion)
    monkeypatch.setattr(activate, 'run', lambda *a, **k: pytest.fail('workload must not launch'))
    with pytest.raises(ValueError, match='initial service failed'): activate.canary(args)


@pytest.mark.parametrize("publication", [False, True])
def test_wrong_resource_profile_prevents_both_receipts(canary_args, monkeypatch, publication):
    import pi_publication_recovery_canary as recovery
    import pi_cdr_quality_resources as resources
    from tests.test_cdr_quality_resources import receipt

    args = canary_args
    # Both launchers request legacy by default. Supply a mismatched unit
    # receipt and let the real profile check reject it before any PASS write.
    wrong = receipt()
    wrong["schema"] = resources.PRESSURE_SCHEMA
    monkeypatch.setattr(activate, "run", lambda *a, **kw: None)
    monkeypatch.setattr(activate, "read", lambda path: wrong if path.name == "resources.json"
                        else pytest.fail("worker read before profile validation"))
    monkeypatch.setattr(recovery, "verify_inputs", lambda opts: {})
    monkeypatch.setattr(recovery, "datetime", activate.datetime)
    with pytest.raises(ValueError, match="expected pressure profile"):
        if publication:
            recovery._locked_replay(args)
        else:
            activate.canary(args)
    assert not (args.operation / "canary.json").exists()
    assert not (args.operation / "publication-replay.json").exists()
