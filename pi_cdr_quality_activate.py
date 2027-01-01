"""D-027 sealed canary and exact-commit activation; no moving-main checkout."""
from __future__ import annotations

import argparse
import getpass
import gzip
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ar_local_pi_runtime import PI_PUBLIC_BASE_URL
from ar_local_operation_lock import production_lock
from ar_local_backup_policy import atomic_create_json
from pi_cdr_quality_activate_evidence import (
    CANARY_SCHEMA, SCHEMA, app_binding, canary_test_result, checked, ci_binding, read,
    record, relative, sha, source_acceptance, validate_manifest,
)
from pi_cdr_quality_runtime_state import control_state, require_controls, require_predecessor, rollback_contract
from pi_cdr_quality_read_io import require_dropbehind_reads

TIMERS = ("ar-local-daily-watchdog.timer", "ar-local-runtime-health.timer")
TZ = ZoneInfo("Australia/Hobart")
SMOKE_VERIFIER_SECONDS = 300
ACTIVATION_ADMISSION_SECONDS = 30 * 60


def run(argv, *, cwd=None, timeout=120, output: Path | None = None) -> str:
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        # Both output-path callers consume the file, not a returned string.
        # Write directly so the operator sees progress before a long job exits.
        with output.open("xb") as stream:
            stream.write(f"[{datetime.now(timezone.utc).isoformat()}] command started\n".encode())
            stream.flush()
            try:
                result = subprocess.run(list(map(str, argv)), cwd=cwd, stdout=stream,
                                        stderr=subprocess.STDOUT, timeout=timeout, shell=False)
            finally:
                stream.write(f"[{datetime.now(timezone.utc).isoformat()}] command finished\n".encode())
                stream.flush()
                os.fsync(stream.fileno())
    else:
        result = subprocess.run(list(map(str, argv)), cwd=cwd, text=True, encoding="utf-8", errors="replace",
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, shell=False)
    if result.returncode:
        from pi_cdr_quality_smoke import output_tail
        detail = f"; output {output}:\n{output_tail(output)}" if output else "; see private operation evidence"
        raise RuntimeError(f"{Path(str(argv[0])).name} command failed with exit {result.returncode}{detail}")
    return "" if output else result.stdout.strip()


def git(repo: Path, *args, **kwargs) -> str:
    return run(["git", "--no-optional-locks", "-C", repo, *args], **kwargs)


def write_bytes(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())


def write(path: Path, value: dict) -> None:
    write_bytes(path, (json.dumps(value, sort_keys=True, indent=2) + "\n").encode())


def canary_phase(operation: Path, phase: str) -> None:
    """Create-once private progress, independent of canary acceptance receipts."""
    write(operation / f"phase-{phase}.json", {"phase": phase,
          "started_at": datetime.now(timezone.utc).isoformat(), "monotonic_ns": time.monotonic_ns()})


def layout(source: Path, production: Path, data: Path, operation: Path) -> None:
    roots = (source, production, data, operation)
    if any(p is None or not p.is_absolute() or p.resolve() != p or any(x.is_symlink() for x in (p, *p.parents)) for p in roots):
        raise ValueError("absolute canonical paths without symlinks are required")
    if any(not p.is_dir() for p in roots[:3]):
        raise ValueError("source, production and data directories must already exist")
    if any(a == b or a in b.parents or b in a.parents for i, a in enumerate(roots) for b in roots[i + 1:]):
        raise ValueError("candidate, production, data and operation directories must be separate")


def clean_commit(repo: Path) -> str:
    if git(repo, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"):
        raise ValueError("checkout contains uncommitted or untracked files")
    return git(repo, "rev-parse", "HEAD")


def source_files(repo: Path) -> dict:
    return {name: sha(relative(repo, name)) for name in git(repo, "ls-files", "-z").split("\0") if name}


def main_commit(repo: Path) -> str:
    # Reading the remote ref never changes a checkout or trusts a stale tracking ref.
    url = git(repo, "remote", "get-url", "origin")
    if url not in {"https://github.com/yanniedog/AR-local.git", "https://github.com/yanniedog/AR-local",
                   "git@github.com:yanniedog/AR-local.git"}:
        raise ValueError("origin must be the authoritative AR-local repository")
    result = git(repo, "ls-remote", "--exit-code", "origin", "refs/heads/main").split()
    if len(result) != 2 or result[1] != "refs/heads/main":
        raise ValueError("cannot resolve authoritative main")
    return result[0]


def protected_files(data: Path) -> dict:
    from cdr_export_contract import load_contract
    from cdr_quality_sources import source_files as audit_files
    from pi_cdr_quality_digest import DigestSnapshot
    snapshot = DigestSnapshot(data)
    pointer = data / "state/observation-pointers-v2/latest-observation.json"
    selected = snapshot.read(pointer)
    marker = relative(data / "state", selected["marker_path"])
    completion = snapshot.read(marker)
    exports = relative(data, selected["export_path"])
    contract_path = relative(data / "state", completion["export_contract_path"])
    snapshot.digest(contract_path)
    contract = load_contract(contract_path)
    snapshot.digest(contract_path)
    if relative(data, contract["source_path"]) != exports or contract["generation_id"] != selected["generation_id"]:
        raise ValueError("selected source differs from its export contract")
    source = {"root": exports, "contract": contract, "run_date": contract["observation_date"]}
    def inventory():
        events = data / "state/ledger-v2/events"
        snapshot.directory(exports)
        snapshot.directory(events)
        directories = tuple(sorted(p for p in events.iterdir() if p.is_dir() or p.is_symlink()))
        for directory in directories:
            snapshot.directory(directory)
        return (tuple(sorted(events.glob("*/*.json"))), audit_files(source), directories)

    before = inventory()
    for path in (data / "state/ledger-v2/head.json", *before[0]):
        snapshot.digest(path)
    for path, descriptor in before[1]:
        snapshot.digest(path, descriptor)
    if inventory() != before:
        raise ValueError("protected evidence inventory changed during snapshot")
    snapshot.finish()
    if inventory() != before:
        raise ValueError("protected evidence inventory changed during snapshot")
    return snapshot.finish()


def guard(data: Path, production: Path, *, approved_deadline: datetime | None = None) -> None:
    if os.name != "posix":
        raise RuntimeError("activation requires the Pi Linux host")
    from pi_cdr_recovery import assert_recovery_start_safe
    from ar_local_pi_runtime import data_root
    from pi_cdr_quality_resources import preflight
    if data_root(production) != data:
        raise ValueError("requested data root differs from production runtime data root")
    if approved_deadline is None:
        assert_recovery_start_safe(production)
    else:
        assert_recovery_start_safe(production, approved_deadline=approved_deadline)
    if data.resolve() != data or production.resolve() != production:
        raise ValueError("canonical production paths required")
    if run(["systemctl", "show", "ar-local-daily.timer", "-p", "ActiveState", "--value"]) != "active":
        raise RuntimeError("mandatory natural ingest timer is not active")
    preflight(record_host_swap_out=True)


def operation_guard(data, production, reference, target, operation, stage):
    from pi_cdr_quality_window import load
    extension = load(reference, now=datetime.now(timezone.utc), target=target, operation=operation, stage=stage)
    if extension is None:
        guard(data, production)
    else:
        guard(data, production, approved_deadline=extension)
    return extension


def _selection_budget():
    deadline = time.monotonic() + 120
    consumed = 0

    def check(*, size=0, reserve_bytes=0, entries=0):
        nonlocal consumed
        if time.monotonic() >= deadline:
            raise TimeoutError("canary observation verification exceeded its deadline")
        if consumed + max(size, reserve_bytes) > 64 * 1024**2:
            raise ValueError("canary observation verification exceeded its read budget")
        consumed += size

    return check


def _selected_pointer(data: Path, budget) -> dict:
    from pi_cdr_quality_digest import read_digest

    path = data / "state/observation-pointers-v2/latest-observation.json"
    _, raw = read_digest(path, root=data, capture=True, max_bytes=64 * 1024, budget=budget)
    budget()
    pointer = json.loads(raw)
    budget()
    if not isinstance(pointer, dict):
        raise ValueError("selected observation pointer must be an object")
    return pointer


def current_state(data: Path) -> tuple[str, str, Path]:
    pointer = _selected_pointer(data, _selection_budget())
    run_date = str(pointer.get("run_date") or pointer.get("date") or pointer["generation_id"][4:14])
    from ar_local_ingest_schedule import latest_daily_due_utc, expected_run_date_for_due
    expected = expected_run_date_for_due(latest_daily_due_utc(datetime.now(TZ)))
    if run_date != expected:
        raise ValueError("selected observation is not the latest scheduled ingest date")
    return run_date, pointer["generation_id"], relative(data, pointer["export_path"])


def verified_cache_options(args) -> dict:
    path = getattr(args, "verified_cache", None)
    digest = getattr(args, "verified_cache_sha256", None)
    if bool(path) != bool(digest):
        raise ValueError("verified cache requires both manifest and pinned SHA256")
    if not path:
        return {}
    if (not path.is_absolute() or path.resolve() != path or path.name != "manifest.json"
            or any(p.is_symlink() for p in (path, *path.parents))
            or any(path.parent == root or path.parent in root.parents or root in path.parent.parents
                   for root in (args.source, args.production, args.data_root, args.operation))):
        raise ValueError("verified cache must be canonical and separate from all canary roots")
    return {"verified_cache": path, "verified_cache_sha256": digest}


def require_canary_register(coverage: dict | None) -> None:
    """Reconcile the exact register projection sent to the shipped reader."""
    from collections import Counter

    rows = (coverage or {}).get("provider_observations")
    if not coverage or not isinstance(rows, list) or not rows:
        raise ValueError("canary requires the full audited provider register")
    states = Counter()
    seen = set()
    for row in rows:
        uid = row.get("provider_uid")
        state = row.get("state")
        if (not isinstance(uid, str) or not uid or uid.strip() != uid or uid in seen
                or state not in ("complete", "empty", "partial", "failed", "not_attempted")
                or (state == "not_attempted") != (row.get("prd_availability") == "UNAVAILABLE")):
            raise ValueError("invalid audited provider register entry")
        seen.add(uid)
        states[state] += 1
    expected = {
        "providers_registered": len(rows),
        # Empty responses are attempts but are separate from complete responses.
        "providers_attempted": len(rows) - states["not_attempted"],
        "providers_complete": states["complete"],
        "providers_partial": states["partial"],
        "providers_failed": states["failed"],
    }
    if states["not_attempted"] or "providers_prd_unavailable" in coverage:
        expected["providers_prd_unavailable"] = states["not_attempted"]
    for key, count in expected.items():
        if type(coverage.get(key)) is not int or coverage[key] != count:
            raise ValueError(f"audited provider register differs from {key}")


def build_canary_payload(data: Path, exports: Path, output: Path, audited: dict, *, offer_source=None) -> dict:
    """Use the daily publisher's register, bound to the freshly audited export."""
    from app_payload_build import build_payload
    from app_payload_observation_gate import contract_coverage
    from cdr_observation_selection import load_pointer_observation

    budget = _selection_budget()
    pointer = _selected_pointer(data, budget)
    selected = load_pointer_observation(data / "state", pointer, budget=budget)
    budget()
    if selected["export_root"] != exports:
        raise ValueError("canary selection differs from audited export")
    contract = selected["contract"]
    identity = {
        "generation_id": audited["generation_id"],
        "observation_date": audited["run_date"],
        "observation_state": audited["observation_state"],
        "contract_digest": audited["contract_digest"],
        "source_path": audited["key"],
    }
    if any(not value or contract.get(key) != value for key, value in identity.items()):
        raise ValueError("canary contract differs from audited observation")
    coverage = contract_coverage(contract)
    # The row-derived fallback loses registered holders without product rows.
    # Never certify a candidate without the selected register evidence.
    require_canary_register(coverage)
    return build_payload(exports, output, contract_coverage=coverage, source_observation=identity,
                         **({"offer_source": offer_source} if offer_source is not None else {}))


@require_dropbehind_reads()
def canary_worker(args) -> dict:
    from app_payload_revisions_state import validate_manifest as validate_payload
    from app_payload_details import build_details
    from cdr_quality_accounting import SECTIONS, canonical_digest, rate_rows_digest, reconcile_public_core
    from cdr_quality_audit import audit
    from cdr_quality_sources import read_source_bytes
    source, data, operation = args.source, args.data_root, args.operation
    layout(source, args.production, data, operation)
    if os.name != "posix" or any(os.access(p, os.W_OK) for p in (source, args.production, data)):
        raise ValueError("canary worker requires read-only production, data and candidate mounts")
    local_only=getattr(args,'local_only',False)
    if local_only:
        from pi_cdr_quality_local_upgrade import require_local_canary_boundary
        require_local_canary_boundary(source,args.production,data)
    cache_options = verified_cache_options(args)
    if cache_options and os.access(args.verified_cache.parent, os.W_OK):
        raise ValueError("verified cache must be mounted read-only in the protected worker")
    target = clean_commit(source)
    canary_phase(operation, "01-source-snapshot")
    before, files = protected_files(data), source_files(source)
    controls = control_state(data)
    predecessor = rollback_contract(source, args.production)
    require_controls(data, controls, predecessor)
    run_date, generation, exports = current_state(data)
    if not local_only:
        canary_phase(operation, "02-pytest")
        from pi_cdr_pytest_runner import run_suite
        run_suite(source, operation, args.python, target, files)
        test_result = canary_test_result(operation, source, target, files)
    canary_phase(operation, "03-source-audit")
    report = audit(data, run_date, scrub=True, public=False, audit_root=operation / "source-audit", **cache_options)
    if report["capture"]["status"] != "PASS":
        raise ValueError("canary has no verified current source")
    dispositions = read(args.dispositions) if args.dispositions else {}
    source_acceptance(report, generation, dispositions)
    current = next(row for row in report["sources"] if row.get("generation_id") == generation)
    if current["run_date"] != run_date:
        raise ValueError("canary audit date differs from selected observation")
    output = operation / "payload"
    canary_phase(operation, "04-payload-build")
    # The genuine source audit and acceptance above precede contextual evidence.
    # Revalidate the selected pointer/contract, never borrow candidate output.
    offer_source = None
    if run_date >= "2027-01-03" and run_date == datetime.now(TZ).date().isoformat():
        from app_payload_offer_journal import admitted_selected_offer_source
        from cdr_observation_selection import load_pointer_observation
        budget = _selection_budget()
        selected = load_pointer_observation(data / "state", _selected_pointer(data, budget), budget=budget)
        contract = selected["contract"]
        if (selected["export_root"] != exports or contract["generation_id"] != generation
                or contract["contract_digest"] != current["contract_digest"]):
            raise ValueError("canary selected offer source differs from audited source")
        if (current["binding"]["contract_bound"] is not True
                or current["sqlite_to_export"]["status"] != "PASS"):
            raise ValueError("canary selected offer source lacks actual audited contract binding")
        offer_source = admitted_selected_offer_source(data / "state", exports, run_date, contract,
                                                       audited_binding=current["binding"])
    manifest = build_canary_payload(data, exports, output, current,
                                    **({"offer_source": offer_source} if offer_source is not None else {}))
    validate_payload(manifest, output)
    canary_phase(operation, "05-reconciliation")
    if manifest.get("enc"):
        raise ValueError("canary must build private plaintext for local reconciliation")
    core = json.loads(gzip.decompress((output / manifest["files"]["core"]["name"]).read_bytes()))
    if reconcile_public_core(core, report["capture"]["coverage"]):
        raise ValueError("candidate payload does not reconcile with verified source")
    for section in SECTIONS:
        rows = ((core.get("sections") or {}).get(section) or {}).get("rates") or []
        if rate_rows_digest(rows) != current["published_rate_digests"][section]:
            raise ValueError("candidate payload rate content differs from verified source")
    details = json.loads(gzip.decompress((output / manifest["files"]["details"]["name"]).read_bytes()))
    exported = json.loads(read_source_bytes(
        exports / "dashboard-cache" / run_date / "banks.json", 512 * 1024**2))
    # Repeat the builder's entire details transform, including decision facts.
    # Hint sections come from verified export rates (account_class is outside the
    # published rate digest), never from the candidate core being checked.
    from app_payload_common import section_filter
    from app_payload_decision_facts import attach_decision_facts
    from app_payload_detail_standardize import apply_detail_standardization
    exported_products = exported["products"]
    hint_sections = {
        section: {
            "rates": [
                row for row in (exported.get("rates") or [])
                if row.get("dataset") == section
                and section_filter(section, row, require_absolute=False)
            ]
        }
        for section in SECTIONS
    }
    # The historical/default comparison has no prospective offer context.
    # Future contextual details use the independently audited export, not the
    # candidate's details, and recheck their actual selected source on both sides.
    if run_date >= "2027-01-03" and offer_source is not None:
        from app_payload_offer_journal import build_selected_details
        offer_source.recheck(exports, contract, run_date)
        expected_products = build_selected_details(exported_products, exports, offer_source)
        offer_source.recheck(exports, contract, run_date)
    else:
        expected_products = build_details(exported_products, exports=exports)
    apply_detail_standardization(exported_products, expected_products, hint_sections)
    attach_decision_facts(expected_products, hint_sections, run_date)
    if canonical_digest(details["products"]) != canonical_digest(expected_products):
        raise ValueError("candidate payload product details differ from verified source")
    canary_phase(operation, "06-final-inventory")
    if protected_files(data) != before or source_files(source) != files or clean_commit(source) != target:
        raise ValueError("canary changed production evidence or candidate code")
    require_controls(data, controls, predecessor)
    require_predecessor(args.production, predecessor)
    latest = read(operation / "source-audit/latest.json")
    result={"schema": CANARY_SCHEMA, "result": "PASS", "target_commit": target,
            "run_date": run_date, "generation_id": generation, "protected_files": before,
            "source_files": files,
            "publication_controls": controls, "rollback_contract": predecessor,
            "source_audit": record(operation / "source-audit" / latest["path"]),
            "candidate_manifest": record(output / "manifest.json"),
            "dispositions": dispositions, "completed_at": datetime.now(timezone.utc).isoformat()}
    if local_only:
        result.update(schema='ar-local-quality-local-canary-v1',result='PASS_GENUINE_RETAINED_SOURCE',
                      qualification_profile='local-only-v1',
                      scope='actual retained-source audit, private payload build and reconciliation; legacy mocked suite not run or claimed')
    else:
        result.update(tests=test_result,scope='full pytest and retained-real-source replay; no live capture or publication')
    return result


def pressure_launch_budget(command, closing, maximum_seconds=5400, cleanup_reserve=76) -> int:
    # Retain the original 45-second unit-stop/controller margin and reserve
    # the companion's additional bounded 31-second exit. Startup has elapsed.
    runtime = min(maximum_seconds, int((closing - datetime.now(TZ)).total_seconds()) - cleanup_reserve)
    if runtime < 300:
        raise ValueError("insufficient time after service readiness for canary and cleanup")
    for index, item in enumerate(command):
        if isinstance(item, str) and item.startswith("--property=RuntimeMaxSec="):
            command[index] = f"--property=RuntimeMaxSec={runtime}s"
    command[command.index("--runtime-seconds") + 1] = str(runtime - 15)
    return runtime


def canary(args) -> dict:
    layout(args.source, args.production, args.data_root, args.operation)
    from pi_cdr_quality_window import reference, deadline
    authorization = reference(args)
    extension = operation_guard(args.data_root, args.production, authorization, args.expected_commit, args.operation, "quality-canary")
    closing = deadline(datetime.now(TZ), extension)
    if clean_commit(args.source) != args.expected_commit or main_commit(args.source) != args.expected_commit:
        raise ValueError("canary must use exact clean authoritative main")
    result = _run_canary_unit(args, authorization, extension, closing)
    write(args.operation / "canary.json", result)
    return result


def hosted_queue_unit():
    """Bind hosted replay to the actual admitting service, never caller text."""
    group = Path("/proc/self/cgroup").read_text(encoding="ascii")
    owner = re.fullmatch(r"0::/system\.slice/(ar-local-queue-task-[0-9a-f]{32}\.service)\n?", group)
    if not owner:
        raise ValueError("hosted replay requires its transient AR-local queue unit")
    return owner[1]


def _run_canary_unit(args, authorization, extension, closing) -> dict:
    """Run the protected full suite. Only the admitting caller can issue its receipt."""
    from pi_cdr_quality_window import deadline
    owner = hosted_queue_unit() if getattr(args, "hosted_quality", False) else None
    cache_options = verified_cache_options(args)
    if cache_options:
        from cdr_quality_cache import VerifiedAuditCache
        cache = VerifiedAuditCache(args.verified_cache, args.verified_cache_sha256, source_root=args.source)
        try:
            origin = cache.manifest["origin"]
            if origin.get("kind") == "genuine-local-timeout-v1":
                if not getattr(args, "local_only", False):
                    raise ValueError("genuine local cache requires local-only protected canary")
                # A narrow orchestration change may add resume support; the
                # complete audit semantic closure is still bound by the cache.
                if subprocess.run(["git", "-C", str(args.source), "merge-base", "--is-ancestor",
                                   origin["commit"], args.expected_commit], timeout=15).returncode != 0:
                    raise ValueError("genuine local cache origin is not an actual candidate ancestor")
            elif owner and origin["commit"] != args.expected_commit:
                raise ValueError("hosted cache origin differs from approved candidate")
        finally:
            cache.close()
    unit = f"ar-local-quality-canary-{uuid.uuid4().hex[:12]}.service"
    pressure_profile = getattr(args, "pressure_profile", "legacy")
    if pressure_profile not in {"legacy", "allocation-v1"}:
        raise ValueError("unsupported pressure policy profile")
    command = ["sudo", "-n", "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", f"--unit={unit}"]
    current = datetime.now(TZ)
    closing = min(closing, deadline(current, extension))
    margin = 108 if pressure_profile == "allocation-v1" else 45
    if extension is not None:
        margin = max(margin, 180)  # Preserve cleanup time before the one-off hard cutoff.
    minutes = getattr(args, "canary_minutes", 90)
    if minutes not in (90, 150):
        raise ValueError("unsupported canary duration")
    runtime = min(minutes * 60, int((closing - current).total_seconds()) - margin)
    if runtime < 300:
        raise ValueError("insufficient time for canary before recovery cutoff")
    args.operation.mkdir(parents=True, exist_ok=False)
    (args.operation / "tmp").mkdir()
    (args.operation / "home").mkdir()
    properties = [f"User={getpass.getuser()}", f"WorkingDirectory={args.source}", "ProtectSystem=strict",
                  "ProtectHome=true", "PrivateTmp=true", "PrivateNetwork=true", "NoNewPrivileges=true",
                  "ProtectControlGroups=true", "RestrictNamespaces=true", "CapabilityBoundingSet=",
                  f"ReadOnlyPaths={args.production}", f"ReadOnlyPaths={args.data_root}",
                  f"ReadWritePaths={args.operation}", "InaccessiblePaths=-/etc/ar-local",
                  "InaccessiblePaths=-/var/lib/ar-local-drive-backup/credentials",
                  "Environment=PYTHONDONTWRITEBYTECODE=1",
                  f"Environment=HOME={args.operation / 'home'}",
                  f"Environment=XDG_CONFIG_HOME={args.operation / 'home' / '.config'}",
                  "Environment=GIT_CONFIG_GLOBAL=/dev/null", "Environment=GIT_CONFIG_NOSYSTEM=1",
                  # PrivateTmp /var/tmp: on disk, private to the unit, and
                  # outside the /srv/ar-local production root that tests refuse.
                  "Environment=TMPDIR=/var/tmp",
                  f"Environment=AR_LOCAL_DATA_ROOT={args.operation / 'private-data'}",
                  f"Environment=AR_LOCAL_PORTABLE_ROOT={args.operation / 'private-portable'}",
                  "CPUQuota=200%", "LimitAS=3G",
                  "IOWeight=10", "TasksMax=256", "OOMPolicy=stop", "KillMode=control-group",
                  "TimeoutStopSec=30s", f"RuntimeMaxSec={runtime}s"]
    if owner:
        # Stop the replay before its queue unit on cancellation, including
        # shutdown between receipt creation and the systemd-run acknowledgement.
        properties += [f"BindsTo={owner}", f"After={owner}"]
    if "memory" in Path("/sys/fs/cgroup/cgroup.controllers").read_text().split():
        properties += ["MemoryHigh=2500M", "MemoryMax=3G", "MemorySwapMax=0"]
    if cache_options:
        properties.append(f"ReadOnlyPaths={args.verified_cache.parent}")
    if pressure_profile == "allocation-v1":
        # The host parent writes these observations. Private-network workers
        # can only read the directory and cannot forge service-health samples.
        properties.append(f"ReadOnlyPaths={args.operation / 'pressure'}")
    command += [f"--property={p}" for p in properties]
    command += [args.python, "-B", args.source / "pi_cdr_quality_resources.py",
                "--output", args.operation / "resources.json", "--canary-minutes", str(minutes), "--runtime-seconds", str(runtime - 15), "--",
                args.python, "-B", args.source / "pi_cdr_quality_activate.py", "canary-worker",
                "--source", args.source, "--production", args.production, "--data-root", args.data_root,
                "--operation", args.operation, "--python", args.python]
    if getattr(args,'local_only',False):
        command += ['--local-only']
    if args.dispositions:
        command += ["--dispositions", args.dispositions]
    if cache_options:
        command += ["--verified-cache", args.verified_cache, "--verified-cache-sha256", args.verified_cache_sha256]
    # A controller must prove exact child ownership even if the launch log is
    # empty or truncated. Persist before systemd can create the child unit.
    atomic_create_json(args.operation / "canary-unit.json", {
        "schema_version": 1, "unit": unit, "source": str(args.source),
        "operation": str(args.operation), "expected_commit": args.expected_commit,
    })
    companion = nullcontext()
    if pressure_profile == "allocation-v1":
        from pi_cdr_quality_service import ServiceCompanion
        companion = ServiceCompanion(args.operation / "pressure", {
            "schema": "ar-local-service-companion-v1",
            "source_sha256": sha(args.source / "pi_cdr_quality_service.py"),
            "source_commit": args.expected_commit, "operation": str(args.operation), "unit": unit,
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "nonce": uuid.uuid4().hex + uuid.uuid4().hex,
        })
    with companion as service:
        if service is not None:
            position = command.index("--")
            command[position:position] = ["--pressure-binding-sha256", service.binding_sha256]
            runtime = pressure_launch_budget(command, closing, minutes * 60, 180 if extension is not None else 76)
        if getattr(args,'local_only',False):
            run(['sudo','-n','-l','--',*command[2:]],timeout=10)
        run(command, timeout=runtime + 60, output=args.operation / "canary-service.txt")
    from pi_cdr_quality_resources import require_receipt
    require_receipt(read(args.operation / "resources.json"),
                    expected_operation=args.operation, expected_commit=args.expected_commit,
                    expected_profile=pressure_profile, expected_canary_minutes=minutes, record_host_swap_out=True)
    result = read(args.operation / "canary-worker.json")
    result["canary_minutes"] = minutes
    result["pressure_profile"] = pressure_profile
    result["resources"] = record(args.operation / "resources.json")
    if authorization is not None:
        result["window_authorization"] = authorization
    return result


@require_dropbehind_reads()
def seal(args) -> dict:
    layout(args.source, args.production, args.data_root, args.operation)
    target = clean_commit(args.source)
    if target != args.expected_commit or main_commit(args.source) != target:
        raise ValueError("seal requires exact clean authoritative main")
    canary_path = args.operation / "canary.json"
    canary_result = read(canary_path)
    from pi_cdr_quality_resources import require_receipt
    recorded_profile = canary_result.get("pressure_profile", "legacy")
    if recorded_profile is None:
        raise ValueError("recorded pressure profile must not be null")
    require_receipt(read(checked(canary_result["resources"])),
                    expected_operation=args.operation, expected_commit=target,
                    expected_profile=recorded_profile, expected_canary_minutes=canary_result.get("canary_minutes", 90),
                    record_host_swap_out=True)
    ci_binding(read(args.ci_binding), target)
    app_binding(read(args.app_acceptance), target, canary_result)
    if canary_test_result(args.operation, args.source, target, canary_result["source_files"],
                          resources=read(checked(canary_result["resources"]))) != canary_result["tests"]:
        raise ValueError("canary lacks exact complete sequential suite proof")
    if canary_result.get("result") != "PASS" or canary_result.get("target_commit") != target:
        raise ValueError("candidate canary missing or failed")
    from pi_cdr_quality_window import reference, deadline
    authorization = reference(args)
    if authorization != canary_result.get("window_authorization"):
        raise ValueError("seal must retain the canary operator authorization")
    extension = operation_guard(args.data_root, args.production, authorization, target, args.operation, "quality-seal")
    closing = deadline(datetime.now(TZ), extension)
    with production_lock(args.data_root / "state/daily-ingest.lock", "quality-seal"):
        extension = operation_guard(args.data_root, args.production, authorization, target, args.operation, "quality-seal")
        current_state(args.data_root)
        previous = clean_commit(args.production)
        before = protected_files(args.data_root)
        if before != canary_result["protected_files"]:
            raise ValueError("current observation changed since canary")
        controls, predecessor = canary_result["publication_controls"], canary_result["rollback_contract"]
        if rollback_contract(args.source, args.production) != predecessor:
            raise ValueError("publication helper changed since canary")
        require_controls(args.data_root, controls, predecessor)
        bundle = args.operation / "candidate.bundle"
        rollback = args.operation / "rollback.bundle"
        git(args.source, "bundle", "create", bundle, "HEAD", timeout=300)
        git(args.production, "bundle", "create", rollback, "HEAD", timeout=300)
        # Resolve the predecessor in the candidate's object store read-only.
        changed = git(args.source, "diff", "--name-only", "-z", previous, target).split("\0")
        changed_files = {name: sha(relative(args.source, name)) if relative(args.source, name).exists() else None
                         for name in changed if name}
        created = datetime.now(timezone.utc)
        expires = min(created + timedelta(hours=6), closing, deadline(created, extension))
        if expires <= created:
            raise ValueError("seal preparation exceeded its admission cutoff")
        value = {"schema": SCHEMA, "authority": "D-027", "target_commit": target, "previous_commit": previous,
                 "source_root": str(args.source), "production_root": str(args.production), "data_root": str(args.data_root),
                 "operation_root": str(args.operation), "created_at": created.isoformat(), "expires_at": expires.isoformat(),
                 "source_files": source_files(args.source), "changed_files": changed_files, "protected_files": before,
                 "publication_controls": controls, "rollback_contract": predecessor,
                 "evidence": {"candidate_bundle": record(bundle), "rollback_bundle": record(rollback),
                              "ci": record(args.ci_binding), "app": record(args.app_acceptance), "canary": record(canary_path)},
                 "backup": {"status": "UNVERIFIED", "reason": "independent Drive receipt; never inferred from activation"}}
        if authorization is not None:
            value["window_authorization"] = authorization
        manifest = args.operation / "activation.json"
        require_controls(args.data_root, controls, predecessor)
        require_predecessor(args.production, predecessor)
        write(manifest, value)
        validate_manifest(manifest, sha(manifest))
        return {"result": "SEALED", **record(manifest), "target_commit": target}


def active(unit: str) -> str:
    return run(["systemctl", "show", unit, "-p", "ActiveState", "--value"])


def smoke(source: Path, *, operation: Path, phase: str, commit: str, files: dict) -> None:
    from pi_deploy_verify import wait_for_http_smoke
    from pi_cdr_quality_smoke import capture_readiness, smoke_phase
    from cdr_quality_accounting import canonical_digest

    def bound_check(output, check):
        def verify_source():
            # Rollback retains its existing reader; a new cache capability
            # requirement must not obstruct restoration after a forward failure.
            with nullcontext() if phase == "rollback" else require_dropbehind_reads():
                if clean_commit(source) != commit or source_files(source) != files:
                    raise ValueError("smoke source differs from sealed commit or complete source inventory")
        verify_source()
        check(output)
        # A successful command cannot hide source changes during its execution.
        verify_source()

    verifier = source / "verify_local.py"
    dashboard_url = PI_PUBLIC_BASE_URL

    def readiness(output):
        capture_readiness(output, lambda: wait_for_http_smoke(
            dashboard_url, require_rates=True, budget_seconds=120))

    def verify_local(output):
        run([sys.executable, "-u", verifier, f"--base-url={dashboard_url}", "--require-banks-rates",
             "--history-timeout-seconds=90", "--progress"], timeout=SMOKE_VERIFIER_SECONDS, output=output)

    binding = {"sealed_commit": commit, "source_files_sha256": canonical_digest(files)}
    smoke_phase(operation, phase + "-readiness", lambda output: bound_check(output, readiness),
        metadata={**binding, "helper": "pi_deploy_verify.wait_for_http_smoke", "budget_seconds": 120})
    smoke_phase(operation, phase + "-verify-local", lambda output: bound_check(output, verify_local),
        metadata={**binding, "verifier": {"path": str(verifier), "sha256": files["verify_local.py"]}, "timeout_seconds": SMOKE_VERIFIER_SECONDS,
                  "history_timeout_seconds": 90})


def verify_runtime(production: Path, target: str, files: dict, data: Path, protected: dict, *, operation: Path,
                   verifier_source: Path) -> None:
    with require_dropbehind_reads():
        if clean_commit(production) != target or source_files(production) != files:
            raise ValueError("deployed code does not match sealed candidate")
        if protected_files(data) != protected:
            raise ValueError("protected observation changed during activation")
    if active("ar-local-daily.timer") != "active" or active("ar-local-dashboard.service") != "active":
        raise RuntimeError("required production units are not active")
    smoke(verifier_source, operation=operation, phase="post-switch", commit=target, files=files)


def activation_admission(manifest: dict, *, current: datetime | None = None) -> None:
    # 21 minutes for all three smoke paths plus 9 minutes for other work.
    # This admission margin is not a hard deadline for inline source hashing.
    remaining = (datetime.fromisoformat(manifest["expires_at"]) - (current or datetime.now(timezone.utc))).total_seconds()
    if remaining < ACTIVATION_ADMISSION_SECONDS:
        raise ValueError("activation requires at least 30 minutes before sealed expiry for verification and rollback")


def activate(args) -> dict:
    with require_dropbehind_reads():
        manifest = validate_manifest(args.manifest, args.manifest_sha256)
    from pi_cdr_quality_resources import require_receipt
    canary = read(checked(manifest["evidence"]["canary"]))
    require_receipt(read(checked(canary["resources"])), expected_canary_minutes=canary.get("canary_minutes", 90),
                    expected_operation=manifest["operation_root"], expected_commit=manifest["target_commit"], record_host_swap_out=True)
    source, production, data, operation = (Path(manifest[key]) for key in
                                         ("source_root", "production_root", "data_root", "operation_root"))
    layout(source, production, data, operation)
    authorization = manifest.get("window_authorization")
    operation_guard(data, production, authorization, manifest["target_commit"], operation, "quality-activate")
    if main_commit(source) != manifest["target_commit"] or clean_commit(production) != manifest["previous_commit"]:
        raise ValueError("main or production changed since sealing")
    for unit in ("ar-local-dashboard.service", "ar-local-daily.service"):
        if run(["systemctl", "show", unit, "-p", "WorkingDirectory", "--value"]) != str(production):
            raise ValueError("service uses a different production checkout")
    activation_admission(manifest)
    controls, predecessor = manifest["publication_controls"], manifest["rollback_contract"]
    require_predecessor(production, predecessor)
    require_controls(data, controls, predecessor)
    if args.dry_run:
        with require_dropbehind_reads():
            if protected_files(data) != manifest["protected_files"]:
                raise ValueError("protected observation changed since sealing")
        return {"result": "READY", "target_commit": manifest["target_commit"], "mutated": False}
    transaction = operation / ("activation-" + uuid.uuid4().hex)
    transaction.mkdir()
    timers = {unit: active(unit) for unit in TIMERS}
    receipt = {"schema": SCHEMA, "result": "RUNNING", "manifest": record(args.manifest),
               "started_at": datetime.now(timezone.utc).isoformat(), "timers_before": timers, "backup": manifest["backup"]}
    write(transaction / "intent.json", receipt)
    switched = False
    failure = None
    try:
        for unit, state in timers.items():
            if state == "active":
                run(["sudo", "-n", "systemctl", "stop", unit])
        for unit in ("ar-local-daily-watchdog.service", "ar-local-runtime-health.service"):
            if active(unit) not in {"inactive", "failed"}:
                raise RuntimeError("coordination service still running; retry after it finishes")
        with production_lock(data / "state/daily-ingest.lock", "quality-activation"):
            operation_guard(data, production, authorization, manifest["target_commit"], operation, "quality-activate")
            with require_dropbehind_reads():
                current_state(data)
                validate_manifest(args.manifest, args.manifest_sha256)
            require_receipt(read(checked(canary["resources"])), expected_canary_minutes=canary.get("canary_minutes", 90),
                            expected_operation=operation, expected_commit=manifest["target_commit"], record_host_swap_out=True)
            with require_dropbehind_reads():
                if (main_commit(source) != manifest["target_commit"] or clean_commit(production) != manifest["previous_commit"]
                        or protected_files(data) != manifest["protected_files"]):
                    raise ValueError("production or protected data changed before activation lock")
            require_predecessor(production, predecessor)
            require_controls(data, controls, predecessor)
            smoke(source, operation=transaction, phase="pre-switch", commit=manifest["target_commit"], files=manifest["source_files"])
            candidate_bundle = checked(manifest["evidence"]["candidate_bundle"])
            rollback_bundle = checked(manifest["evidence"]["rollback_bundle"])
            for bundle, expected in ((candidate_bundle, manifest["target_commit"]), (rollback_bundle, manifest["previous_commit"])):
                if git(production, "bundle", "list-heads", bundle).splitlines() != [f"{expected} HEAD"]:
                    raise ValueError("code bundle does not identify its sealed commit")
                git(production, "bundle", "verify", bundle)
            try:
                git(production, "fetch", "--no-tags", candidate_bundle, "HEAD", timeout=300)
                activation_admission(manifest)
                require_predecessor(production, predecessor)
                require_controls(data, controls, predecessor)
                # Mark before checkout so a partially failed checkout also rolls back.
                switched = True
                git(production, "checkout", "--detach", manifest["target_commit"])
                run(["sudo", "-n", "systemctl", "restart", "ar-local-dashboard.service"])
                verify_runtime(production, manifest["target_commit"], manifest["source_files"], data, manifest["protected_files"],
                               operation=transaction, verifier_source=source)
                require_controls(data, controls, predecessor)
                # Restore coordination while still holding the lease. A failure
                # here takes the same rollback path as a failed runtime probe.
                for unit, state in timers.items():
                    if state == "active":
                        run(["sudo", "-n", "systemctl", "start", unit])
                    if active(unit) != state:
                        raise RuntimeError("coordination timer restoration failed")
                require_controls(data, controls, predecessor)
            except BaseException as error:
                receipt["activation_failure"] = type(error).__name__ + ": " + str(error)
                if switched:
                    # Never discard a new obligation to make old code safe to run.
                    # Changed controls require an operator decision, not a blind downgrade.
                    require_controls(data, controls, predecessor)
                    git(production, "checkout", "--detach", manifest["previous_commit"])
                    require_predecessor(production, predecessor)
                    run(["sudo", "-n", "systemctl", "restart", "ar-local-dashboard.service"])
                    if clean_commit(production) != manifest["previous_commit"]:
                        raise RuntimeError("CRITICAL: rollback commit could not be verified")
                    smoke(source, operation=transaction, phase="rollback", commit=manifest["target_commit"], files=manifest["source_files"])
                    require_controls(data, controls, predecessor)
                    receipt["rollback"] = "PASS"
                raise
        receipt.update(result="PASS", target_commit=manifest["target_commit"], protected_data="UNCHANGED", dashboard="PASS")
    except BaseException as error:
        receipt.update(result="FAIL", error=type(error).__name__ + ": " + str(error))
        failure = error
    finally:
        restoration = []
        for unit, state in timers.items():
            try:
                if state == "active":
                    run(["sudo", "-n", "systemctl", "start", unit])
                if active(unit) != state:
                    raise RuntimeError("timer state differs from pre-activation")
            except BaseException as error:
                restoration.append(f"{unit}: {type(error).__name__}")
        if restoration:
            receipt.update(result="FAIL", timer_restoration_errors=restoration)
        receipt["completed_at"] = datetime.now(timezone.utc).isoformat()
        from pi_cdr_quality_smoke import smoke_records
        receipt["smoke_checks"] = smoke_records(transaction)
        write(transaction / "result.json", receipt)
    if failure or receipt["result"] != "PASS":
        reason = receipt.get("error") or "; ".join(receipt.get("timer_restoration_errors", []))
        raise RuntimeError(f"activation failed: {reason}; inspect {transaction / 'result.json'}")
    return receipt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("canary", "canary-worker", "seal", "activate","upgrade-local","upgrade-local-canary","upgrade-local-prepare","upgrade-local-worker","recover-local"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--production", type=Path, default=Path("/srv/ar-local/AR-local"))
    parser.add_argument("--data-root", type=Path, default=Path("/srv/ar-local/data"))
    parser.add_argument("--operation", type=Path)
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--expected-commit")
    parser.add_argument("--dispositions", type=Path)
    parser.add_argument("--verified-cache", type=Path)
    parser.add_argument("--verified-cache-sha256")
    parser.add_argument("--pressure-profile", choices=("legacy", "allocation-v1"), default="legacy")
    parser.add_argument("--hosted-quality", action="store_true")
    parser.add_argument("--canary-minutes", type=int, choices=(90, 150), default=90)
    parser.add_argument("--ci-binding", type=Path)
    parser.add_argument("--app-acceptance", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--local-only",action="store_true")
    parser.add_argument("--plan",type=Path)
    from pi_cdr_quality_window import add_arguments
    add_arguments(parser)
    args = parser.parse_args(argv)
    try:
        if args.command in ('upgrade-local','upgrade-local-canary','upgrade-local-prepare','upgrade-local-worker','recover-local'):
            from pi_cdr_quality_local_upgrade import dispatch
            result=dispatch(args.command,args.plan)
            print(json.dumps(result,sort_keys=True),flush=True)
            return 0 if result.get('result')=='PASS' or args.command=='recover-local' and result.get('result') in ('RECOVERED','NO_RECOVERY_REQUIRED') else 2
        if args.local_only and args.command!='canary-worker':
            raise ValueError('local-only canary is admitted only by upgrade-local')
        if args.hosted_quality and args.command != "canary":
            raise ValueError("hosted quality admission is for the canary parent only")
        if args.command != "canary" and args.pressure_profile != "legacy":
            raise ValueError("pressure profile is selected only by the canary parent")
        if args.command == "activate" and (not args.manifest or not args.manifest_sha256):
            raise ValueError("activate requires --manifest and --manifest-sha256")
        if args.command != "activate" and (not args.source or not args.operation):
            raise ValueError("canary/seal requires --source and --operation")
        if args.command == "seal" and (not args.ci_binding or not args.app_acceptance):
            raise ValueError("seal requires --ci-binding and --app-acceptance")
        if args.command == "canary-worker":
            result = canary_worker(args)
            write(args.operation / "canary-worker.json", result)
        else:
            result = {"canary": canary, "seal": seal, "activate": activate}[args.command](args)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
        result = {"result": "BLOCKED", "error": type(error).__name__ + ": " + str(error)}
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["result"] in {"PASS", "READY", "SEALED","PASS_GENUINE_RETAINED_SOURCE"} else 2


if __name__ == "__main__":
    if os.name == "posix":
        def interrupted(_signal, _frame):
            raise RuntimeError("activation interrupted; attempting bounded cleanup")
        signal.signal(signal.SIGTERM, interrupted)
    raise SystemExit(main())
