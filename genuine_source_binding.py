"""Verify actual retained-source and resource receipts for a future genuine seal.

Runs only as the existing ordinary read-only verifier; never imports candidate
code as root. This scoped proof is not a deployment or final admission receipt.
"""
from __future__ import annotations
import os,re,sys
from pathlib import Path

def verify(binding_path, binding_sha256, resources_path, resources_sha256, *, source,production,data,operation,target,previous):
    if os.geteuid()==0:raise ValueError('genuine source evidence requires ordinary verifier')
    from pi_cdr_quality_activate_evidence import checked,read,sha,relative,source_acceptance
    from pi_cdr_quality_activate import source_files,protected_files,clean_commit
    from pi_cdr_quality_runtime_state import require_controls,require_predecessor
    from pi_cdr_quality_resources import require_receipt
    from app_payload_revisions_state import validate_manifest
    binding=read(checked({'path':str(binding_path),'sha256':binding_sha256}));res=read(checked({'path':str(resources_path),'sha256':resources_sha256}))
    source,production,data,operation=map(Path,(source,production,data,operation))
    if (binding.get('schema')!='ar-local-genuine-source-binding-v1' or binding.get('scope')!='actual_retained_source_only'
            or binding.get('target_commit')!=target or binding.get('previous_commit')!=previous
            or any(binding.get(k)!=str(p) for k,p in (('source_root',source),('production_root',production),('data_root',data),('operation_root',operation)))):
        raise ValueError('source receipt does not bind exact operation and commits')
    if any(not p.is_absolute() or p.resolve()!=p for p in (source,production,data,operation)):
        raise ValueError('noncanonical genuine source roots')
    python=binding.get('python') or {}
    if python.get('path')!=str(Path(sys.executable).absolute()) or python.get('sha256')!=sha(Path(sys.executable).resolve()):
        raise ValueError('actual genuine worker interpreter differs')
    cgroup=binding.get('native_cgroup','')
    if not re.fullmatch(r'0::/system\.slice/ar-local-quality-canary-[0-9a-f]{12}\.service',cgroup) or res.get('cgroup')!='/sys/fs/cgroup'+cgroup[3:] or res.get('command')!=binding.get('worker_command'):
        raise ValueError('genuine worker and actual resource owner differ')
    profile='allocation-v1' if res.get('schema')=='ar-local-quality-resources-v6' else 'legacy'
    require_receipt(res,expected_operation=operation,expected_commit=target,expected_profile=profile,
                    expected_canary_minutes=res['limits']['canary_minutes'],record_host_swap_out=True)
    report_path=checked(binding['source_audit']);manifest_path=checked(binding['candidate_manifest'])
    if not report_path.is_relative_to(operation/'source-audit') or manifest_path!=operation/'payload/manifest.json':raise ValueError('source/payload evidence escapes operation')
    dispositions={};entry=binding.get('historical_dispositions')
    if entry is not None:
        p=checked(entry)
        if p!=relative(source,'docs/evidence/cdr-quality-20260912/historical-dispositions.json') or binding['source_files'].get(p.relative_to(source).as_posix())!=entry['sha256']:
            raise ValueError('historical dispositions not exact reviewed source')
        dispositions=read(p)
    report=read(report_path);source_acceptance(report,binding['generation_id'],dispositions)
    manifest=read(manifest_path);validate_manifest(manifest,manifest_path.parent)
    if manifest.get('run_date')!=binding['run_date'] or manifest.get('source_observation',{}).get('generation_id')!=binding['generation_id']:
        raise ValueError('actual candidate payload differs from verified observation')
    if clean_commit(source)!=target or clean_commit(production)!=previous or source_files(source)!=binding['source_files'] or protected_files(data)!=binding['protected_files']:
        raise ValueError('actual candidate or protected source changed since qualification')
    require_controls(data,binding['publication_controls'],binding['rollback_contract']);require_predecessor(production,binding['rollback_contract'])
    return {'result':'PASS_GENUINE_SOURCE_RESOURCE_SCOPED','target_commit':target,'previous_commit':previous,'run_date':binding['run_date'],'generation_id':binding['generation_id'],'core_sha256':manifest['files']['core']['sha256'],'manifest_sha256':binding['candidate_manifest']['sha256']}
