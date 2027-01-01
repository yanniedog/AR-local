"""GitHub release publish helpers for the mobile-app payload."""
from __future__ import annotations

from app_payload_secure_upload import secure_upload, publication_key, validate_upload_paths, decode_public_bytes
from release_transport import OVERHEAD

import hashlib
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable, ContextManager, Dict, Iterable, List, Optional, Tuple

from pi_payload_freshness import fresh_document_url
from app_payload_optional_assets import executable_asset_url
from app_payload_publication_assets import complete_assets, has_evidence, verify_publication_root, asset_url

from app_payload_common import (
    DATED_TAG_PREFIX,
    DATES_INDEX_FILENAME,
    DEFAULT_REPO,
    DEFAULT_TAG,
    HISTORY_MIN_DATE,
    KEEP_RECENT_ASSETS,
    SCHEMA_VERSION,
    SUBPROCESS_TIMEOUT_SEC,
    SUBPROCESS_UPLOAD_TIMEOUT_SEC,
    _RUN_DATE_RE,
    _app_payload,
    dated_release_title,
    dated_tag,
    is_dated_tag,
    is_rolling_tag,
    release_display_title,
    release_title,
)
def _gh_available() -> Optional[str]:
    return shutil.which("gh")



def build_dates_index(
    dates: Iterable[str],
    *,
    min_date: str = HISTORY_MIN_DATE,
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_TAG,
) -> Dict[str, Any]:
    """Build the mobile history dates index (sorted, bounded, with download URL hints)."""
    valid = sorted(
        {d for d in dates if _RUN_DATE_RE.match(d) and (not min_date or d >= min_date)}
    )
    latest = valid[-1] if valid else ""
    base = f"https://github.com/{repo}/releases/download"
    return {
        "schema_version": SCHEMA_VERSION,
        "dates": valid,
        "count": len(valid),
        "min_date": min_date,
        "latest_date": latest,
        "dates_index_url": f"{base}/{tag}/{DATES_INDEX_FILENAME}",
        "dated_manifest_url_pattern": f"{base}/{DATED_TAG_PREFIX}{{run_date}}/manifest.json",
    }


def _published_history_dates(
    repo: str,
    *,
    min_date: str = HISTORY_MIN_DATE,
) -> List[str]:
    """Return sorted run_dates with a live, COMPLETE dated snapshot release on GitHub.

    A dated tag (``app-payload-<run_date>``, date format validated by is_dated_tag)
    is included only when its manifest.json is actually present with a matching
    run_date — this excludes an incomplete release whose tag was created but whose
    manifest upload failed (which would otherwise advertise a date that 404s for the
    app). The per-release manifest checks run CONCURRENTLY, so the refresh costs ~one
    round-trip's latency instead of the former N sequential GETs (the N+1).
    """
    gh = _app_payload("_gh_available")()
    if not gh or not _app_payload("_gh_authed")(gh):
        return []
    try:
        tags = _app_payload("_list_payload_release_tags")(gh, repo)
    except RuntimeError as exc:
        print(f"[app_payload] dates-index tag list failed (non-fatal) error={exc!r}")
        return []
    candidates: List[Tuple[str, str]] = []
    for tag in tags:
        if not is_dated_tag(tag):
            continue
        run_date = tag[len(DATED_TAG_PREFIX) :]
        if min_date and run_date < min_date:
            continue
        candidates.append((tag, run_date))
    if not candidates:
        return []

    def _verified_date(item: Tuple[str, str]) -> Optional[str]:
        tag, run_date = item
        status, live = _app_payload("_live_manifest_status")(repo, tag)
        if status == "present" and live and str(live.get("run_date") or "") == run_date:
            return run_date
        return None

    with ThreadPoolExecutor(max_workers=min(8, len(candidates))) as pool:
        verified = [d for d in pool.map(_verified_date, candidates) if d]
    return sorted(set(verified))


def _upload_dates_index(
    gh: str,
    repo: str,
    tag: str,
    index_path: Path,
) -> bool:
    """Upload ``dates-index.json`` to the rolling release (clobber)."""
    if not index_path.is_file():
        return False
    validate_upload_paths([index_path])
    publication_key()
    # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
    view = _app_payload("subprocess").run(
        [gh, "release", "view", tag, "--repo", repo],
        capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT_SEC,
    )
    if view.returncode != 0:
        print(f"[app_payload] dates-index upload skipped: release {tag!r} missing")
        return False
    # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
    secure_upload(
        [gh, "release", "upload", tag, str(index_path), "--repo", repo, "--clobber"], runner=_app_payload("subprocess").run,
        check=True, timeout=SUBPROCESS_UPLOAD_TIMEOUT_SEC,
    )
    from app_payload_revisions_github import GitHubRevisionStore
    from app_payload_revisions_state import RevisionError
    if GitHubRevisionStore(repo, gh=gh).read(tag, "dates-index.json", require_encrypted=True) != index_path.read_bytes():
        raise RevisionError("dates index failed encrypted readback")
    return True


def refresh_dates_index(
    runs_root: Path,
    *,
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_TAG,
    min_date: str = HISTORY_MIN_DATE,
    out_dir: Optional[Path] = None,
) -> bool:
    """Rebuild ``dates-index.json`` from published dated releases and upload to rolling tag."""
    from app_payload_revisions import revision_mode_enabled

    if revision_mode_enabled():
        print("[app_payload] dates-index refresh skipped: revision coordinator owns selected heads")
        return False
    gh = _app_payload("_gh_available")()
    if not gh or not _app_payload("_gh_authed")(gh):
        print("[app_payload] dates-index refresh skipped: no gh auth")
        return False

    # Protocol adoption is durable. A service restart with an omitted feature
    # flag must never erase selected revision heads during the legacy refresh.
    from app_payload_revisions_github import GitHubRevisionStore
    from app_payload_revisions_state import decode_document

    try:
        current = GitHubRevisionStore(repo, gh=gh).read(tag, DATES_INDEX_FILENAME)
        if current is not None and decode_document(current).get("revision_protocol") is not None:
            print("[app_payload] dates-index refresh skipped: public revision protocol is adopted")
            return False
    except (OSError, ValueError, RuntimeError):
        print("[app_payload] dates-index refresh skipped: cannot verify existing index")
        return False

    dates = _published_history_dates(repo, min_date=min_date)
    if not dates:
        from app_payload_build import iter_valid_export_dates

        disk_dates = [d for d, _ in iter_valid_export_dates(runs_root, from_date=min_date)]
        dates = sorted(set(disk_dates))
    if not dates:
        print("[app_payload] dates-index refresh skipped: no published dates")
        return False

    index = build_dates_index(dates, min_date=min_date, repo=repo, tag=tag)
    payload = {
        "schema_version": index["schema_version"],
        "dates": index["dates"],
        "count": index["count"],
        "min_date": index["min_date"],
        "latest_date": index["latest_date"],
    }
    out_dir = out_dir or (runs_root.expanduser().resolve() / ".dates-index")
    out_dir.mkdir(parents=True, exist_ok=True)
    index_path = out_dir / DATES_INDEX_FILENAME
    index_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    try:
        ok = _upload_dates_index(gh, repo, tag, index_path)
    except subprocess.SubprocessError as exc:
        print(f"[app_payload] dates-index upload failed error={exc!r}")
        return False
    print(
        f"[app_payload] dates-index refresh finished count={index['count']} "
        f"latest={index['latest_date']} uploaded={ok}"
    )
    return ok


def _update_release_title(gh: str, repo: str, tag: str, run_date: str) -> bool:
    """Refresh a release title to match the manifest run_date (rolling or dated)."""
    from pi_code_first_publication_hold import require_publication_allowed
    require_publication_allowed()
    if not run_date:
        return False
    title = release_display_title(tag, run_date)
    try:
        # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
        res = _app_payload("subprocess").run(
            [gh, "release", "edit", tag, "--repo", repo, "--title", title],
            capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT_SEC,
        )
        if res.returncode == 0:
            print(f"[app_payload] release title updated to {title!r}")
            return True
        print(
            f"[app_payload] release title update failed (exit={res.returncode}): "
            f"{(res.stderr or res.stdout or '').strip()}"
        )
        return False
    except Exception as exc:  # noqa: BLE001 - title sync must never fail publish
        print(f"[app_payload] release title update skipped (non-fatal): {exc}")
        return False


def _gh_authed(gh: str) -> bool:
    if os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"):
        return True
    try:
        # nosemgrep: dangerous-subprocess-use-audit - fixed argv, shell=False, no user input.
        res = _app_payload("subprocess").run(
            [gh, "auth", "status"], capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT_SEC
        )
        return res.returncode == 0
    except Exception:
        return False


def _prune_release_assets(gh: str, repo: str, tag: str, keep_names: set[str]) -> int:
    """Removal belongs to a separately verified preserve/migrate/remove operation."""
    return 0


def _manifest_should_replace(
    status: str,
    live: Optional[Dict[str, Any]],
    *,
    our_run_date: str,
    our_gen: str,
    tag: str,
    force: bool,
    our_revision: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    """Decide whether to replace the live manifest on ``tag`` (rolling vs dated rules)."""
    # Force cannot bypass unknown live state or move the rolling head backward.
    if status == "error":
        return False, "live_manifest_verify_error"
    if (is_rolling_tag(tag) and status == "present"
            and str((live or {}).get("run_date") or "") > our_run_date):
        return False, "live_newer"
    live_revision = (live or {}).get("payload_revision")
    if live_revision and not our_revision:
        return False, "revision_protocol_downgrade"
    if (isinstance(live_revision, dict) and isinstance(our_revision, dict)
            and (live or {}).get("run_date") == our_run_date):
        # Selected revision order is authoritative; archive generated_at is
        # stable across retries and need not match a prior alias rebuild time.
        live_number = live_revision.get("revision")
        our_number = our_revision.get("revision")
        if type(live_number) is not int or type(our_number) is not int:
            return False, "revision_identity_invalid"
        if live_number > our_number:
            return False, "live_newer"
        if live_number == our_number and live_revision != our_revision:
            return False, "revision_identity_collision"
        return True, "revision"
    if (status == "present" and not live_revision and isinstance(our_revision, dict)
            and (live or {}).get("run_date") == our_run_date):
        # The coordinator has already selected this immutable revision. A
        # compatibility alias rebuilt without the flag cannot outrank that
        # selection merely by acquiring a later wall-clock timestamp.
        number = our_revision.get("revision")
        if type(number) is not int or not 1 <= number <= 999999:
            return False, "revision_identity_invalid"
        return True, "revision"
    if force:
        return True, "force"
    if status == "error":
        return False, "live_manifest_verify_error"
    if status == "missing":
        return True, "missing"
    live_run_date = str((live or {}).get("run_date") or "")
    live_gen = str((live or {}).get("generated_at") or "")
    if is_rolling_tag(tag):
        live_newer = bool(live_run_date) and (
            live_run_date > our_run_date
            or (live_run_date == our_run_date and live_gen > our_gen)
        )
    else:
        # Dated snapshots only skip a same-day correction with a newer generated_at.
        live_newer = live_run_date == our_run_date and live_gen > our_gen
    if live_newer:
        return False, "live_newer"
    return True, "ok"


def _live_manifest_status(repo: str, tag: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Return the live release manifest's state, distinguishing a transient failure from
    a genuinely missing manifest: ("present", dict) | ("missing", None) | ("error", None).
    Uses the public asset URL (follows the 302 redirect) so a 404 is unambiguous."""
    url = fresh_document_url(f"https://github.com/{repo}/releases/download/{tag}/manifest.json")
    try:
        with urllib.request.urlopen(url, timeout=SUBPROCESS_TIMEOUT_SEC) as resp:  # nosec B310 - https URL
            raw = resp.read(4 * 1024 * 1024 + OVERHEAD + 1)
            return "present", json.loads(decode_public_bytes(raw, 4 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return ("missing", None) if exc.code == 404 else ("error", None)
    except Exception:
        return "error", None


def publish_payload(
    payload_dir: Path,
    *,
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_TAG,
    dry_run: bool = False,
    require_token: bool = False,
    force: bool = False,
    pre_promotion_guard: Callable[[], None] | None = None,
    pre_promotion_fence: Callable[[], ContextManager] | None = None,
) -> bool:
    """Publish or verify a compatibility alias, with its manifest written last.

    Dated aliases keep data copies. For the rolling alias a selected revision
    already supplies every data URL. Verify it before changing the selector.

    Token-gated: with no gh/auth it prints a message and returns False (a no-op),
    unless ``require_token`` is set, in which case it raises. ``force`` overrides the
    same-day generation-time guard only; it cannot roll the rolling day or revision backward.
    """
    if not dry_run:
        from pi_code_first_publication_hold import require_publication_allowed
        require_publication_allowed()
    manifest_path = payload_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"no manifest.json in {payload_dir} (run build first)")
    validate_upload_paths([manifest_path])
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    from app_payload_revisions import revision_mode_enabled
    from app_payload_v2_archive import is_archive_tag

    if (is_archive_tag(tag)
            or re.fullmatch(r"app-payload-\d{4}-\d{2}-\d{2}-(?:r\d{6}|legacy-[0-9a-f]+)", tag)):
        raise RuntimeError("immutable revision archives must use the revision coordinator")
    if revision_mode_enabled() and not manifest.get("payload_revision"):
        raise RuntimeError("revision mode refuses an unversioned alias publish")
    if any(key in manifest for key in ("bank_rate_history_catalogue", "bank_rate_history_catalogue_packed", "bank_rate_history_ready")):
        from app_payload_revisions_state import validate_manifest
        validate_manifest(manifest, payload_dir)
    verify_publication_root(payload_dir, manifest)
    inventory = complete_assets(manifest, root=payload_dir)
    for key, entry in inventory:
        if has_evidence(manifest):
            asset_url(manifest, key, entry, repo=repo, inventory=inventory)
        elif key.startswith(('executable_v2_','monetary_v3_','monetary_v4_')):
            executable_asset_url(manifest,entry,repo=repo)
    names = [entry["name"] for _, entry in inventory]
    # Upload the data assets first and the manifest LAST, so the rolling manifest is
    # never left pointing at a missing/half-replaced asset if an upload fails.
    data_assets = [payload_dir / n for n in names]
    assets = data_assets + [manifest_path]
    missing = [str(a) for a in assets if not a.exists()]
    if missing:
        raise FileNotFoundError(f"missing payload assets: {missing}")
    validate_upload_paths(assets)
    publication_key()

    gh = _app_payload("_gh_available")()
    if not gh or not _app_payload("_gh_authed")(gh):
        msg = (
            "[app_payload] gh CLI / GitHub auth not available - skipping publish. "
            "Set GH_TOKEN (contents:read+write) to enable the daily upload."
        )
        if require_token:
            raise RuntimeError(msg)
        print(msg)
        print(
            f"[app_payload] publish skipped run_date={str(manifest.get('run_date') or '')} "
            "reason=no_gh_auth exit=0"
        )
        return False

    our_run_date = str(manifest.get("run_date") or "")
    our_gen = str(manifest.get("generated_at") or "")
    print(
        f"[app_payload] publish starting run_date={our_run_date} tag={tag} repo={repo} "
        f"assets={[*names, 'manifest.json']}"
    )
    rolling = is_rolling_tag(tag)
    title = release_title(our_run_date) if rolling else dated_release_title(our_run_date)
    notes = (
        "Rolling mobile-app data payload. Updated automatically by the daily Pi ingest."
        if rolling
        else f"Immutable mobile-app data snapshot for run_date {our_run_date}."
    )
    if dry_run:
        print(
            f"[app_payload] publish dry-run run_date={our_run_date} tag={tag} repo={repo} "
            f"assets={[a.name for a in assets]}"
        )
        return False

    from app_payload_revisions_github import GitHubRevisionStore
    from app_payload_publication_assets import verify_selected_head, verify_selected_remote
    store = GitHubRevisionStore(repo, gh=gh)
    selected_rolling = rolling and "payload_revision" in manifest
    if selected_rolling:
        # The selected manifest and every one of its asset routes must be
        # independently recoverable from the immutable release. Existing
        # rolling data files stay untouched, including displaced revisions.
        verify_selected_remote(store, manifest, payload_dir, inventory, rolling_bytes=manifest_bytes)
    elif has_evidence(manifest):
        verify_selected_remote(store, manifest, payload_dir, inventory)
        # Evidence URLs always name the verified immutable revision. Aliases
        # retain their financial copies; duplicating every lazy shard here only
        # consumes release slots and cannot serve an additional consumer route.
        from app_payload_product_evidence_reference import LANES
        data_assets = [payload_dir / entry['name'] for key, entry in inventory
                       if not key.startswith(tuple(lane + '_' for lane in LANES))]

    # Current descriptors already bind content. Older name-only descriptors
    # need an explicit snapshot hash for the same encrypted upload/readback.
    expected = {entry["name"]: entry["sha256"] for _, entry in inventory if "sha256" in entry}
    for asset in data_assets:
        if asset.name not in expected:
            expected[asset.name] = hashlib.sha256(asset.read_bytes()).hexdigest()
    expected[manifest_path.name] = hashlib.sha256(manifest_bytes).hexdigest()

    # Ensure the release/tag exists (idempotent). All calls use a fixed argv with
    # shell=False and a timeout; repo/tag/paths are operator-controlled, not untrusted.
    # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
    view = _app_payload("subprocess").run(
        [gh, "release", "view", tag, "--repo", repo],
        capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT_SEC,
    )
    if view.returncode != 0 and not selected_rolling:
        # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
        _app_payload("subprocess").run(
            [gh, "release", "create", tag, "--repo", repo, "--title", title,
             "--notes", notes, "--latest=false"],
            check=True, timeout=SUBPROCESS_TIMEOUT_SEC,
        )

    # Upload missing names without clobber; existing names still require encrypted
    # byte verification below. Never delete an
    # asset the current manifest still references (an interrupted clobber could lose it).
    # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
    from app_payload_publication_listing import check_release_capacity, list_asset_names
    from app_payload_revisions_state import RevisionError
    if has_evidence(manifest) or "payload_revision" in manifest:
        existing = list_asset_names(gh, repo, tag, runner=_app_payload("subprocess").run)
    else:
        listed = _app_payload("subprocess").run(
            [gh, "release", "view", tag, "--repo", repo, "--json", "assets", "-q", ".assets[].name"],
            capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT_SEC,
        )
        if listed.returncode:
            raise RevisionError("could not verify existing release inventory before upload")
        existing = set(listed.stdout.splitlines())
        existing.discard("")
    if selected_rolling:
        # Still authenticate retained copies on a retry. A corrupt existing
        # object can shadow the service's fallback and must not be ignored.
        data_assets = [asset for asset in data_assets if asset.name in existing]
    required = {a.name for a in data_assets} | {manifest_path.name}
    if tag == DEFAULT_TAG and manifest.get("payload_revision"):
        required.update({DATES_INDEX_FILENAME, "publication-status.json", "manifest-v2.json"})
    check_release_capacity(tag, existing, required)
    to_upload = [a for a in data_assets if a.name not in existing]
    if to_upload:
        batch_size = 16 if has_evidence(manifest) else len(to_upload)
        # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
        for start in range(0, len(to_upload), batch_size):
            secure_upload(
                [gh, "release", "upload", tag, *[str(a) for a in to_upload[start:start+batch_size]], "--repo", repo],
                runner=_app_payload("subprocess").run, expected_sha256=expected,
                check=True, timeout=SUBPROCESS_UPLOAD_TIMEOUT_SEC,
            )
    for asset in data_assets:
        # A content-addressed name does not prove encryption. Legacy plaintext
        # requires separately verified migration before ordinary publication.
        observed = store.read(tag, asset.name, max(asset.stat().st_size, 1), require_encrypted=True)
        if (observed is None or hashlib.sha256(observed).hexdigest() != expected[asset.name]
                or observed != asset.read_bytes()):
            raise RevisionError("public asset failed encrypted byte verification")
    # ...then replace manifest.json last, so it only ever points at assets already live.
    # First check the live manifest, distinguishing present / missing / transient-error.
    status, live = _app_payload("_live_manifest_status")(repo, tag)

    should_replace, replace_reason = _app_payload("_manifest_should_replace")(
        status,
        live,
        our_run_date=our_run_date,
        our_gen=our_gen,
        tag=tag,
        force=force,
        **({"our_revision": manifest["payload_revision"]} if manifest.get("payload_revision") else {}),
    )
    if not should_replace:
        reason = replace_reason
        if reason == "live_manifest_verify_error":
            print(
                "[app_payload] publish failed run_date="
                f"{our_run_date} reason=live_manifest_verify_error exit=0"
            )
            return False
        live_run_date = str((live or {}).get("run_date") or "")
        live_gen = str((live or {}).get("generated_at") or "")
        print(
            f"[app_payload] publish skipped manifest run_date={our_run_date} tag={tag} "
            f"reason={reason} live_run_date={live_run_date} live_generated_at={live_gen} "
            f"uploaded_assets={len(to_upload)}"
        )
        return False

    # Replaying a verified revision after a timeout must not delete and
    # re-upload an identical selector. Asset bytes were authenticated above.
    # Recheck the actual encrypted manifest under the same promotion fence.
    if status == "present" and manifest.get("payload_revision") and live == manifest:
        with pre_promotion_fence() if pre_promotion_fence else nullcontext():
            if pre_promotion_guard:
                pre_promotion_guard()
            if selected_rolling:
                verify_selected_head(store, manifest, manifest_bytes, latest=True)
            if store.read(tag, "manifest.json", require_encrypted=True) != manifest_bytes:
                raise RevisionError("compatibility alias changed during retry")
        if tag == DEFAULT_TAG:
            from publication_status import publish as publish_status
            publish_status(store, manifest_bytes)
        print(f"[app_payload] verified existing revision run_date={our_run_date} tag={tag}")
        return True

    # A v2 selector can still bind the former v1 core/details. Preserve its exact
    # complete bundle before v1 replacement or pruning, including direct callers.
    from app_payload_v2_archive import preserve_current_v2
    preserve_current_v2(payload_dir / "v2-preservation", repo=repo, tag=tag, gh=gh)

    # Keep the displaced manifest so a failed --clobber replacement can be rolled back.
    backup_gen = str((live or {}).get("generated_at") or "") if status == "present" else None
    backup_dir = payload_dir / ".prev-manifest"
    backup_manifest = backup_dir / "manifest.json"
    if status == 'present' or not has_evidence(manifest):
        backup_dir.mkdir(exist_ok=True)
    if backup_manifest.exists():
        backup_manifest.unlink()
    if status == "present" and live is not None:
        backup_manifest.write_text(json.dumps(live), encoding="utf-8")

    # Source snapshots may change while data assets upload. Fence only the
    # selection check and this small manifest mutation, never the data upload.
    with pre_promotion_fence() if pre_promotion_fence else nullcontext():
        if pre_promotion_guard:
            pre_promotion_guard()
        if selected_rolling:
            verify_selected_head(store, manifest, manifest_bytes, latest=True)
        try:
            # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
            secure_upload(
                [gh, "release", "upload", tag, str(manifest_path), "--repo", repo, "--clobber"],
                runner=_app_payload("subprocess").run, expected_sha256=expected,
                check=True, timeout=SUBPROCESS_UPLOAD_TIMEOUT_SEC,
            )
        except subprocess.SubprocessError:
            # Restore only a positively verified displaced manifest. A
            # transient recheck cannot establish that restoration is safe.
            if backup_manifest.exists():
                recheck, cur = _app_payload("_live_manifest_status")(repo, tag)
                cur_gen = str((cur or {}).get("generated_at") or "")
                safe_to_restore = recheck == "missing" or (
                    recheck == "present" and backup_gen is not None and cur_gen <= backup_gen
                )
                if safe_to_restore:
                    try:
                        # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
                        secure_upload(
                            [gh, "release", "upload", tag, str(backup_manifest), "--repo", repo, "--clobber"], runner=_app_payload("subprocess").run,
                            check=True, timeout=SUBPROCESS_UPLOAD_TIMEOUT_SEC,
                        )
                        print("[app_payload] restored previous manifest after a failed replacement upload")
                    except subprocess.SubprocessError:
                        print("[app_payload] WARNING: manifest upload failed AND restore failed")
                else:
                    print(f"[app_payload] not restoring backup (live recheck={recheck}); avoiding a clobber")
            raise
    if store.read(tag, "manifest.json", require_encrypted=True) != manifest_bytes:
        raise RevisionError("compatibility alias failed encrypted manifest verification")
    if tag == DEFAULT_TAG and manifest.get('payload_revision'):
        from publication_status import publish as publish_status
        publish_status(store, manifest_bytes)
    print(
        f"[app_payload] publish succeeded run_date={our_run_date} tag={tag} repo={repo} "
        f"manifest_replaced=true new_data_assets={len(to_upload)} exit=0"
    )
    _app_payload("_update_release_title")(gh, repo, tag, our_run_date)
    if rolling:
        # Retention hook only. Ordinary publication must never remove older assets.
        try:
            keep = set(names)
            pruned = _app_payload("_prune_release_assets")(gh, repo, tag, keep)
            if pruned:
                print(f"[app_payload] pruned {pruned} obsolete release asset(s)")
        except Exception as exc:  # noqa: BLE001 - pruning must never fail a publish
            print(f"[app_payload] asset prune skipped (non-fatal): {exc}")
    return True


def _list_payload_release_tags(gh: str, repo: str) -> List[str]:
    """Return sorted ``app-payload-*`` release tag names from GitHub."""
    # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
    res = _app_payload("subprocess").run(
        [gh, "release", "list", "--repo", repo, "--limit", "500", "--json", "tagName",
         "-q", ".[].tagName"],
        capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT_SEC,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"gh release list failed (exit={res.returncode}): "
            f"{(res.stderr or res.stdout or '').strip()}"
        )
    tags = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    return sorted(t for t in tags if is_rolling_tag(t) or is_dated_tag(t))


def _release_current_title(gh: str, repo: str, tag: str) -> str:
    # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
    res = _app_payload("subprocess").run(
        [gh, "release", "view", tag, "--repo", repo, "--json", "name", "-q", ".name"],
        capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT_SEC,
    )
    if res.returncode != 0:
        return ""
    return res.stdout.strip()


def _release_run_date_for_retitle(repo: str, tag: str) -> str:
    """Resolve manifest run_date for retitle (tag suffix or live manifest)."""
    if is_dated_tag(tag):
        return tag[len(DATED_TAG_PREFIX) :]
    status, live = _app_payload("_live_manifest_status")(repo, tag)
    if status == "present" and live:
        return str(live.get("run_date") or "")
    return ""


def retitle_payload_releases(
    *,
    repo: str = DEFAULT_REPO,
    from_date: str = "",
    to_date: str = "",
    dry_run: bool = False,
) -> Tuple[int, int]:
    """Retitle existing app-payload releases. Returns ``(updated, skipped)``."""
    gh = _app_payload("_gh_available")()
    if not gh or not _app_payload("_gh_authed")(gh):
        raise RuntimeError(
            "[app_payload] gh CLI / GitHub auth required for retitle "
            "(set GH_TOKEN or gh auth login)"
        )
    tags = _app_payload("_list_payload_release_tags")(gh, repo)
    updated = 0
    skipped = 0
    print(
        f"[app_payload] retitle starting repo={repo} tags={len(tags)} "
        f"from={from_date or '*'} to={to_date or '*'} dry_run={dry_run}"
    )
    for tag in tags:
        run_date = _release_run_date_for_retitle(repo, tag)
        if not run_date:
            print(f"[app_payload] retitle skip tag={tag} reason=no_run_date")
            skipped += 1
            continue
        if from_date and run_date < from_date:
            continue
        if to_date and run_date > to_date:
            continue
        want = release_display_title(tag, run_date)
        current = _release_current_title(gh, repo, tag)
        if current == want:
            print(f"[app_payload] retitle skip tag={tag} reason=already_current")
            skipped += 1
            continue
        if dry_run:
            print(f"[app_payload] retitle dry-run tag={tag} {current!r} -> {want!r}")
            updated += 1
            continue
        if _app_payload("_update_release_title")(gh, repo, tag, run_date):
            updated += 1
        else:
            skipped += 1
    print(f"[app_payload] retitle finished updated={updated} skipped={skipped}")
    return updated, skipped
