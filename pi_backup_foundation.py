#!/usr/bin/env python3
"""Create, restore-test, and gate AR-local off-device preservation snapshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import shlex
import sqlite3
import stat
import sys
import time
import uuid
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from jsonschema import Draft202012Validator, FormatChecker

from ar_local_backup_policy import (
    BackupPolicy,
    COMMIT_RE,
    SHA256_RE,
    atomic_create_json,
    atomic_replace_json,
    canonical_json_bytes,
    fsync_directory,
    mount_preflight,
    record_is_fresh,
    sha256_file,
    utc_now,
    validate_plan_identity,
)
from ar_local_boot_proof import archive_boot_evidence, validate_boot_proof
from ar_local_backup_scope import (
    build_data_scope,
    copy_regular_tree as _copy_regular_tree,
    copy_scoped_data,
    metadata_only_records,
    retention_capacity_plan,
    scoped_tree_metadata,
)
from ar_local_checkout import git_command, git_state, install_candidate, rollback_candidate
from ar_local_deployment_chain import reconcile_deployment_chain
from ar_local_operation_lock import production_lock, recovery_lock_path
from ar_local_restore_verification import (
    _daily_export_reconciliation,
    _pointer_matches_marker,
    validate_restore_acceptance,
    verify_restored_manifest_files,
    verify_restored_state,
)
from ar_local_restore_io import (
    checkpoint, copy_file as restore_copy_file, copy_tree as restore_copy_tree,
    hash_file as restore_hash_file, read_bytes as restore_read_bytes,
    regular_identity, walk as restore_walk,
)
from ar_local_rollback_record import record_rollback_acceptance
from cdr_sqlite_budget import RESTORE_BUDGET_SECONDS, audit_budget, check_deadline, sqlite_budget
DEFAULT_CONFIG = Path("/etc/ar-local/backup.env")
DEFAULT_BOOT_PROOF = Path("/etc/ar-local/backup-boot-proof.json")
SNAPSHOT_SCHEMA_PATH = Path(__file__).resolve().parent / "contracts/pi-preservation-snapshot-v1.schema.json"
SECRET_PATHS = (
    Path("/etc/ar-local/app-payload.env"),
    Path("/etc/ar-local/notify.env"),
    Path("/etc/ar-local/payload.key"),
    Path("/etc/ar-local/payload-keys"),
    Path("/var/lib/ar-local-drive-backup/credentials/restic.password"),
    Path("/var/lib/ar-local-drive-backup/credentials/rclone.conf"),
)
SYSTEM_CONFIGURATION_PATHS = (
    Path("/etc/fstab"),
    Path("/etc/nginx/sites-available/ar-local-status"),
    Path("/etc/nginx/sites-available/ar-local-dashboard"),
    Path("/etc/nginx/conf.d/ar-local-netdata-map.conf"),
)
REQUIRED_MACRO_TABLES = {"series_observations", "ingest_runs"}
MACRO_COUNT_QUERIES = {
    "series_observations": "SELECT COUNT(*) FROM series_observations",
    "ingest_runs": "SELECT COUNT(*) FROM ingest_runs",
}


def _json(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"expected JSON object: {path}")
    return payload


def _remove_tree(path: Path) -> None:
    def clear_readonly(function, failing_path, _error) -> None:
        os.chmod(failing_path, stat.S_IWRITE)
        function(failing_path)

    shutil.rmtree(path, onerror=clear_readonly)


def _fsync_tree(root: Path) -> None:
    """Flush copied payload bytes and directory entries before publication."""

    if os.name == "nt":
        return
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
    directories = [path for path in root.rglob("*") if path.is_dir()]
    for directory in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        fsync_directory(directory)
    fsync_directory(root)


def verify_plan_document(policy: BackupPolicy, repo: Path) -> dict[str, object]:
    path = repo / "docs/PI_INGEST_PAYLOAD_RECOVERY_RUNBOOK.md"
    findings: list[str] = []
    try:
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != policy.plan_raw_sha256:
            findings.append("plan_raw_sha256_mismatch")
        text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        if text.count(policy.plan_sha256) != 2:
            findings.append("plan_controlled_digest_occurrence_mismatch")
        canonical = text.replace(policy.plan_sha256, "PLAN_SHA256_PENDING").encode("utf-8")
        if hashlib.sha256(canonical).hexdigest() != policy.plan_sha256:
            findings.append("plan_controlled_sha256_mismatch")
        commit = git_command(("git", "log", "-1", "--format=%H", "--", path.relative_to(repo).as_posix()), repo)
        if commit != policy.plan_git_commit:
            findings.append("plan_git_commit_mismatch")
    except (OSError, UnicodeError, RuntimeError, ValueError) as exc:
        findings.append(f"plan_verification_error:{type(exc).__name__}")
    return {"ok": not findings, "findings": findings, "path": str(path)}


def _sqlite_backup(source: Path, destination: Path) -> dict[str, object]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_uri = f"file:{source.as_posix()}?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True, timeout=30)) as src, closing(
        sqlite3.connect(destination, timeout=30)
    ) as dst:
        source_quick = src.execute("PRAGMA quick_check").fetchone()[0]
        source_tables = {row[0] for row in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = sorted(REQUIRED_MACRO_TABLES - source_tables)
        if source_quick != "ok" or missing:
            raise ValueError(f"macro source validation failed: quick_check={source_quick}, missing={missing}")
        source_counts = {
            name: src.execute(MACRO_COUNT_QUERIES[name]).fetchone()[0]
            for name in sorted(REQUIRED_MACRO_TABLES)
        }
        src.backup(dst)
        quick_check = dst.execute("PRAGMA quick_check").fetchone()[0]
        user_version = dst.execute("PRAGMA user_version").fetchone()[0]
        page_count = dst.execute("PRAGMA page_count").fetchone()[0]
        target_counts = {
            name: dst.execute(MACRO_COUNT_QUERIES[name]).fetchone()[0]
            for name in sorted(REQUIRED_MACRO_TABLES)
        }
    if quick_check != "ok":
        raise ValueError(f"SQLite backup failed quick_check: {source}")
    if source_counts != target_counts:
        raise ValueError("macro backup row counts changed")
    return {"source": str(source), "path": str(destination), "source_quick_check": source_quick, "quick_check": quick_check, "user_version": user_version, "page_count": page_count, "table_counts": target_counts}


def _manifest_entries(root: Path) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path != root / "manifest.json":
            entries.append({"path": path.relative_to(root).as_posix(), "size": path.stat().st_size, "sha256": sha256_file(path)})
    return entries


def _category_summary(entries: list[dict[str, object]]) -> dict[str, dict[str, int]]:
    categories: dict[str, dict[str, int]] = {}
    for entry in entries:
        path = str(entry["path"])
        if path.startswith("data/runs/"):
            if "raw-attempt" in path or "/_failed_attempts/" in path:
                category = "raw_attempt_evidence"
            elif path.endswith("/local-cdr.sqlite"):
                category = "daily_sqlite"
            else:
                category = "run_exports_and_state"
        elif path.startswith("data/state/export-contracts-v2/"):
            category = "export_contracts"
        elif path.startswith("data/state/ledger-v2/"):
            category = "ledger"
        elif path.startswith("data/state/observation-pointers-v2/"):
            category = "observation_pointers"
        elif "app-payload" in path:
            category = "publication_state"
        else:
            category = path.split("/", 1)[0]
        summary = categories.setdefault(category, {"files": 0, "bytes": 0})
        summary["files"] += 1
        summary["bytes"] += int(entry["size"])
    return categories


def preflight(policy: BackupPolicy, repo: Path, site_repo: Path, data_root: Path, *, probe: bool = True) -> dict[str, object]:
    report = mount_preflight(policy, (repo, site_repo, data_root), perform_probe=probe)
    plan = verify_plan_document(policy, repo)
    report["findings"].extend(plan["findings"])
    report["ok"] = not report["findings"]
    report["plan_document"] = plan
    report.update({"created_at": utc_now(), **policy.plan_identity(), "repo": str(repo), "site_repo": str(site_repo), "data_root": str(data_root)})
    return report


def create_snapshot(
    policy: BackupPolicy,
    repo: Path,
    site_repo: Path,
    data_root: Path,
    macro_db: Path,
    operator: str,
    exact_commands: list[str] | None = None,
    *,
    config_path: Path = DEFAULT_CONFIG,
) -> dict[str, object]:
    check = preflight(policy, repo, site_repo, data_root)
    if not check["ok"]:
        raise RuntimeError(f"backup preflight failed: {check['findings']}")
    created_at = utc_now()
    snapshot_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:12]
    staging = policy.backup_dir / f".partial-{snapshot_id}"
    final = policy.backup_dir / "snapshots" / snapshot_id
    staging.mkdir(parents=True, mode=0o700)
    lock = data_root / "state" / "daily-ingest.lock"
    try:
        with production_lock(lock, "backup"):
            repos = {"ar_local": git_state(repo), "site": git_state(site_repo)}
            if not all(state["clean"] for state in repos.values()):
                raise RuntimeError("production checkout is dirty")
            snapshots_root = policy.backup_dir / "snapshots"
            if snapshots_root.is_symlink() or (
                snapshots_root.exists() and not snapshots_root.is_dir()
            ):
                raise RuntimeError("snapshot root is not a real directory")
            snapshot_children = list(snapshots_root.iterdir()) if snapshots_root.is_dir() else []
            if any(path.is_symlink() or not path.is_dir() for path in snapshot_children):
                raise RuntimeError("snapshot root contains an invalid entry")
            retained_snapshots = (
                snapshot_children if snapshots_root.is_dir() else []
            )
            if len(retained_snapshots) >= policy.retention_count:
                raise RuntimeError(
                    "snapshot retention ceiling reached; archive/removal requires a separately authorized decision"
                )
            macro = macro_db.resolve()
            if not macro.is_file():
                raise ValueError(f"macro database is missing: {macro}")
            data_scope = build_data_scope(data_root)
            macro_exclusions = {macro, Path(str(macro) + "-wal"), Path(str(macro) + "-shm")}
            exclusions = macro_exclusions | {lock.resolve(), recovery_lock_path(lock).resolve()}
            before = scoped_tree_metadata(data_scope, exclusions)
            initial_payload_bytes = sum(size for size, _mtime in before.values()) + macro.stat().st_size
            remaining_slots = policy.retention_count - len(retained_snapshots)
            initial_required_free = max(
                policy.min_free_bytes,
                initial_payload_bytes * remaining_slots + 1024**3,
            )
            available_free = shutil.disk_usage(policy.backup_dir).free
            if available_free < initial_required_free:
                raise RuntimeError(f"backup target lacks retention reserve: required={initial_required_free}")
            copy_scoped_data(data_scope, staging / "data", exclude=exclusions)
            after_scope = build_data_scope(data_root)
            if after_scope.manifest() != data_scope.manifest() or scoped_tree_metadata(after_scope, exclusions) != before:
                raise RuntimeError("production data changed during snapshot")
            macro_report = _sqlite_backup(macro, staging / "macro/local-macro.sqlite")
            system_root = staging / "system"
            system_configuration: list[dict[str, object]] = []
            for source in (*SYSTEM_CONFIGURATION_PATHS, config_path):
                if source.is_symlink():
                    raise ValueError(f"system configuration is a symlink: {source}")
                if source.is_file():
                    target = system_root / source.relative_to(source.anchor)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
                    info = source.stat()
                    system_configuration.append(
                        {
                            "path": str(source),
                            "snapshot_path": target.relative_to(staging).as_posix(),
                            "uid": info.st_uid,
                            "gid": info.st_gid,
                            "mode": oct(info.st_mode & 0o777),
                            "sha256": sha256_file(target),
                        }
                    )
            unit_root = Path("/etc/systemd/system")
            systemd_enablement: list[dict[str, str]] = []
            if unit_root.is_dir():
                for source in sorted(unit_root.glob("ar-local*")):
                    if source.is_file() and not source.is_symlink():
                        target = system_root / source.relative_to("/")
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, target)
                    elif source.is_dir() and not source.is_symlink():
                        _copy_regular_tree(source, system_root / source.relative_to("/"))
                for wants in sorted(unit_root.glob("*.wants")):
                    for link in sorted(wants.glob("ar-local*")):
                        if link.is_symlink():
                            systemd_enablement.append(
                                {"path": str(link), "target": os.readlink(link)}
                            )
            bundles = staging / "code"
            bundles.mkdir()
            for name, source in (("AR-local", repo), ("australianrates", site_repo)):
                git_command(("git", "bundle", "create", str((bundles / f"{name}.bundle").resolve()), "HEAD"), source)
            entries = _manifest_entries(staging)
            capacity_plan = retention_capacity_plan(
                entries, remaining_slots, available_free, shutil.disk_usage(policy.backup_dir).free, policy.min_free_bytes
            )
            capacity_plan["retained_snapshots"] = len(retained_snapshots)
            if not capacity_plan.pop("ok"):
                raise RuntimeError(f"backup target lacks complete-snapshot retention reserve: required={capacity_plan['required_free_bytes']}")
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    manifest: dict[str, object] = {
        "schema_version": 1,
        "snapshot_id": snapshot_id,
        "created_at": created_at,
        "operator": operator,
        "started_at": created_at,
        "completed_at": utc_now(),
        "exact_commands": exact_commands or [],
        "deviations": [],
        "deviation_authorization": None,
        **policy.plan_identity(),
        "candidate_code_sha": repos["ar_local"]["commit"],
        "repositories": repos,
        "source_paths": {"data": str(data_root), "repo": str(repo), "site_repo": str(site_repo), "macro_db": str(macro_db.resolve())},
        "secret_locations": metadata_only_records((*SECRET_PATHS, *data_scope.secret_locations)),
        "data_scope": data_scope.manifest(),
        "system_configuration": system_configuration,
        "systemd_enablement": systemd_enablement,
        "exclusions": [
            {"path": str(lock), "reason": "transient backup lock"},
            {"path": str(recovery_lock_path(lock)), "reason": "persistent stale-recovery mutex"},
        ],
        "macro_backup": macro_report,
        "source_data_bytes": sum(size for size, _mtime in before.values()),
        "capacity_plan": capacity_plan,
        "category_summary": _category_summary(entries),
        "files": entries,
        "result": "PASS",
    }
    # Validate before publishing: an invalid manifest (e.g. an empty --operator) must not
    # consume a retention slot and only fail at the next restore drill.
    schema_errors = [
        f"{'.'.join(str(part) for part in error.path) or '$'}:{error.message}"
        for error in Draft202012Validator(_json(SNAPSHOT_SCHEMA_PATH), format_checker=FormatChecker()).iter_errors(
            json.loads(canonical_json_bytes(manifest))
        )
    ]
    if schema_errors:
        shutil.rmtree(staging, ignore_errors=True)
        raise ValueError(f"snapshot manifest violates its schema: {schema_errors[:5]}")
    manifest_path = staging / "manifest.json"
    with manifest_path.open("wb") as stream:
        stream.write(canonical_json_bytes(manifest))
        stream.flush()
        os.fsync(stream.fileno())
    _fsync_tree(staging)
    try:
        with production_lock(lock, "backup-publish"):
            publication_mount = mount_preflight(policy, (repo, site_repo, data_root), perform_probe=False)
            if not publication_mount["ok"]:
                raise RuntimeError(f"backup mount changed before publication: {publication_mount['findings']}")
            final.parent.mkdir(parents=True, exist_ok=True)
            current = list(final.parent.iterdir())
            if final.parent.is_symlink() or any(path.is_symlink() or not path.is_dir() for path in current):
                raise RuntimeError("snapshot root changed before publication")
            if len(current) >= policy.retention_count:
                raise RuntimeError("snapshot retention ceiling reached before publication")
            staging.replace(final)
            fsync_directory(final.parent)
            for evidence_root in (policy.backup_dir / "manifests", policy.backup_dir / "receipts"):
                evidence_root.mkdir(parents=True, exist_ok=True)
                if evidence_root.is_symlink() or not evidence_root.resolve().is_relative_to(policy.backup_dir.resolve()):
                    raise RuntimeError("backup evidence directory escapes backup storage")
            manifest_archive = policy.backup_dir / "manifests" / f"{snapshot_id}.json"
            atomic_create_json(manifest_archive, manifest)
            receipt = {**policy.plan_identity(), "schema_version": 1, "snapshot_id": snapshot_id, "created_at": created_at, "started_at": created_at, "completed_at": utc_now(), "operator": operator, "candidate_code_sha": repos["ar_local"]["commit"], "exact_commands": exact_commands or [], "evidence": [{"path": str(manifest_archive), "sha256": sha256_file(manifest_archive)}], "deviations": [], "deviation_authorization": None, "manifest_sha256": sha256_file(final / "manifest.json"), "result": "PASS"}
            atomic_create_json(policy.backup_dir / "receipts" / f"{snapshot_id}.backup.json", receipt)
            if not mount_preflight(policy, (repo, site_repo, data_root), perform_probe=False)["ok"]:
                raise RuntimeError("backup mount changed while publishing acceptance evidence")
            atomic_replace_json(policy.backup_dir / "latest-backup.json", receipt)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return receipt


def verify_snapshot(snapshot: Path, *, evidence: dict | None = None) -> dict[str, object]:
    findings: list[str] = []
    if snapshot.is_symlink() or not snapshot.is_dir():
        return {"ok": False, "findings": ["invalid_snapshot_root"], "manifest": {}}
    manifest_path = snapshot / "manifest.json"
    if manifest_path.is_symlink():
        return {"ok": False, "findings": ["invalid_manifest_symlink"], "manifest": {}}
    try:
        body = restore_read_bytes(manifest_path)
        manifest = json.loads(body.decode('utf-8'))
        if not isinstance(manifest, dict):
            raise ValueError('snapshot manifest must be a JSON object')
        manifest_sha = hashlib.sha256(body).hexdigest()
        if evidence is not None:
            evidence.update(manifest=manifest, manifest_sha256=manifest_sha)
        checkpoint()
    except TimeoutError:
        raise
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {"ok": False, "findings": [f"invalid_manifest:{exc}"], "manifest": {}}
    try:
        checkpoint()
        schema = _json(SNAPSHOT_SCHEMA_PATH)
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        for error in sorted(validator.iter_errors(manifest), key=lambda item: list(item.path)):
            checkpoint()
            location = ".".join(str(part) for part in error.path) or "$"
            findings.append(f"manifest_schema_invalid:{location}:{error.message}")
    except TimeoutError:
        raise
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        findings.append(f"manifest_schema_unavailable:{exc}")
    entries = manifest.get("files")
    if not isinstance(entries, list):
        return {"ok": False, "findings": ["invalid_manifest_files"], "manifest": manifest}
    expected_paths: set[str] = set()
    source_identities = {}
    root = snapshot.resolve()
    for index, entry in enumerate(entries):
        checkpoint()
        if not isinstance(entry, Mapping):
            findings.append(f"invalid_entry:{index}")
            continue
        relative_text = entry.get("path")
        relative = Path(str(relative_text or ""))
        size = entry.get("size")
        digest = str(entry.get("sha256") or "")
        if (
            not relative_text
            or relative.is_absolute()
            or ".." in relative.parts
            or not isinstance(size, int)
            or size < 0
            or not SHA256_RE.fullmatch(digest)
            or relative.as_posix() in expected_paths
        ):
            findings.append(f"invalid_entry:{index}")
            continue
        path = root / relative
        if not path.resolve().is_relative_to(root):
            findings.append(f"path_escape:{relative.as_posix()}")
            continue
        expected_paths.add(relative.as_posix())
        if not path.is_file() or path.is_symlink():
            findings.append(f"missing:{relative.as_posix()}")
        else:
            before = regular_identity(path)
            if before[3] != size or restore_hash_file(path, expected=before) != digest:
                findings.append(f"changed:{relative.as_posix()}")
            source_identities[relative.as_posix()] = before
    snapshot_paths = list(restore_walk(snapshot))
    for path in snapshot_paths:
        checkpoint()
        if path.is_symlink():
            findings.append(f"symlink:{path.relative_to(snapshot).as_posix()}")
        elif not path.is_dir() and not path.is_file():
            findings.append(f"special:{path.relative_to(snapshot).as_posix()}")
    actual_paths = {
        path.relative_to(snapshot).as_posix()
        for path in snapshot_paths
        if path.is_file()
        and not path.is_symlink()
        and path.relative_to(snapshot).as_posix() != "manifest.json"
    }
    for extra in sorted(actual_paths - expected_paths):
        findings.append(f"unmanifested:{extra}")
    checkpoint()
    return {"ok": not findings, "findings": findings, "manifest": manifest,
            "manifest_sha256": manifest_sha, "source_identities": source_identities}


def _verify_restored_state(data_root: Path) -> dict[str, object]:
    return verify_restored_state(data_root)


def _verify_restored_manifest_files(
    manifest: Mapping[str, object], destination: Path
) -> dict[str, object]:
    return verify_restored_manifest_files(manifest, destination)


def _create_restore_directory(scratch_root: Path, destination_name: str) -> Path:
    """Create the destination relative to validated, no-follow directory handles."""
    owner = os.geteuid()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(scratch_root.anchor, flags)
    try:
        for part in scratch_root.parts[1:]:
            checkpoint()
            parent = os.fstat(directory)
            if parent.st_uid not in {0, owner}:
                raise ValueError("scratch restore parent is not trusted")
            # Sticky parents (such as /tmp) protect entries owned by this account or root.
            if parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX:
                raise ValueError("scratch restore parent is writable by another account")
            try:
                child = os.open(part, flags, dir_fd=directory)
            except FileNotFoundError:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=directory)
                except FileExistsError:
                    pass  # A concurrent creator won. Open and validate its directory.
                child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        info = os.fstat(directory)
        if info.st_uid != owner or info.st_mode & 0o077:
            raise ValueError("scratch restore root must be owned by and private to this account")
        os.mkdir(destination_name, mode=0o700, dir_fd=directory)
        return scratch_root / destination_name
    finally:
        os.close(directory)


def _prepare_restore_destination(policy, scratch_root, snapshot_id, custody):
    checkpoint()
    configured = scratch_root.expanduser()
    if not configured.is_absolute():
        raise ValueError("scratch restore root must be absolute")
    scratch_root = configured.resolve(strict=False)
    if configured != scratch_root or configured.is_symlink():
        raise ValueError("scratch restore root must be a canonical non-symlink path")
    for forbidden in (policy.mountpoint.resolve(), policy.backup_dir.resolve()):
        checkpoint()
        if scratch_root == forbidden or forbidden in scratch_root.parents or scratch_root in forbidden.parents:
            raise ValueError("scratch restore must be outside backup storage")
    destination_name = f"restore-{snapshot_id}-{uuid.uuid4().hex[:8]}"
    if os.name == "nt":
        from pi_backup_restore_windows import create_restore_directory
        return create_restore_directory(scratch_root, destination_name, custody)
    return _create_restore_directory(scratch_root, destination_name)


def _restore_payload(verified, snapshot, destination, deadline):
    snapshot_bytes = sum(int(item.get("size") or 0) for item in verified["manifest"]["files"])
    if shutil.disk_usage(destination.parent).free < snapshot_bytes + 1024**3:
        raise ValueError("scratch storage lacks restore headroom")
    restore_copy_tree(snapshot / "data", destination / "data", expected=verified['source_identities'])
    result = _verify_restored_state(destination / "data")
    macro_source = snapshot / "macro/local-macro.sqlite"
    macro_target = destination / "macro/local-macro.sqlite"
    macro_target.parent.mkdir(parents=True)
    restore_copy_file(macro_source, macro_target,
        expected=verified['source_identities']['macro/local-macro.sqlite'])
    restored_files = _verify_restored_manifest_files(verified["manifest"], destination)
    result["restored_files"] = restored_files
    checkpoint()
    if not restored_files["ok"]:
        result["ok"] = False
        result["findings"].extend(restored_files["findings"])
    with audit_budget(deadline), closing(
        sqlite3.connect(f"file:{macro_target.as_posix()}?mode=ro", uri=True)
    ) as connection, sqlite_budget(connection):
        macro_quick = connection.execute("PRAGMA quick_check").fetchone()[0]
        macro_tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        macro_counts = {
            name: connection.execute(MACRO_COUNT_QUERIES[name]).fetchone()[0]
            for name in sorted(REQUIRED_MACRO_TABLES & macro_tables)
        }
    result["macro"] = {"quick_check": macro_quick, "tables": sorted(macro_tables), "counts": macro_counts}
    missing_macro = sorted(REQUIRED_MACRO_TABLES - macro_tables)
    expected_macro_counts = verified["manifest"].get("macro_backup", {}).get("table_counts")
    if macro_quick != "ok" or missing_macro or macro_counts != expected_macro_counts:
        result["ok"] = False
        result["findings"].append(f"macro_validation_failed:{','.join(missing_macro)}")
    checkpoint()
    return result


def restore_drill(
    policy: BackupPolicy,
    snapshot_id: str,
    scratch_root: Path,
    operator: str,
    exact_commands: list[str] | None = None,
) -> dict[str, object]:
    if (not isinstance(snapshot_id, str) or snapshot_id in {'', '.', '..'}
            or any(char in snapshot_id for char in '/\\:\x00')
            or Path(snapshot_id).is_absolute() or Path(snapshot_id).drive
            or Path(snapshot_id).name != snapshot_id
            or snapshot_id.endswith((' ', '.'))
            or snapshot_id.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL',
                *(f'COM{n}' for n in range(1, 10)), *(f'LPT{n}' for n in range(1, 10))}):
        raise ValueError('snapshot id must be one unambiguous path component')
    if not exact_commands or any(
        not isinstance(command, str) or not command.strip()
        for command in exact_commands
    ):
        raise ValueError("restore drill requires at least one exact command")
    started_at = utc_now()
    deadline = time.monotonic() + RESTORE_BUDGET_SECONDS
    snapshot = policy.backup_dir / "snapshots" / snapshot_id
    verified: dict = {"manifest": {}}
    destination = None
    custody = ExitStack()
    failure: Exception | None = None
    result: dict[str, object] = {"ok": False, "findings": []}
    try:
        with audit_budget(deadline):
            verified.update(verify_snapshot(snapshot, evidence=verified))
            if not verified["ok"]:
                raise ValueError(f"snapshot verification failed: {verified['findings']}")
            destination = _prepare_restore_destination(policy, scratch_root, snapshot_id, custody)
            result = _restore_payload(verified, snapshot, destination, deadline)
    except Exception as exc:
        failure = exc
        result = {"ok": False, "findings": [f"restore_exception:{type(exc).__name__}"]}
    finally:
        try:
            if destination is not None:
                _remove_tree(destination)
        except OSError as exc:
            result["ok"] = False
            result["findings"].append(f"scratch_cleanup_failed:{type(exc).__name__}")
        finally:
            custody.close()
    receipt = {**policy.plan_identity(), "schema_version": 1, "restore_acceptance_version": 1, "snapshot_id": snapshot_id, "created_at": utc_now(), "started_at": started_at, "completed_at": utc_now(), "operator": operator, "candidate_code_sha": verified["manifest"].get("candidate_code_sha"), "manifest_sha256": verified.get('manifest_sha256'), "scratch_path": str(destination) if destination else None, "scratch_retained": destination is not None and destination.exists(), "exact_commands": exact_commands, "deviations": [], "deviation_authorization": None, "checks": result, "result": "PASS" if result["ok"] else "FAIL"}
    receipt_name = f"{snapshot_id}.restore.{uuid.uuid4().hex}.json"
    receipt_path = policy.backup_dir / "receipts" / receipt_name
    atomic_create_json(receipt_path, receipt)
    if result["ok"]:
        atomic_replace_json(policy.backup_dir / "latest-restore.json", {**receipt, "receipt_path": receipt_path.relative_to(policy.backup_dir).as_posix()})
    if failure is not None:
        raise RuntimeError(f"restore drill failed; receipt={receipt_path}") from failure
    return receipt


def gate(
    policy: BackupPolicy,
    repo: Path,
    site_repo: Path,
    data_root: Path,
    protected_code_sha: str,
    candidate_sha: str,
    boot_proof: Path,
    operator: str = "unknown",
    exact_commands: list[str] | None = None,
) -> dict[str, object]:
    now = datetime.now(timezone.utc)
    if not COMMIT_RE.fullmatch(protected_code_sha) or not COMMIT_RE.fullmatch(candidate_sha):
        return {"ok": False, "created_at": utc_now(), **policy.plan_identity(), "protected_code_sha": protected_code_sha, "candidate_code_sha": candidate_sha, "operator": operator, "exact_commands": exact_commands or [], "deviations": [], "deviation_authorization": None, "findings": ["invalid_code_sha"], "result": "BLOCKED"}
    mount = preflight(policy, repo, site_repo, data_root)
    findings = list(mount["findings"])
    evidence_binding: dict[str, object] | None = None
    try:
        backup = _json(policy.backup_dir / "latest-backup.json")
        snapshot_id = str(backup["snapshot_id"])
        backup_receipt_path = policy.backup_dir / "receipts" / f"{snapshot_id}.backup.json"
        receipt = _json(backup_receipt_path)
        restore_pointer = _json(policy.backup_dir / "latest-restore.json")
        restore_path = (policy.backup_dir / str(restore_pointer["receipt_path"])).resolve()
        if not restore_path.is_relative_to((policy.backup_dir / "receipts").resolve()):
            raise ValueError("restore receipt path escapes receipt directory")
        restore = _json(restore_path)
        manifest = policy.backup_dir / "snapshots" / snapshot_id / "manifest.json"
        manifest_archive = policy.backup_dir / "manifests" / f"{snapshot_id}.json"
        if backup != receipt or not validate_plan_identity(receipt, policy):
            findings.append("backup_receipt_mismatch")
        if receipt.get("candidate_code_sha") != protected_code_sha:
            findings.append("current_production_sha_not_backed_up")
        if receipt.get("manifest_sha256") != sha256_file(manifest):
            findings.append("snapshot_manifest_digest_mismatch")
        if receipt.get("manifest_sha256") != sha256_file(manifest_archive):
            findings.append("snapshot_manifest_archive_digest_mismatch")
        snapshot_report = verify_snapshot(manifest.parent)
        if not snapshot_report["ok"]:
            findings.append("snapshot_contents_failed_verification")
        if not record_is_fresh(receipt, policy.max_backup_age_hours, now):
            findings.append("backup_stale_or_future")
        pointer_material = dict(restore_pointer)
        pointer_material.pop("receipt_path", None)
        if restore != pointer_material:
            findings.append("restore_pointer_mismatch")
        if restore.get("snapshot_id") != snapshot_id or restore.get("result") != "PASS" or restore.get("manifest_sha256") != receipt.get("manifest_sha256"):
            findings.append("restore_receipt_mismatch")
        restore_acceptance = validate_restore_acceptance(
            restore, snapshot_report["manifest"], protected_code_sha
        )
        if not restore_acceptance["ok"]:
            findings.extend(restore_acceptance["findings"])
        snapshot_state = _verify_restored_state(manifest.parent / "data")
        restore_checks = restore.get("checks")
        selected_receipt_observation = (
            restore_checks.get("selected_observation")
            if isinstance(restore_checks, Mapping)
            else None
        )
        if not snapshot_state["ok"]:
            findings.append("snapshot_observation_state_invalid")
        elif selected_receipt_observation != snapshot_state.get(
            "selected_observation"
        ):
            findings.append("restore_selected_observation_mismatch")
        if not validate_plan_identity(restore, policy) or not record_is_fresh(restore, policy.max_restore_age_hours, now):
            findings.append("restore_receipt_stale_or_wrong_plan")
        evidence_binding = {
            "snapshot_id": snapshot_id,
            "backup_receipt_path": backup_receipt_path.relative_to(policy.backup_dir).as_posix(),
            "restore_receipt_path": restore_path.relative_to(policy.backup_dir).as_posix(),
            "manifest_archive_path": manifest_archive.relative_to(policy.backup_dir).as_posix(),
            "manifest_sha256": receipt.get("manifest_sha256"),
            "restore_receipt_sha256": sha256_file(restore_path),
        }
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        findings.append("backup_or_restore_receipt_missing_or_invalid")
    try:
        boot = validate_boot_proof(boot_proof, policy, now, candidate_sha)
        findings.extend(boot["findings"])
        if evidence_binding is not None:
            evidence_binding["boot_proof_sha256"] = sha256_file(boot_proof)
    except (OSError, ValueError, json.JSONDecodeError):
        findings.append("boot_proof_missing_or_invalid")
    return {"ok": not findings, "created_at": utc_now(), **policy.plan_identity(), "protected_code_sha": protected_code_sha, "candidate_code_sha": candidate_sha, "operator": operator, "exact_commands": exact_commands or [], "deviations": [], "deviation_authorization": None, "evidence_binding": evidence_binding if not findings else None, "findings": findings, "result": "PASS" if not findings else "BLOCKED"}


def record_deployment_acceptance(
    policy: BackupPolicy,
    repo: Path,
    site_repo: Path,
    data_root: Path,
    protected_code_sha: str,
    candidate_sha: str,
    boot_proof: Path,
    operator: str,
    exact_commands: list[str],
    *,
    dashboard_verified: bool,
    services_verified: bool,
) -> dict[str, object]:
    started_at = utc_now()
    gate_report = gate(
        policy,
        repo,
        site_repo,
        data_root,
        protected_code_sha,
        candidate_sha,
        boot_proof,
        operator,
        exact_commands,
    )
    if not gate_report["ok"]:
        raise ValueError(f"deployment evidence gate failed: {gate_report['findings']}")
    repository = git_state(repo)
    if not repository["clean"] or repository["commit"] != candidate_sha:
        raise ValueError("deployed checkout is not the exact clean candidate")
    if not dashboard_verified or not services_verified:
        raise ValueError("status and service verification must precede acceptance")
    binding = gate_report.get("evidence_binding")
    if not isinstance(binding, Mapping):
        raise ValueError("deployment gate did not return immutable evidence identities")
    backup_root = policy.backup_dir.resolve()
    bound_paths: dict[str, Path] = {}
    for key in ("backup_receipt_path", "restore_receipt_path", "manifest_archive_path"):
        relative = Path(str(binding.get(key) or ""))
        resolved = (backup_root / relative).resolve()
        if relative.is_absolute() or ".." in relative.parts or not resolved.is_relative_to(backup_root):
            raise ValueError(f"bound deployment evidence escapes backup storage: {key}")
        bound_paths[key] = resolved
    snapshot_id = str(binding.get("snapshot_id") or "")
    backup_receipt = bound_paths["backup_receipt_path"]
    restore_receipt = bound_paths["restore_receipt_path"]
    manifest_archive = bound_paths["manifest_archive_path"]
    backup = _json(backup_receipt)
    restore = _json(restore_receipt)
    manifest_payload = _json(manifest_archive)
    restore_acceptance = validate_restore_acceptance(
        restore, manifest_payload, protected_code_sha
    )
    if (
        backup.get("snapshot_id") != snapshot_id
        or restore.get("snapshot_id") != snapshot_id
        or backup.get("result") != "PASS"
        or restore.get("result") != "PASS"
        or not validate_plan_identity(backup, policy)
        or not validate_plan_identity(restore, policy)
        or backup.get("manifest_sha256") != binding.get("manifest_sha256")
        or restore.get("manifest_sha256") != binding.get("manifest_sha256")
        or not restore_acceptance["ok"]
        or sha256_file(restore_receipt) != binding.get("restore_receipt_sha256")
        or sha256_file(manifest_archive) != binding.get("manifest_sha256")
        or sha256_file(boot_proof) != binding.get("boot_proof_sha256")
    ):
        raise ValueError("immutable evidence no longer matches the snapshot accepted by the gate")
    completed_at = utc_now()
    records_root = policy.backup_dir / "deployment-records"
    records_root.mkdir(parents=True, exist_ok=True)
    if records_root.is_symlink() or not records_root.resolve().is_relative_to(backup_root):
        raise ValueError("deployment record root is not confined to backup storage")
    fsync_directory(records_root.parent)
    with production_lock(records_root / ".chain.lock", "deployment-record"):
        head_path = records_root / "head.json"
        sequence, previous_record_sha256 = reconcile_deployment_chain(records_root, policy)
        record_id = f"{sequence:020d}-{uuid.uuid4().hex}-{candidate_sha}"
        deployment_evidence_root = policy.backup_dir / "deployment-evidence"
        deployment_evidence_root.mkdir(parents=True, exist_ok=True)
        if deployment_evidence_root.is_symlink() or not deployment_evidence_root.resolve().is_relative_to(backup_root):
            raise ValueError("deployment evidence root is not confined to backup storage")
        boot_evidence = archive_boot_evidence(
            boot_proof,
            deployment_evidence_root / record_id,
            str(binding["boot_proof_sha256"]),
        )
        evidence_paths = (backup_receipt, restore_receipt, manifest_archive, *boot_evidence)
        evidence = [
            {"path": str(path.resolve()), "sha256": sha256_file(path)} for path in evidence_paths
        ]
        record: dict[str, object] = {
            "schema_version": 1,
            "sequence": sequence,
            **policy.plan_identity(),
            "protected_code_sha": protected_code_sha,
            "candidate_code_sha": candidate_sha,
            "operator": operator,
            "started_at": started_at,
            "completed_at": completed_at,
            "exact_commands": exact_commands,
            "evidence": evidence,
            "previous_record_sha256": previous_record_sha256,
            "checks": {
                "backup_gate": "PASS",
                "clean_candidate_checkout": "PASS",
                "services": "PASS",
                "dashboard": "PASS",
            },
            "deviations": [],
            "deviation_authorization": None,
            "result": "PASS",
        }
        record_path = records_root / f"{record_id}.record.json"
        atomic_create_json(record_path, record)
        record_sha256 = sha256_file(record_path)
        atomic_replace_json(
            head_path,
            {
                "schema_version": 1,
                "sequence": sequence,
                "record_path": record_path.relative_to(records_root).as_posix(),
                "record_sha256": record_sha256,
            },
        )
    return {**record, "record_path": str(record_path), "record_sha256": record_sha256}


def _paths(args: argparse.Namespace) -> tuple[Path, Path, Path]:
    return args.repo.resolve(), args.site_repo.resolve(), args.data_root.resolve()


def main(argv: Sequence[str] | None = None) -> int:
    effective_argv = list(argv) if argv is not None else sys.argv[1:]
    exact_command = shlex.join([sys.executable, str(Path(__file__).resolve()), *effective_argv])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "snapshot", "verify", "restore-drill", "gate", "verify-boot-proof", "install-checkout", "rollback-checkout", "record-deployment", "record-rollback", "drive-backup", "drive-gate", "drive-record-deployment", "drive-record-rollback"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--repo", type=Path, default=Path("/srv/ar-local/AR-local"))
    parser.add_argument("--site-repo", type=Path, default=Path("/srv/ar-local/australianrates"))
    parser.add_argument("--data-root", type=Path, default=Path("/srv/ar-local/data"))
    parser.add_argument("--macro-db", type=Path, default=None)
    parser.add_argument("--snapshot-id")
    parser.add_argument("--scratch-root", type=Path, default=Path("/srv/ar-local/restore-drills"))
    parser.add_argument("--operator", default=os.environ.get("USER", "unknown"))
    parser.add_argument("--candidate-sha")
    parser.add_argument("--protected-code-sha")
    parser.add_argument("--boot-proof", type=Path, default=DEFAULT_BOOT_PROOF)
    parser.add_argument("--parent-command", action="append", default=[])
    parser.add_argument("--dashboard-verified", action="store_true")
    parser.add_argument("--services-verified", action="store_true")
    args = parser.parse_args(argv)
    try:
        repo, site_repo, data_root = _paths(args)
        if args.command.startswith("drive-"):
            # Drive-evidence mode needs no local backup disk and so no backup.env.
            import pi_drive_evidence_gate as drive

            protected, candidate = args.protected_code_sha or "", args.candidate_sha or ""
            try:
                if args.command == "drive-backup":
                    report = drive.create_backup(repo, site_repo, data_root, protected, candidate)
                elif args.command == "drive-gate":
                    report = drive.gate(protected, candidate)
                else:
                    if args.command == "drive-record-deployment" and not (args.dashboard_verified and args.services_verified):
                        raise ValueError("--dashboard-verified and --services-verified are required for drive-record-deployment")
                    kind = "deployment" if args.command == "drive-record-deployment" else "rollback"
                    report = drive.record(kind, protected, candidate, [*args.parent_command, exact_command], repo=repo)
            except drive.Blocked as exc:
                raise RuntimeError(str(exc)) from exc
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report.get("ok", report.get("result") in {"PASS", "ROLLED_BACK"}) else 1
        # Checkout moves use the production lock only; they never read the backup policy.
        policy = None if args.command in {"install-checkout", "rollback-checkout"} else BackupPolicy.from_env_file(args.config)
        if args.command == "preflight":
            report = preflight(policy, repo, site_repo, data_root)
        elif args.command == "snapshot":
            macro_db = (args.macro_db or (repo / "state/local-macro.sqlite")).resolve()
            report = create_snapshot(policy, repo, site_repo, data_root, macro_db, args.operator, [exact_command], config_path=args.config)
        elif args.command == "verify":
            if not args.snapshot_id:
                raise ValueError("--snapshot-id is required")
            report = verify_snapshot(policy.backup_dir / "snapshots" / args.snapshot_id)
        elif args.command == "restore-drill":
            if not args.snapshot_id:
                raise ValueError("--snapshot-id is required")
            report = restore_drill(policy, args.snapshot_id, args.scratch_root, args.operator, [exact_command])
        elif args.command == "verify-boot-proof":
            report = validate_boot_proof(args.boot_proof, policy, datetime.now(timezone.utc))
        elif args.command == "gate":
            if not args.candidate_sha or not args.protected_code_sha:
                raise ValueError("--candidate-sha and --protected-code-sha are required")
            report = gate(policy, repo, site_repo, data_root, args.protected_code_sha, args.candidate_sha, args.boot_proof, args.operator, [exact_command])
        elif args.command == "install-checkout":
            if not args.candidate_sha:
                raise ValueError("--candidate-sha is required")
            report = install_candidate(repo, data_root, args.candidate_sha)
        elif args.command == "rollback-checkout":
            if not args.protected_code_sha:
                raise ValueError("--protected-code-sha is required")
            report = rollback_candidate(repo, data_root, args.protected_code_sha)
        elif args.command == "record-rollback":
            if not args.candidate_sha or not args.protected_code_sha:
                raise ValueError("--candidate-sha and --protected-code-sha are required")
            report = record_rollback_acceptance(policy, repo, site_repo, data_root, args.protected_code_sha, args.candidate_sha, args.operator, [*args.parent_command, exact_command], services_verified=args.services_verified, dashboard_verified=args.dashboard_verified)
        else:
            if not args.candidate_sha or not args.protected_code_sha:
                raise ValueError("--candidate-sha and --protected-code-sha are required")
            report = record_deployment_acceptance(
                policy,
                repo,
                site_repo,
                data_root,
                args.protected_code_sha,
                args.candidate_sha,
                args.boot_proof,
                args.operator,
                [*args.parent_command, exact_command],
                dashboard_verified=args.dashboard_verified,
                services_verified=args.services_verified,
            )
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report.get("ok", report.get("result") in {"PASS", "ROLLED_BACK"}) else 1
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "result": "BLOCKED", "error": str(exc)}), file=sys.stderr)
        lock_busy = args.command in {"install-checkout", "rollback-checkout", "record-rollback"} and str(exc).startswith(
            "production lock"
        )
        return 75 if lock_busy else 1


if __name__ == "__main__":
    raise SystemExit(main())
