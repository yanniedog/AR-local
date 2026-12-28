"""Seal completed source audits from a closed protected run; never promote its result.

The operator supplies the exact original checkout and attests that this operation
is closed. The seal records raw failed/successful run evidence, immutable Git
blobs, runtime identity and a standalone SQLite snapshot. A new protected run
pins the seal's SHA256 and rehashes every observation before using any result.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.metadata
import json
import platform
import re
import stat
import shutil
import sqlite3
import subprocess
import sys
import zlib
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

from cdr_atomic import atomic_write_json
from cdr_quality_sources import AUDIT_VERSION, require_materialized_contract, stat_fingerprint, verify_source
from cdr_quality_sqlite import database_view
from pi_cdr_quality_activate_evidence import canary_test_result, read, relative, sha

SCHEMA = "ar-local-verified-audit-cache-v2"
RESULT_LIMIT = 128 * 1024 * 1024
REQUIRED_RESULT = {"key", "run_date", "fingerprint", "verified_at", "binding", "database",
                   "generation_id", "contract_digest", "observation_state", "accounting", "products",
                   "sqlite_to_export", "status", "duplicate_product_keys", "missing_product_keys",
                   "invalid_rate_rows", "orphan_rate_rows", "malformed_product_details", "missing_taxonomy_rows",
                   "provider_products", "published_rate_digests", "duplicate_exact_rate_rows"}


def git(source: Path, *args: str) -> bytes:
    return subprocess.run(["git", "--no-optional-locks", "-C", str(source), *args],
                          check=True, capture_output=True, timeout=30).stdout


def semantics(source: Path) -> dict:
    """Bind the complete local import closure plus the contract's schema data.

    These modules contain the unchanged full source audit, including rate
    filtering and SQLite recovery. The new cache/activation orchestration is
    deliberately outside the closure and cannot change a cached calculation.
    """
    pending, files = ["cdr_quality_sources.py"], {}
    while pending:
        name = pending.pop()
        if name in files:
            continue
        path = relative(source, name)
        files[name] = sha(path)
        tree = ast.parse(path.read_bytes(), filename=name)
        for node in ast.walk(tree):
            modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                       else [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            for module in modules:
                candidate = module.replace(".", "/") + ".py"
                if (source / candidate).is_file() and candidate not in files:
                    pending.append(candidate)
    for name in ("contracts/export-contract-v2.schema.json", "requirements.txt"):
        files[name] = sha(relative(source, name))
    return dict(sorted(files.items()))


def runtime_identity() -> dict:
    packages = {}
    # Distribution names differ between supported system-Python jsonschema
    # generations. Absence is part of the identity, not a new install demand.
    for name in ("jsonschema", "attrs", "jsonschema-specifications", "referencing", "rpds-py", "pyrsistent"):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = None
    return {"python": platform.python_version(), "implementation": platform.python_implementation(),
            "platform": sys.platform, "sqlite": sqlite3.sqlite_version,
            "packages": packages}


def decode_result(blob: bytes, key: str, day: str, fingerprint: str) -> dict | None:
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(blob, RESULT_LIMIT)
        if not decoder.eof or decoder.unused_data:
            return None
        result = json.loads(raw)
        if (not isinstance(result, dict) or not REQUIRED_RESULT <= result.keys()
                or result["key"] != key or result["run_date"] != day or result["fingerprint"] != fingerprint
                or date.fromisoformat(day).isoformat() != day
                or datetime.fromisoformat(result["verified_at"]).tzinfo is None
                or result["database"].get("integrity") != "PASS"
                or not re.fullmatch(r"[0-9a-f]{64}", result["binding"].get("artifact_set_sha256", ""))):
            return None
        return result
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, zlib.error):
        return None


def file_record(path: Path) -> dict:
    return {"sha256": sha(path), "bytes": path.stat().st_size}


def worker_options(command: list[str], *, local_only=False) -> dict:
    """Parse the actual unambiguous worker argv, including --option=value."""
    allowed = {"--source", "--production", "--data-root", "--operation", "--python",
               "--dispositions", "--verified-cache", "--verified-cache-sha256"}
    values, offset = {}, 4
    while offset < len(command):
        option, separator, value = command[offset].partition("=")
        offset += 1
        if local_only and option == "--local-only" and not separator and option not in values:
            values[option] = True
            continue
        if option not in allowed or option in values:
            raise ValueError("unknown or duplicate original canary worker option")
        if not separator:
            if offset == len(command) or command[offset].startswith("--"):
                raise ValueError("original canary worker option has no value")
            value = command[offset]
            offset += 1
        if not value:
            raise ValueError("original canary worker option has no value")
        values[option] = value
    if not {"--source", "--production", "--data-root", "--operation", "--python"} <= values.keys():
        raise ValueError("complete original canary worker arguments required")
    if local_only and values.get("--local-only") is not True:
        raise ValueError("actual original local-only canary flag required")
    return values


LOCAL_EVIDENCE = {"resources.json", "canary-service.txt", "canary-unit.json",
                  "phase-01-source-snapshot.json", "phase-03-source-audit.json", "queue.log"}


def local_origin_proof(operation, source, expected_commit, resources, queue_log, *, original_operation=None):
    marker = read(operation / "canary-unit.json")
    child = marker.get("unit", "")
    if (not re.fullmatch(r"ar-local-quality-canary-[0-9a-f]{12}\.service", child)
            or marker.get("schema_version") != 1 or marker.get("source") != str(source)
            or marker.get("operation") != str(original_operation or operation) or marker.get("expected_commit") != expected_commit
            or resources.get("cgroup") != "/sys/fs/cgroup/system.slice/" + child
            or resources.get("workload_started") is not True or resources.get("group_clean") is not True
            or resources.get("result") != "FAIL" or resources.get("reason") != "RuntimeError: workload_timeout"):
        raise ValueError("actual closed local-only timeout and unit identity required")
    for phase in ("01-source-snapshot", "03-source-audit"):
        item = read(operation / ("phase-" + phase + ".json"))
        if item.get("phase") != phase or not isinstance(item.get("monotonic_ns"), int):
            raise ValueError("actual original local-only audit phase proof missing")
    # A completed result never becomes success here, and a failed origin only
    # contributes independently complete per-source calculations.
    for path in (queue_log, operation / "canary-service.txt"):
        if path.stat().st_size > 16 * 1024**2:
            raise ValueError("actual local terminal output exceeds bound")
        sha(path)
    log = queue_log.read_text(encoding="utf-8")
    service = (operation / "canary-service.txt").read_text(encoding="utf-8")
    units = re.findall(r"^Running as unit: (ar-local-queue-task-[0-9a-f]{32}\.service); invocation ID: ([0-9a-f]{32})$", log, re.M)
    if (len(units) != 1 or f"Running as unit: {child}" not in service
            or "Finished with result: exit-code" not in log
            or "Finished with result: exit-code" not in service
            or "status=2/INVALIDARGUMENT" not in log or "status=2/INVALIDARGUMENT" not in service):
        raise ValueError("actual failed local-only queue/child terminal logs required")
    return {"queue_unit": units[0][0], "queue_invocation": units[0][1], "child_unit": child}


def local_origin_closed(proof):
    # Only the ordinary owner of the actual Pi can seal this origin. No sudo,
    # mutation or active source read; reopen later checks immutable raw proof.
    from pi_cdr_quality_local_upgrade import native_terminal, private_read, QUEUE_STATE
    import os
    if os.geteuid() != 1000 or sys.platform != "linux":
        raise ValueError("actual ordinary Pi owner required to seal local cache")
    queue = proof["queue_unit"]
    child = proof["child_unit"]
    manager = native_terminal(queue)
    observed = subprocess.run(["/usr/bin/systemctl", "show", child, "-p", "Id", "-p", "LoadState",
                               "-p", "ActiveState", "-p", "MainPID", "-p", "ControlGroup"],
                              capture_output=True, text=True, timeout=10)
    state = dict(x.split("=", 1) for x in observed.stdout.splitlines() if "=" in x)
    if (observed.returncode not in (0, 1) or state.get("Id") != child
            or state.get("LoadState") != "not-found" or state.get("ActiveState") != "inactive"
            or state.get("MainPID") != "0" or state.get("ControlGroup") != ""
            or manager.get("LoadState") != "not-found" or manager.get("MainPID") != "0"
            or any((Path("/sys/fs/cgroup/system.slice") / unit).exists() for unit in (queue, child))
            or any(row.get("unit") == queue for row in private_read(QUEUE_STATE)["jobs"])):
        raise ValueError("actual original owned local queue and child closure unavailable")
    return {"queue": manager, "child": state, "cgroups_absent": True, "queue_claim_absent": True}


def origin_evidence(source: Path, operation: Path, expected_commit: str, *, local_queue_log=None) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}", expected_commit):
        raise ValueError("exact original commit required")
    if (git(source, "rev-parse", "HEAD").decode().strip() != expected_commit
            or git(source, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")):
        raise ValueError("original protected candidate must still be clean at the expected commit")
    resources = read(operation / "resources.json")
    command = resources.get("command")
    if (resources.get("result") not in {"FAIL", "PASS"} or resources.get("group_clean") is not True
            or not isinstance(command, list) or len(command) < 4
            or command[1:4] != ["-B", str(source / "pi_cdr_quality_activate.py"), "canary-worker"]
            or Path(command[0]).resolve() != Path(sys.executable).resolve()):
        raise ValueError("closed supervised original canary command required")
    options = worker_options(command, local_only=local_queue_log is not None)
    for option, value in (("--source", str(source)), ("--operation", str(operation))):
        if options[option] != value:
            raise ValueError("original canary command does not bind the supplied paths")
    if Path(options["--python"]).resolve() != Path(sys.executable).resolve():
        raise ValueError("original canary test interpreter differs from the sealing runtime")
    from pi_cdr_quality_activate import source_files
    if local_queue_log is None:
        tests = canary_test_result(operation, source, expected_commit, source_files(source), resources=resources)
        evidence = {"suite": file_record(operation / "pytest-suite.json"),
                    "tests": {key: tests[key] for key in ("result", "tests", "failures", "errors", "skipped")}}
    else:
        info = local_queue_log.lstat()
        if (local_queue_log.parent != operation.parent or local_queue_log.resolve() != local_queue_log
                or not stat.S_ISREG(info.st_mode) or info.st_uid != 1000 or info.st_nlink != 1 or info.st_mode & 0o077
                or not re.fullmatch(r"local-canary-queue-[0-9]+\.txt", local_queue_log.name)
                or options.get("--production") != "/srv/ar-local/AR-local"
                or options.get("--data-root") != "/srv/ar-local/data"):
            raise ValueError("exact original local queue output required")
        proof = local_origin_proof(operation, source, expected_commit, resources, local_queue_log)
        evidence = {"kind": "genuine-local-timeout-v1", "proof": proof, "closure": local_origin_closed(proof)}
    files = semantics(source)
    blobs = {}
    for name in [*files, "pi_cdr_quality_activate.py"]:
        body = git(source, "show", expected_commit + ":" + name)
        if hashlib.sha256(body).hexdigest() != sha(relative(source, name)):
            raise ValueError("original validation source differs from its exact Git blob")
        blobs[name] = git(source, "rev-parse", expected_commit + ":" + name).decode().strip()
    return {"commit": expected_commit, "source": str(source), "operation": str(operation),
            "worker_options": options,
            "resource_result": resources["result"], "resource_reason": resources.get("reason"),
            **evidence,
            "semantics": files, "git_blobs": blobs, "runtime": runtime_identity(),
            "runtime_provenance": "measured_at_seal; operator_attests_unchanged_since_original_run"}


def seal_cache(source: Path, operation: Path, output: Path, expected_commit: str, *, attest_closed: bool, local_queue_log=None) -> dict:
    if not attest_closed:
        raise ValueError("operator attestation of the closed protected origin is required")
    for path in (source, operation, output):
        if not path.is_absolute() or path.resolve() != path or any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError("canonical paths without symlinks required")
    if any(a == b or a in b.parents or b in a.parents
           for i, a in enumerate((source, operation, output)) for b in (source, operation, output)[i + 1:]):
        raise ValueError("cache output and origin directories must be separate")
    origin = origin_evidence(source, operation, expected_commit, local_queue_log=local_queue_log)
    if local_queue_log is None:
        from pi_cdr_pytest_proof import evidence_names, validate_suite
        suite = validate_suite(operation, expected_commit, source=source)
        names = ["resources.json", "canary-service.txt", *evidence_names(suite)]
        paths = {name: relative(operation, name) for name in names}
    else:
        paths = {name: relative(operation, name) for name in LOCAL_EVIDENCE - {"queue.log"}}
        paths["queue.log"] = local_queue_log
    evidence = {name: file_record(path) for name, path in paths.items()}
    output.mkdir(parents=True, exist_ok=False)
    for name in evidence:
        (output / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(paths[name], output / name)
        if file_record(output / name) != evidence[name] or file_record(paths[name]) != evidence[name]:
            raise ValueError("origin evidence changed while sealing")
    # database_view recovers journals only in a verified private copy. SQLite
    # backup produces one complete DB; copying an index.sqlite alone loses WAL.
    destination = output / "index.sqlite"
    with database_view(operation / "source-audit/index.sqlite") as (original, _):
        with closing(sqlite3.connect(destination)) as snapshot:
            original.backup(snapshot)
            snapshot.execute("PRAGMA journal_mode=DELETE")
    entries, rejected = {}, 0
    with closing(sqlite3.connect(destination.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        if list(db.execute("PRAGMA integrity_check")) != [("ok",)]:
            raise ValueError("sealed audit index failed integrity check")
        for key, day, fingerprint, version, blob in db.execute("SELECT source_key,run_date,fingerprint,version,result FROM audits"):
            result = decode_result(blob, key, day, fingerprint) if version == AUDIT_VERSION else None
            if result is None:
                rejected += 1
                continue
            entries[key] = {"run_date": day, "fingerprint": fingerprint, "result_sha256": hashlib.sha256(blob).hexdigest()}
    if not entries:
        raise ValueError("origin has no complete exact-version source audits")
    # Close the provenance fence after reading the cache, not just before it.
    if (origin_evidence(source, operation, expected_commit, local_queue_log=local_queue_log) != origin
            or any(file_record(paths[name]) != expected for name, expected in evidence.items())):
        raise ValueError("protected origin changed while sealing")
    manifest = {"schema": SCHEMA, "audit_version": AUDIT_VERSION, "origin": origin,
                "created_at": datetime.now(timezone.utc).isoformat(), "operator_attested_closed": True,
                "acceptance": "NONE; completed source calculations only; original run result remains unchanged",
                "index": file_record(destination), "evidence": evidence, "entries": entries,
                "rejected_entries": rejected}
    path = output / "manifest.json"
    atomic_write_json(path, manifest, create_once=True)
    return {"result": "SEALED", "manifest": str(path), "sha256": sha(path), "entries": len(entries),
            "rejected_entries": rejected, "origin_result": origin["resource_result"]}


class VerifiedAuditCache:
    """Hash-pinned immutable import; no writes to the originating cache or run."""
    def __init__(self, manifest_path: Path, expected_sha256: str, *, source_root: Path | None = None):
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256) or sha(manifest_path) != expected_sha256:
            raise ValueError("verified cache manifest hash mismatch")
        self.manifest = read(manifest_path)
        self.path, self.expected_sha256 = manifest_path, expected_sha256
        manifest = self.manifest
        origin = manifest["origin"]
        if (manifest.get("schema") != SCHEMA or manifest.get("audit_version") != AUDIT_VERSION
                or manifest.get("operator_attested_closed") is not True
                or not re.fullmatch(r"[0-9a-f]{40}", origin.get("commit", ""))
                or origin.get("semantics") != semantics(source_root or Path(__file__).resolve().parent)
                or origin.get("runtime") != runtime_identity() or not manifest.get("entries")):
            raise ValueError("verified cache origin, audit semantics or runtime mismatch")
        self.verify_files()
        resources = read(manifest_path.parent / "resources.json")
        if resources.get("group_clean") is not True or resources.get("result") != origin["resource_result"]:
            raise ValueError("verified cache origin is not a closed run")
        if origin.get("kind") == "genuine-local-timeout-v1":
            options = worker_options(resources["command"], local_only=True)
            if (options != origin.get("worker_options")
                    or options.get("--source") != origin["source"] or options.get("--operation") != origin["operation"]
                    or options.get("--production") != "/srv/ar-local/AR-local"
                    or options.get("--data-root") != "/srv/ar-local/data"
                    or options.get("--local-only") is not True
                    or local_origin_proof(manifest_path.parent, Path(origin["source"]), origin["commit"],
                                         resources, manifest_path.parent / "queue.log",
                                         original_operation=Path(origin["operation"])) != origin.get("proof")
                    or origin.get("closure", {}).get("cgroups_absent") is not True
                    or origin.get("closure", {}).get("queue_claim_absent") is not True
                    or any(origin["closure"].get(kind, {}).get("Id") != origin["proof"][kind + "_unit"]
                           or origin["closure"][kind].get("LoadState") != "not-found"
                           or origin["closure"][kind].get("ActiveState") != "inactive"
                           or origin["closure"][kind].get("MainPID") != "0"
                           or origin["closure"][kind].get("ControlGroup") != ""
                           for kind in ("queue", "child"))):
                raise ValueError("sealed genuine local timeout custody differs")
        else:
            tests = canary_test_result(manifest_path.parent, Path(origin["source"]), origin["commit"],
                                       original_operation=Path(origin["operation"]), resources=resources)
            if file_record(manifest_path.parent / "pytest-suite.json") != origin["suite"]:
                raise ValueError("verified cache original suite proof mismatch")
            if any(tests[k] != value for k, value in origin["tests"].items()):
                raise ValueError("verified cache original tests mismatch")
        self.db = sqlite3.connect((manifest_path.parent / "index.sqlite").as_uri() + "?mode=ro&immutable=1", uri=True)
        self.reused = 0

    def verify_files(self) -> None:
        if sha(self.path) != self.expected_sha256:
            raise ValueError("verified cache manifest changed during audit")
        records = {"index.sqlite": self.manifest["index"], **self.manifest["evidence"]}
        # Establish the sealed byte boundary before parsing any suite-provided
        # paths or JSON. Corrupted evidence must fail as a sealed-file mismatch.
        for name, expected in records.items():
            if file_record(relative(self.path.parent, name)) != expected:
                raise ValueError("verified cache sealed file hash mismatch: " + name)
        origin = self.manifest["origin"]
        if origin.get("kind") == "genuine-local-timeout-v1":
            if set(records) != {"index.sqlite", *LOCAL_EVIDENCE}:
                raise ValueError("genuine local cache evidence inventory mismatch")
        else:
            from pi_cdr_pytest_proof import evidence_names, validate_suite
            origin = self.manifest["origin"]
            suite = validate_suite(self.path.parent, origin["commit"], source=Path(origin["source"]),
                                   original_operation=Path(origin["operation"]),
                                   resource_group=read(self.path.parent / "resources.json")["cgroup"])
            if set(records) != {"index.sqlite", "resources.json", "canary-service.txt", *evidence_names(suite)}:
                raise ValueError("verified cache evidence inventory mismatch")

    def get(self, data_root: Path, source: dict, run_date: str) -> dict | None:
        require_materialized_contract(source)
        # Current-day observations always execute the complete current algorithm.
        entry = self.manifest["entries"].get(source["key"])
        if source["run_date"] >= run_date or entry is None:
            return None
        before = stat_fingerprint(source)
        binding = verify_source(data_root, source)  # ALL artifact bytes, including banks.json and retained journals.
        if stat_fingerprint(source) != before:
            raise ValueError("source changed during verified cache byte recheck")
        row = self.db.execute("SELECT run_date,fingerprint,version,result FROM audits WHERE source_key=?", (source["key"],)).fetchone()
        if (row is None or row[0] != entry["run_date"] or row[1] != entry["fingerprint"]
                or row[2] != AUDIT_VERSION or hashlib.sha256(row[3]).hexdigest() != entry["result_sha256"]):
            raise ValueError("verified cache entry differs from sealed provenance")
        result = decode_result(row[3], source["key"], row[0], row[1])
        contract = source["contract"] or {}
        if (result is None or result["run_date"] != source["run_date"] or result["binding"] != binding
                or result["generation_id"] != contract.get("generation_id")
                or result["contract_digest"] != contract.get("contract_digest")
                or result["observation_state"] != contract.get("observation_state", "legacy_unverified")):
            return None  # Changed or incomplete sources run a new full audit.
        result["fingerprint"] = before
        result["cache_reuse"] = {"manifest_sha256": self.expected_sha256, "origin_commit": self.manifest["origin"]["commit"],
                                 "content_verified_at": datetime.now(timezone.utc).isoformat(),
                                 "original_verified_at": result["verified_at"], "all_artifacts_rehashed": True}
        self.reused += 1
        print(f"[cdr-audit] rehashed and reused {source['key']}", flush=True)
        return result

    def close(self) -> None:
        self.db.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--operation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--attest-closed-protected-run", action="store_true",
                        help="Attest this closed run produced the index and its interpreter/dependencies have not changed")
    parser.add_argument("--local-queue-log", type=Path, help="Exact actual closed genuine local-only queue output")
    args = parser.parse_args(argv)
    result = seal_cache(args.source, args.operation, args.output, args.expected_commit,
                        attest_closed=args.attest_closed_protected_run, local_queue_log=args.local_queue_log)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
