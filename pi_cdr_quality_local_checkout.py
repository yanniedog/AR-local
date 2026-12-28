"""Shared actual in-place checkout and interrupted-write recovery for D-027G.
Ordinary owner on the Pi; exact disposable native qualification may drop root
to the real ordinary identity. No foundation or remote control helper.
"""
from __future__ import annotations
import hashlib,json,os,stat,subprocess,time
from pathlib import Path
import pi_ci_release as release
PRODUCTION=Path('/srv/ar-local/AR-local')
SITE=Path('/srv/ar-local/australianrates')
ENV={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LANG':'C.UTF-8','HOME':'/nonexistent',
     'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_OPTIONAL_LOCKS':'0','GIT_NO_LAZY_FETCH':'1','GIT_TERMINAL_PROMPT':'0','PYTHONDONTWRITEBYTECODE':'1'}

def private_path(path):
    path=release.canonical(path);info=path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid not in (0,os.geteuid()) or info.st_mode&0o022:
        raise ValueError('exact ordinary/private rollback evidence required')
    return path

def private_read(path,expected=None):
    path=private_path(path)
    if path.stat().st_size>16*1024**2 or expected is not None and release.sha(path)!=expected:
        raise ValueError('exact private recovery digest differs')
    return json.loads(path.read_bytes(),object_pairs_hook=release.unique)

def private_write(path,value):
    raw=(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400)
    with os.fdopen(fd,'wb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
    release.sync_directory(path.parent)

def command(argv, *, timeout=30):
    return subprocess.run(list(map(str, argv)), env=ENV, cwd='/', stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, check=True, timeout=timeout, shell=False, close_fds=True)

def monitored_worker(argv, binding, guard, output, observer, *, timeout=450):
    """Bound all worker processes together, with an independent root observer."""
    deadline = time.monotonic() + timeout
    from pi_ci_resources import kill_scope, members
    observer.check()
    with output.open('xb') as stream:
        process = subprocess.Popen(argv, env=ENV, cwd='/', stdin=subprocess.DEVNULL,
                                   stdout=stream, stderr=stream, shell=False, close_fds=True)
        observer.worker_active = True
        try:
            next_guard = 0
            while process.poll() is None:
                now = time.monotonic()
                observer.check()
                if now >= deadline or stream.tell() > 8 * 1024**2:
                    raise RuntimeError('verification resource or deadline guard failed')
                if now >= next_guard:
                    guard(); next_guard = now + 1
                time.sleep(.1)
            if process.returncode:
                raise RuntimeError('bounded read-only worker failed')
            if time.monotonic()>=deadline or stream.tell()>8*1024**2:
                raise RuntimeError('verification resource or deadline guard failed')
            # A successful Git/native parent can exit immediately before its
            # last child is reaped. Require natural zero within the existing
            # deadline, rather than treating the first point sample as final.
            pending=members(binding['cgroup'])-set(observer.excluded)
            if pending:
                initial=len(pending);started=time.monotonic();closure=min(deadline,started+3.0)
                while pending and time.monotonic()<closure:
                    observer.check();guard()
                    if stream.tell()>8*1024**2:raise RuntimeError('verification resource or deadline guard failed')
                    remaining=closure-time.monotonic()
                    if remaining<=0:break
                    time.sleep(min(0.05,remaining))
                    pending=members(binding['cgroup'])-set(observer.excluded)
                if time.monotonic()>closure:raise RuntimeError('natural child closure observation exceeded the worker deadline')
                if stream.tell()>8*1024**2-512:raise RuntimeError('verification output reserve unavailable')
                stream.write((json.dumps({'owned_descendants_at_parent_exit':initial,
                    'owned_descendants_after_natural_wait':len(pending),
                    'natural_wait_seconds':round(time.monotonic()-started,3)},sort_keys=True)+'\n').encode())
                stream.flush()
                if pending:raise RuntimeError('worker exited with surviving descendants after bounded natural closure')
            guard()
            if time.monotonic()>=deadline or stream.tell()>8*1024**2:
                raise RuntimeError('verification resource or deadline guard failed')
        finally:
            clean = kill_scope(binding['cgroup'], observer.excluded)
            observer.worker_active = False
            process.wait(timeout=5)
            if not clean or members(binding['cgroup']) - set(observer.excluded):
                raise RuntimeError('worker cgroup descendants remain; retain admission')

def local_checkout_owner(owner=None):
    import pwd
    if owner is None:
        actual=pwd.getpwnam('pi')
        if os.geteuid()!=actual.pw_uid or os.getegid()!=actual.pw_gid:raise ValueError('ordinary production pi UID/GID required')
        return actual
    # Explicit ordinary UID1000 identity is only for the genuine disposable
    # native primitive qualification. Production calls always use fixed pi.
    actual=pwd.getpwuid(1000)
    if (owner!=actual or os.geteuid()!=0 or os.environ.get('GITHUB_ACTIONS')!='true'
            or os.environ.get('RUNNER_ENVIRONMENT')!='github-hosted'
            or Path('/proc/self/cgroup').read_text().strip()!='0::/system.slice/ar-local-native-checkout-rehearsal.service'
            or Path('/etc/ar-local').exists()
            or not Path('/srv/ar-local-native-checkout-rehearsal/control').is_dir()):
        raise ValueError('explicit checkout identity is restricted to disposable native qualification')
    return actual

def ordinary_argv(owner,argv):
    pi=local_checkout_owner(owner)
    if os.geteuid()!=0:return argv
    return ['/usr/bin/setpriv',f'--reuid={pi.pw_uid}',f'--regid={pi.pw_gid}',
            '--clear-groups','--no-new-privs','--bounding-set=-all','--inh-caps=-all','--ambient-caps=-all','--',*argv]

def local_git_args(repo,*args,file_transport=False,owner=None):
    pi=local_checkout_owner(owner)
    if repo not in (PRODUCTION,SITE) or release.canonical(repo)!=repo:
        raise ValueError('local checkout must be a fixed canonical production root')
    return ordinary_argv(owner,['/usr/bin/git','--no-replace-objects','--no-optional-locks','--literal-pathspecs',
            '-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-c','maintenance.auto=false','-c','gc.auto=0','-c','checkout.workers=1','-c','protocol.allow=never',
            '-c','protocol.file.allow='+('always' if file_transport else 'never'),'-C',str(repo),*map(str,args)])

def local_readback(repo,commit,expected,guard,*,owner=None):
    guard()
    if command(local_git_args(repo,'rev-parse','--show-toplevel',owner=owner),timeout=10).stdout.strip()!=str(repo):
        raise ValueError('actual local repository root differs')
    if command(local_git_args(repo,'rev-parse','HEAD',owner=owner),timeout=10).stdout.strip()!=commit:
        raise ValueError('actual local code commit differs')
    if command(local_git_args(repo,'status','--porcelain=v1','--untracked-files=no',owner=owner),timeout=30).stdout:
        raise ValueError('actual local tracked source is dirty')
    rows=command(local_git_args(repo,'ls-files','--stage','-z',owner=owner),timeout=30).stdout.split(chr(0))
    if rows.pop()!='':raise ValueError('actual local tracked inventory truncated')
    actual=set()
    for row in rows:
        metadata,name=row.split(chr(9),1);mode,oid,stage=metadata.split(' ')
        release.relative(name);path=repo/name
        info=path.lstat()
        if (stage!='0' or mode not in ('100644','100755') or name in actual or name not in expected
                or path.resolve()!=path or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                or bool(info.st_mode&0o111)!=(mode=='100755') or release.sha(path,guard)!=expected[name]):
            raise ValueError('actual local tracked source bytes/mode differ')
        actual.add(name)
    if actual!=set(expected):raise ValueError('actual local tracked source inventory differs')

def local_checkout(context,backend,repo,which,commit,label,*,rollback=False,owner=None):
    guard=backend.rollback_guard if rollback else backend.guard
    refs=private_read(Path(context['sealed']['evidence']['local_recovery']['path']),
                      context['sealed']['evidence']['local_recovery']['sha256'])['evidence']
    ref=refs[which];bundle=private_path(Path(ref['path']))
    if not bundle.is_relative_to(context.get('operation',context['work'])) or release.sha(bundle,guard)!=ref['sha256']:raise ValueError('approved local code bundle changed')
    # Original D027 mechanism; no force, overwrite ignored, Git clean, root Git.
    monitored_worker(local_git_args(repo,'fetch','--no-tags','--no-write-fetch-head',bundle,'HEAD',file_transport=True,owner=owner),
                     backend.binding,guard,context['work']/(label+'-fetch.log'),backend.monitor,timeout=300)
    if os.path.lexists(repo/'.git/index.lock'):raise ValueError('local Git index lock appeared before checkout')
    private_write(context['work']/(label+'-checkout-intent.json'),
                  {'repo':str(repo),'commit':commit,'index_lock_absent_at_ns':time.time_ns()})
    monitored_worker(local_git_args(repo,'checkout','--no-overwrite-ignore','--detach',commit,owner=owner),
                     backend.binding,guard,context['work']/(label+'-checkout.log'),backend.monitor,timeout=300)

def local_switch_paths(repo,old_files,new_files):
    """Prove new tracked names cannot overwrite or later misidentify owner files."""
    if os.path.lexists(repo/'.git/index.lock'):raise ValueError('local Git index lock must be absent before switching')
    old=set(old_files);new=set(new_files);union=old|new
    for name in union:
        release.relative(name)
        path=repo/name
        if path.resolve()!=path or any(str(parent.relative_to(repo)) in union for parent in path.parents if parent!=repo and repo in parent.parents):
            raise ValueError('unsafe tracked path ancestry for code-only checkout')
        if name in new-old and os.path.lexists(path):
            raise ValueError('candidate new tracked name collides with existing local state')

def local_tree_entries(repo,commit,expected,*,owner=None):
    rows=command(local_git_args(repo,'ls-tree','-r','-z',commit,owner=owner),timeout=30).stdout.split(chr(0))
    if rows.pop()!='':raise ValueError('approved Git tree inventory truncated')
    result={}
    for row in rows:
        meta,name=row.split(chr(9),1);mode,kind,oid=meta.split(' ')
        release.relative(name)
        if mode not in ('100644','100755') or kind!='blob' or name in result:raise ValueError('unsupported approved Git tree entry')
        result[name]=(mode,oid)
    if set(result)!=set(expected):raise ValueError('approved Git tree inventory differs')
    return result

def local_recover_partial(context,backend,repo,prefix,previous,target,old_files,new_files,label,*,owner=None):
    """Restore only approved tracked paths when an interrupted checkout left a mixed tree."""
    guard=backend.rollback_guard
    guard()
    from pi_ci_resources import members
    pi=local_checkout_owner(owner)
    intent=private_read(context['work']/('forward-'+prefix+'-checkout-intent.json'))
    if (set(intent)!={'repo','commit','index_lock_absent_at_ns'} or intent['repo']!=str(repo) or intent['commit']!=target
            or type(intent['index_lock_absent_at_ns']) is not int or not 0<intent['index_lock_absent_at_ns']<=time.time_ns()
            or members(backend.binding['cgroup'])-set(backend.monitor.excluded)):
        raise ValueError('actual interrupted checkout ownership not proved; retain admission')
    lock=repo/'.git/index.lock'
    if os.path.lexists(lock):
        # Only a lock created after the durable exact checkout intent, with
        # the native observer proving no owned worker remains, may be removed.
        info=lock.lstat()
        if (lock.resolve()!=lock or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                or info.st_uid!=pi.pw_uid or info.st_ctime_ns<intent['index_lock_absent_at_ns']):
            raise ValueError('local Git index lock ownership ambiguous; retain admission')
        monitored_worker(ordinary_argv(owner,['/usr/bin/rm','--',str(lock)]),backend.binding,guard,
                         context['work']/(label+'-index-lock.log'),backend.monitor,timeout=10)
        if os.path.lexists(lock):raise ValueError('local Git lock closure failed')
    old=local_tree_entries(repo,previous,old_files,owner=owner);new=local_tree_entries(repo,target,new_files,owner=owner)
    rows=command(local_git_args(repo,'ls-files','--stage','-z',owner=owner),timeout=30).stdout.split(chr(0))
    if rows.pop()!='':raise ValueError('partial local index inventory truncated')
    index={}
    for row in rows:
        meta,name=row.split(chr(9),1);mode,oid,stage=meta.split(' ')
        if stage!='0' or name in index or (mode,oid) not in (old.get(name),new.get(name)):
            raise ValueError('unexpected local index entry; no blind rollback')
        index[name]=(mode,oid)
    changed={name for name in old.keys()|new.keys() if old.get(name)!=new.get(name)}
    orphan={}
    def identity(info):
        return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,info.st_mode,info.st_uid,info.st_gid,info.st_nlink)
    def actual_digest(path,info):
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
        value=hashlib.sha256()
        with os.fdopen(fd,'rb') as stream:
            if identity(os.fstat(stream.fileno()))!=identity(info):raise ValueError('local source identity changed before digest')
            remaining=info.st_size
            while remaining:
                guard();block=stream.read(min(1024*1024,remaining))
                if not block:raise ValueError('local source truncated during digest')
                value.update(block);remaining-=len(block)
            if stream.read(1) or identity(os.fstat(stream.fileno()))!=identity(info):
                raise ValueError('local source identity or length changed during digest')
        if identity(path.lstat())!=identity(info):raise ValueError('local source name changed during digest')
        return value.hexdigest()
    def owned_partial(info):
        permissions=stat.S_IMODE(info.st_mode)
        return (info.st_uid==pi.pw_uid and info.st_gid==pi.pw_gid
                and permissions&0o600==0o600 and not permissions&(0o7000|0o002)
                and info.st_size<=64*1024**2)
    def approved_prefix(path,name,info,digest):
        # A real Git interruption may leave an incomplete file or unfinished
        # executable mode. Accept only bytes proven to be an exact prefix of
        # an approved raw Git object and only in this actual owned checkout.
        if name not in changed or not owned_partial(info):return False
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
        with os.fdopen(fd,'rb') as stream:
            if identity(os.fstat(stream.fileno()))!=identity(info):raise ValueError('partial local source identity changed')
            actual=stream.read(info.st_size+1)
            if identity(os.fstat(stream.fileno()))!=identity(info):raise ValueError('partial local source changed during read')
        if identity(path.lstat())!=identity(info) or len(actual)!=info.st_size or hashlib.sha256(actual).hexdigest()!=digest:
            raise ValueError('partial local source changed during read')
        for tree,files in ((old,old_files),(new,new_files)):
            if name not in tree:continue
            oid=tree[name][1]
            guard()
            length=int(command(local_git_args(repo,'cat-file','-s',oid,owner=owner),timeout=10).stdout.strip())
            if length<len(actual) or length>64*1024**2:continue
            body=subprocess.run(local_git_args(repo,'cat-file','blob',oid,owner=owner),env=ENV,cwd='/',
                stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=30,shell=False,close_fds=True).stdout
            guard()
            if (len(body)!=length or hashlib.sha1(f'blob {length}\0'.encode()+body).hexdigest()!=oid
                    or hashlib.sha256(body).hexdigest()!=files[name]):
                raise ValueError('approved partial-recovery Git object identity differs')
            if body.startswith(actual):return True
        return False
    for name in old.keys()|new.keys():
        path=repo/name
        guard()
        if path.resolve()!=path:raise ValueError('local source path became unsafe')
        if not os.path.lexists(path):
            if name not in changed:raise ValueError('unchanged local source disappeared')
            continue
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
            raise ValueError('unexpected local file kind; retain admission')
        digest=actual_digest(path,info);mode='100755' if info.st_mode&0o111 else '100644'
        choices={(files[name],tree[name][0]) for tree,files in ((old,old_files),(new,new_files)) if name in tree}
        partial=(digest,mode) not in choices
        if partial and not approved_prefix(path,name,info,digest):
            raise ValueError(f'unapproved local source bytes; retain admission: {name}, size={info.st_size}, mode={mode}, sha256={digest}')
        if name not in changed and index.get(name)!=old[name]:raise ValueError('unchanged local index differs')
        if name not in old and name not in index:
            if not owned_partial(info):raise ValueError('candidate-only orphan ownership differs')
            orphan[name]=(identity(info),digest)
        if partial:
            # Source path and digest only, never raw content.
            with (context['work']/(label+'-partial-prefix.jsonl')).open('a',encoding='utf-8') as out:
                out.write(json.dumps({'path':name,'bytes':info.st_size,'mode':mode,'sha256':digest},sort_keys=True)+'\n')
    # The exact durable switch intent follows the no-collision preflight.
    # Remove only verified target-added checkout leftovers, rechecking identity.
    for name,(before,digest) in orphan.items():
        guard();path=repo/name
        info=path.lstat()
        if path.resolve()!=path or identity(info)!=before or actual_digest(path,info)!=digest or identity(path.lstat())!=before:
            raise ValueError('orphaned candidate bytes changed')
        monitored_worker(ordinary_argv(owner,['/usr/bin/rm','--',str(path)]),backend.binding,guard,
                         context['work']/(label+'-orphan-'+hashlib.sha256(name.encode()).hexdigest()+'.log'),backend.monitor,timeout=10)
    restore=sorted(name for name in changed if name in old or name in index)
    if restore:
        monitored_worker(local_git_args(repo,'restore','--source='+previous,'--staged','--worktree','--',*restore,owner=owner),
                         backend.binding,guard,context['work']/(label+'-restore.log'),backend.monitor,timeout=300)
    if command(local_git_args(repo,'rev-parse','HEAD',owner=owner),timeout=10).stdout.strip()!=previous:
        monitored_worker(local_git_args(repo,'checkout','--no-overwrite-ignore','--detach',previous,owner=owner),
                         backend.binding,guard,context['work']/(label+'-head.log'),backend.monitor,timeout=300)
    local_readback(repo,previous,old_files,guard,owner=owner)
