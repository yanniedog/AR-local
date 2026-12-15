"""Bound the v2 retry separately while its parent owns the production lock."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from ar_local_operation_lock import _lock_values
from cdr_atomic import atomic_write_json
import pi_daily_sync as sync
from pi_payload_retry_policy import publication_retry_candidates, publication_source_key


def pending_source(repo: Path, key: str) -> dict:
    pending = sync.read_payload_publication_pending(repo)
    return next((item for item in publication_retry_candidates(pending)
                 if publication_source_key(item) == key), {})


def bound_source(repo: Path, receipt: dict) -> dict:
    """A missing or overwritten handoff must never become 'v2 not required'."""
    candidate = pending_source(repo, receipt["source_key"])
    if not candidate:
        raise ValueError("publication source no longer pending")
    pointer = candidate.get("pointer") or sync.current_publication_pointer(repo)
    path = sync.data_state_root(repo) / sync.V2_SOURCE_FILENAME
    source = json.loads(path.read_bytes())
    if (not isinstance(source, dict) or not receipt.get("attempt_id")
            or source.get("attempt_id") != receipt["attempt_id"]
            or type(source.get("v2_eligible")) is not bool
            or source["v2_eligible"] is not receipt.get("v2_eligible")
            or not isinstance(pointer, dict) or not pointer.get("export_path")
            or source.get("exports_relative") != pointer["export_path"]):
        raise ValueError("deferred publication source changed")
    manifest = source.get("v1_manifest")
    day = pointer.get("observation_date")
    if (not day or day != receipt.get("run_date") or not isinstance(manifest, dict)
            or manifest.get("run_date") != day):
        raise ValueError("deferred publication day changed")
    if manifest.get("payload_revision"):
        observation = manifest.get("source_observation")
        if (not isinstance(observation, dict) or not pointer.get("generation_id")
                or observation.get("generation_id") != pointer["generation_id"]
                or observation.get("observation_date") != day
                or observation.get("observation_state") != pointer.get("observation_state")
                or observation.get("source_path") != pointer["export_path"]):
            raise ValueError("deferred publication generation changed")
    return source


def run(repo: Path, key: str, attempt: str) -> None:
    import app_payload

    state = sync.data_state_root(repo)
    lock = state / "daily-ingest.lock"
    owner = _lock_values(lock)
    if (lock.is_symlink() or owner.get("role") != "ingest"
            or os.getppid() <= 1 or owner.get("pid") != str(os.getppid())):
        raise RuntimeError("outlook worker requires its parent's production lease")
    path = sync.dated_settlement_path(repo, key)
    receipt = json.loads(path.read_bytes())
    if (not isinstance(receipt, dict) or receipt.get("attempt_id") != attempt
            or receipt.get("source_key") != key or receipt.get("index_readback") is not True
            or receipt.get("dated_verified") is not True or receipt.get("v2_eligible") is not True
            or not sync.v2_publication_allowed() or not sync._app_payload_enabled()):
        raise ValueError("outlook worker has no matching verified publication")
    source = bound_source(repo, receipt)
    exports = sync._exports_from_pointer(state, {"export_path": source["exports_relative"]})
    if exports is None:
        raise ValueError("outlook source unavailable")
    manifest = source["v1_manifest"]
    status, current = app_payload._live_manifest_status(app_payload.DEFAULT_REPO, app_payload.DEFAULT_TAG)
    if (status != "present" or not isinstance(current, dict)
            or not sync._same_payload_revision(manifest, current)):
        raise ValueError("outlook base no longer current")
    _, published = app_payload.build_and_publish_v2(
        exports, v1_manifest=manifest, out_dir=state / "app-payload" / "v2",
        economic_store_path=sync.DEFAULT_MACRO_STORE_PATH,
    )
    if not published or _lock_values(lock) != owner or json.loads(path.read_bytes()) != receipt:
        raise RuntimeError("unconfirmed outlook publication")
    atomic_write_json(path, {**receipt, "outlook_confirmed": True})


if __name__ == "__main__":
    run(Path(__file__).resolve().parent, *sys.argv[1:])
