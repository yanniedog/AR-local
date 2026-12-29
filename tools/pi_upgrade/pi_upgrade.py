#!/usr/bin/env python3
"""One deterministic Pi upgrade rehearsal transaction. Never uses mocks.

The isolated ARM rehearsal runs this entrypoint against genuine repository and
published or retained source data. It cannot confer live deployment authority.
The existing protected production transaction remains the sole live activator.
"""
from __future__ import annotations
import argparse
import fcntl
import gzip
import hashlib
import json
import os
import pwd
import signal
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, HTTPRedirectHandler, build_opener

SCHEMA = 'ar-local-pi-upgrade-plan-v1'
HEX40 = re.compile(r'[0-9a-f]{40}')
HEX64 = re.compile(r'[0-9a-f]{64}')
CONTROL = Path(__file__).resolve().parents[2]
UNIT = 'ar-local-dashboard.service'
ROLLBACK_RESERVE = 300
AR_ORIGIN = 'https://github.com/yanniedog/AR-local.git'
SITE_ORIGIN = 'https://github.com/yanniedog/AustralianRates.git'
ENV = {'PATH':'/usr/bin:/bin', 'HOME':'/nonexistent', 'LANG':'C', 'LC_ALL':'C',
       'GIT_CONFIG_NOSYSTEM':'1', 'GIT_CONFIG_GLOBAL':'/dev/null', 'GIT_NO_REPLACE_OBJECTS':'1',
       'GIT_OPTIONAL_LOCKS':'0', 'GIT_NO_LAZY_FETCH':'1', 'GIT_TERMINAL_PROMPT':'0',
       'PYTHONDONTWRITEBYTECODE':'1'}

class Hold(RuntimeError): pass

def require(value, message):
    if not value: raise Hold(message)

def unique(pairs):
    result = {}
    for k,v in pairs:
        require(k not in result, 'duplicate JSON key'); result[k]=v
    return result

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''): h.update(block)
    return h.hexdigest()

def path(value, *, exists=True, directory=True):
    p=Path(value); require(p.is_absolute() and p.resolve()==p and not any(q.is_symlink() for q in (p,*p.parents)), 'noncanonical path')
    if exists: require(p.is_dir() if directory else p.is_file(), 'required path unavailable')
    else: require(not os.path.lexists(p), 'operation path already exists')
    return p

def under(root,p):
    require(p!=root and p.is_relative_to(root), 'rehearsal path escapes isolated root')
    return p

def bounded_read(p, maximum):
    with Path(p).open('rb') as f:
        before=os.fstat(f.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_size<=maximum,'evidence exceeds bound')
        data=f.read(maximum+1);after=os.fstat(f.fileno())
    require(len(data)<=maximum and (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)==(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns),'evidence changed or exceeds bound')
    return data

def read_json(p, maximum=2*1024*1024):
    return json.loads(bounded_read(p,maximum),object_pairs_hook=unique)

def sync_dir(p):
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)

@contextmanager
def target_locks(targets):
    # Persistent inode: unlinking a flock permits a second opener to bypass a waiter.
    held=[]
    try:
        for target in sorted(set(targets)):
            lock=target.parent/('.pi-upgrade-'+hashlib.sha256(os.fsencode(target)).hexdigest()+'.lock')
            fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600);held.append(fd)
            st=os.fstat(fd);ls=lock.lstat()
            require(stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid() and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o600 and (st.st_dev,st.st_ino)==(ls.st_dev,ls.st_ino),'canonical target lock identity differs')
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        for fd in reversed(held):os.close(fd)

class Interrupted(Hold): pass

@contextmanager
def termination_guard():
    # A first cancellation enters the inverse path; subsequent SIGTERM cannot
    # interrupt an already-running inverse. SIGKILL/power loss still needs journal recovery.
    previous=signal.getsignal(signal.SIGTERM)
    state={'restoring':False,'cancelled':False}
    def handle(signum,frame):
        state['cancelled']=True
        if not state['restoring']:raise Interrupted('native queue SIGTERM')
    signal.signal(signal.SIGTERM,handle)
    try:yield state
    finally:signal.signal(signal.SIGTERM,previous)


def write(p,value):
    with p.open('x',encoding='utf-8') as f:
        json.dump(value,f,sort_keys=True,indent=2,allow_nan=False); f.write('\n');f.flush();os.fsync(f.fileno())
    fd=os.open(p.parent,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)

def now(): return datetime.now(timezone.utc).isoformat()

class Run:
    def __init__(self, root, plan, plan_sha):
        self.root=root; self.plan=plan; self.plan_sha=plan_sha; self.started=time.monotonic();self.started_at=now();self.events=[];self.commands=[]
        expiry=datetime.fromisoformat(plan['deadline_utc'].replace('Z','+00:00'))
        require(expiry.tzinfo is not None, 'deadline lacks timezone')
        self.deadline=time.monotonic()+(expiry-datetime.now(timezone.utc)).total_seconds()
        require(0<self.deadline-self.started<=7200, 'invalid bounded operation deadline')
        write(root/'intent.json',{'schema':'ar-local-pi-upgrade-intent-v1','plan_sha256':plan_sha,'started_at':now(),'mode':plan['mode']})
    def remaining(self, reserve=0):
        left=self.deadline-time.monotonic()-reserve
        require(left>0,'operation deadline or rollback reserve exhausted');return left
    def command(self,args,*,cwd=None,timeout=120,rollback=False):
        t=min(timeout,self.remaining(0 if rollback else ROLLBACK_RESERVE))
        argv=list(map(str,args))
        require(argv and argv[0] in ('/usr/bin/git','/usr/bin/systemctl','/usr/bin/busctl','/usr/bin/sudo','/usr/bin/setpriv',sys.executable),'unapproved command executable')
        # The callers construct argv from fixed commands and validated commits,
        # canonical paths and fixed loopback URLs; these are not shell fragments.
        # Privileged execution and the sandbox interpreter have additional exact boundaries.
        if argv[0]=='/usr/bin/sudo':
            require(argv in (['/usr/bin/sudo','-n','--','/usr/bin/systemctl','start',UNIT],
                             ['/usr/bin/sudo','-n','--','/usr/bin/systemctl','stop',UNIT]),'unapproved privileged command')
        elif argv[0]=='/usr/bin/setpriv':
            require(argv[:4]==['/usr/bin/setpriv','--no-new-privs','--','/usr/bin/bwrap'] and '--' in argv[4:],'unapproved sandbox launcher')
            cut=argv.index('--',4)
            require(argv[cut+1:cut+4]==['/usr/bin/python3','-I','-B'] and len(argv)>cut+4 and argv[cut+4] in tuple(str(Path(__file__).resolve().parent/x) for x in ('public_core.py','retained_source.py')),'unapproved sandbox worker')
        elif argv[0]==sys.executable:
            require(argv[:3]==[sys.executable,'-B',str(CONTROL/'verify_local.py')],'unapproved verifier script')
        self.commands.append({'argv':argv,'cwd':str(cwd) if cwd else None,'at':now()})
        # Spool actual subprocess output into bounded monitored files rather than
        # allocate unbounded PIPE bytes in the operator. The native queue owns child lifetime.
        import tempfile
        with tempfile.TemporaryFile(dir=self.root) as out,tempfile.TemporaryFile(dir=self.root) as err:
            with subprocess.Popen(argv,cwd=cwd,env=ENV,stdout=out,stderr=err,stdin=subprocess.DEVNULL,shell=False,close_fds=True) as proc:
                deadline=time.monotonic()+t
                try:
                    while proc.poll() is None:
                        require(time.monotonic()<deadline,'command deadline exceeded')
                        require(os.fstat(out.fileno()).st_size<=32*1024*1024 and os.fstat(err.fileno()).st_size<=1024*1024,'command output bound exceeded')
                        time.sleep(.05)
                except BaseException:
                    proc.kill();proc.wait(timeout=5);raise
                out.seek(0);err.seek(0)
                stdout=out.read(32*1024*1024+1);stderr=err.read(1024*1024+1)
                require(len(stdout)<=32*1024*1024 and len(stderr)<=1024*1024,'command output bound exceeded')
                require(proc.returncode==0,f'{Path(argv[0]).name} exited {proc.returncode}')
                return stdout
    def bind_native_queue(self):
        from time import monotonic_ns
        raw=Path('/proc/self/cgroup').read_text().strip()
        if not re.fullmatch(r'0::/system\.slice/ar-local-queue-task-[0-9a-f]{32}\.service',raw):
            self.queue=None;return
        unit=raw.split('/')[-1];self.queue=unit
        self.queue_guard(initial=True)
    def queue_guard(self,initial=False):
        require(self.queue is not None,'actual exclusive native systemd queue required before service switch')
        state=read_json(Path('/var/lib/shared-pi-queue/state.json'));rows=[j for j in state['jobs'] if j['unit']==self.queue]
        require(len(rows)==1,'actual queue owner absent');j=rows[0]
        require(j['project']=='ar-local' and set(j['resources'])=={'ar-local','host'} and len(j['resources'])==2 and j['mode']=='exclusive' and j['state']=='running' and j['cgroup']=='/system.slice/'+self.queue and j['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'native exclusive queue identity differs')
        require(all(x is j or x.get('state')=='waiting' for x in state['jobs']),'host-exclusive native queue conflicts with another running or invalid-state job')
        require(Path('/proc/self/cgroup').read_text().strip()=='0::'+j['cgroup'],'current native cgroup drift')
        raw=self.command(['/usr/bin/systemctl','show','--property=Id,LoadState,ActiveState,MainPID,InvocationID,ControlGroup,ActiveEnterTimestampMonotonic','--',self.queue],timeout=5)
        actual=dict(line.split('=',1) for line in raw.decode().splitlines() if '=' in line)
        require(actual.get('LoadState')=='loaded' and actual.get('ActiveState')=='active' and actual.get('MainPID')==str(j['pid']) and actual.get('InvocationID')==j['invocation_id'] and actual.get('ControlGroup')==j['cgroup'],'native systemd queue owner differs')
        proc=Path('/proc')/str(j['pid']);require(proc.stat().st_uid==os.geteuid() and int((proc/'stat').read_text().rsplit(')',1)[1].split()[19])==j['start_ticks'],'native owner process identity differs')
        active=int(actual['ActiveEnterTimestampMonotonic']);runtime=int(j['max_duration_seconds']);obj='/org/freedesktop/systemd1/unit/'+self.queue.replace('-','_2d').replace('.','_2e')
        typed=self.command(['/usr/bin/busctl','--system','get-property','org.freedesktop.systemd1',obj,'org.freedesktop.systemd1.Service','RuntimeMaxUSec'],timeout=5).decode()
        require(typed.strip()=='t '+str(runtime*1000000),'actual native deadline differs')
        self.deadline=min(self.deadline,(active+runtime*1000000)/1e6)
        if initial:self.event('native-queue-bound',unit=self.queue,actual_runtime_seconds=runtime)
        self.remaining(ROLLBACK_RESERVE)
    def event(self,name,**details):
        row={'phase':name,'at':now(),'elapsed_seconds':round(time.monotonic()-self.started,3),**details};self.events.append(row)
        write(self.root/f'{len(self.events):02d}-{name}.json',row)
        print(json.dumps(row,sort_keys=True),flush=True)
    def finish(self,result,**extra):
        value={'schema':'ar-local-pi-upgrade-result-v1','result':result,'mode':self.plan['mode'],
               'elapsed_seconds':round(time.monotonic()-self.started,3),'commands':self.commands,'events':self.events,
               **self.plan['record'],'candidate_code_sha':self.plan['target_commit'],'started_at':self.started_at,
               'plan_input_sha256':self.plan_sha,'deviations':[],
               'evidence':[{'path':p.name,'sha256':sha(p)} for p in sorted(self.root.glob('*.json')) if p.is_file() and not p.is_symlink()],
               'live_deployment_authority':False,'finished_at':now(),**extra}
        write(self.root/'result.json',value);print(json.dumps(value,sort_keys=True),flush=True)
        return 0 if result=='PASS' else 2

def git(run,repo,*args,local_bundle=False,rollback=False):
    return run.command(['/usr/bin/git','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false',
        '-c','protocol.allow=never','-c','protocol.file.allow='+('always' if local_bundle else 'never'),
        '--no-optional-locks','-C',repo,*args],timeout=300,rollback=rollback)

def checkout_identity(run,repo,expected,*,rollback=False):
    require(HEX40.fullmatch(expected) and git(run,repo,'rev-parse','HEAD',rollback=rollback).decode().strip()==expected,'checkout commit differs')
    require(not git(run,repo,'status','--porcelain=v1','--untracked-files=all','--ignored=matching',rollback=rollback),'dirty, ignored or extra checkout paths')
    raw=git(run,repo,'ls-tree','-rz','HEAD',rollback=rollback); h=hashlib.sha256();count=0
    for entry in raw.split(b'\0'):
        if not entry:continue
        run.remaining(0 if rollback else ROLLBACK_RESERVE)
        meta,name=entry.split(b'\t',1);mode,kind,obj=meta.split();rel=Path(os.fsdecode(name))
        require(kind==b'blob' and mode in (b'100644',b'100755') and not rel.is_absolute() and '..' not in rel.parts,'unsupported source tree entry')
        p=repo/rel;require(p.resolve()==p and p.is_file() and not p.is_symlink(),'source path escapes checkout')
        st=p.stat();require(stat.S_ISREG(st.st_mode) and bool(st.st_mode&0o111)==(mode==b'100755'),'source file mode differs')
        blob=hashlib.sha1();blob.update(f'blob {st.st_size}\0'.encode());digest=hashlib.sha256()
        with p.open('rb') as f:
            for piece in iter(lambda:f.read(1024*1024),b''):blob.update(piece);digest.update(piece)
        require(blob.hexdigest().encode()==obj,'physical source differs from exact Git object')
        h.update(entry+b'\0'+digest.digest());count+=1
    require(count>0,'empty source tree')
    return {'commit':expected,'tree_sha256':h.hexdigest(),'tracked_files':count}

def bundle(run,repo,expected,output):
    git(run,repo,'bundle','create',output,'HEAD')
    heads=git(run,repo,'bundle','list-heads',output).decode().splitlines();require(heads==[expected+' HEAD'],'bundle does not identify exact detached HEAD')
    # Verify independently against an empty bare object store: no hidden prerequisite.
    verify=output.parent/(output.stem+'-verify.git');run.command(['/usr/bin/git','init','--bare',verify])
    git(run,verify,'bundle','verify',output)
    git(run,verify,'fetch','--no-tags',output,'HEAD',local_bundle=True)
    require(git(run,verify,'rev-parse','FETCH_HEAD').decode().strip()==expected,'standalone bundle readback differs')
    missing=git(run,verify,'rev-list','--objects','--missing=print',expected)
    require(not any(row.startswith(b'?') for row in missing.splitlines()),'bundle has missing objects')
    return {'path':str(output),'sha256':sha(output),'bytes':output.stat().st_size,'exact_commit':expected}

def materialize(run,source_bundle,stage,expected):
    run.command(['/usr/bin/git','init',stage]);git(run,stage,'fetch','--no-tags',source_bundle,'HEAD',local_bundle=True)
    git(run,stage,'checkout','--detach',expected)
    return checkout_identity(run,stage,expected)

def stage_repo(run,name,source,production,previous,target,origin):
    require(git(run,source,'remote','get-url','origin').decode().strip()==origin,'source origin does not match project')
    before=checkout_identity(run,production,previous);desired=checkout_identity(run,source,target)
    require(run.command(['/usr/bin/git','--no-optional-locks','-C',source,'merge-base','--is-ancestor',previous,target])==b'','non-fast-forward target')
    if previous==target:
        run.event(name+'-unchanged',identity=before);return None
    old_bundle=bundle(run,production,previous,run.root/(name+'-rollback.bundle'))
    new_bundle=bundle(run,source,target,run.root/(name+'-candidate.bundle'))
    stage=run.root/(name+'-candidate');staged=materialize(run,Path(new_bundle['path']),stage,target)
    require(staged==desired,'staged source differs from exact target')
    run.event(name+'-staged',previous=before,candidate=staged,rollback_bundle=old_bundle,candidate_bundle=new_bundle)
    sys.path.insert(0,str(CONTROL));from pi_ci_release import identity
    return {'name':name,'production':production,'stage':stage,'previous':previous,'target':target,'before':before,'desired':desired,'old_dir':identity(production),'new_dir':identity(stage)}

def state_identity(path):
    value=path.stat()
    require(stat.S_ISDIR(value.st_mode),'actual state directory required')
    return f'{value.st_dev}:{value.st_ino}'


def state_topology(plan):
    # Root-created plan binds the original inode before the lease copy overlays
    # data/state. Never derive the expected original from that selected path.
    binding=plan['state_binding']
    require(isinstance(binding,dict) and set(binding)=={'original','lease'}
            and all(isinstance(v,str) and re.fullmatch(r'[0-9]+:[1-9][0-9]*',v) for v in binding.values())
            and binding['original']!=binding['lease'],'root-approved original/lease state identities differ')
    data=Path(plan['data_root'])
    original=Path('/srv/ar-local/rehearsal-control/retained-state')
    lease=original.parent/'native-lease-state'
    selected=data/'state'
    require(data==Path('/srv/ar-local/data') and Path(plan['rehearsal_root'])==Path('/srv/ar-local')
            and Path(plan['operation_root']).parent==original.parent,
            'actual isolated state topology paths differ')
    for item in (data,original,lease,selected):
        require(item.resolve()==item and item.is_dir() and item.stat().st_uid==os.geteuid(),
                'actual canonical ordinary state directory differs')
    rows=[line.split() for line in Path('/proc/self/mountinfo').read_text().splitlines()]
    for item,mode in ((data,'ro'),(original,'ro'),(selected,'rw')):
        mounts=[row for row in rows if len(row)>6 and row[4]==str(item)]
        require(len(mounts)==1 and mode in mounts[0][5].split(','),
                'actual state mountpoint/mode differs')
        require(bool(os.statvfs(item).f_flag&os.ST_RDONLY)==(mode=='ro'),
                'actual state VFS mode differs')
    require(not os.statvfs(lease).f_flag&os.ST_RDONLY
            and state_identity(original)==binding['original']
            and state_identity(lease)==state_identity(selected)==binding['lease'],
            'actual original state or writable lease-copy binding differs')
    return original,binding['original']


def worker(run,script,readonly,writable,args,*,timeout):
    # Only in the root-authorized disposable rehearsal; no ambient host mounts,
    # homes, sudo configuration, credentials or host network. Candidate and data RO.
    control=Path(__file__).resolve().parent
    require(script in ('public_core.py','retained_source.py'),'unknown worker')
    bwrap=['/usr/bin/setpriv','--no-new-privs','--','/usr/bin/bwrap','--unshare-all','--die-with-parent','--new-session','--cap-drop','ALL','--ro-bind','/usr','/usr','--proc','/proc','--dev','/dev','--tmpfs','/tmp','--dir','/etc','--clearenv']
    for alias in ('/lib','/lib64','/bin','/sbin'):
        if Path(alias).is_symlink():bwrap+=['--symlink',os.readlink(alias),alias]
        elif Path(alias).is_dir():bwrap+=['--ro-bind',alias,alias]
    if writable is not None:bwrap+=['--bind',str(writable),str(writable)]
    for p in (control,*readonly):
        bwrap+=['--ro-bind',str(p),str(p)]
    # The host must present the independently pinned writable lease copy,
    # and workers always receive precisely the separately pinned immutable state.
    data=Path(run.plan['data_root'])
    require(data in readonly,'worker data root must be bound read-only')
    original,expected=state_topology(run.plan)
    bwrap+=['--ro-bind',str(original),str(data/'state')]
    bwrap+=['--setenv','AR_REHEARSAL_ORIGINAL_STATE_ID',expected]
    for key,value in {'PATH':'/usr/bin:/bin','HOME':'/nonexistent','LANG':'C.UTF-8','TZ':'Australia/Hobart','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_NO_REPLACE_OBJECTS':'1','GIT_NO_LAZY_FETCH':'1','GIT_OPTIONAL_LOCKS':'0','GIT_TERMINAL_PROMPT':'0','AR_REHEARSAL_PARENT_NET':os.readlink('/proc/self/ns/net'),'AR_LOCAL_PORTABLE_ROOT':run.plan['rehearsal_root'],'AR_LOCAL_DATA_ROOT':run.plan['data_root']}.items():
        bwrap+=['--setenv',key,value]
    return run.command([*bwrap,'--chdir',str(control),'--','/usr/bin/python3','-I','-B',str(control/script),*args],timeout=timeout)

def public_qualification(run,candidate,q):
    require(set(q)=={'kind','manifest','manifest_sha256','core','core_sha256','provenance'} and q['kind'] in ('published-core','retained-source'),'unsupported qualification input')
    manifest=path(q['manifest'],directory=False);core=path(q['core'],directory=False)
    require(manifest.stat().st_size<=2*1024*1024 and core.stat().st_size<=64*1024*1024 and HEX64.fullmatch(q['manifest_sha256']) and HEX64.fullmatch(q['core_sha256']) and sha(manifest)==q['manifest_sha256'] and sha(core)==q['core_sha256'],'published input bytes differ')
    provenance=q['provenance']
    require(provenance=={'kind':'retained-predecessor-build','source_commit':run.plan['previous_commit'],'manifest_sha256':q['manifest_sha256'],'core_sha256':q['core_sha256']},'root-approved build provenance differs')
    require(manifest.parent==core.parent and os.statvfs(manifest.parent).f_flag&os.ST_RDONLY,'publication data not genuinely read-only')
    result=json.loads(worker(run,'public_core.py',(candidate,Path(run.plan['data_root'])),None,(str(candidate),str(manifest),str(core)),timeout=120))
    write(run.root/'published-qualification.json',{'plan_sha256':run.plan_sha,'manifest_sha256':q['manifest_sha256'],'core_sha256':q['core_sha256'],'provenance':provenance,'result':result})
    run.event('genuine-published-core',scope='published bytes, schema and internal financial reconciliation only',manifest_sha256=q['manifest_sha256'],core_sha256=q['core_sha256'],**result)
    return result

def service_state(run,service,production,*,rollback=False):
    _,original_id=state_topology(run.plan)
    require(service['unit']==UNIT and set(service)=={'unit','fragment_sha256','health_url'},'unsupported rehearsal service')
    raw=run.command(['/usr/bin/systemctl','show','--all','--property=Id,LoadState,ActiveState,MainPID,WorkingDirectory,User,FragmentPath,InvocationID,ControlGroup,NoNewPrivileges,ProtectSystem,ProtectHome,PrivateTmp,RestrictSUIDSGID,DropInPaths,EnvironmentFiles,PassEnvironment','--',UNIT],timeout=10,rollback=rollback).decode()
    x=dict(line.split('=',1) for line in raw.splitlines() if '=' in line)
    require(x.get('Id')==UNIT and x.get('LoadState')=='loaded' and x.get('WorkingDirectory')==str(production) and x.get('User') not in ('','root','0',None),'wrong isolated service identity')
    fragment=path(x['FragmentPath'],directory=False);st=fragment.stat();require(st.st_uid==0 and not st.st_mode&0o022 and sha(fragment)==service['fragment_sha256'],'service definition not root-controlled or changed')
    require(all(x.get(k)=='' for k in ('DropInPaths','EnvironmentFiles','PassEnvironment')),'service has unapproved overrides or inherited configuration')
    require(x.get('NoNewPrivileges')=='yes' and x.get('ProtectSystem')=='strict' and x.get('ProtectHome')=='yes' and x.get('PrivateTmp')=='yes' and x.get('RestrictSUIDSGID')=='yes','actual service hardening differs')
    if x.get('ActiveState')=='active':
        pid=int(x['MainPID']);require(pid>1,'invalid actual service PID');proc=Path('/proc')/str(pid)
        # Always inspect the service namespace; an RO host selection cannot
        # excuse a wrong dashboard bind or substitute the writable lease copy.
        data=Path(run.plan['data_root'])
        shown=proc/'root'/str(data/'state').lstrip('/')
        require(os.statvfs(shown).f_flag&os.ST_RDONLY
                and state_identity(shown)==original_id,
                'actual dashboard original state mount differs')
        status=dict(line.split(':',1) for line in (proc/'status').read_text().splitlines() if ':' in line)
        require(status.get('NoNewPrivs','').strip()=='1' and all(status.get(k,'').strip()=='0000000000000000' for k in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb')),'native service privilege scope differs')
        require((proc/'exe').resolve()==Path('/usr/bin/python3').resolve(),'native service executable differs')
        require(proc.stat().st_uid==pwd.getpwnam(x['User']).pw_uid!=0 and (proc/'cwd').resolve()==production,'actual native service UID/cwd differs')
        with (proc/'cmdline').open('rb') as f:raw_argv=f.read(32769)
        require(len(raw_argv)<=32768 and raw_argv.endswith(b'\0'),'invalid native argv')
        argv=[os.fsdecode(v) for v in raw_argv[:-1].split(b'\0')]
        q=run.plan['qualification'];port=str(urlsplit(service['health_url']).port)
        if q['kind']=='retained-source':
            expected=['/usr/bin/python3','-B',str(production/'cdr_dashboard_server.py'),'--exports',run.retained['export_root'],'--runs',str(Path(run.plan['data_root'])/'runs'),'--host','127.0.0.1','--port',port,'--site-root',str(Path(run.plan['site']['production_root'])/'site'),'--preload']
        else:
            expected=['/usr/bin/python3','-I','-B',str(CONTROL/'tools/pi_upgrade/rehearsal_service.py'),'--production-root',str(production),'--manifest',q['manifest'],'--core',q['core'],'--manifest-sha256',q['manifest_sha256'],'--core-sha256',q['core_sha256'],'--port',port]
        require(argv==expected,'native service argument identity differs')
        require(re.fullmatch('[0-9a-f]{32}',x['InvocationID']) and (proc/'cgroup').read_text().strip()=='0::'+x['ControlGroup'],'native service invocation/cgroup differs')
        x['start_ticks']=int((proc/'stat').read_text().rsplit(')',1)[1].split()[19])

    return x

def listener_identity(state,port):
    require(state.get('ActiveState')=='active','native service inactive')
    pid=int(state['MainPID']);proc=Path('/proc')/str(pid)
    # The fixed IPv4 loopback endpoint must have exactly one listening socket,
    # owned by the exact MainPID. All identity checks are repeated after probes.
    target='0100007F:'+format(port,'04X')
    rows=[]
    with (proc/'net'/'tcp').open('rt') as f:
        next(f)
        for line in f:
            row=line.split()
            if row[1]==target and row[3]=='0A':rows.append(row[9])
    require(len(rows)==1,'loopback listener not unique')
    sockets=set()
    for entry in (proc/'fd').iterdir():
        try:sockets.add(os.readlink(entry))
        except FileNotFoundError:continue
    require('socket:['+rows[0]+']' in sockets,'dashboard listener not owned by inspected MainPID')
    return (pid,state['InvocationID'],state['start_ticks'],state['ControlGroup'],rows[0])

def action(run,verb,*,rollback=False):
    require(verb in ('start','stop'),'unsupported service action')
    run.command(['/usr/bin/sudo','-n','--','/usr/bin/systemctl',verb,UNIT],timeout=45,rollback=rollback)

def probe(run,service,production,commit,expected,*,rollback=False):
    retained=run.plan['qualification']['kind']=='retained-source'
    parsed=urlsplit(service['health_url']);require(parsed.scheme=='http' and parsed.hostname=='127.0.0.1' and parsed.port and parsed.path==('/' if retained else '/health') and not parsed.query and not parsed.fragment and not parsed.username,'health must be fixed loopback')
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):raise Hold('health redirect rejected')
    opener=build_opener(ProxyHandler({}),NoRedirect());end=time.monotonic()+min(30,run.remaining(0 if rollback else ROLLBACK_RESERVE))
    if retained:
        # One bounded readiness wait, then the real existing verifier once.
        ready=False
        while time.monotonic()<end:
            try:
                observed=listener_identity(service_state(run,service,production,rollback=rollback),parsed.port)
                with opener.open(service['health_url']+'api/latest',timeout=2) as response:
                    require(response.status==200 and response.geturl()==service['health_url']+'api/latest','dashboard readiness redirect')
                    raw=response.read(65537);require(len(raw)<=65536,'latest response exceeds bound')
                    latest=json.loads(raw);require(latest.get('run_date')==expected['run_date'],'dashboard selected date differs')
                ready=True;break
            except (OSError,ValueError,Hold):time.sleep(.25)
        require(ready,'actual dashboard readiness unavailable')
        run.command([sys.executable,'-B',CONTROL/'verify_local.py','--base-url',service['health_url'],'--require-banks-rates','--expect-run-date',expected['run_date'],'--history-mode','compact'],timeout=120,rollback=rollback)
        banks_url=service['health_url']+'api/banks?date='+expected['run_date']
        digest=hashlib.sha256();total=0
        with opener.open(banks_url,timeout=2) as response:
            require(response.status==200 and response.geturl()==banks_url and response.headers.get('Content-Encoding','identity')=='identity','dashboard banks response differs')
            for block in iter(lambda:response.read(1024*1024),b''):
                run.remaining(0 if rollback else ROLLBACK_RESERVE);total+=len(block)
                require(total<=512*1024*1024,'dashboard banks response exceeds bound');digest.update(block)
        require(digest.hexdigest()==run.retained['banks_sha256'],'served dashboard data differs from audited export')
        state=service_state(run,service,production,rollback=rollback)
        require(listener_identity(state,parsed.port)==observed and git(run,production,'rev-parse','HEAD',rollback=rollback).decode().strip()==commit,'dashboard invocation or deployed commit differs')
        return {'commit':commit,'pid':int(state['MainPID']),'invocation_id':state['InvocationID'],'actual_dashboard_verified':True,'run_date':expected['run_date'],'banks_sha256':digest.hexdigest()}
    while time.monotonic()<end:
        try:
            observed=listener_identity(service_state(run,service,production,rollback=rollback),parsed.port)
            with opener.open(service['health_url'],timeout=2) as response:
                require(response.geturl()==service['health_url'] and response.status==200,'health redirect or status')
                body=response.read(65537);require(len(body)<=65536,'health body exceeds bound');actual=json.loads(body)
            state=service_state(run,service,production,rollback=rollback)
            require(listener_identity(state,parsed.port)==observed and actual['pid']==int(state['MainPID']) and actual['invocation_id']==state['InvocationID'] and actual['commit']==commit and actual['financial']==expected,'native running service or actual financial readback differs')
            return {'commit':commit,'pid':int(state['MainPID']),'invocation_id':state['InvocationID'],'financial':actual['financial']}
        except (OSError,ValueError,KeyError,Hold):time.sleep(.25)
    raise Hold('actual service readiness did not verify')

def exchange(run,record,*,rollback=False):
    # Existing production atomic exchange primitive; exact original directory
    # identities determine recovery even if a post-switch validation failed.
    sys.path.insert(0,str(CONTROL));from pi_ci_release import exchange as native_exchange,identity
    a,b=record['production'],record['stage']
    prior,desired=(record['new_dir'],record['old_dir']) if rollback else (record['old_dir'],record['new_dir'])
    require(identity(a)==prior and identity(b)==desired,'exchange directory identity drift')
    if not rollback:require(checkout_identity(run,a,record['previous'])==record['before'],'exchange incumbent drift')
    require(checkout_identity(run,b,record['previous'] if rollback else record['target'],rollback=rollback)==(record['before'] if rollback else record['desired']),'exchange counterpart drift')
    native_exchange(a,b,prior,desired)
    require(checkout_identity(run,a,record['previous'] if rollback else record['target'],rollback=rollback)==(record['before'] if rollback else record['desired']),'atomic exchange readback differs')

def ensure_stopped(run,service,production,*,rollback=False):
    # Intent may have been acted on even if the command returned an error.
    state=service_state(run,service,production,rollback=rollback)
    if state['ActiveState']!='inactive' or state['MainPID']!='0':action(run,'stop',rollback=rollback)
    state=service_state(run,service,production,rollback=rollback)
    require(state['ActiveState']=='inactive' and state['MainPID']=='0','service did not stop; preserve custody')

def cleanup_owned(run,records):
    for item in records:
        for p in (item['stage'],run.root/(item['name']+'-rollback-verify.git'),run.root/(item['name']+'-candidate-verify.git')):
            require(p.parent==run.root and p.resolve()==p and p.is_dir() and p.stat().st_uid==os.geteuid(),'unexpected cleanup path')
            shutil.rmtree(p)
    run.event('cleanup',retained_operation=str(run.root),retained='exact standalone bundles and actual receipts; owned staging checkouts removed')

def durable_records(records):
    return [{**item,'stage':str(item['stage']),'production':str(item['production'])} for item in records]

def restore(run,records,service,production,financial,cancellation,*,recovery=False):
    cancellation['restoring']=True
    if recovery:run.queue_guard()
    ensure_stopped(run,service,production,rollback=True)
    sys.path.insert(0,str(CONTROL));from pi_ci_release import identity
    # Actual directory inode pairs determine precisely which exchanges happened,
    # including a crash immediately after the atomic rename. Restore AR then site.
    for item in records:
        if recovery:run.queue_guard()
        actual=identity(item['production']);other=identity(item['stage'])
        if [actual,other]==[item['new_dir'],item['old_dir']]:exchange(run,item,rollback=True)
        else:require([actual,other]==[item['old_dir'],item['new_dir']],'ambiguous exchange identity; stop and retain custody')
        require(checkout_identity(run,item['production'],item['previous'],rollback=True)==item['before'],'restored predecessor differs')
    if recovery:run.queue_guard()
    action(run,'start',rollback=True)
    restored=probe(run,service,production,records[0]['previous'],financial,rollback=True)
    run.event('real-inverse-restored',**restored)
    return restored

def root_controlled_file(p):
    for q in (p,*p.parents):
        st=q.lstat()
        require(st.st_uid==0 and not st.st_mode&0o022 and not q.is_symlink(),'approval not root-controlled')
    return bounded_read(p,2*1024*1024)

def approved_plan(planfile):
    expected=Path('/etc/ar-local-upgrade-rehearsal/approved-plan.json')
    require(planfile==expected,'exact root-approved rehearsal plan required')
    raw=root_controlled_file(planfile)
    plan=json.loads(raw,object_pairs_hook=unique);require(plan['schema']==SCHEMA,'unknown upgrade plan')
    record=plan['record']
    require(set(record)=={'document_id','document_version','document_containing_commit','controlled_plan_sha256','raw_file_sha256','operator'} and record['document_id']=='ARL-OPS-001' and record['document_version']=='1.5' and record['operator']==pwd.getpwuid(os.geteuid()).pw_name and HEX40.fullmatch(record['document_containing_commit']),'execution record identity differs')
    doc=CONTROL/'docs/PI_INGEST_PAYLOAD_RECOVERY_RUNBOOK.md';body=bounded_read(doc,2*1024*1024)
    canonical=body.decode('utf-8').replace('\r\n','\n').replace('\r','\n')
    digest=record['controlled_plan_sha256']
    require(digest=='a512b7424de16dabf7d0b71db00539b4b0b653d1239749bceda6b27e05bd7ada' and canonical.count(digest)==2 and hashlib.sha256(canonical.replace(digest,'PLAN_SHA256_PENDING').encode()).hexdigest()==digest and hashlib.sha256(body).hexdigest()==record['raw_file_sha256'],'controlled runbook identity differs')
    actual=subprocess.run(['/usr/bin/git','-c','core.hooksPath=/dev/null','-c','protocol.allow=never','--no-optional-locks','-C',str(CONTROL),'log','-1','--format=%H','--','docs/PI_INGEST_PAYLOAD_RECOVERY_RUNBOOK.md'],env=ENV,capture_output=True,timeout=5,check=True).stdout.decode().strip()
    require(actual==record['document_containing_commit'],'runbook-containing commit differs')
    return plan,hashlib.sha256(raw).hexdigest()

def execute(planfile,recover=False):
    plan,plan_sha=approved_plan(planfile)
    # Live production is paused and requires separately qualified genuine policy
    # and existing root-controlled transaction. Never reinterpret a rehearsal as live.
    require(plan['mode']=='rehearsal','live upgrade paused; existing trusted live activator not qualified by rehearsal')
    require(os.geteuid()!=0 and sys.platform=='linux','ordinary native Linux controller required')
    require(set(plan)=={'schema','mode','rehearsal_root','operation_root','source_repository','production_root','data_root','previous_commit','target_commit','site','qualification','service','deadline_utc','record','state_binding'},'unexpected plan fields')
    root=path(plan['rehearsal_root']);require(root.stat().st_uid==os.geteuid() and stat.S_IMODE(root.stat().st_mode)==0o700,'isolated owner-private rehearsal root required')
    production=under(root,path(plan['production_root']));data=under(root,path(plan['data_root']));operation=under(root,path(plan['operation_root'],exists=recover));source=path(plan['source_repository'])
    require(not any(x==y or x in y.parents or y in x.parents for i,x in enumerate((source,production,data,operation)) for y in (source,production,data,operation)[i+1:]),'overlapping roots')
    vm=subprocess.run(['/usr/bin/systemd-detect-virt','--vm'],env=ENV,capture_output=True,text=True,timeout=5)
    require(vm.returncode==0 and vm.stdout.strip() in ('qemu','kvm') and os.uname().machine in ('aarch64','arm64') and not Path('/etc/ar-local').exists() and not Path('/var/lib/ar-local-drive-backup/credentials').exists(),'actual disposable isolated ARM VM without production credentials required')
    state_topology(plan)
    site=plan['site'];require(isinstance(site,dict) and set(site)=={'source_repository','production_root','previous_commit','target_commit'},'site dependency must be explicitly bound')
    site_prod=under(root,path(site['production_root']))
    with target_locks((production,site_prod)),termination_guard() as cancellation:
        if recover:return recover_locked(plan,plan_sha,root,production,operation,cancellation)
        return execute_locked(plan,plan_sha,root,production,data,operation,source,site_prod,cancellation)

def recover_locked(plan,plan_sha,root,production,operation,cancellation):
    approval=json.loads(root_controlled_file(Path('/etc/ar-local-upgrade-rehearsal/recovery-approval.json')),object_pairs_hook=unique)
    require(set(approval)=={'plan_sha256','deadline_utc','journal_sha256','retained_result_sha256','public_receipt_sha256','attempt_id','restored_sha256'} and approval['plan_sha256']==plan_sha and re.fullmatch(r'[0-9a-f]{32}',approval['attempt_id']),'exact root-approved recovery authority required')
    def approved_evidence(relative,key):
        raw=bounded_read(path(operation/relative,directory=False),2*1024*1024)
        require(HEX64.fullmatch(approval[key]) and hashlib.sha256(raw).hexdigest()==approval[key],'root-approved recovery evidence differs: '+relative)
        return json.loads(raw,object_pairs_hook=unique)
    marker=operation/'restored.json';marked=os.path.lexists(marker)
    if marked:
        restored_marker=approved_evidence('restored.json','restored_sha256')
        require(restored_marker['plan_sha256']==plan_sha and restored_marker['restored']['commit']==plan['previous_commit'],'restoration marker differs')
    else:require(approval['restored_sha256'] is None,'approved restoration marker missing')
    journal=approved_evidence('exchange-recovery.json','journal_sha256')
    require(set(journal)=={'schema','plan_sha256','records','financial','retained','service'} and journal['schema']=='ar-local-pi-exchange-recovery-v1' and journal['plan_sha256']==plan_sha and journal['service']==plan['service'],'recovery journal differs')
    # Validate immutable plan/path mapping before trusting persisted inode records.
    expected=[('ar-local',plan['production_root'],plan['previous_commit'],plan['target_commit'])]
    if plan['site']['previous_commit']!=plan['site']['target_commit']:expected.append(('website',plan['site']['production_root'],plan['site']['previous_commit'],plan['site']['target_commit']))
    records=journal['records'];require(len(records)==len(expected),'recovery record count differs')
    for item,(name,target,previous,desired) in zip(records,expected):
        require(set(item)=={'name','production','stage','previous','target','before','desired','old_dir','new_dir'} and (item['name'],item['production'],item['previous'],item['target'])==(name,target,previous,desired) and item['stage']==str(operation/(name+'-candidate')),'recovery plan binding differs')
        item['production']=path(item['production'])
        stage_exists=os.path.lexists(item['stage'])
        require(stage_exists or marked,'unrestored recovery stage missing')
        item['stage']=path(item['stage'],exists=stage_exists)
        require(item['before']['commit']==previous and item['desired']['commit']==desired and item['old_dir']!=item['new_dir'],'recovery object identities differ')
    q=plan['qualification'];real=journal['retained'];financial=journal['financial']
    retained=approved_evidence('retained-audit/retained-source-result.json','retained_result_sha256')
    published=approved_evidence('published-qualification.json','public_receipt_sha256')
    require(q['provenance']=={'kind':'retained-predecessor-build','source_commit':plan['previous_commit'],'manifest_sha256':q['manifest_sha256'],'core_sha256':q['core_sha256']} and published=={'plan_sha256':plan_sha,'manifest_sha256':q['manifest_sha256'],'core_sha256':q['core_sha256'],'provenance':q['provenance'],'result':financial},'original approved publication provenance differs')
    data=path(plan['data_root']);manifest=path(q['manifest'],directory=False);core=path(q['core'],directory=False)
    require(re.fullmatch(r'\d{4}-\d{2}-\d{2}',real['run_date']) and real['run_date']==financial['run_date'],'recovery observation date differs')
    exports=path(real['export_root']);banks=path(exports/'dashboard-cache'/real['run_date']/'banks.json',directory=False)
    require(exports.is_relative_to(data/'runs') and manifest.is_relative_to(data) and core.is_relative_to(data) and all(os.statvfs(p).f_flag&os.ST_RDONLY for p in (data,exports,manifest,core,banks)),'recovery inputs not canonical actual read-only data')
    require(manifest.stat().st_size<=2*1024*1024 and core.stat().st_size<=64*1024*1024 and banks.stat().st_size<=512*1024*1024 and sha(manifest)==q['manifest_sha256'] and sha(core)==q['core_sha256'] and sha(banks)==real['banks_sha256'] and real==retained and real['source_observation']==financial['source_observation'] and real['section_rate_digests']=={k:v['rate_digest'] for k,v in financial['sections'].items()},'recovery audited evidence differs')
    lock=root/'upgrade.lock';fd=None;st=None
    try:
        if os.path.lexists(lock):
            fd=os.open(lock,os.O_WRONLY|os.O_NOFOLLOW);st=os.fstat(fd);ls=lock.lstat()
            require(stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid() and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o600 and (st.st_dev,st.st_ino)==(ls.st_dev,ls.st_ino),'recovery lock identity differs')
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        else:require(marked,'unrestored recovery lock missing')
        recovery=operation/('recovery-'+approval['attempt_id']);recovery.mkdir(mode=0o700)
        recovery_plan={**plan,'deadline_utc':approval['deadline_utc']}
        run=Run(recovery,recovery_plan,plan_sha);run.retained=real
        run.event('recovery-authority',attempt_id=approval['attempt_id'],journal_sha256=approval['journal_sha256'],retained_result_sha256=approval['retained_result_sha256'],public_receipt_sha256=approval['public_receipt_sha256'])
        try:
            run.bind_native_queue();run.queue_guard()
            sys.path.insert(0,str(CONTROL));from pi_ci_release import identity
            old_pairs=all(identity(i['production'])==i['old_dir'] and (not i['stage'].exists() or identity(i['stage'])==i['new_dir']) for i in records)
            state=service_state(run,plan['service'],production,rollback=True)
            if marked or old_pairs and state['ActiveState']=='active':
                require(old_pairs,'restoration marker disagrees with current directory identities')
                for item in records:
                    require(checkout_identity(run,item['production'],item['previous'],rollback=True)==item['before'],'already-restored predecessor differs')
                restored=probe(run,plan['service'],production,records[0]['previous'],financial,rollback=True)
                run.event('already-restored-readback',**restored)
            else:
                restored=restore(run,records,plan['service'],production,financial,cancellation,recovery=True)
            if not marked:write(marker,{'at':now(),'plan_sha256':plan_sha,'restored':restored,'recovery':True})
            run.queue_guard()
            if fd is not None:
                ls=lock.lstat();require((st.st_dev,st.st_ino)==(ls.st_dev,ls.st_ino),'recovery lock changed')
                lock.unlink();sync_dir(root)
            else:require(not os.path.lexists(lock),'unexpected recovery lock appeared')
            return run.finish('ROLLED_BACK',reason='interrupted rehearsal restored',full_live_qualification=False)
        except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
            return run.finish('BLOCKED',reason=str(error),rollback_required=True,full_live_qualification=False)
    finally:
        if fd is not None:os.close(fd)

def execute_locked(plan,plan_sha,root,production,data,operation,source,site_prod,cancellation):
    lock=root/'upgrade.lock';fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    run=None; switched=[]; stopped=False; completed=False; mutation_intent=False; restored_ok=False
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        operation.mkdir(mode=0o700);run=Run(operation,plan,plan_sha);run.event('preflight',root=str(root),platform=sys.platform,architecture=os.uname().machine);run.bind_native_queue()
        ar=stage_repo(run,'ar-local',source,production,plan['previous_commit'],plan['target_commit'],AR_ORIGIN);require(ar is not None,'no AR-local change to rehearse')
        records=[ar];site=plan['site'];site_source=path(site['source_repository']);require(not any(site_prod==p or site_prod in p.parents or p in site_prod.parents for p in (source,production,data,operation)),'site production overlap')
        s=stage_repo(run,'website',site_source,site_prod,site['previous_commit'],site['target_commit'],SITE_ORIGIN)
        if s:records.append(s)
        require(all(path(plan['qualification'][k],directory=False).is_relative_to(data) for k in ('manifest','core')),'published evidence must remain in isolated data root')
        financial=public_qualification(run,ar['stage'],plan['qualification'])
        retained=plan['qualification']['kind']=='retained-source'
        require(retained,'published-core-only service activation is not qualified; authenticated sandbox evidence retained')
        audit=operation/'retained-audit';audit.mkdir(mode=0o700)
        worker(run,'retained_source.py',(ar['stage'],production,data),audit,(str(ar['stage']),str(production),str(data),str(audit)),timeout=3600)
        real=read_json(audit/'retained-source-result.json')
        require(real['status']=='PASS_GENUINE_RETAINED_SOURCE' and real['target_commit']==ar['target'] and real['run_date']==financial['run_date'] and real['source_observation']==financial['source_observation'] and real['section_rate_digests']=={k:v['rate_digest'] for k,v in financial['sections'].items()},'actual audited observation or section digest differs from publication')
        require(path(real['export_root']).is_relative_to(data/'runs') and HEX64.fullmatch(real['banks_sha256']),'retained export identity differs')
        run.retained=real;run.event('genuine-retained-source',**real)
        # Actual published proof is not original source audit, independent app
        # financial verification, off-device backup, or live Pi admission.
        run.event('scope',financial_source_audit='PASS_GENUINE_RETAINED_SOURCE' if retained else 'NOT_QUALIFIED_PUBLIC_CORE_ONLY',app_native_financial='NOT_QUALIFIED',off_device_recovery='NOT_QUALIFIED',live_activation='NOT_AUTHORIZED')
        run.queue_guard();service=plan['service'];before=probe(run,service,production,ar['previous'],financial);run.event('incumbent-ready',**before)
        run.queue_guard()
        write(operation/'exchange-recovery.json',{'schema':'ar-local-pi-exchange-recovery-v1','plan_sha256':plan_sha,'records':durable_records(records),'financial':financial,'retained':real,'service':service})
        mutation_intent=True
        try:
            run.event('exchange-intent',previous=ar['previous'],target=ar['target'],site_changed=bool(s))
            stopped=True;ensure_stopped(run,service,production)
            for item in reversed(records):
                switched.append(item);exchange(run,item)
                run.event('exchange-'+item['name'],production_inode=item['new_dir'],stage_inode=item['old_dir'])
            action(run,'start');stopped=False
            after=probe(run,service,production,ar['target'],financial);run.event('candidate-ready',**after)
        finally:
            stopped=True
            restored=restore(run,records,service,production,financial,cancellation)
            write(operation/'restored.json',{'at':now(),'plan_sha256':plan_sha,'restored':restored,'recovery':False})
            stopped=False;restored_ok=True
        require(not cancellation['cancelled'],'rehearsal cancelled; actual predecessor restored')
        require(checkout_identity(run,production,ar['previous'],rollback=True)==ar['before'],'final predecessor mismatch')
        if s:require(checkout_identity(run,s['production'],s['previous'],rollback=True)==s['before'],'website predecessor mismatch')
        cleanup_owned(run,records);completed=True
        return run.finish('PASS',full_live_qualification=False,original_source_audit=retained,app_native_financial=False,off_device_recovery=False)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
        if run:return run.finish('ROLLED_BACK' if restored_ok else 'BLOCKED',reason=str(error),rollback_required=mutation_intent and not restored_ok,service_may_be_stopped=stopped,full_live_qualification=False)
        raise
    finally:
        try:
            if completed or restored_ok or not mutation_intent and not (operation/'exchange-recovery.json').exists():
                st=os.fstat(fd);entry=lock.lstat();require((st.st_dev,st.st_ino)==(entry.st_dev,entry.st_ino),'operation lock identity changed');lock.unlink();sync_dir(root)
        finally:os.close(fd) # ambiguous BLOCKED retains exact lock for recovery

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--plan',required=True,type=Path);parser.add_argument('--recover',action='store_true');args=parser.parse_args()
    try:return execute(path(args.plan,directory=False),args.recover)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
        print(json.dumps({'result':'BLOCKED','reason':str(error),'live_deployment_authority':False}),flush=True);return 2
if __name__=='__main__':raise SystemExit(main())
