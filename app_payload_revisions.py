"""Opt-in immutable v1 revisions; all current aliases remain backwards compatible.

The caller must hold the Pi production operation lock throughout this call and
the subsequent legacy alias writes. state_dir must be persistent across runtime
deployments, not an observation's disposable staging directory. A second local
crash-recoverable lock serializes revision reservations and GitHub promotion.
"""
from __future__ import annotations

import os
import re
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, ContextManager, Mapping

from app_payload_bundle_identity import consumer_numbers_compatible
from app_payload_common import DEFAULT_REPO, DEFAULT_TAG, HISTORY_MIN_DATE
from app_payload_revisions_github import (
    GitHubRevisionStore, download_manifest_assets, write_once,
)
from app_payload_revisions_state import (
    RevisionError, bundle_sha256, canonical, decode_document, digest,
    reserve_revision, revised_index, revision_delta, revision_tag,
    validate_index, validate_manifest,
)
from ar_local_operation_lock import production_lock
from app_payload_publication_assets import complete_assets, has_evidence, verify_publication_root, checked_asset_bytes
from app_payload_bank_history_asset import retag_namespace


@dataclass(frozen=True)
class RevisionPublication:
    archive_dir: Path
    manifest: dict[str, Any]
    head: dict[str, Any]
    index_changed: bool


def revision_mode_enabled() -> bool:
    value = os.environ.get("AR_LOCAL_PAYLOAD_REVISIONS", "0")
    if value not in {"0", "1"}:
        raise RevisionError("AR_LOCAL_PAYLOAD_REVISIONS must be 0 or 1")
    return value == "1"


def _consumer_commit(value: str | None) -> str:
    commit = value or os.environ.get("AR_APP_REVISION_CONSUMER_SHA", "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise RevisionError("revision publication requires the verified shipped AR-app consumer commit")
    return commit


def _empty_index() -> dict[str, Any]:
    return {"schema_version": 1, "dates": [], "count": 0,
            "min_date": HISTORY_MIN_DATE, "latest_date": ""}


def _timestamp(manifest: dict[str, Any]) -> datetime:
    try:
        timestamp = datetime.fromisoformat(str(manifest["generated_at"]).replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            raise ValueError("timestamp requires a timezone")
        return timestamp
    except (KeyError, ValueError) as exc:
        raise RevisionError("manifest requires a valid generated_at timestamp") from exc


def _load_selected(
    store: Any, head: dict[str, Any], run_date: str, root: Path,
    *, require_encrypted: bool = False,
) -> tuple[Path, dict[str, Any]]:
    tag = revision_tag(run_date, head["revision"])
    if head["manifest_url"] != store.url(tag, "manifest.json"):
        raise RevisionError("selected manifest URL is not the expected immutable revision")
    options = {"require_encrypted": True} if require_encrypted else {}
    raw = store.read_url(head["manifest_url"], **options)
    if raw is None or digest(raw) != head["manifest_sha256"]:
        raise RevisionError("selected manifest hash verification failed")
    manifest = decode_document(raw)
    validate_manifest(manifest)
    if require_encrypted and (manifest.get("tag") != tag or manifest.get("repo") != store.repo):
        raise RevisionError("selected manifest names a different archive")
    if not require_encrypted and has_evidence(manifest) and store.read_url(
            head['manifest_url'], len(raw), require_encrypted=True) != raw:
        raise RevisionError('selected evidence manifest lacks exact encrypted readback')
    identity = manifest.get("payload_revision", {})
    if (manifest["run_date"] != run_date or identity.get("schema_version") != 1
            or identity.get("revision") != head["revision"]
            or identity.get("generation_id") != head["generation_id"]
            or identity.get("bundle_sha256") != head["bundle_sha256"]
            or bundle_sha256(manifest) != head["bundle_sha256"]):
        raise RevisionError("selected manifest identity differs from its index head")
    if any(entry["url"] != store.url(tag, entry["name"])
           for _, entry in complete_assets(manifest, store=store) if "url" in entry):
        raise RevisionError("selected asset URL leaves its immutable revision")
    destination = root / "selected" / tag
    write_once(destination / "manifest.json", raw)
    download_manifest_assets(store, manifest, destination, **options)
    verify_publication_root(destination, manifest)
    return destination, manifest


def _preserve_alias(
    store: Any, alias: str, root: Path, *, encrypted_namespace: bool = False,
) -> tuple[Path, dict[str, Any]] | None:
    raw = store.read(alias, "manifest.json")
    if raw is None:
        return None
    original = decode_document(raw)
    validate_manifest(original)
    # Even a revision-aware alias is captured byte-for-byte. This protects an
    # interrupted migration where its source archive was never committed.
    # A prior plaintext preservation archive is immutable. Explicit migration
    # uses a separate deterministic namespace instead of overwriting it.
    namespace = b"ARE2-preservation-v1\n" if encrypted_namespace else b""
    archive_id = digest(namespace + alias.encode("utf-8") + b"\n" + raw)
    tag = f"app-payload-{original['run_date']}-legacy-{archive_id}"
    destination = root / "legacy" / tag
    write_once(destination / "source-manifest.json", raw)
    download_manifest_assets(store, original, destination)
    archived = {**original, "tag": tag, "files": {
        key: {**entry, "url": store.url(tag, entry["name"])}
        for key, entry in original["files"].items()
    }}
    retag_namespace(archived, url=lambda name: store.url(tag, name))
    write_once(destination / "manifest.json", canonical(archived))
    write_once(destination / "preservation.json", canonical({
        "schema_version": 1, "source_manifest_sha256": digest(raw),
        "source_tag": alias, "source_manifest_file": "source-manifest.json",
    }))
    paths = [destination / entry["name"] for _, entry in complete_assets(original, root=destination)]
    paths.extend([destination / "source-manifest.json", destination / "preservation.json",
                  destination / "manifest.json"])
    verify_publication_root(destination, archived)
    store.archive(tag, paths)
    return destination, original


def _prepare_archive(
    payload_dir: Path, manifest: dict[str, Any], destination: Path,
    reservation: dict[str, Any], store: Any,
) -> dict[str, Any]:
    tag = revision_tag(manifest["run_date"], reservation["revision"])
    identity = {key: reservation[key] for key in (
        "schema_version", "revision", "generation_id", "bundle_sha256", "parent_revision",
    )}
    archived = {**manifest, "tag": tag, "payload_revision": identity, "files": {
        key: {**entry, "url": store.url(tag, entry["name"])}
        for key, entry in manifest["files"].items()
    }}
    retag_namespace(archived, url=lambda name: store.url(tag, name))
    # Identical rebuilds may have a later generated_at. Keep the original exact
    # staged manifest bytes for the reserved bundle after any interruption.
    existing = destination / "manifest.json"
    if existing.exists():
        archived = decode_document(existing.read_bytes())
        if archived.get("payload_revision") != identity or bundle_sha256(archived) != reservation["bundle_sha256"]:
            raise RevisionError("reserved archive identity differs from staged bytes")
    for _, entry in complete_assets(manifest, root=payload_dir):
        raw = (checked_asset_bytes(payload_dir, entry) if has_evidence(manifest)
               else (payload_dir / entry['name']).read_bytes())
        write_once(destination / entry["name"], raw)
    write_once(existing, canonical(archived))
    verify_publication_root(destination, archived)
    return archived


def verified_public_head(
    run_date: str, *, state_dir: Path, repo: str = DEFAULT_REPO, store: Any = None,
) -> RevisionPublication | None:
    """Return the public archive when both _publish_locked checks still pass.

    Authenticate each asset on the first read and recheck the encrypted index
    after the complete archive and control files. No second asset download.
    Nothing here rewrites the index, the rolling manifest, or the pending pin.
    """
    try:
        backend = store or GitHubRevisionStore(repo)
        prior_raw = backend.read(DEFAULT_TAG, "dates-index.json", require_encrypted=True)
        if not prior_raw:
            return None
        index = decode_document(prior_raw)
        validate_index(index, repo=repo)
        head = (index.get("revision_heads") or {}).get(run_date)
        if not isinstance(head, dict) or not isinstance(head.get("revision"), int):
            return None
        root = Path(state_dir).expanduser().resolve()
        archive, manifest = _load_selected(backend, head, run_date, root, require_encrypted=True)
        from app_payload_revision_transport import encrypted_controls
        controls = root / "revisions" / run_date / f"r{head['revision']:06d}"
        if not encrypted_controls(backend, manifest, controls):
            return None
        if backend.read(DEFAULT_TAG, "dates-index.json", require_encrypted=True) != prior_raw:
            return None
        return RevisionPublication(archive, manifest, head, False)
    except (RevisionError, OSError, ValueError, KeyError, TypeError):
        return None


def verified_retry_source(
    run_date: str, *, exports_dir: Path, state_dir: Path, repo: str, store: Any,
    observation: Mapping[str, Any] | None,
) -> RevisionPublication | None:
    """Reuse an authenticated archive only while its observation remains selected."""
    # First publication has no local revision tree and must scan history.
    if store is None and not (state_dir / "revisions" / run_date).is_dir():
        return None
    _consumer_commit(None)
    verified = verified_public_head(run_date, state_dir=state_dir, repo=repo, store=store)
    requested = dict(observation) if observation else None
    if (verified is None or verified.manifest.get("source_observation") != requested
            or not consumer_numbers_compatible(verified.manifest)):
        return None
    selected = None
    if requested is not None:
        from app_payload_bank_rate_source import require_selected_current_export
        selected = require_selected_current_export(exports_dir, run_date)
        if selected is not None and any(selected.get(k) != v for k, v in requested.items()):
            raise ValueError("Retry source differs from selected observation")
    if "bank_rate_history_ready" in verified.manifest:
        from app_payload_bank_history_ready_asset import ReadyCompilerMismatch, validate_local_asset
        try:
            validate_local_asset(verified.manifest, verified.archive_dir)
        except ReadyCompilerMismatch:
            # Only the exact selected source may produce a new revision after
            # a compiler change. Never republish or rewrite the older bytes.
            if (not selected or not requested or not requested.get("generation_id")
                    or not requested.get("contract_digest") or requested.get("observation_date") != run_date):
                raise
            print("[app_payload] rebuilding selected observation after ready history compiler change")
            return None
    return verified


def publish_verified_aliases(
    publication: RevisionPublication, *, repo: str, run_date: str, need_latest: bool,
    update_latest: bool, pre_promotion_guard: Callable[[], None] | None,
    pre_promotion_fence: Callable[[], ContextManager] | None,
) -> tuple[dict[str, Any], bool, bool]:
    """Publish compatibility aliases from an archive that already verified.

    Skips history rebuild and does not replace dates-index.json.
    """
    from app_payload_common import dated_tag
    from app_payload_publish import publish_payload
    guard: dict[str, Any] = {}
    if pre_promotion_guard is not None or pre_promotion_fence is not None:
        guard = {"pre_promotion_guard": pre_promotion_guard,
                 "pre_promotion_fence": pre_promotion_fence}
    if pre_promotion_guard:
        pre_promotion_guard()
    dated = publish_payload(publication.archive_dir, repo=repo, tag=dated_tag(run_date), **guard)
    if update_latest and not need_latest:
        from publication_status import refresh_current
        refresh_current(repo, expected_dated=publication.manifest)
    if not dated:
        raise RuntimeError("dated compatibility alias not verified")
    if pre_promotion_guard and need_latest:
        pre_promotion_guard()
    latest = (publish_payload(publication.archive_dir, repo=repo, tag=DEFAULT_TAG, **guard)
              if need_latest else False)
    return publication.manifest, dated, latest


def publish_revision_bundle(
    payload_dir: Path, *, state_dir: Path, repo: str = DEFAULT_REPO,
    consumer_commit: str | None = None, enabled: bool = False, store: Any = None,
    migrate_encryption: bool = False,
    pre_promotion_guard: Callable[[], None] | None = None,
    pre_promotion_fence: Callable[[], ContextManager] | None = None,
    expected_predecessor: dict[str, Any] | None = None,
) -> RevisionPublication:
    """Archive, independently verify, then advance one date's selected head.

Explicit ``enabled=True`` and a shipped consumer SHA are required. On success,
publish BOTH legacy dated/latest aliases from ``result.archive_dir`` while still
holding the outer production lock. Skip legacy dates-index regeneration: this
transaction has already preserved all prior dates and revision heads.
    """
    if not enabled:
        raise RevisionError("revision publication is disabled until consumer rollout")
    if type(migrate_encryption) is not bool:
        raise RevisionError("encryption migration requires an explicit boolean")
    consumer = _consumer_commit(consumer_commit)
    if expected_predecessor is not None:
        if not isinstance(expected_predecessor, dict):
            raise RevisionError('expected predecessor must be an exact selected head')
        expected_predecessor = decode_document(canonical(expected_predecessor))
    manifest = decode_document((payload_dir / "manifest.json").read_bytes())
    validate_manifest(manifest, payload_dir)
    if not consumer_numbers_compatible(manifest):
        raise RevisionError("manifest numbers must be safe integers for app bundle identity")
    _timestamp(manifest)
    state_dir = state_dir.expanduser().resolve()
    backend = store or GitHubRevisionStore(repo)
    with production_lock(state_dir / ".revision-publication.lock", "payload-revisions"):
        result = _publish_locked(payload_dir, manifest, state_dir, backend, consumer, repo,
                                 migrate_encryption=migrate_encryption,
                                 pre_promotion_guard=pre_promotion_guard,
                                 pre_promotion_fence=pre_promotion_fence,
                                 expected_predecessor=expected_predecessor)
        # Canonical ARE2 releases are delivered through Cloudflare. Historical
        # direct-delivery metadata never adds a public-branch publication dependency.
        return result


def _publish_locked(
    payload_dir: Path, manifest: dict[str, Any], root: Path, store: Any, consumer: str, repo: str,
    *, migrate_encryption: bool = False,
    pre_promotion_guard: Callable[[], None] | None = None,
    pre_promotion_fence: Callable[[], ContextManager] | None = None,
    expected_predecessor: dict[str, Any] | None = None,
) -> RevisionPublication:
    run_date = manifest["run_date"]
    prior_raw = store.read(DEFAULT_TAG, "dates-index.json")
    if prior_raw is None:
        prior_raw = _recover_interrupted_index(root, store, repo=repo)
    index = decode_document(prior_raw) if prior_raw is not None else _empty_index()
    validate_index(index, repo=repo)
    head = index.get("revision_heads", {}).get(run_date)
    changed_predecessor = expected_predecessor is not None and canonical(head) != canonical(expected_predecessor)
    if changed_predecessor and (not head or head.get('bundle_sha256') != bundle_sha256(manifest)):
        raise RevisionError('selected predecessor changed before revision reservation')
    previous_root, previous = _load_selected(store, head, run_date, root) if head else (None, None)
    if changed_predecessor:
        from app_payload_publication_predecessor import verify_completed_predecessor
        verify_completed_predecessor(root/'revisions'/run_date/f"r{head['revision']:06d}",
                                     previous, head, expected_predecessor)
    from app_payload_revision_transport import encrypted_selection
    same_bundle = bool(head and head["bundle_sha256"] == bundle_sha256(manifest))
    if (same_bundle
            and ((not migrate_encryption and not has_evidence(manifest)) or encrypted_selection(
                store, previous, previous_root, prior_raw,
                root / 'revisions' / run_date / f"r{head['revision']:06d}"))):
        with pre_promotion_fence() if pre_promotion_fence else nullcontext():
            if pre_promotion_guard:
                pre_promotion_guard()
        write_once(previous_root / f"verified-{digest(prior_raw)}.json", canonical({
            "schema_version": 1, "head": head, "index_sha256": digest(prior_raw),
        }))
        return RevisionPublication(previous_root, previous, head, False)
    if same_bundle and migrate_encryption:
        # Migrate the exact verified selected bytes, including its metadata.
        # An older retained copy of identical facts is not a stale publication.
        payload_dir, manifest = previous_root, previous
    if previous and _timestamp(manifest) < _timestamp(previous):
        raise RevisionError("stale publisher: candidate predates the selected manifest")
    parent_revision = head["revision"] if head else None
    pattern = re.compile(rf"app-payload-{re.escape(run_date)}-r([0-9]{{6}})")
    tags = store.tags()
    if prior_raw is None and any(re.fullmatch(r"app-payload-\d{4}-\d{2}-\d{2}", tag)
                                 for tag in tags):
        raise RevisionError("missing dates-index with retained history; restore it before promotion")
    remote_max = max((int(match[1]) for tag in tags
                      if (match := pattern.fullmatch(tag))), default=0)
    destination, reservation = reserve_revision(root / "revisions", manifest,
                                               remote_max=remote_max,
                                               parent_revision=parent_revision)
    if reservation["parent_revision"] != parent_revision:
        raise RevisionError("stale publisher: reserved revision has a superseded parent")
    if head is None:
        dated_previous = _preserve_alias(store, f"app-payload-{run_date}", root,
                                         encrypted_namespace=migrate_encryption)
        rolling_previous = _preserve_alias(store, DEFAULT_TAG, root,
                                           encrypted_namespace=migrate_encryption)
        for preserved in (dated_previous, rolling_previous):
            if preserved and preserved[1]["run_date"] == run_date:
                previous_root, previous = preserved
    archived = _prepare_archive(payload_dir, manifest, destination, reservation, store)
    delta = revision_delta(destination, archived, previous_root, previous)
    write_once(destination / "revision-delta.json", canonical(delta))
    provenance_path = destination / "publication-provenance.json"
    if not provenance_path.exists():
        write_once(provenance_path, canonical({
            "schema_version": 1, "consumer_commit": consumer,
            "candidate_manifest_sha256": digest((payload_dir / "manifest.json").read_bytes()),
            "bundle_sha256": reservation["bundle_sha256"],
        }))
    verify_publication_root(destination, archived)
    paths = [destination / entry["name"] for _, entry in complete_assets(archived, root=destination)]
    paths.extend([destination / "revision-delta.json", destination / "publication-provenance.json",
                  destination / "manifest.json"])
    store.archive(archived["tag"], paths)
    new_head = {key: reservation[key] for key in ("revision", "generation_id", "bundle_sha256")}
    new_head.update(manifest_url=store.url(archived["tag"], "manifest.json"),
                    manifest_sha256=digest((destination / "manifest.json").read_bytes()))
    new_index = revised_index(index, run_date, new_head, repo=repo)
    index_bytes = canonical(new_index)
    promotion_root = destination / "promotions" / digest(index_bytes)
    index_path = promotion_root / "dates-index.json"
    write_once(index_path, index_bytes)
    if prior_raw is not None:
        write_once(promotion_root / "predecessor" / "dates-index.json", prior_raw)
    write_once(promotion_root / "promotion-intent.json", canonical({
        "schema_version": 1, "index_sha256": digest(index_bytes),
        "predecessor_index_sha256": digest(prior_raw) if prior_raw is not None else None,
    }))
    with pre_promotion_fence() if pre_promotion_fence else nullcontext():
        if pre_promotion_guard:
            pre_promotion_guard()
        store.replace_index(DEFAULT_TAG, index_path, prior_raw)
    write_once(promotion_root / "promotion-receipt.json", canonical({
        "schema_version": 1, "head": new_head, "index_sha256": digest(index_path.read_bytes()),
        "predecessor_index_sha256": digest(prior_raw) if prior_raw is not None else None,
    }))
    return RevisionPublication(destination, archived, new_head, True)


def _recover_interrupted_index(root: Path, store: Any, *, repo: str = DEFAULT_REPO) -> bytes | None:
    """Recover a killed --clobber from its durable exact predecessor bytes.

    Single-writer publication is enforced by the outer operation lock. Only the
    newest prepared transaction can have removed the current index; the upload
    deliberately has no clobber flag so a newly appearing index wins safely.
    """
    intents = list((root / "revisions").glob("*/r*/promotions/*/promotion-intent.json"))
    if not intents:
        return None
    latest = max(intents, key=lambda path: path.stat().st_mtime_ns)
    intent = decode_document(latest.read_bytes())
    committed = (latest.parent / "promotion-receipt.json").exists()
    predecessor = (latest.parent / "dates-index.json" if committed else
                   latest.parent / "predecessor" / "dates-index.json")
    expected_hash = intent.get("index_sha256" if committed else "predecessor_index_sha256")
    if expected_hash is None:
        return None
    raw = predecessor.read_bytes()
    if digest(raw) != expected_hash:
        raise RevisionError("interrupted promotion predecessor hash mismatch")
    validate_index(decode_document(raw), repo=repo)
    store.restore_missing_index(DEFAULT_TAG, predecessor)
    return raw
