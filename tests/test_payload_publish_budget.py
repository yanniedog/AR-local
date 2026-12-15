"""Settled public heads skip history; sidecar failure does not move the pin."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone

import pytest

import app_payload
import app_payload_build
import pi_daily_sync as sync
import pi_daily_watchdog as watchdog
import pi_payload_retry_policy as policy
from app_payload_common import DEFAULT_TAG
from app_payload_revisions import publish_revision_bundle
from app_payload_revisions_state import canonical, decode_document
from ar_local_ingest_schedule import DAILY_INGEST_TZ
from tests.test_app_payload_revisions import CONSUMER, DAY, REPO, MemoryStore, build_payload


class ReadbackStore(MemoryStore):
    def __init__(self):
        super().__init__()
        self.repo = REPO
        self.bad_manifest = False

    def read(self, tag, name, limit=8 * 1024 * 1024, *, require_encrypted=False):
        raw = super().read(tag, name, limit)
        if self.bad_manifest and require_encrypted and name == "manifest.json":
            return b"{}"
        return raw

    def read_url(self, url, limit=64 * 1024 * 1024, *, require_encrypted=False):
        prefix = f"https://github.com/{REPO}/releases/download/"
        tag, name = url[len(prefix):].split("/", 1)
        return self.read(tag, name, limit, require_encrypted=require_encrypted)


def _local_time():
    return datetime(2026, 10, 1, 10, 0, tzinfo=DAILY_INGEST_TZ).astimezone(timezone.utc)


def _publish(tmp_path, store):
    build_payload(tmp_path / "payload")
    state = tmp_path / "persistent" / "revision-history"
    return publish_revision_bundle(
        tmp_path / "payload", state_dir=state, repo=REPO, enabled=True,
        consumer_commit=CONSUMER, store=store,
    )


def _dual(tmp_path, store, monkeypatch, compute, source=None, **options):
    exports = tmp_path / "exports"
    (exports / "dashboard-cache").mkdir(parents=True)
    (exports / "dashboard-cache" / "latest.json").write_bytes(canonical({"run_date": DAY}))
    monkeypatch.setenv("AR_LOCAL_PAYLOAD_REVISIONS", "1")
    monkeypatch.setenv("AR_APP_REVISION_CONSUMER_SHA", CONSUMER)
    monkeypatch.setattr(app_payload, "_compute_payload", compute)
    monkeypatch.setattr(app_payload, "_live_manifest_status", lambda *_a: ("missing", None))
    aliases = []

    def alias(directory, *, repo, tag, **_kwargs):
        assert (directory / "manifest.json").is_file()
        aliases.append(tag)
        return True

    monkeypatch.setattr("app_payload_publish.publish_payload", alias)
    app_payload_build.build_and_publish_dual(
        exports, repo=REPO, state_dir=tmp_path / "persistent", revision_store=store,
        source_observation=source, **options,
    )
    return aliases


def test_verified_public_head_skips_history_compute(tmp_path, monkeypatch):
    store = ReadbackStore()
    published = _publish(tmp_path, store)
    index_before = store.objects[(DEFAULT_TAG, "dates-index.json")]

    def compute(*_args, **_kwargs):
        raise AssertionError("history compute")

    aliases = _dual(tmp_path, store, monkeypatch, compute)
    assert aliases == [f"app-payload-{DAY}", DEFAULT_TAG]
    assert store.promotions == 1
    assert store.objects[(DEFAULT_TAG, "dates-index.json")] == index_before
    assert published.index_changed is True


def test_manifest_identity_uses_only_consumer_safe_numbers():
    from app_payload_bundle_identity import consumer_numbers_compatible
    limit = 2**53 - 1
    assert consumer_numbers_compatible({"a": [True, False, None, -limit, limit, "0.80"]})
    for value in (0.8, 1.0, -0.0, limit + 1, -limit - 1):
        assert not consumer_numbers_compatible({"a": [{"nested": value}]})


def test_incompatible_budget_cannot_be_published_or_reused_but_can_be_replaced(tmp_path, monkeypatch):
    from app_payload_revisions_state import RevisionError
    store = ReadbackStore()
    root = tmp_path / "payload"
    build_payload(root)
    path = root / "manifest.json"
    manifest = decode_document(path.read_bytes())
    manifest["core_budget"] = {"core_utilization": 0.7999, "utilization_target": 0.8}
    path.write_bytes(canonical(manifest))
    options = dict(state_dir=tmp_path / "persistent" / "revision-history", repo=REPO,
                   enabled=True, consumer_commit=CONSUMER, store=store)
    with pytest.raises(RevisionError, match="safe integers"):
        publish_revision_bundle(root, **options)
    assert not store.objects and not options["state_dir"].exists()

    # Seed the exact pre-fix wire format, then restore the new guard.
    with monkeypatch.context() as legacy:
        legacy.setattr("app_payload_revisions.consumer_numbers_compatible", lambda _: True)
        first = publish_revision_bundle(root, **options)

    def compute(*args, **kwargs):
        raise RuntimeError("requires rebuild")

    with pytest.raises(RuntimeError, match="requires rebuild"):
        _dual(tmp_path, store, monkeypatch, compute)
    manifest["core_budget"] = {"utilization_target_bytes": 838860}
    path.write_bytes(canonical(manifest))
    replacement = publish_revision_bundle(root, **options, expected_predecessor=first.head)
    assert replacement.head["revision"] == 2
    assert replacement.manifest["payload_revision"]["parent_revision"] == 1
    assert first.head["bundle_sha256"] != replacement.head["bundle_sha256"]


@pytest.mark.parametrize("extra", ["terms_root", "public_rates_root", "executable_v3_root"])
def test_existing_head_cannot_swallow_new_publication_inputs(tmp_path, monkeypatch, extra):
    store = ReadbackStore()
    _publish(tmp_path, store)

    def compute(*args, **kwargs):
        raise RuntimeError("requires rebuild")

    with pytest.raises(RuntimeError, match="requires rebuild"):
        _dual(tmp_path, store, monkeypatch, compute, **{extra: tmp_path})


def test_authenticated_retry_reads_each_archive_asset_once_and_rechecks_index(tmp_path, monkeypatch):
    from app_payload_revisions import verified_public_head
    store = ReadbackStore()
    publication = _publish(tmp_path, store)
    original = store.read
    reads = []

    def read(tag, name, *args, **kwargs):
        assert kwargs.get("require_encrypted") is True
        reads.append(name)
        return original(tag, name, *args, **kwargs)

    monkeypatch.setattr(store, "read", read)
    kwargs = dict(state_dir=tmp_path / "persistent" / "revision-history", repo=REPO, store=store)
    assert verified_public_head(DAY, **kwargs).head == publication.head
    assert reads[0] == reads[-1] == "dates-index.json"
    assert reads.count("manifest.json") == 1
    for descriptor in publication.manifest["files"].values():
        assert reads.count(descriptor["name"]) == 1
    assert reads.count("publication-provenance.json") == reads.count("revision-delta.json") == 1

    def drift(tag, name, *args, **kw):
        if name == "revision-delta.json":
            store.objects[(DEFAULT_TAG, "dates-index.json")] += b" "
        return read(tag, name, *args, **kw)

    monkeypatch.setattr(store, "read", drift)
    assert verified_public_head(DAY, **kwargs) is None


def test_different_source_observation_still_computes_history(tmp_path, monkeypatch):
    store = ReadbackStore()
    _publish(tmp_path, store)
    seen = []

    def compute(*_args, **_kwargs):
        seen.append(True)
        raise RuntimeError("history-computed")

    with pytest.raises(RuntimeError, match="history-computed"):
        _dual(tmp_path, store, monkeypatch, compute, source={"generation_id": "newer"})
    assert seen == [True]


@pytest.mark.parametrize("fault", ["sha256", "readback"])
def test_failed_sha256_or_readback_still_computes_history(tmp_path, monkeypatch, fault):
    store = ReadbackStore()
    _publish(tmp_path, store)
    if fault == "sha256":
        index = decode_document(store.objects[(DEFAULT_TAG, "dates-index.json")])
        index["revision_heads"][DAY]["bundle_sha256"] = "0" * 64
        store.objects[(DEFAULT_TAG, "dates-index.json")] = canonical(index)
    else:
        store.bad_manifest = True
    seen = []

    def compute(*_args, **_kwargs):
        seen.append(True)
        raise RuntimeError("history-computed")

    with pytest.raises(RuntimeError, match="history-computed"):
        _dual(tmp_path, store, monkeypatch, compute)
    assert seen == [True]


@pytest.mark.parametrize("failure", [
    subprocess.TimeoutExpired("cdr_macro_ingest.py", 180),
    OSError("macro refresh could not start"),
    {"status": "error", "message": "Macro refresh could not start: OSError"},
])
def test_sidecar_timeout_does_not_advance_pending_pin(tmp_path, monkeypatch, failure):
    """A finished dated proof stays put when macro refresh times out or cannot start."""
    state = tmp_path / "state"
    monkeypatch.setattr(sync, "data_state_root", lambda _repo: state)
    monkeypatch.setattr(policy, "data_state_root", lambda _repo: state)
    monkeypatch.setenv("AR_LOCAL_APP_PAYLOAD", "1")
    monkeypatch.setattr(watchdog, "REPO_ROOT", tmp_path)
    day12 = {"observation_date": "2026-12-12", "generation_id": "dec-12"}
    day13 = {"observation_date": "2026-12-13", "generation_id": "dec-13",
             "export_path": "runs/2026-12-13/_exports"}
    sync.mark_payload_publication_pending(tmp_path, "published-v1", day12)
    sync.mark_payload_publication_pending(tmp_path, "queued", day13)
    admitted = policy.publication_source_key({"pointer": day13})
    receipt_path = sync.dated_settlement_path(tmp_path, admitted)
    receipt_path.write_text(json.dumps({
        "schema_version": 1, "dated_verified": True, "run_date": "2026-12-13",
        "source_key": admitted, "index_readback": True, "v2_eligible": True,
    }), encoding="utf-8")
    real_admission = policy.retry_admission
    real_finish = policy.finish_retry
    monkeypatch.setattr(watchdog, "retry_admission", lambda repo, marker, **kwargs:
                        real_admission(repo, marker, now_utc=_local_time(), **kwargs))
    monkeypatch.setattr(watchdog, "finish_retry", lambda repo, attempt, **kwargs:
                        real_finish(repo, attempt, now_utc=_local_time(), **kwargs))

    monkeypatch.setattr(watchdog, "sidecar_window_reason", lambda *args, **kwargs: "")

    def launch(_cmd, timeout_seconds=None, env=None):
        assert timeout_seconds == watchdog.PAYLOAD_TIMEOUT_SECONDS == 1800
        assert env["AR_LOCAL_DEFER_PAYLOAD_SIDECAR"] == "1"
        assert env[policy.ATTEMPT_ID_ENV]
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        receipt["attempt_id"] = env[policy.ATTEMPT_ID_ENV]
        (state / sync.V2_SOURCE_FILENAME).write_text(json.dumps({
            "attempt_id": receipt["attempt_id"], "exports_relative": day13["export_path"],
            "v2_eligible": True, "v1_manifest": {"run_date": day13["observation_date"]},
        }), encoding="utf-8")
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    def timed_out(_repo):
        if isinstance(failure, BaseException):
            raise failure
        return failure

    monkeypatch.setattr(watchdog, "run_ingest_process_group", launch)
    monkeypatch.setattr(sync, "refresh_economic_data", timed_out)
    result = watchdog.run_payload_retry(False)
    pending = sync.read_payload_publication_pending(tmp_path)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    expected_error = type(failure).__name__ if isinstance(failure, BaseException) else failure["message"]
    assert result["status"] == "held" and result["dated_verified"] is True
    assert result["reason"] == "sidecar_timeout"
    assert pending["pointer"] == day12
    assert pending["queued_pointers"] == [day13]
    assert receipt["sidecar_status"] == "timeout"
    assert receipt["sidecar_error"] == expected_error
    assert json.loads(policy.retry_state_path(tmp_path, admitted).read_bytes())["status"] == "held"
    assert watchdog.SUBPROCESS_PAYLOAD_TIMEOUT_SEC == 1800


def test_legacy_retry_settles_the_resolved_observation(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "data_state_root", lambda _repo: tmp_path)
    monkeypatch.setattr("app_payload_revisions.revision_mode_enabled", lambda: False)
    monkeypatch.setenv(sync.DEFER_PAYLOAD_SIDECAR_ENV, "1")
    monkeypatch.setenv(policy.ATTEMPT_ID_ENV, "attempt-1")
    key = "ab" * 32
    pointer = {"observation_date": "2026-12-13", "generation_id": "legacy"}
    assert sync.release_publication_pin(
        tmp_path, sync.PUBLISH_PUBLISHED, pointer, source_key=key) == "deferred"
    receipt = json.loads(sync.dated_settlement_path(tmp_path, key).read_text(encoding="utf-8"))
    assert receipt["run_date"] == "2026-12-13" and receipt["source_key"] == key
    assert sync.release_publication_pin(tmp_path, sync.PUBLISH_PUBLISHED, None) == "held"
