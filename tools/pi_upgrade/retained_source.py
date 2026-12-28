"""Genuine retained-source qualification without invoking the legacy suite."""
from __future__ import annotations
import gzip,hashlib,json,os,stat,sys
from datetime import datetime,timezone
from pathlib import Path

CORE_EXPANDED_LIMIT=64*1024*1024
DETAILS_EXPANDED_LIMIT=256*1024*1024
ASSET_COMPRESSED_LIMIT=64*1024*1024

def _unique(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise ValueError('duplicate generated JSON member')
        result[key]=value
    return result

def _asset_json(root,entry,expanded_limit):
    # Check actual descriptor and compressed-size ceiling before allocating.
    # Read through one no-follow descriptor; hash in blocks, then bound the
    # expansion from the exact same file identity. No unbounded gzip.decompress.
    name=entry['name'];size=entry['bytes'];expected=entry['sha256']
    if not isinstance(name,str) or Path(name).name!=name or type(size) is not int or not 0<size<=ASSET_COMPRESSED_LIMIT:raise ValueError('invalid generated asset bound')
    path=root/name
    if path.resolve()!=path or path.is_symlink():raise ValueError('generated asset path escapes output')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    with os.fdopen(fd,'rb') as compressed:
        before=os.fstat(compressed.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size!=size:raise ValueError('generated compressed size differs')
        digest=hashlib.sha256()
        for block in iter(lambda:compressed.read(1024*1024),b''):digest.update(block)
        if digest.hexdigest()!=expected:raise ValueError('generated compressed SHA differs')
        compressed.seek(0)
        with gzip.GzipFile(fileobj=compressed,mode='rb') as stream:raw=stream.read(expanded_limit+1)
        after=os.fstat(compressed.fileno());entry_now=path.lstat()
        identity=lambda info:(info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)
        if len(raw)>expanded_limit or not stat.S_ISREG(entry_now.st_mode) or identity(before)!=identity(after) or identity(after)!=identity(entry_now):raise ValueError('generated asset expansion exceeds limit or bytes changed')
    return json.loads(raw,object_pairs_hook=_unique,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('non-finite generated JSON number')))

def check(source,production,data,operation,dispositions_sha256=None):
    source,production,data,operation=map(Path,(source,production,data,operation))
    # The shared trusted launcher must establish real isolation; the worker
    # does not grant it to itself. -I excludes the script directory, so import
    # only the reviewed sibling scope helper before the candidate path.
    trusted=Path(__file__).resolve().parent
    sys.path.insert(0,str(trusted))
    from sandbox_boundary import require_worker_scope
    require_worker_scope(source,production,data,trusted)
    if operation.resolve()!=operation or not operation.is_dir() or operation.stat().st_uid!=os.geteuid() or operation.stat().st_mode&0o077 or not os.access(operation,os.W_OK):raise ValueError('private writable operation required')
    sys.path.insert(0,str(source))
    from pi_cdr_quality_activate import current_state,protected_files,source_files,build_canary_payload,clean_commit
    from pi_cdr_quality_activate_evidence import source_acceptance,record,read,relative,sha
    from pi_cdr_quality_read_io import require_dropbehind_reads
    from pi_cdr_quality_runtime_state import control_state,rollback_contract,require_controls,require_predecessor
    from cdr_quality_audit import audit
    from cdr_quality_accounting import SECTIONS,reconcile_public_core,rate_rows_digest,canonical_digest
    from app_payload_revisions_state import validate_manifest
    from app_payload_details import build_details
    from app_payload_common import section_filter
    from app_payload_detail_standardize import apply_detail_standardization
    from app_payload_decision_facts import attach_decision_facts
    from cdr_quality_sources import read_source_bytes
    with require_dropbehind_reads():
        target=clean_commit(source); before=protected_files(data); files=source_files(source)
        controls=control_state(data); predecessor=rollback_contract(source,production)
        require_controls(data,controls,predecessor);require_predecessor(production,predecessor)
        run_date,generation,exports=current_state(data)
        report=audit(data,run_date,scrub=True,public=False,audit_root=operation/'source-audit')
        if report['capture']['status']!='PASS':raise ValueError('real selected capture did not pass')
        dispositions={};disposition_ref=None
        if dispositions_sha256 is not None:
            dp=relative(source,'docs/evidence/cdr-quality-20260912/historical-dispositions.json');disposition_ref=record(dp)
            if disposition_ref['sha256']!=dispositions_sha256:raise ValueError('reviewed historical dispositions changed')
            dispositions=read(dp)
        source_acceptance(report,generation,dispositions)
        current=next(row for row in report['sources'] if row.get('generation_id')==generation)
        if current['run_date']!=run_date:raise ValueError('selected date differs')
        output=operation/'payload';manifest=build_canary_payload(data,exports,output,current);validate_manifest(manifest,output)
        if manifest.get('enc'):raise ValueError('private candidate payload unexpectedly encrypted')
        core=_asset_json(output,manifest['files']['core'],CORE_EXPANDED_LIMIT)
        if reconcile_public_core(core,report['capture']['coverage']):raise ValueError('real source accounting differs')
        for section in SECTIONS:
            rows=((core.get('sections') or {}).get(section) or {}).get('rates') or []
            if rate_rows_digest(rows)!=current['published_rate_digests'][section]:raise ValueError('actual source rate digest differs')
        details=_asset_json(output,manifest['files']['details'],DETAILS_EXPANDED_LIMIT)
        exported_bytes=read_source_bytes(exports/'dashboard-cache'/run_date/'banks.json',512*1024**2)
        banks_sha256=hashlib.sha256(exported_bytes).hexdigest()
        exported=json.loads(exported_bytes);del exported_bytes
        products=exported['products']
        hints={section:{'rates':[row for row in exported.get('rates') or [] if row.get('dataset')==section and section_filter(section,row,require_absolute=False)]} for section in SECTIONS}
        expected=build_details(products,exports=exports);apply_detail_standardization(products,expected,hints);attach_decision_facts(expected,hints,run_date)
        if canonical_digest(details['products'])!=canonical_digest(expected):raise ValueError('actual source product details differ')
        if protected_files(data)!=before or source_files(source)!=files or clean_commit(source)!=target:raise ValueError('actual protected source changed')
        require_controls(data,controls,predecessor);require_predecessor(production,predecessor)
        observation={'generation_id':generation,'observation_date':run_date,'observation_state':current['observation_state'],'contract_digest':current['contract_digest'],'source_path':current['key']}
        if manifest.get('source_observation')!=observation:raise ValueError('generated candidate manifest observation identity differs from exact audited source')
        from pi_cdr_quality_activate_evidence import sha
        latest=read(operation/'source-audit/latest.json')
        source_report=relative(operation/'source-audit',latest['path'])
        binding={'schema':'ar-local-genuine-source-binding-v1','scope':'actual_retained_source_only','target_commit':target,'previous_commit':clean_commit(production),'run_date':run_date,'generation_id':generation,'source_root':str(source),'production_root':str(production),'data_root':str(data),'operation_root':str(operation),'source_files':files,'protected_files':before,'publication_controls':controls,'rollback_contract':predecessor,'source_audit':record(source_report),'historical_dispositions':disposition_ref,'candidate_manifest':record(output/'manifest.json'),'python':{'path':str(Path(sys.executable).absolute()),'sha256':sha(Path(sys.executable).resolve())},'worker_command':[os.fsdecode(v) for v in Path('/proc/self/cmdline').read_bytes().split(b'\0') if v],'native_cgroup':Path('/proc/self/cgroup').read_text().strip(),'completed_at':datetime.now(timezone.utc).isoformat()}
        with (operation/'live-source-binding.json').open('x',encoding='utf-8') as f:json.dump(binding,f,sort_keys=True);f.flush();os.fsync(f.fileno())
        result={'status':'PASS_GENUINE_RETAINED_SOURCE','target_commit':target,'run_date':run_date,'generation_id':generation,'source_observation':observation,'export_root':str(exports),'banks_sha256':banks_sha256,'section_rate_digests':{section:current['published_rate_digests'][section] for section in SECTIONS},'candidate_manifest_sha256':sha(output/'manifest.json'),'candidate_core_sha256':manifest['files']['core']['sha256'],'details_sha256':canonical_digest(expected),'app_native_financial':False,'live_deployment_authority':False}
        with (operation/'retained-source-result.json').open('x',encoding='utf-8') as f:json.dump(result,f,sort_keys=True);f.flush();os.fsync(f.fileno())
        return result
if __name__=='__main__':
    print(json.dumps(check(*sys.argv[1:]),sort_keys=True))
