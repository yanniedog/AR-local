"""Single ordinary-owner standalone code bundle proof for the local D-027 transaction."""
from __future__ import annotations
import hashlib,json,os,shutil,stat,subprocess
from pathlib import Path
from pi_cdr_quality_local_checkout import ENV,private_write,private_read,private_path

def need(value,message):
    if not value:raise ValueError(message)

def git(repo,*args,local=False):
    return subprocess.run(['/usr/bin/git','--no-replace-objects','--no-optional-locks','-c','core.hooksPath=/dev/null','-c','maintenance.auto=false','-c','protocol.allow=never','-c','protocol.file.allow='+('always' if local else 'never'),'-C',str(repo),*map(str,args)],env=ENV,stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=300).stdout

def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def map_digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def raw_map(repo,commit):
    from pi_ci_release import relative
    rows=git(repo,'ls-tree','-rz',commit).split(b'\0');need(rows.pop()==b'','actual tree inventory truncated')
    entries={};objects=[]
    for row in rows:
        header,name=row.split(b'\t',1);mode,kind,oid=header.split();name=os.fsdecode(name);relative(name)
        need(mode in (b'100644',b'100755') and kind==b'blob' and name not in entries,'unsupported actual tree entry')
        entries[name]=(mode,oid);objects.append(oid)
    body=subprocess.run(['/usr/bin/git','--no-replace-objects','-C',str(repo),'cat-file','--batch'],env=ENV,input=b'\n'.join(objects)+b'\n',capture_output=True,check=True,timeout=300).stdout
    need(len(body)<=256*1024**2,'actual raw code inventory exceeds bound')
    result={};offset=0
    for name,(mode,oid) in entries.items():
        end=body.index(b'\n',offset);header=body[offset:end].split();need(header[:2]==[oid,b'blob'],'actual object identity differs')
        size=int(header[2]);raw=body[end+1:end+1+size]
        need(len(raw)==size and hashlib.sha1(f'blob {size}\0'.encode()+raw).hexdigest().encode()==oid,'actual raw object hash differs')
        result[name]=hashlib.sha256(raw).hexdigest();offset=end+size+2
    need(offset==len(body) and result,'actual source inventory incomplete')
    return result

def prepare(repo,commit,expected,directory,label):
    """Reuse exact prior proof if present; otherwise import this one bundle once."""
    need(os.geteuid()!=0 and directory.is_dir() and directory.stat().st_uid==os.geteuid() and not directory.stat().st_mode&0o077,'ordinary private bundle directory required')
    need(repo.resolve()==repo and git(repo,'rev-parse','HEAD').decode().strip()==commit,'exact source checkout required')
    bundle=directory/(label+'.bundle');proof=directory/(label+'.verification.json')
    if bundle.exists() or proof.exists():
        private_path(bundle);observed=private_read(proof)
        need(observed.get('schema')=='ar-local-owner-bundle-closure-v1' and observed.get('commit')==commit and observed.get('bundle_sha256')==digest(bundle) and observed.get('source_files_sha256')==map_digest(expected) and observed.get('result')=='FRESH_STANDALONE_IMPORT_VERIFIED','existing exact complete bundle proof differs')
    else:
        git(repo,'bundle','create',bundle,'HEAD');bundle.chmod(0o400)
        need(git(repo,'bundle','list-heads',bundle).decode().splitlines()==[commit+' HEAD'],'actual sole bundle HEAD differs')
        store=directory/(label+'.verify.git');store.mkdir(mode=0o700)
        try:
            git(store,'init','--bare','--template=/dev/null')
            git(store,'bundle','verify',bundle)
            git(store,'fetch','--no-tags','--no-write-fetch-head',bundle,'HEAD',local=True)
            objects=git(store,'rev-list','--objects','--missing=print',commit).splitlines()
            need(objects and not any(row.startswith(b'?') for row in objects),'actual standalone object closure incomplete')
            need(raw_map(store,commit)==expected,'actual standalone raw tree differs from reviewed source')
            observed={'schema':'ar-local-owner-bundle-closure-v1','result':'FRESH_STANDALONE_IMPORT_VERIFIED','commit':commit,'bundle_sha256':digest(bundle),'source_files_sha256':map_digest(expected),'source_files':len(expected),'objects':len(objects)}
            private_write(proof,observed)
        finally:
            need(store.resolve()==store and store.parent==directory and store.stat().st_uid==os.geteuid(),'unexpected verification store custody')
            shutil.rmtree(store)
    return {'path':str(bundle),'sha256':digest(bundle),'verification':{'path':str(proof),'sha256':digest(proof)}}
