"""Shared actual in-place checkout and interrupted-write recovery for D-027G.
Ordinary owner on the Pi; exact disposable native qualification may drop root
to the real ordinary identity. No foundation or remote control helper.
"""
from __future__ import annotations
import ctypes,hashlib,json,os,re,stat,subprocess,time,uuid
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
    path=Path(path);parent=release.canonical(path.parent)
    # Linux renameat2(RENAME_NOREPLACE) publishes the fully flushed single-link
    # file with no overwrite or link-count window. A killed writer before
    # publication can leave only a private temporary, never a partial journal.
    rename=ctypes.CDLL(None,use_errno=True).renameat2
    rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
    rename.restype=ctypes.c_int
    directory=os.open(parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    temporary='.'+path.name+'.pending-'+uuid.uuid4().hex;created=None
    try:
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o400,dir_fd=directory)
        with os.fdopen(fd,'wb') as stream:
            info=os.fstat(stream.fileno());created=(info.st_dev,info.st_ino)
            stream.write(raw);stream.flush();os.fsync(stream.fileno())
        if rename(directory,os.fsencode(temporary),directory,os.fsencode(path.name),1)!=0:
            error=ctypes.get_errno();raise OSError(error,os.strerror(error),str(path))
        created=None
        os.fsync(directory)
    finally:
        try:
            if created is not None:
                info=os.stat(temporary,dir_fd=directory,follow_symlinks=False)
                if (info.st_dev,info.st_ino)==created and stat.S_ISREG(info.st_mode) and info.st_nlink==1:
                    os.unlink(temporary,dir_fd=directory)
        finally:os.close(directory)

def checked_argv(argv):
    # Dispatch only the fixed local Git/owned-removal grammar; no shell,
    # arbitrary executable, options, URL transport, or external command string.
    a=list(map(str,argv));prefix=[]
    if os.geteuid()==0:
        import pwd
        pi=local_checkout_owner(pwd.getpwuid(1000))
        prefix=['/usr/bin/setpriv',f'--reuid={pi.pw_uid}',f'--regid={pi.pw_gid}',
                '--clear-groups','--no-new-privs','--bounding-set=-all','--inh-caps=-all','--ambient-caps=-all','--']
        if a[:len(prefix)]!=prefix:raise ValueError('actual ordinary native argv differs')
    else:local_checkout_owner()
    rest=a[len(prefix):]
    if not rest:raise ValueError('empty local command')
    if rest[0]=='/usr/bin/rm':
        if len(rest)!=3 or rest[1]!='--':raise ValueError('unsupported owned removal argv')
        path=Path(rest[2])
        if not any(path.is_relative_to(repo) and path!=repo for repo in (PRODUCTION,SITE)) or path.resolve()!=path:
            raise ValueError('owned removal escaped fixed checkout')
        return a
    fixed=['/usr/bin/git','--no-replace-objects','--no-optional-locks','--literal-pathspecs',
            '-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-c','maintenance.auto=false','-c','gc.auto=0','-c','checkout.workers=1','-c','protocol.allow=never','-c']
    n=len(fixed)
    if rest[:n]!=fixed or len(rest)<n+4 or rest[n] not in ('protocol.file.allow=never','protocol.file.allow=always') or rest[n+1]!='-C' or rest[n+2] not in (str(PRODUCTION),str(SITE)):
        raise ValueError('unsupported fixed local Git argv')
    args=rest[n+3:];file_enabled=rest[n]=='protocol.file.allow=always'
    sha=lambda v:bool(re.fullmatch(r'[0-9a-f]{40}',v))
    valid=(args in (['rev-parse','--show-toplevel'],['rev-parse','HEAD'],
           ['status','--porcelain=v1','--untracked-files=all'],['ls-files','--stage','-z'],
           ['ls-files','--others','--exclude-standard','-z']) and not file_enabled)
    if args[0]=='init':valid=args==['init','--template=/dev/null'] and bool(prefix) and not file_enabled
    elif args[0]=='fetch':
        valid=len(args)==5 and args[1:3]==['--no-tags','--no-write-fetch-head'] and args[-1]=='HEAD' and file_enabled
        if valid:private_path(Path(args[3]))
    elif args[0]=='checkout':valid=len(args)==4 and args[1:3]==['--no-overwrite-ignore','--detach'] and sha(args[3]) and not file_enabled
    elif args[0]=='ls-tree':valid=len(args)==4 and args[1:3]==['-r','-z'] and sha(args[3]) and not file_enabled
    elif args[0]=='cat-file':valid=len(args)==3 and args[1] in ('-s','blob') and sha(args[2]) and not file_enabled
    elif args[0]=='restore':
        valid=len(args)>5 and args[1].startswith('--source=') and sha(args[1][9:]) and args[2:5]==['--staged','--worktree','--'] and not file_enabled
        if valid:
            for name in args[5:]:release.relative(name)
    if not valid:raise ValueError('unsupported fixed local Git operation')
    return a

def command(argv, *, timeout=30, text=True):
    return subprocess.run(checked_argv(argv), env=ENV, cwd='/', stdin=subprocess.DEVNULL,
                          capture_output=True, text=text, check=True, timeout=timeout, shell=False, close_fds=True)

def monitored_worker(argv, binding, guard, output, observer, *, timeout=450):
    """Bound all worker processes together, with an independent root observer."""
    deadline = time.monotonic() + timeout
    from pi_ci_resources import kill_scope, members
    observer.check()
    with output.open('xb') as stream:
        process = subprocess.Popen(checked_argv(argv), env=ENV, cwd='/', stdin=subprocess.DEVNULL,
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

def local_clean(repo,guard,*,owner=None):
    guard()
    if command(local_git_args(repo,'status','--porcelain=v1','--untracked-files=all',owner=owner),timeout=30).stdout:
        raise ValueError('actual local tracked or nonignored untracked source is dirty')
    guard()

def untracked_paths(repo,guard,*,owner=None):
    guard()
    rows=command(local_git_args(repo,'ls-files','--others','--exclude-standard','-z',owner=owner),timeout=30).stdout.split(chr(0))
    if rows.pop()!='' or len(rows)!=len(set(rows)):raise ValueError('actual untracked source inventory differs')
    for name in rows:release.relative(name)
    guard();return set(rows)

LOCK_NAMES=('index.lock','HEAD.lock')

def checkout_locks_absent(repo):
    if any(os.path.lexists(repo/'.git'/name) for name in LOCK_NAMES):
        raise ValueError('actual local Git checkout lock present; exact recovery required')

def checkout_root_identity(repo):
    result=[]
    for path in (repo,repo/'.git'):
        st=path.lstat()
        if path.resolve()!=path or not stat.S_ISDIR(st.st_mode):raise ValueError('actual fixed Git directory identity differs')
        result.append([st.st_dev,st.st_ino])
    return result

def record_checkout_intent(context,backend,repo,commit,label,*,phase='checkout',owner=None,guard=None):
    from pi_ci_resources import members
    if repo not in (PRODUCTION,SITE) or release.canonical(repo)!=repo:
        raise ValueError('fixed canonical local checkout intent root required')
    guard=backend.guard if guard is None else guard
    guard();pi=local_checkout_owner(owner)
    if not re.fullmatch(r'[a-z0-9-]+',label) or not re.fullmatch(r'[0-9a-f]{40}',commit) or phase not in ('checkout','restore'):
        raise ValueError('exact checkout lock intent identity differs')
    if members(backend.binding['cgroup'])-set(backend.monitor.excluded):
        raise ValueError('actual checkout worker scope is not empty before intent')
    checkout_locks_absent(repo);identity=checkout_root_identity(repo)
    marker=context['work']/(label+'-intent.json')
    manifest_sha=context.get('manifest_sha256')
    if owner is None and (not isinstance(manifest_sha,str) or not re.fullmatch(r'[0-9a-f]{64}',manifest_sha)):
        raise ValueError('sealed ordinary checkout manifest identity required')
    value={'schema':'ar-local-checkout-lock-intent-v2','repo':str(repo),'commit':commit,'phase':phase,'manifest_sha256':manifest_sha,
           'locks_absent':list(LOCK_NAMES),'absent_at_ns':time.time_ns(),'root_identity':identity,
           'uid':pi.pw_uid,'gid':pi.pw_gid,'cgroup':backend.binding['cgroup'],
           'owner_pid':backend.binding['owner_pid'],'owner_ticks':backend.binding['owner_ticks'],
           'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    private_write(marker,value);checkout_locks_absent(repo);guard()
    return marker

def finish_checkout_intent(marker,backend,repo,guard):
    from pi_ci_resources import members
    guard();checkout_locks_absent(repo)
    if members(backend.binding['cgroup'])-set(backend.monitor.excluded):
        raise ValueError('actual checkout worker scope not closed')
    private_write(marker.with_name(marker.name.replace('-intent.json','-complete.json')),
                  {'intent_sha256':release.sha(marker),'locks_absent':list(LOCK_NAMES)})

def local_readback(repo,commit,expected,guard,*,owner=None):
    guard();checkout_locks_absent(repo)
    if command(local_git_args(repo,'rev-parse','--show-toplevel',owner=owner),timeout=10).stdout.strip()!=str(repo):
        raise ValueError('actual local repository root differs')
    if command(local_git_args(repo,'rev-parse','HEAD',owner=owner),timeout=10).stdout.strip()!=commit:
        raise ValueError('actual local code commit differs')
    local_clean(repo,guard,owner=owner)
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
    local_clean(repo,guard,owner=owner);checkout_locks_absent(repo)

def local_checkout(context,backend,repo,which,commit,label,*,rollback=False,owner=None):
    guard=backend.rollback_guard if rollback else backend.guard
    refs=private_read(Path(context['sealed']['evidence']['local_recovery']['path']),
                      context['sealed']['evidence']['local_recovery']['sha256'])['evidence']
    ref=refs[which];bundle=private_path(Path(ref['path']))
    if not bundle.is_relative_to(context.get('operation',context['work'])) or release.sha(bundle,guard)!=ref['sha256']:raise ValueError('approved local code bundle changed')
    # Original D027 mechanism; no force, overwrite ignored, Git clean, root Git.
    monitored_worker(local_git_args(repo,'fetch','--no-tags','--no-write-fetch-head',bundle,'HEAD',file_transport=True,owner=owner),
                     backend.binding,guard,context['work']/(label+'-fetch.log'),backend.monitor,timeout=300)
    local_clean(repo,guard,owner=owner)
    marker=record_checkout_intent(context,backend,repo,commit,label+'-checkout',owner=owner,guard=guard)
    monitored_worker(local_git_args(repo,'checkout','--no-overwrite-ignore','--detach',commit,owner=owner),
                     backend.binding,guard,context['work']/(label+'-checkout.log'),backend.monitor,timeout=300)
    finish_checkout_intent(marker,backend,repo,guard)

def local_switch_paths(repo,old_files,new_files):
    """Prove new tracked names cannot overwrite or later misidentify owner files."""
    checkout_locks_absent(repo)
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
    if members(backend.binding['cgroup'])-set(backend.monitor.excluded):
        raise ValueError('actual interrupted checkout ownership not proved; retain admission')
    fixed_identity=checkout_root_identity(repo);boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    expected_fields=set('schema repo commit phase manifest_sha256 locks_absent absent_at_ns root_identity uid gid cgroup owner_pid owner_ticks boot_id'.split())
    def validate_intent(path,commit,phase):
        value=private_read(path)
        if (set(value)!=expected_fields or value['schema']!='ar-local-checkout-lock-intent-v2'
                or value['repo']!=str(repo) or value['commit']!=commit or value['phase']!=phase
                or value['locks_absent']!=list(LOCK_NAMES) or value['root_identity']!=fixed_identity
                or (value['uid'],value['gid'])!=(pi.pw_uid,pi.pw_gid)
                or value['manifest_sha256']!=context.get('manifest_sha256')
                or (owner is None and (not isinstance(value['manifest_sha256'],str) or not re.fullmatch(r'[0-9a-f]{64}',value['manifest_sha256'])))
                or not isinstance(value['cgroup'],str) or not value['cgroup'].startswith('/system.slice/')
                or type(value['absent_at_ns']) is not int or not 0<value['absent_at_ns']<=time.time_ns()
                or type(value['owner_pid']) is not int or value['owner_pid']<=0
                or type(value['owner_ticks']) is not int or value['owner_ticks']<=0
                or not isinstance(value['boot_id'],str) or not re.fullmatch(r'[0-9a-f-]{36}',value['boot_id'])):
            raise ValueError('durable checkout intent ownership differs; retain admission')
        if value['cgroup']!=backend.binding['cgroup']:
            # Ordinary recovery runs under a fresh native queue invocation.
            # The core must prove the exact prior recorded scope belongs to
            # THIS manifest/operation and is terminal; no generic fallback.
            authorize=context.get('authorize_prior_checkout_scope')
            if owner is not None or not callable(authorize) or authorize(value) is not True:
                raise ValueError('prior exact checkout native scope authority unavailable')
        elif (value['boot_id'],value['owner_pid'],value['owner_ticks'])!=(boot,backend.binding['owner_pid'],backend.binding['owner_ticks']):
            raise ValueError('same native checkout scope owner/boot identity differs')
        complete=path.with_name(path.name.replace('-intent.json','-complete.json'))
        if os.path.lexists(complete) and private_read(complete)!={'intent_sha256':release.sha(path),'locks_absent':list(LOCK_NAMES)}:
            raise ValueError('durable checkout completion differs')
        return value,os.path.lexists(complete)
    forward=context['work']/('forward-'+prefix+'-checkout-intent.json')
    original,forward_complete=validate_intent(forward,target,'checkout')
    intents=[(original['absent_at_ns'],original,forward_complete)]
    # Only exact inverse/recovery labels for this repository, never an
    # arbitrary Git reference or unrelated prior checkout. The native-only
    # rehearsal uses its fixed real-interruption label.
    pattern=rf'(?:inverse-{re.escape(prefix)}|recovery-[0-9a-f]{{32}}-{re.escape(prefix)})-(checkout|restore|head)-intent\.json'
    if owner is not None:pattern=rf'(?:inverse-{re.escape(prefix)}|recovery-[0-9a-f]{{32}}-{re.escape(prefix)}|real-interruption)-(checkout|restore|head)-intent\.json'
    for path in context['work'].glob('*-intent.json'):
        if not re.fullmatch(pattern,path.name):continue
        kind=path.name.removesuffix('-intent.json').rsplit('-',1)[1]
        value,completed=validate_intent(path,previous,'restore' if kind=='restore' else 'checkout')
        if value['absent_at_ns']<=original['absent_at_ns']:raise ValueError('inverse intent predates original forward checkout')
        intents.append((value['absent_at_ns'],value,completed))
    intents.sort(key=lambda item:item[0])
    if len({x[0] for x in intents})!=len(intents):raise ValueError('ambiguous durable checkout intent order')
    _,latest,completed=intents[-1]
    allowed_untracked=set(new_files)-set(old_files)
    if untracked_paths(repo,guard,owner=owner)-allowed_untracked:
        raise ValueError('unapproved nonignored untracked files; no blind rollback')
    def lock_identity(info):
        return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,info.st_mode,info.st_uid,info.st_gid,info.st_nlink)
    for name in LOCK_NAMES:
        lock=repo/'.git'/name
        if not os.path.lexists(lock):continue
        guard();info=lock.lstat()
        if (completed or (name=='HEAD.lock' and latest['phase']!='checkout')
                or lock.resolve()!=lock or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                or (info.st_uid,info.st_gid)!=(pi.pw_uid,pi.pw_gid)
                or stat.S_IMODE(info.st_mode)&0o7022 or not info.st_mode&0o200
                or info.st_ctime_ns<latest['absent_at_ns'] or checkout_root_identity(repo)!=fixed_identity
                or members(backend.binding['cgroup'])-set(backend.monitor.excluded)):
            raise ValueError('local Git checkout lock ownership ambiguous; retain admission')
        if name=='HEAD.lock':
            # A detached ref update writes only its exact intended commit plus LF.
            # A genuine interrupted write can leave an exact byte prefix.
            if info.st_size>41:raise ValueError('unapproved HEAD lock length')
            fd=os.open(lock,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
            with os.fdopen(fd,'rb') as stream:
                if lock_identity(os.fstat(stream.fileno()))!=lock_identity(info):raise ValueError('HEAD lock identity changed')
                body=stream.read(info.st_size+1)
                if len(body)!=info.st_size or lock_identity(os.fstat(stream.fileno()))!=lock_identity(info):
                    raise ValueError('HEAD lock changed during bounded read')
            if not (latest['commit']+'\n').encode('ascii').startswith(body):raise ValueError('unapproved HEAD lock bytes')
        if lock_identity(lock.lstat())!=lock_identity(info):raise ValueError('actual local Git lock changed before removal')
        monitored_worker(ordinary_argv(owner,['/usr/bin/rm','--',str(lock)]),backend.binding,guard,
                         context['work']/(label+'-'+name.replace('.','-')+'.log'),backend.monitor,timeout=10)
        if os.path.lexists(lock):raise ValueError('local Git lock closure failed')
    checkout_locks_absent(repo)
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
            body=command(local_git_args(repo,'cat-file','blob',oid,owner=owner),timeout=30,text=False).stdout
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
    if untracked_paths(repo,guard,owner=owner)-set(orphan):
        raise ValueError('nonignored untracked source not proved as actual owned orphan')
    for name,(before,digest) in orphan.items():
        if untracked_paths(repo,guard,owner=owner)-set(orphan):
            raise ValueError('unapproved untracked source appeared during recovery')
        guard();path=repo/name
        info=path.lstat()
        if path.resolve()!=path or identity(info)!=before or actual_digest(path,info)!=digest or identity(path.lstat())!=before:
            raise ValueError('orphaned candidate bytes changed')
        monitored_worker(ordinary_argv(owner,['/usr/bin/rm','--',str(path)]),backend.binding,guard,
                         context['work']/(label+'-orphan-'+hashlib.sha256(name.encode()).hexdigest()+'.log'),backend.monitor,timeout=10)
    if untracked_paths(repo,guard,owner=owner):
        raise ValueError('untracked source remains before exact inverse')
    restore=sorted(name for name in changed if name in old or name in index)
    if restore:
        marker=record_checkout_intent(context,backend,repo,previous,label+'-restore',phase='restore',owner=owner,guard=guard)
        monitored_worker(local_git_args(repo,'restore','--source='+previous,'--staged','--worktree','--',*restore,owner=owner),
                         backend.binding,guard,context['work']/(label+'-restore.log'),backend.monitor,timeout=300)
        finish_checkout_intent(marker,backend,repo,guard)
    if command(local_git_args(repo,'rev-parse','HEAD',owner=owner),timeout=10).stdout.strip()!=previous:
        marker=record_checkout_intent(context,backend,repo,previous,label+'-head',owner=owner,guard=guard)
        monitored_worker(local_git_args(repo,'checkout','--no-overwrite-ignore','--detach',previous,owner=owner),
                         backend.binding,guard,context['work']/(label+'-head.log'),backend.monitor,timeout=300)
        finish_checkout_intent(marker,backend,repo,guard)
    local_readback(repo,previous,old_files,guard,owner=owner)
