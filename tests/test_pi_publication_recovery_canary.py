"""Recovery acceptance stays separate from deployment credentials and receipts."""
from argparse import Namespace
from contextlib import nullcontext

import pytest

import pi_publication_recovery_canary as recovery

quality = recovery.quality


@pytest.fixture
def args(tmp_path, monkeypatch):
    for name in ("candidate", "production", "data"):
        (tmp_path / name).mkdir()
    opts = Namespace(source=tmp_path / "candidate", production=tmp_path / "production",
                     data_root=tmp_path / "data", operation=tmp_path / "operation",
                     controller_commit="c" * 40, dispositions=tmp_path / "dispositions")
    refs = {opts.source: recovery.CANDIDATE, opts.production: recovery.BASE}
    monkeypatch.setattr(quality, "clean_commit", lambda p: refs.get(p, opts.controller_commit))
    monkeypatch.setattr(quality, "main_commit", lambda p: opts.controller_commit)
    monkeypatch.setattr(quality, "git", lambda *a: recovery.TREE)
    monkeypatch.setattr(recovery, "verify_bytes", lambda *a, **kw: None)
    monkeypatch.setattr(quality, "production_lock", lambda *a: nullcontext())
    monkeypatch.setattr(quality, "sha", lambda p: recovery.DISPOSITIONS if p == opts.dispositions else recovery.PENDING_SHA256)
    monkeypatch.setattr(quality, "guard", lambda *a: None)
    monkeypatch.setattr(quality, "control_state", lambda p: {"pending_has_queue": True})
    monkeypatch.setattr(quality, "rollback_contract", lambda *a: {"queue_compatible": True})
    monkeypatch.setattr(quality, "require_controls", lambda *a: None)
    monkeypatch.setattr(quality, "current_state", lambda p: ("2026-12-14", recovery.GENERATIONS[-1], p))
    pointers = [dict(generation_id=g, observation_date=g[4:14]) for g in recovery.GENERATIONS]
    monkeypatch.setattr(quality, "read", lambda p: dict(pointer=pointers[0], queued_pointers=pointers[1:]))
    monkeypatch.setattr(recovery, "deadline", lambda *a: 123)
    return opts


@pytest.mark.parametrize("change", ["controller", "base", "candidate", "tree", "dispositions", "marker", "queue", "current"])
def test_reject_drift_before_launch(args, monkeypatch, change):
    if change == "controller":
        monkeypatch.setattr(quality, "main_commit", lambda p: "f" * 40)
    if change in ("base", "candidate"):
        original = quality.clean_commit
        target = args.production if change == "base" else args.source
        monkeypatch.setattr(quality, "clean_commit", lambda p: "f" * 40 if p == target else original(p))
    if change == "tree":
        monkeypatch.setattr(quality, "git", lambda *a: "f" * 40)
    if change == "dispositions":
        monkeypatch.setattr(quality, "sha", lambda p: "f" * 64)
    if change == "marker":
        monkeypatch.setattr(quality, "sha", lambda p: recovery.DISPOSITIONS)
    if change == "queue":
        pending = quality.read(None)
        pending["queued_pointers"].reverse()
        monkeypatch.setattr(quality, "read", lambda p: pending)
    if change == "current":
        monkeypatch.setattr(quality, "current_state", lambda p: ("2026-12-15", "other", p))
    monkeypatch.setattr(quality, "_run_canary_unit", lambda *a: pytest.fail("unexpected launch"))
    with pytest.raises(ValueError):
        recovery.replay(args)


def test_pinned_blob_verification(tmp_path, monkeypatch):
    monkeypatch.setattr(quality, "git", lambda *a: "")
    monkeypatch.setattr(recovery, "checkout_binding", lambda p: {"head": recovery.BASE})
    recovery.verify_bytes(tmp_path, recovery.BASE, production=True)
    with pytest.raises(ValueError, match="moved"):
        recovery.verify_bytes(tmp_path, recovery.CANDIDATE)
    monkeypatch.setattr(quality, "git", lambda *a: "ignored.py")
    with pytest.raises(ValueError, match="unexpected files"):
        recovery.verify_bytes(tmp_path, recovery.BASE)


def test_lock_conflict_blocks_replay(args, monkeypatch):
    def busy(path, role):
        assert path == args.data_root / "state/daily-ingest.lock"
        raise RuntimeError("busy")

    monkeypatch.setattr(quality, "production_lock", busy)
    with pytest.raises(RuntimeError, match="busy"):
        recovery.replay(args)


@pytest.mark.parametrize("mode", ["pass", "drift", "failure"])
def test_replay_cannot_issue_activation_evidence(args, monkeypatch, mode):
    def run(opts, authorization, extension, closing):
        assert opts.expected_commit == recovery.CANDIDATE and closing == 123
        assert opts.canary_minutes == 150
        assert authorization is extension is None
        opts.operation.mkdir()
        if mode == "drift":
            monkeypatch.setattr(quality, "main_commit", lambda p: "changed")
        return dict(result="FAIL" if mode == "failure" else "PASS", target_commit=recovery.CANDIDATE,
                    publication_controls={"pending_has_queue": True}, generation_id=recovery.GENERATIONS[-1])

    monkeypatch.setattr(quality, "_run_canary_unit", run)
    if mode == "pass":
        recovery.replay(args)
    else:
        with pytest.raises(ValueError):
            recovery.replay(args)
    assert (args.operation / "publication-replay.json").exists() == (mode == "pass")
    assert not (args.operation / "canary.json").exists()


def test_normal_canary_still_requires_main(args, monkeypatch):
    args.expected_commit = recovery.CANDIDATE
    monkeypatch.setattr(quality, "operation_guard", lambda *a: None)
    monkeypatch.setattr("pi_cdr_quality_window.deadline", lambda *a: 123)
    with pytest.raises(ValueError, match="authoritative main"):
        quality.canary(args)
