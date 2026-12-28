"""Genuine retained-source qualification without invoking the legacy suite."""
from __future__ import annotations
import gzip,json,os,sys
from pathlib import Path

def check(source,production,data,operation):
    source,production,data,operation=map(Path,(source,production,data,operation))
    if os.geteuid()==0 or not os.statvfs(data).f_flag&os.ST_RDONLY:raise ValueError('actual ordinary read-only data root required')
    sys.path.insert(0,str(source))
    from pi_cdr_quality_activate import current_state,protected_files,source_files,build_canary_payload,clean_commit
    from pi_cdr_quality_activate_evidence import source_acceptance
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
        source_acceptance(report,generation,{}) # no unreviewed historical dispositions or cache
        current=next(row for row in report['sources'] if row.get('generation_id')==generation)
        if current['run_date']!=run_date:raise ValueError('selected date differs')
        output=operation/'payload';manifest=build_canary_payload(data,exports,output,current);validate_manifest(manifest,output)
        if manifest.get('enc'):raise ValueError('private candidate payload unexpectedly encrypted')
        core=json.loads(gzip.decompress((output/manifest['files']['core']['name']).read_bytes()))
        if reconcile_public_core(core,report['capture']['coverage']):raise ValueError('real source accounting differs')
        for section in SECTIONS:
            rows=((core.get('sections') or {}).get(section) or {}).get('rates') or []
            if rate_rows_digest(rows)!=current['published_rate_digests'][section]:raise ValueError('actual source rate digest differs')
        details=json.loads(gzip.decompress((output/manifest['files']['details']['name']).read_bytes()))
        exported=json.loads(read_source_bytes(exports/'dashboard-cache'/run_date/'banks.json',512*1024**2));products=exported['products']
        hints={section:{'rates':[row for row in exported.get('rates') or [] if row.get('dataset')==section and section_filter(section,row,require_absolute=False)]} for section in SECTIONS}
        expected=build_details(products,exports=exports);apply_detail_standardization(products,expected,hints);attach_decision_facts(expected,hints,run_date)
        if canonical_digest(details['products'])!=canonical_digest(expected):raise ValueError('actual source product details differ')
        if protected_files(data)!=before or source_files(source)!=files or clean_commit(source)!=target:raise ValueError('actual protected source changed')
        require_controls(data,controls,predecessor);require_predecessor(production,predecessor)
        result={'status':'PASS_GENUINE_RETAINED_SOURCE','target_commit':target,'run_date':run_date,'generation_id':generation,'section_rate_digests':current['published_rate_digests'],'details_sha256':canonical_digest(expected),'app_native_financial':False,'live_deployment_authority':False}
        with (operation/'retained-source-result.json').open('x',encoding='utf-8') as f:json.dump(result,f,sort_keys=True);f.flush();os.fsync(f.fileno())
        return result
if __name__=='__main__':
    print(json.dumps(check(*sys.argv[1:]),sort_keys=True))
