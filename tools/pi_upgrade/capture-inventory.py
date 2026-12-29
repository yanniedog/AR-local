#!/usr/bin/env python3
"""Seal/verify one genuine completed, job-local native ARM capture. Never creates data."""
import hashlib,json,os,re,stat,sys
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
def measure_live(root,limit,archive=None):
    """Bounded apparent-size observation of an actively mutating owned tree.

    Only a real ENOENT during entry discovery/stat/open is a transient loss.
    The count is diagnostic, never a frozen inventory or proof of completeness.
    The independent final inventory still requires exact stable files/hashes.
    """
    require(root.is_absolute() and root.resolve()==root and root.is_dir() and not any(p.is_symlink() for p in (root,*root.parents)),'noncanonical live capture root')
    require(type(limit) is int and limit==LIMIT and os.geteuid()!=0,'invalid live capture scope')
    total=0; vanished=0; entries=0
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
    # These complete writer forms come from the pinned real daily-capture
    # predecessor: cdr_atomic/copy/attempt_evidence_promotion, runtime copy,
    # observation DB and generation tempfile, ledger integrity, outputs,
    # xlsx, terms blob store and actual archive state. Only ENOENT while
    # sampling these mutable paths is tolerated. Final inventory is unchanged.
    writer_tmp=re.compile(r"\.[^/]+\.(?:tmp-(?:[1-9][0-9]*-(?:[0-9a-f]{16}|[0-9]+)|[a-z0-9_]{8}|[0-9a-f]{32})|copy-[1-9][0-9]*-[0-9a-f]{16}|(?:promote|install)-[0-9a-f]{16}|previous-[0-9]+|tmp|[1-9][0-9]*\.[0-9a-f]{12}\.tmp|[0-9a-f]{32}\.tmp)")
    def temporary(parts):
        name=parts[-1]
        if writer_tmp.fullmatch(name) or re.fullmatch(r"\.pending-[a-z0-9_]{8}",name):
            return True
        if re.fullmatch(r"\.write-probe-[1-9][0-9]*",name) and parts[:-1] in ((),("runs",),("state",)):
            return True
        if len(parts)==2 and parts[0]=="state":
            if name in ("ledger-append.pending","daily-ingest.lock"):
                return True
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.obs-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9a-f]{16}\.ram-stage-ownership\.json",name):
                return True
        if len(parts)==4 and parts[0]=="runs" and parts[2]=="banks" and name=="failures.recovery.tmp":
            return True
        # SQLite's real transient journal/WAL/SHM files beside the known
        # output DB or the source-backed temporary observation DB candidate.
        for suffix in ("-journal","-wal","-shm"):
            if name.endswith(suffix):
                base=name[:-len(suffix)]
                if writer_tmp.fullmatch(base):
                    return True
                if base=="local-cdr.sqlite" and "_exports" in parts[:-1]:
                    return True
                if base=="evidence.sqlite3" and "terms" in parts[:-1]:
                    return True
        return False
    def walk(fd,depth,transient_scope=False,archive_tree=False,parts=()):
        nonlocal total,vanished,entries
        require(depth<=64,'live capture directory depth exceeds bound')
        here=os.fstat(fd)
        require(stat.S_ISDIR(here.st_mode) and here.st_uid==os.geteuid(),'live capture directory owner/type differs')
        total+=here.st_size
        with os.scandir(fd) as listing:
            for entry in listing:
                entries+=1
                require(entries<=2*MAX_FILES+MAX_FILES,'live capture entry bound exceeded')
                # The dedicated archive output lifecycle legitimately creates/removes work,
                # verification, request, metadata and local-rclone files. Source
                # capture and archive config retain the stricter original rule.
                relative=parts+(entry.name,)
                transient=transient_scope or temporary(relative) or (archive_tree and depth==0 and entry.name in ("spool","archive"))
                try: st=entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    require(transient,"non-temporary live capture entry disappeared");vanished+=1;continue
                require(st.st_uid==os.geteuid(),'live capture entry owner differs')
                if stat.S_ISDIR(st.st_mode):
                    try: child=os.open(entry.name,flags,dir_fd=fd)
                    except FileNotFoundError:
                        require(transient,"non-temporary live capture directory disappeared");vanished+=1;continue
                    try: walk(child,depth+1,transient,archive_tree,relative)
                    finally: os.close(child)
                else:
                    require(stat.S_ISREG(st.st_mode),'live capture entry type differs')
                    total+=st.st_size
                # An observed over-limit value is sufficient to stop, rather
                # than continuing an expensive traversal of a mutating tree.
                if total>limit:return
    fd=os.open(root,flags)
    try: walk(fd,0)
    finally: os.close(fd)
    if archive is not None:
        require(archive.is_absolute() and archive.resolve()==archive and archive.parent==Path("/srv/ar-local/canary") and archive.name.startswith("evening-gap-") and archive.is_dir() and not any(p.is_symlink() for p in (archive,*archive.parents)),"noncanonical local archive root")
        if total<=limit:
            fd=os.open(archive,flags)
            try: walk(fd,0,archive_tree=True)
            finally: os.close(fd)
    print(total,vanished,flush=True)
def main():
    if sys.argv[1:2]==['measure-live']:
        require(len(sys.argv) in (4,5),'exact mutable measurement arguments required')
        measure_live(Path(sys.argv[2]),int(sys.argv[3]),Path(sys.argv[4]) if len(sys.argv)==5 else None);return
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
