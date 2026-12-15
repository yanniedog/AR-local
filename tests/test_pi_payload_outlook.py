"""Exercise interrupted publication using the existing retained v1 fixture."""
from __future__ import annotations

import json
import subprocess
from unittest.mock import Mock

import pytest

import app_payload
import pi_daily_sync as sync
import pi_daily_watchdog as watchdog
import pi_payload_outlook as worker
import pi_payload_retry_policy as policy
from tests.test_app_payload_revisions import DAY, build_payload


@pytest.fixture
def attempt(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setattr(sync, "data_state_root", lambda _: state)
    monkeypatch.setattr(watchdog, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(watchdog, "finish_retry", Mock())
    monkeypatch.setattr(watchdog, "sidecar_window_reason", lambda **kw: "")
    monkeypatch.setenv("AR_LOCAL_APP_PAYLOAD", "1")
    monkeypatch.setenv("AR_LOCAL_PAYLOAD_ENC", "0")
    monkeypatch.setattr(sync, "queue_drive_backup", Mock())
    monkeypatch.setattr(sync, "refresh_economic_data", Mock(return_value={"status": "ok"}))
    pointer = {"observation_date": DAY, "generation_id": "retained", "export_path": f"runs/{DAY}/_exports"}
    (tmp_path / pointer["export_path"]).mkdir(parents=True)
    sync.mark_payload_publication_pending(tmp_path, "publication_started", pointer)
    monkeypatch.setattr(sync, "current_publication_pointer", lambda _: pointer)
    key = policy.publication_source_key({"pointer": pointer})
    path = sync.dated_settlement_path(tmp_path, key)
    manifest_dir = tmp_path / "payload"
    build_payload(manifest_dir)
    manifest = json.loads((manifest_dir / "manifest.json").read_bytes())
    monkeypatch.setattr(app_payload, "_live_manifest_status", lambda *_: ("present", manifest))
    monkeypatch.setattr(app_payload, "build_and_publish_v2", Mock(return_value=({}, True)))
    handoff = state / sync.V2_SOURCE_FILENAME
    admission = {"source_key": key, "attempt_id": "ab" * 16}
    receipt = {**admission, "run_date": DAY, "schema_version": 1, "dated_verified": True,
               "index_readback": True, "v2_eligible": True}
    path.write_text(json.dumps(receipt))
    handoff.write_text(json.dumps({"attempt_id": admission["attempt_id"], "v2_eligible": True,
                                   "exports_relative": pointer["export_path"], "v1_manifest": manifest}))
    return admission, path, handoff


def change(path, **fields):
    path.write_text(json.dumps({**json.loads(path.read_bytes()), **fields}))


def test_historical_day_skips_macro_and_preserves_next_capture(tmp_path, monkeypatch, attempt):
    admission, path, handoff = attempt
    change(path, v2_eligible=False)
    change(handoff, v2_eligible=False)
    current = {"observation_date": "2026-05-20", "generation_id": "newer"}
    sync.mark_payload_publication_pending(tmp_path, "newer_capture", current)
    monkeypatch.setattr(sync, "current_publication_pointer", lambda _: current)
    monkeypatch.setattr(watchdog, "run_ingest_process_group", Mock())
    assert watchdog._sidecar_after_dated_proof(admission) is None
    sync.refresh_economic_data.assert_not_called()
    watchdog.run_ingest_process_group.assert_not_called()
    assert sync.pending_publication_pointer(tmp_path) == current
    sync.queue_drive_backup.assert_called_once_with("repair-publication")


@pytest.mark.parametrize("fault", ["missing", "overwrite", "eligibility", "source", "index", "day"])
def test_lost_or_changed_handoff_cannot_clear_pending(tmp_path, attempt, fault):
    admission, path, handoff = attempt
    if fault == "missing":
        handoff.unlink()
    elif fault == "overwrite":
        change(handoff, attempt_id="cd" * 16)
    elif fault == "eligibility":
        change(path, v2_eligible=False)
    elif fault == "source":
        change(handoff, exports_relative="other")
    elif fault == "day":
        change(path, run_date="2026-05-20")
    else:
        change(path, index_readback=False)
    before = sync.payload_publication_pending_path(tmp_path).read_bytes()
    result = watchdog._sidecar_after_dated_proof(admission)
    assert result["status"] == "held"
    assert result["reason"] == ("dates_index_readback_pending" if fault == "index"
                                else "sidecar_source_unverified")
    assert sync.payload_publication_pending_path(tmp_path).read_bytes() == before
    sync.refresh_economic_data.assert_not_called()
    sync.queue_drive_backup.assert_not_called()


@pytest.mark.parametrize("outcome", ["success", "timeout", "zero_without_receipt", "wrong_receipt"])
def test_bounded_outlook_requires_exact_receipt(tmp_path, monkeypatch, attempt, outcome):
    admission, path, _ = attempt

    def launch(cmd, timeout_seconds):
        assert timeout_seconds == policy.OUTLOOK_DEADLINE_SECONDS == 720
        assert cmd[-2:] == [admission["source_key"], admission["attempt_id"]]
        assert (path.parent / "daily-ingest.lock").is_file()
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(cmd, timeout_seconds)
        if outcome == "success":
            change(path, outlook_confirmed=True)
        if outcome == "wrong_receipt":
            change(path, outlook_confirmed=True, run_date="2026-05-20")

    monkeypatch.setattr(watchdog, "run_ingest_process_group", launch)
    result = watchdog._sidecar_after_dated_proof(admission)
    if outcome == "success":
        assert result is None and not sync.payload_publication_pending(tmp_path)
    else:
        assert result["status"] == "held" and sync.payload_publication_pending(tmp_path)
        assert result["reason"] == ("sidecar_timeout" if outcome == "timeout"
                                    else "sidecar_v2_not_confirmed")
        if outcome == "wrong_receipt":
            assert json.loads(path.read_bytes())["run_date"] == "2026-05-20"
    assert not (path.parent / "daily-ingest.lock").exists()


def test_only_child_of_lock_owner_can_publish_exact_live_base(tmp_path, monkeypatch, attempt):
    admission, path, _ = attempt
    args = tmp_path, admission["source_key"], admission["attempt_id"]
    with pytest.raises(RuntimeError, match="lease"):
        worker.run(*args)
    monkeypatch.setattr(worker.os, "getppid", worker.os.getpid)
    with sync.DailyIngestLock(path.parent / "daily-ingest.lock"):
        with monkeypatch.context() as scoped:
            scoped.setattr(app_payload, "_live_manifest_status", lambda *_: ("missing", None))
            with pytest.raises(ValueError, match="base"):
                worker.run(*args)
        app_payload.build_and_publish_v2.assert_not_called()
        worker.run(*args)
        assert json.loads(path.read_bytes())["outlook_confirmed"] is True
    app_payload.build_and_publish_v2.assert_called_once()
