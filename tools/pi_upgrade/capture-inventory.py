#!/usr/bin/env python3
"""Seal/verify one genuine completed, job-local native ARM capture. Never creates data."""
import hashlib,json,os,stat,sys
from pathlib import Path

LIMIT=8*1024**3
MAX_FILES=150000
MAX_RECEIPT=64*1024**2
def require(x,msg):
    if not x:raise ValueError(msg)
def hash_file(p):
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    with os.fdopen(fd,'rb') as f:
        a=os.fstat(f.fileno());require(stat.S_ISREG(a.st_mode),'nonregular file')
        h=hashlib.sha256()
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
        b=os.fstat(f.fileno());c=p.lstat()
        ident=lambda x:(x.st_dev,x.st_ino,x.st_size,x.st_mtime_ns,x.st_ctime_ns,x.st_nlink)
        require(ident(a)==ident(b)==ident(c),'capture file changed')
        return a,h.hexdigest()
def inventory(root):
    require(root.is_absolute() and root.resolve()==root and root.is_dir() and not any(p.is_symlink() for p in (root,*root.parents)),'noncanonical capture root')
    require(os.geteuid()!=0 and root.stat().st_uid==os.geteuid(),'capture must belong to ordinary owner')
    files=[];dirs=[];seen={};count=0;total=0
    for path,children,names in os.walk(root,followlinks=False,onerror=lambda e:(_ for _ in ()).throw(e)):
        parent=Path(path)
        for name in sorted(children):
            p=parent/name;st=p.lstat()
            require(stat.S_ISDIR(st.st_mode) and st.st_uid==os.geteuid(),'capture directory link/type/owner differs')
            dirs.append([p.relative_to(root).as_posix(),stat.S_IMODE(st.st_mode)])
        for name in sorted(names):
            p=parent/name;st=p.lstat()
            require(stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid(),'capture file type/owner differs')
            count+=1;total+=st.st_size
            require(count<=MAX_FILES and len(dirs)<=MAX_FILES and total<=LIMIT,'capture inventory/disk bound exceeded')
            actual,digest=hash_file(p)
            rel=p.relative_to(root).as_posix()
            seen.setdefault((actual.st_dev,actual.st_ino),[]).append((rel,actual.st_nlink))
            files.append([rel,stat.S_IMODE(actual.st_mode),actual.st_size,digest])
    files.sort();dirs.sort()
    links=[]
    for rows in seen.values():
        require(all(n==len(rows) for _,n in rows),'capture hardlink points outside sealed tree')
        if len(rows)>1:links.append(sorted(p for p,_ in rows))
    require(count and total and len(dirs)<=MAX_FILES,'no complete genuine capture')
    return {'files':files,'directories':dirs,'hardlinks':sorted(links),'bytes':total,'count':count,'root_mode':stat.S_IMODE(root.stat().st_mode)}
def bounded_json(path,maximum):
    require(path.is_absolute() and path.resolve()==path and not path.is_symlink(),'noncanonical receipt')
    with path.open('rb') as f:raw=f.read(maximum+1)
    require(len(raw)<=maximum,'receipt bound exceeded')
    return raw,json.loads(raw)
def main():
    mode,rootpath,receiptpath,*arg=sys.argv[1:]
    root,receipt=map(Path,(rootpath,receiptpath))
    if mode=='seal':
        require(len(arg)==1,'selected observation required')
        _,selected=bounded_json(Path(arg[0]),8192)
        require(set(selected)=={'generation_id','observation_date','observation_state','contract_digest','source_path','ledger_event_digest'},'selected scope differs')
        require(os.statvfs(root).f_flag&os.ST_RDONLY,'native capture not genuinely read-only')
        value={'schema':'ar-local-native-public-capture-v1','selected':selected,'inventory':inventory(root)}
        raw=(json.dumps(value,sort_keys=True,separators=(',',':'))+'\n').encode()
        require(len(raw)<=MAX_RECEIPT,'manifest exceeds bound')
        with receipt.open('xb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
    elif mode=='verify':
        require(len(arg)==1 and len(arg[0])==64,'exact receipt SHA required')
        raw,value=bounded_json(receipt,MAX_RECEIPT)
        require(hashlib.sha256(raw).hexdigest()==arg[0] and set(value)=={'schema','selected','inventory'} and value['schema']=='ar-local-native-public-capture-v1','capture receipt differs')
        require(inventory(root)==value['inventory'],'transferred source tree bytes, paths, modes or hardlinks differ')
    else:raise ValueError('unknown exact operation')
    print(json.dumps({'result':mode.upper()+'_GENUINE_PUBLIC_CAPTURE','receipt_sha256':hashlib.sha256(raw).hexdigest(),'files':value['inventory']['count'],'bytes':value['inventory']['bytes']},sort_keys=True))
if __name__=='__main__':main()
