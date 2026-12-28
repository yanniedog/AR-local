"""Shared actual published-core decoder for controller and native rehearsal service."""
from __future__ import annotations
import gzip,hashlib,json,os,sys,stat,io
from pathlib import Path

def bounded(path,maximum):
    path=Path(path)
    if path.resolve()!=path:raise ValueError('noncanonical evidence path')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as f:
        a=os.fstat(f.fileno());b=path.lstat()
        if not stat.S_ISREG(a.st_mode) or a.st_size>maximum or (a.st_dev,a.st_ino)!=(b.st_dev,b.st_ino):raise ValueError('evidence identity or bound differs')
        raw=f.read(maximum+1);c=os.fstat(f.fileno())
        if len(raw)!=a.st_size or len(raw)>maximum or (a.st_dev,a.st_ino,a.st_size,a.st_mtime_ns)!=(c.st_dev,c.st_ino,c.st_size,c.st_mtime_ns):raise ValueError('evidence changed')
        return raw

def qualify(candidate,manifest,core):
    control=Path(__file__).resolve().parent
    sys.path.insert(0,str(control))
    from sandbox_boundary import require_worker_scope
    candidate=Path(candidate).resolve();manifest=Path(manifest);p=Path(core)
    require_worker_scope(candidate,manifest.parent,control)
    sys.path.insert(0,str(candidate))
    from app_payload_revisions_state import validate_manifest,decode_document
    from app_payload_contracts import validate_coverage
    from cdr_quality_accounting import reconcile_public_core,rate_rows_digest
    m=decode_document(bounded(manifest,2*1024*1024));validate_manifest(m)
    # Validate actual complete build-root assets, not a self-consistent supplied pair.
    total=0
    for item in manifest.parent.iterdir():
        st=item.lstat()
        if item.is_symlink() or not stat.S_ISREG(st.st_mode) or st.st_size>64*1024*1024:raise ValueError('publication asset scope/bound differs')
        total+=st.st_size
        if total>256*1024*1024:raise ValueError('publication root aggregate exceeds bound')
    validate_manifest(m,manifest.parent)
    entry=m['files']['core'];compressed=bounded(p,64*1024*1024)
    if p.parent!=manifest.parent or p.name!=entry['name'] or entry['bytes']!=len(compressed) or entry['sha256']!=hashlib.sha256(compressed).hexdigest():raise ValueError('core differs from real manifest')
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as f:raw=f.read(64*1024*1024+1)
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
    return {'run_date':c['run_date'],'source_observation':{k:m['source_observation'][k] for k in ('generation_id','observation_date','observation_state','contract_digest','source_path')},'sections':{k:{'rows':len(v['rates']),'rate_digest':rate_rows_digest(v['rates'])} for k,v in c['sections'].items()}}
if __name__=='__main__':print(json.dumps(qualify(*sys.argv[1:]),sort_keys=True))
