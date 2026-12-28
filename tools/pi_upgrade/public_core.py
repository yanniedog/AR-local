"""Shared actual published-core decoder for controller and native rehearsal service."""
from __future__ import annotations
import gzip,hashlib,json,sys
from pathlib import Path

def qualify(candidate,manifest,core):
    candidate=Path(candidate).resolve();sys.path.insert(0,str(candidate))
    from app_payload_revisions_state import validate_manifest,decode_document
    from app_payload_contracts import validate_coverage
    from cdr_quality_accounting import reconcile_public_core,rate_rows_digest
    m=decode_document(Path(manifest).read_bytes());validate_manifest(m)
    p=Path(core);entry=m['files']['core']
    if entry['bytes']!=p.stat().st_size or entry['sha256']!=hashlib.sha256(p.read_bytes()).hexdigest():raise ValueError('core differs from real manifest')
    with gzip.open(p,'rb') as f:raw=f.read(64*1024*1024+1)
    if len(raw)>64*1024*1024:raise ValueError('core expansion exceeds bound')
    def unique(pairs):
        d={}
        for key,value in pairs:
            if key in d:raise ValueError('duplicate core field')
            d[key]=value
        return d
    c=json.loads(raw,object_pairs_hook=unique,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('nonfinite core value')))
    if c['run_date']!=m['run_date']:raise ValueError('core date differs')
    validate_coverage(c['coverage'])
    if reconcile_public_core(c,c['coverage']['payload_accounting']):raise ValueError('published core accounting differs')
    return {'run_date':c['run_date'],'observation_state':m['source_observation']['observation_state'],'sections':{k:{'rows':len(v['rates']),'rate_digest':rate_rows_digest(v['rates'])} for k,v in c['sections'].items()}}
if __name__=='__main__':print(json.dumps(qualify(*sys.argv[1:]),sort_keys=True))
