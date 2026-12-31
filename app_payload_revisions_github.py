"""Bounded GitHub release I/O for immutable v1 archives, never pruning assets.

The Pi is the single publication writer. Callers hold the production operation
lock (and the revision coordinator also holds its own crash-recoverable lock).
GitHub release asset replacement has no CAS: check the complete predecessor
immediately before replacement and verify exact public bytes afterwards. A
second publishing host must use the same coordinator/lock, not this low-level
backend directly.
"""
from __future__ import annotations

from app_payload_secure_upload import secure_upload, publication_key, validate_upload_paths, decode_public_bytes
from release_transport import OVERHEAD

import json
import logging
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from ar_local_backup_policy import fsync_directory
from app_payload_revisions_state import (
    MAX_ASSET_BYTES, MAX_DOCUMENT_BYTES, RevisionError, digest,
)
from pi_payload_freshness import fresh_document_url
from app_payload_publication_assets import complete_assets, asset_url, has_evidence


def write_once(path: Path, raw: bytes) -> None:
    """Atomic immutable creation, safe to retry after an interrupted staging write."""
    if path.exists():
        if path.read_bytes() != raw:
            raise RevisionError(f"immutable local bytes differ: {path.name}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.urandom(8).hex()}.partial")
    try:
        with temporary.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        # All writers hold the coordinator lock; no replacing a pre-existing file.
        if path.exists():
            raise RevisionError("immutable staging destination appeared concurrently")
        temporary.rename(path)
        fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


class _GitHubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        parsed = urllib.parse.urlsplit(newurl)
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or not ((parsed.hostname or "") == "github.com"
                        or (parsed.hostname or "").endswith(".githubusercontent.com"))):
            raise RevisionError("public asset redirect left GitHub HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class GitHubRevisionStore:
    def __init__(self, repo: str, gh: str | None = None) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise RevisionError("invalid GitHub repository")
        self.repo = repo
        self.gh = gh or shutil.which("gh")
        if not self.gh:
            raise RevisionError("GitHub CLI is required for revision publication")

    def url(self, tag: str, name: str) -> str:
        return f"https://github.com/{self.repo}/releases/download/{tag}/{name}"

    def _run(self, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        from pi_code_first_publication_hold import require_gh_read_or_publication
        require_gh_read_or_publication(args)
        # nosemgrep: dangerous-subprocess-use-audit - fixed argv, no shell.
        command = [self.gh, *args]
        if args[:2] == ["release", "upload"]:
            result = secure_upload(command, runner=subprocess.run, shell=False,
                                   capture_output=True, text=True, timeout=300)
        else:
            result = subprocess.run(command, shell=False, capture_output=True, text=True, timeout=300)
        if check and result.returncode:
            # CLI diagnostics may contain account-specific information; keep bounded.
            raise RevisionError(f"GitHub {args[0]} failed (exit={result.returncode})")
        return result

    def read(self, tag: str, name: str, limit: int = MAX_DOCUMENT_BYTES,
             *, require_encrypted: bool = False) -> bytes | None:
        return self.read_url(self.url(tag, name), limit, require_encrypted=require_encrypted)

    def read_url(self, url: str, limit: int = MAX_ASSET_BYTES,
                 *, require_encrypted: bool = False) -> bytes | None:
        raw = self.read_wire_url(url, limit)
        return None if raw is None else decode_public_bytes(raw, limit, require_encrypted=require_encrypted)

    def read_wire_url(self, url: str, limit: int = MAX_ASSET_BYTES) -> bytes | None:
        """Bounded exact transport bytes, also used by keyless operational checks."""
        parsed = urllib.parse.urlsplit(url)
        expected = f"/{self.repo}/releases/download/"
        if (parsed.scheme != "https" or parsed.netloc != "github.com"
                or not parsed.path.startswith(expected) or parsed.query or parsed.fragment
                or limit <= 0 or limit > MAX_ASSET_BYTES):
            raise RevisionError("invalid public revision asset URL or byte budget")
        # GitHub caches release-asset redirects, including a replaced index and
        # the initial 404 of an in-progress archive. Exact readback must bypass it.
        request = urllib.request.Request(fresh_document_url(url), headers={
            "Accept-Encoding": "identity", "Cache-Control": "no-cache",
        })
        try:
            opener = urllib.request.build_opener(_GitHubRedirect())
            with opener.open(request, timeout=60) as response:
                declared = response.headers.get("Content-Length")
                if declared is not None and int(declared) > limit + OVERHEAD:
                    raise RevisionError("public response exceeds byte budget")
                raw = response.read(limit + OVERHEAD + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise RevisionError(f"public download failed with HTTP {exc.code}") from exc
        if len(raw) > limit + OVERHEAD:
            raise RevisionError("public response exceeds byte budget")
        return raw

    def tags(self) -> list[str]:
        result = self._run(["api", "--paginate", f"repos/{self.repo}/releases?per_page=100",
                            "--jq", ".[].tag_name"])
        return result.stdout.splitlines()

    def ensure_release(self, tag: str) -> None:
        publication_key()
        result = self._run(["api", f"repos/{self.repo}/releases/tags/{tag}"], check=False)
        if result.returncode == 0:
            return
        if "HTTP 404" not in result.stderr:
            raise RevisionError("cannot distinguish missing release from GitHub failure")
        self._run(["release", "create", tag, "--repo", self.repo,
                   "--title", tag, "--notes", "Preserved mobile payload revision and audit evidence.",
                   "--latest=false"])

    def archive(self, tag: str, paths: list[Path]) -> None:
        validate_upload_paths(paths)
        publication_key()
        self.ensure_release(tag)
        for path in paths:
            local = path.read_bytes()
            remote = self.read(tag, path.name, max(len(local), 1), require_encrypted=True)
            if remote is not None:
                if remote != local:
                    raise RevisionError(f"immutable release collision: {tag}/{path.name}")
                continue
            try:
                self._run(["release", "upload", tag, str(path), "--repo", self.repo])
            except (RevisionError, subprocess.SubprocessError):
                # A timed-out upload may have completed. Never clobber immutable
                # bytes; accept only independently downloaded byte equality.
                if self._read_uploaded_archive(tag, path.name, len(local)) == local:
                    continue
                raise
            verified = self._read_uploaded_archive(tag, path.name, len(local))
            if verified != local:
                raise RevisionError(f"public archive verification failed: {tag}/{path.name}")

    def _read_uploaded_archive(self, tag: str, name: str, size: int) -> bytes | None:
        # A successful upload can precede public download visibility. Retry only
        # missing (HTTP 404) bytes, with fresh uncached URLs on every read. A
        # collision, corrupt response or transport error must fail immediately.
        missing = 0
        try:
            for delay in (0, 1, 2, 4):
                if delay:
                    time.sleep(delay)
                observed = self.read(tag, name, max(size, 1), require_encrypted=True)
                if observed is not None:
                    return observed
                missing += 1
            return None
        finally:
            if missing:
                # One bounded diagnostic, including unsuccessful readbacks;
                # payload bytes, credentials and provider responses stay private.
                try:
                    logging.getLogger(__name__).warning(
                        "archive_visibility_missing_responses=%d", missing)
                except Exception:
                    pass  # A diagnostic sink cannot replace the readback result.

    def replace_index(self, tag: str, path: Path, expected: bytes | None) -> None:
        if expected is None:
            self.ensure_release(tag)
        current = self.read(tag, "dates-index.json")
        if current != expected:
            raise RevisionError("stale publisher: dates-index predecessor changed")
        try:
            self._run(["release", "upload", tag, str(path), "--repo", self.repo, "--clobber"])
        except (RevisionError, subprocess.SubprocessError):
            # An uncertain successful upload is success only after exact readback.
            observed = self.read(tag, "dates-index.json", require_encrypted=True)
            if observed == path.read_bytes():
                return
            if observed is None and expected is not None:
                recovery = path.parent / "restore" / "dates-index.json"
                write_once(recovery, expected)
                self._run(["release", "upload", tag, str(recovery), "--repo", self.repo])
            raise
        if self.read(tag, "dates-index.json", require_encrypted=True) != path.read_bytes():
            raise RevisionError("selected revision index failed public byte verification")

    def restore_missing_index(self, tag: str, path: Path) -> None:
        """Restore an interrupted replacement without overwriting another writer."""
        expected = path.read_bytes()
        observed = self.read(tag, "dates-index.json", require_encrypted=True)
        if observed == expected:
            return
        if observed is not None:
            raise RevisionError("index appeared before interrupted-promotion recovery")
        try:
            self._run(["release", "upload", tag, str(path), "--repo", self.repo])
        except (RevisionError, subprocess.SubprocessError):
            if self.read(tag, "dates-index.json", require_encrypted=True) == expected:
                return
            raise
        if self.read(tag, "dates-index.json", require_encrypted=True) != expected:
            raise RevisionError("restored revision index failed public byte verification")


def download_manifest_assets(
    store: Any, manifest: dict[str, Any], destination: Path, *, require_encrypted: bool = False,
) -> None:
    inventory = complete_assets(manifest, store=store)
    for key, entry in inventory:
        from app_payload_common import DEFAULT_REPO
        url = asset_url(manifest, key, entry, repo=getattr(store, 'repo', DEFAULT_REPO), inventory=inventory)
        kwargs = {'require_encrypted': True} if require_encrypted or has_evidence(manifest) else {}
        raw = store.read_url(url, entry["bytes"], **kwargs)
        if raw is None or len(raw) != entry["bytes"] or digest(raw) != entry["sha256"]:
            raise RevisionError(f"source asset fails hash verification: {entry['name']}")
        write_once(destination / entry["name"], raw)
