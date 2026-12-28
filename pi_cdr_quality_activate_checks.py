"""Parse raw GitHub/Jest/app results used by the sealed D-027 evidence contract."""
from __future__ import annotations

from pathlib import Path


def raw(entry):
    from pi_cdr_quality_activate_evidence import checked, read
    return read(checked(entry))


def merged_pr(value: dict, repository: str, target: str) -> str:
    if (value.get("state") != "closed" or value.get("merged") is not True
            or value.get("merge_commit_sha") != target or value.get("base", {}).get("ref") != "main"
            or value.get("base", {}).get("repo", {}).get("full_name") != repository
            or not value.get("number") or not value.get("merged_at")):
        raise ValueError("raw GitHub pull request does not prove the reviewed main merge")
    return value["head"]["sha"]


def completed_checks(document: dict, commit: str) -> dict:
    rows = document.get("check_runs")
    if not isinstance(rows, list) or document.get("total_count") != len(rows):
        raise ValueError("complete raw check-run response required; paginate before sealing")
    result = {}
    for row in sorted(rows, key=lambda row: int(row["id"])):
        if row.get("head_sha") != commit:
            raise ValueError("check run is not an exact-head result")
        if row.get("app", {}).get("slug") != "github-actions":
            continue
        result[row["name"]] = "SUCCESS" if row.get("status") == "completed" and row.get("conclusion") == "success" else "PENDING_OR_FAILED"
    return result


def producer_review_checks(value: dict, target: str, *, runtime_checks: set) -> None:
    proof = value["evidence"]
    pr = raw(proof["pull_request"])
    head = merged_pr(pr, "yanniedog/AR-local", target)
    if head != value["head_commit"]:
        raise ValueError("CI summary head differs from raw merged pull request")
    protection = raw(proof["protection"])
    status_rule = protection.get("required_status_checks") or {}
    required = set(status_rule.get("contexts") or []) | {c["context"] for c in status_rule.get("checks") or []}
    # Export GET branches/main/rules into {"rules": <raw-array>} so the object
    # envelope remains compatible with bounded evidence JSON reads.
    rules = raw(proof["rules"])
    if not isinstance(rules.get("rules"), list):
        raise ValueError("raw effective branch rules are required")
    for rule in rules["rules"]:
        if rule.get("type") == "required_status_checks":
            required.update(c["context"] for c in rule["parameters"]["required_status_checks"])
    if "bot-feedback-gate" not in required:
        raise ValueError("raw branch protection does not require the universal review gate")
    checks = completed_checks(raw(proof["check_runs"]), head)
    statuses = raw(proof["statuses"])
    if statuses.get("sha") != head or statuses.get("total_count") != len(statuses.get("statuses", [])):
        raise ValueError("complete exact-head raw commit statuses are required")
    for row in reversed(statuses["statuses"]):
        checks[row["context"]] = "SUCCESS" if row.get("state") == "success" else "PENDING_OR_FAILED"
    # Product CI is substantive for this runtime-changing deployment even when
    # repository branch protection only makes the universal gate required.
    required.update(runtime_checks)
    if set(value["required_checks"]) != required or any(checks.get(name) != "SUCCESS" for name in required):
        raise ValueError("raw exact-head checks do not satisfy effective protection and producer CI")
    document = raw(proof["review_threads"])
    reviewed = document["data"]["repository"]["pullRequest"]
    threads = reviewed["reviewThreads"]
    if (reviewed.get("number") != pr["number"] or reviewed.get("headRefOid") != head
            or threads.get("pageInfo", {}).get("hasNextPage") is not False
            or not isinstance(threads.get("nodes"), list) or threads.get("totalCount") != len(threads["nodes"])
            or any(row.get("isResolved") is not True for row in threads["nodes"])):
        raise ValueError("raw complete review threads do not prove exact-head closure")


def producer_checks(value: dict, target: str) -> None:
    # Legacy D-027 remains unchanged. Genuine owner-local policy must call
    # producer_review_checks with the actual protected checks and real ARM receipt.
    producer_review_checks(value, target, runtime_checks={"payload builder (pytest)", "process liveness (Windows)"})

def app_checks(value: dict, canary: dict) -> None:
    from pi_cdr_quality_activate_evidence import checked, read
    app_commit = value["app_commit"]
    head = merged_pr(raw(value["pull_request"]), "yanniedog/AR-app", app_commit)
    checks = completed_checks(raw(value["mobile_ci"]), head)
    if checks.get("mobile-ci") != "SUCCESS":
        raise ValueError("raw mobile-ci did not complete successfully for the merged app")
    jest = raw(value["revision_reader"])
    if (jest.get("success") is not True or jest.get("numFailedTests") != 0
            or jest.get("numFailedTestSuites") != 0 or jest.get("numRuntimeErrorTestSuites") != 0
            or jest.get("numPassedTests", 0) < 1 or not jest.get("testResults")):
        raise ValueError("complete successful raw Jest results are required")
    suites = {Path(row["name"].replace("\\", "/")).name: row for row in jest["testResults"]}
    required = {"payloadRevision.test.ts": 5, "store.payloadRevision.test.ts": 6, "payloadAccounting.test.ts": 4}
    for name, minimum in required.items():
        suite = suites.get(name) or {}
        assertions = suite.get("assertionResults") or []
        if suite.get("status") != "passed" or len(assertions) < minimum or any(row.get("status") != "passed" for row in assertions):
            raise ValueError("Jest lacks completed revision preservation, rejection and accounting cases")
    private_app_payload_checks(value, canary)


def private_app_payload_checks(value: dict, canary: dict) -> None:
    """Real private app acquisition/asset verification, independent of test counts."""
    from pi_cdr_quality_activate_evidence import checked, read
    app_commit = value["app_commit"]
    audit = raw(value["headless_audit"])
    manifest_path = checked(canary["candidate_manifest"])
    manifest = read(manifest_path)
    if (audit.get("schema_version") != 1 or audit.get("status") not in {"PASS", "WARN"}
            or audit.get("app_commit") != app_commit or audit.get("app_worktree_clean") is not True
            or audit.get("run_date") != canary["run_date"]
            or audit.get("manifest_sha256") != canary["candidate_manifest"]["sha256"]
            or audit.get("acquisition") != "private_candidate" or audit.get("publication_verified") is not False
            or audit.get("manifest_url") is not None or audit.get("dates_index_sha256") is not None
            or not audit.get("checks") or any(row.get("status") not in {"pass", "warn"} for row in audit["checks"])):
        raise ValueError("app audit does not prove the exact private canary payload")
    from cdr_product_evidence_acceptance import verified_inventory, validate_private_app_receipt
    assets, optional = verified_inventory(manifest_path.parent,manifest,canary['candidate_manifest']['sha256'])
    if optional is not None:
        validate_private_app_receipt(audit.get('optional_product_evidence'),manifest,
                                     canary['candidate_manifest']['sha256'],assets)
    if set(audit.get("assets", {})) != set(assets):
        raise ValueError("app audit asset inventory differs from the candidate")
    for name, descriptor in assets.items():
        observed = audit["assets"][name]
        if observed.get("status") != "PASS" or any(observed.get(k) != descriptor[k] for k in ("sha256", "bytes")):
            raise ValueError("app audit did not verify every candidate asset")

def unchanged_canary_gates(binding: dict, *, target: str, generation: str, snapshot: str, completed_at: str) -> None:
    """Retain six existing genuine root gates, using their existing evaluator.

    Only the old mocked producer-contracts/stable-app test mechanisms are
    replaced by genuine exact source/reader evidence. No hosted rehearsal can
    stand in for an actual candidate shadow ingest, physical device, or public
    candidate bytes. Missing original gate evidence stays HOLD.
    """
    from pi_cdr_quality_activate_evidence import checked
    from pi_canary_acceptance import CANDIDATE_GENERATION_RE,SHA256_RE
    from pi_canary_acceptance_assemble import evaluate_gate_evidence
    required={'preservation_restore','historical_integrity','shadow_ingest',
              'candidate_emulator_matrix','candidate_device_matrix','public_candidate_bytes'}
    if (binding.get('schema')!='ar-local-genuine-unchanged-canary-gates-v1'
            or binding.get('target_commit')!=target or binding.get('candidate_generation')!=generation
            or binding.get('preservation_snapshot_sha256')!=snapshot
            or not CANDIDATE_GENERATION_RE.fullmatch(generation) or not SHA256_RE.fullmatch(snapshot)
            or set(binding.get('gates',{}))!=required):
        raise ValueError('actual existing root canary gate bindings incomplete')
    for name in sorted(required):
        ref=binding['gates'][name]
        path=checked(ref)
        passed,reason=evaluate_gate_evidence(path,expected_gate=name,expected_commit=target,
            expected_candidate_generation=generation,expected_preservation_snapshot_sha256=snapshot,
            latest_completed_at=completed_at)
        if not passed:raise ValueError(f'existing genuine root gate {name}: {reason}')

def local_canonical_restore_checks(binding: dict, *, target: str, previous: str,
                                   site_previous: str, generation: str, protected: dict, completed_at: str) -> None:
    """Local-only actual canonical recovery; no physical boot or public-UI claim.

    Uses actual existing snapshot/restore receipts and the existing validator.
    Root-approved actual storage-preflight and immutable files establish the
    canonical method. No physical-device/public-release evidence is inferred.
    """
    from pi_cdr_quality_activate_evidence import checked, read
    from ar_local_restore_verification import validate_restore_acceptance
    from ar_local_backup_policy import record_is_fresh
    from datetime import datetime
    if (binding.get('schema')!='ar-local-local-canonical-restore-v1'
            or binding.get('target_commit')!=target or binding.get('previous_commit')!=previous
            or binding.get('site_previous_commit')!=site_previous or binding.get('generation_id')!=generation
            or set(binding.get('evidence',{}))!={'backup_receipt','snapshot_manifest','restore_acceptance','storage_preflight'}):
        raise ValueError('actual local recovery binding incomplete')
    refs=binding['evidence']
    receipt=read(checked(refs['backup_receipt']))
    manifest=read(checked(refs['snapshot_manifest']))
    restore=read(checked(refs['restore_acceptance']))
    storage=read(checked(refs['storage_preflight']))
    mount=storage.get('mount')
    plan_fields=('plan_document_id','plan_version','plan_git_commit','plan_sha256','plan_raw_sha256')
    if (storage.get('ok') is not True or storage.get('findings')!=[] or storage.get('plan_document',{}).get('ok') is not True
            or not isinstance(mount,dict) or not all(mount.get(k) for k in ('mountpoint','source','device','fstype'))
            or 'rw' not in mount.get('options','').split(',')
            or any(not manifest.get(k) or any(row.get(k)!=manifest[k] for row in (receipt,restore,storage)) for k in plan_fields)
            or any(storage.get(k)!=manifest['source_paths'][v] for k,v in (('repo','repo'),('site_repo','site_repo'),('data_root','data')))):
        raise ValueError('actual canonical backup storage/controlled plan authority differs')
    sealed_time=datetime.fromisoformat(completed_at)
    if (sealed_time.tzinfo is None or not record_is_fresh(storage,36,sealed_time)
            or not record_is_fresh(receipt,36,sealed_time) or not record_is_fresh(restore,192,sealed_time)
            or not (datetime.fromisoformat(receipt['created_at'])<=datetime.fromisoformat(restore['created_at'])<=sealed_time)):
        raise ValueError('actual local backup/restore receipt is stale or out of order')
    digest=refs['snapshot_manifest']['sha256']
    if (any(row.get('result')!='PASS' or row.get('schema_version')!=1
            or row.get('candidate_code_sha')!=previous for row in (receipt,manifest,restore))
            or not receipt.get('snapshot_id') or any(row.get('snapshot_id')!=receipt['snapshot_id'] for row in (manifest,restore))
            or receipt.get('manifest_sha256')!=digest or restore.get('manifest_sha256')!=digest
            or restore.get('restore_acceptance_version')!=1 or restore.get('scratch_retained') is not False):
        raise ValueError('actual snapshot/restore baseline or manifest identity differs')
    repos=manifest['repositories']
    if any(repos[name].get('commit')!=commit or repos[name].get('clean') is not True
           for name,commit in (('ar_local',previous),('site',site_previous))):
        raise ValueError('actual snapshot does not bind both clean predecessors')
    result=validate_restore_acceptance(restore,manifest,previous)
    if result.get('ok') is not True:raise ValueError('actual restored file set/SQLite/ledger acceptance failed')
    selected=restore['checks']['selected_observation']
    if selected.get('generation_id')!=generation:
        raise ValueError('actual restored selected observation differs')
    entries={row['path']:row for row in manifest['files']}
    if len(entries)!=len(manifest['files']) or not protected or any(
            entries.get('data/'+name,{}).get('sha256')!=digest for name,digest in protected.items()):
        raise ValueError('actual backup omitted or mismatched protected production evidence')

def local_code_bundle_checks(binding: dict, *, target: str, previous: str, site_target: str,
                             site_previous: str, generation: str) -> None:
    """Original D-027 complete code bundles, never a claim of data/Drive restore."""
    from pi_cdr_quality_activate_evidence import checked,read
    from pi_cdr_quality_activate import git
    expected={'producer_candidate':target,'producer_predecessor':previous,
              'site_candidate':site_target,'site_predecessor':site_previous}
    if (binding.get('schema')!='ar-local-local-code-rollback-v1'
            or any(binding.get(k)!=v for k,v in (('target_commit',target),('previous_commit',previous),('site_target_commit',site_target),('site_previous_commit',site_previous),('generation_id',generation)))
            or set(binding.get('evidence',{}))!=set(expected)):
        raise ValueError('exact local code rollback bundles missing')
    for name,commit in expected.items():
        entry=binding['evidence'][name];p=checked(entry)
        proof=read(checked(entry['verification']))
        if (proof.get('schema')!='ar-local-bundle-import-closure-v1' or proof.get('result')!='EXACT_IMMUTABLE_RELEASE_INPUT'
                or proof.get('object_closure')!='FRESH_STANDALONE_IMPORT_VERIFIED' or proof.get('commit')!=commit
                or proof.get('bundle_sha256')!=entry['sha256'] or proof.get('project')!=('ar-local' if name.startswith('producer') else 'website')):
            raise ValueError('actual complete standalone bundle import evidence differs')
        with p.open('rb') as f:
            if f.readline(128) not in (b'# v2 git bundle\n',b'# v3 git bundle\n'):raise ValueError('invalid actual standalone code bundle')
            total=0;heads=[]
            while True:
                row=f.readline(4096);total+=len(row)
                if total>65536 or not row:raise ValueError('actual bundle header exceeds bounds')
                if row==b'\n':break
                if row.startswith(b'@'):
                    if row!=b'@object-format=sha1\n':raise ValueError('unsupported filtered or alternate code bundle')
                elif row.startswith(b'-'):raise ValueError('thin code bundle is not standalone rollback')
                else:heads.append(row)
            if heads!=[(commit+' HEAD\n').encode()]:raise ValueError('actual bundle does not bind the sole exact commit')
        repo=Path('/srv/ar-local/AR-local' if name.startswith('producer') else '/srv/ar-local/australianrates')
        if git(repo,'bundle','list-heads',p).splitlines()!=[f'{commit} HEAD']:raise ValueError('actual code bundle ref differs')
        git(repo,'bundle','verify',p)
