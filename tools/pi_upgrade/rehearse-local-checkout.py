"""Real native ARM disposable-runner proof of the shared local checkout primitive.

No collector, financial, macro DB, deployment, or live admission claim. Uses
actual public Git objects, an actual systemd unit, ordinary pi Git processes
and real pidfd interruption. The production root must not exist.
"""
from __future__ import annotations
import argparse, ctypes, hashlib, json, os, platform, pwd, select, signal, stat, struct, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace

def need(value, reason):
    if not value: raise ValueError(reason)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,required=True)
    p.add_argument('--previous',required=True)
    p.add_argument('--target',required=True)
    a=p.parse_args()
    need(os.geteuid()==0 and platform.machine()=='aarch64','actual root native ARM rehearsal unit required')
    need(Path('/proc/1/comm').read_text().strip()=='systemd','actual systemd required')
    need(os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted','disposable hosted runner required')
    group=Path('/proc/self/cgroup').read_text().strip().removeprefix('0::')
    need(group=='/system.slice/ar-local-native-checkout-rehearsal.service','exact disposable unit required')
    work=Path('/srv/ar-local-native-checkout-rehearsal')
    production=Path('/srv/ar-local')
    need(not os.path.lexists(work) and not os.path.lexists(production) and not Path('/etc/ar-local').exists(),'refusing existing production or rehearsal root')
    need(a.source.resolve()==a.source and a.source.is_dir() and a.previous!=a.target and all(len(x)==40 and all(c in '0123456789abcdef' for c in x) for x in (a.previous,a.target)),'exact distinct source commits required')
    pi=pwd.getpwuid(1000);need(pi.pw_uid==1000 and pi.pw_gid>0 and pwd.getpwnam(pi.pw_name)==pi,'actual ordinary UID/GID differs')
    work.mkdir(mode=0o755);control=work/'control';control.mkdir(mode=0o755)
    for name in ('pi_cdr_quality_local_checkout.py','pi_ci_release.py','pi_ci_resources.py'):
        raw=(a.source/name).read_bytes()
        file=control/name;file.write_bytes(raw);file.chmod(0o444)
    sys.path.insert(0,str(control))
    import pi_cdr_quality_local_checkout as activate
    import pi_ci_release as release
    import pi_ci_resources as resources
    ticks=int(Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19])
    binding={'cgroup':group,'owner_pid':os.getpid(),'owner_ticks':ticks}
    observer=resources.Observer(binding).start()
    deadline=time.monotonic()+300
    def guard():
        need(time.monotonic()<deadline and Path('/proc/self/cgroup').read_text().strip()=='0::'+group,'actual native rehearsal scope elapsed or changed')
        observer.check()
    backend=SimpleNamespace(binding=binding,monitor=observer,guard=guard,rollback_guard=guard)
    env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','HOME':'/nonexistent','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_NO_REPLACE_OBJECTS':'1','GIT_NO_LAZY_FETCH':'1','GIT_TERMINAL_PROMPT':'0','GIT_OPTIONAL_LOCKS':'0'}
    def git(repo,*args):
        guard()
        return subprocess.run(['/usr/bin/git','-c','safe.directory='+str(repo),'-c','safe.directory='+str(a.source),'-c','core.hooksPath=/dev/null','-c','protocol.allow=never','-c','protocol.file.allow=always','-C',str(repo),*map(str,args)],env=env,stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=90).stdout
    def source_map(repo,revision):
        rows=git(repo,'ls-tree','-rz',revision).split(b'\0')
        need(rows.pop()==b'','actual tree inventory truncated')
        entries={}
        objects=[]
        for row in rows:
            header,raw=row.split(b'\t',1);mode,kind,oid=header.split()
            name=os.fsdecode(raw);release.relative(name)
            need(mode in (b'100644',b'100755') and kind==b'blob' and name not in entries,'unsupported actual tree object')
            entries[name]=oid;objects.append(oid)
        raw=subprocess.run(['/usr/bin/git','-c','safe.directory='+str(repo),'-C',str(repo),'cat-file','--batch'],env=env,input=b'\n'.join(objects)+b'\n',capture_output=True,check=True,timeout=90).stdout
        need(len(raw)<=256*1024**2,'actual raw source exceeds bound')
        offset=0;result={}
        for name,oid in entries.items():
            end=raw.index(b'\n',offset);header=raw[offset:end].split()
            need(header[:2]==[oid,b'blob'],'actual object identity differs')
            size=int(header[2]);body=raw[end+1:end+1+size]
            need(len(body)==size and hashlib.sha1(f'blob {size}\0'.encode()+body).hexdigest().encode()==oid,'actual object hash differs')
            result[name]=hashlib.sha256(body).hexdigest();offset=end+size+2
        need(offset==len(raw),'unexpected actual object output')
        return result
    try:
        # Exact private root-owned full bundle, no broad remote fetch.
        store=work/'objects.git';store.mkdir()
        git(store,'init','--bare')
        for revision in (a.previous,a.target):
            git(store,'fetch','--no-tags','--no-write-fetch-head',a.source,revision)
        refs={}
        maps={}
        for label,revision in (('predecessor',a.previous),('candidate',a.target)):
            git(store,'update-ref','refs/heads/rehearsal',revision)
            git(store,'symbolic-ref','HEAD','refs/heads/rehearsal')
            bundle=work/(label+'.bundle');git(store,'bundle','create',bundle,'HEAD');bundle.chmod(0o444)
            need(git(store,'bundle','list-heads',bundle).decode().splitlines()==[revision+' HEAD'],'actual full bundle head differs')
            refs['producer_'+label]={'path':str(bundle),'sha256':release.sha(bundle,guard)}
            maps[label]=source_map(store,revision)
        recovery=work/'code-recovery.json';release.write(recovery,{'evidence':refs})
        production.mkdir(mode=0o755);repo=activate.PRODUCTION;repo.mkdir(mode=0o755);os.chown(repo,pi.pw_uid,pi.pw_gid)
        # Ordinary Git initialization/import in the actual new disposable root.
        activate.monitored_worker(activate.local_git_args(repo,'init','--template=/dev/null',owner=pi),binding,guard,work/'init.log',observer,timeout=30)
        context={'work':work,'sealed':{'evidence':{'local_recovery':{'path':str(recovery),'sha256':release.sha(recovery,guard)}}}}
        activate.local_checkout(context,backend,repo,'producer_predecessor',a.previous,'initial',owner=pi)
        old,new=maps['predecessor'],maps['candidate']
        activate.local_readback(repo,a.previous,old,guard,owner=pi);activate.local_switch_paths(repo,old,new)
        inode=release.identity(repo)
        activate.local_checkout(context,backend,repo,'producer_candidate',a.target,'normal-forward',owner=pi)
        activate.local_readback(repo,a.target,new,guard,owner=pi)
        activate.local_checkout(context,backend,repo,'producer_predecessor',a.previous,'normal-inverse',rollback=True,owner=pi)
        activate.local_readback(repo,a.previous,old,guard,owner=pi);activate.local_switch_paths(repo,old,new)
        need(release.identity(repo)==inode,'actual in-place checkout changed root identity')
        # Observe a real close-write of a target-added source path, then signal
        # only its own live actual Git process via pidfd. No manual fake files.
        target_only=sorted(set(new)-set(old))
        root_names={name for name in target_only if '/' not in name}
        need(root_names,'actual target has no suitable new root source path')
        libc=ctypes.CDLL(None,use_errno=True)
        fd=libc.inotify_init1(os.O_CLOEXEC|os.O_NONBLOCK);need(fd>=0,'native inotify unavailable')
        pidfd=None;proc=None;observed=None
        try:
            need(libc.inotify_add_watch(fd,os.fsencode(repo),0x00000008)>=0,'native close-write watch unavailable')
            activate.record_checkout_intent(context,backend,repo,a.target,'forward-producer-checkout',owner=pi)
            with (work/'interrupted-checkout.log').open('xb') as log:
                # Exact source commit was validated above; use the shared ordinary
                # checkout argv and confirm the privileged wrapper and fixed command.
                argv=activate.local_git_args(repo,'checkout','--no-overwrite-ignore','--detach',a.target,owner=pi)
                need(argv[:10]==['/usr/bin/setpriv',f'--reuid={pi.pw_uid}',f'--regid={pi.pw_gid}',
                     '--clear-groups','--no-new-privs','--bounding-set=-all','--inh-caps=-all','--ambient-caps=-all','--','/usr/bin/git'] and
                     argv[-6:]==['-C',str(repo),'checkout','--no-overwrite-ignore','--detach',a.target],
                     'actual ordinary checkout argv differs')
                # ENV is the fixed imported Git environment, never caller environment;
                # no shell evaluation, no inherited descriptors or stdin.
                proc=subprocess.Popen(argv,env=activate.ENV,cwd='/',stdin=subprocess.DEVNULL,stdout=log,stderr=log,shell=False,close_fds=True)
                observer.worker_active=True;pidfd=os.pidfd_open(proc.pid)
                until=time.monotonic()+10
                while time.monotonic()<until and proc.poll() is None and observed is None:
                    guard()
                    if not select.select([fd],[],[],.05)[0]:continue
                    raw=os.read(fd,65536);pos=0
                    while pos<len(raw):
                        _,mask,_,n=struct.unpack_from('iIII',raw,pos);pos+=16
                        name=os.fsdecode(raw[pos:pos+n].rstrip(b'\0'));pos+=n
                        if mask&8 and name in root_names and proc.poll() is None:
                            signal.pidfd_send_signal(pidfd,signal.SIGSTOP)
                            observed=name;break
                need(observed is not None and proc.poll() is None,'no live actual checkout interruption observed')
                until=time.monotonic()+2
                while time.monotonic()<until and proc.poll() is None:
                    if Path('/proc',str(proc.pid),'status').read_text().split('State:',1)[1].strip().startswith('T'):break
                    time.sleep(.005)
                else:raise ValueError('actual owned Git stop not observed')
                signal.pidfd_send_signal(pidfd,signal.SIGKILL)
                need(proc.wait(timeout=5)==-signal.SIGKILL,'actual owned Git interruption not observed')
        finally:
            if proc is not None and proc.poll() is None and pidfd is not None:signal.pidfd_send_signal(pidfd,signal.SIGKILL);proc.wait(timeout=5)
            observer.worker_active=False
            if pidfd is not None:os.close(pidfd)
            os.close(fd)
        need(not (resources.members(group)-set(observer.excluded)),'owned interrupted worker not closed')
        activate.local_recover_partial(context,backend,repo,'producer',a.previous,a.target,old,new,'real-interruption',owner=pi)
        activate.local_readback(repo,a.previous,old,guard,owner=pi);activate.local_switch_paths(repo,old,new)
        need(release.identity(repo)==inode,'actual inverse root identity differs')
        prefix_log=work/'real-interruption-partial-prefix.jsonl'
        partial=[]
        if prefix_log.exists():
            need(prefix_log.is_file() and not prefix_log.is_symlink() and prefix_log.stat().st_size<=65536,'actual prefix diagnostic exceeds bounds')
            partial=[json.loads(line) for line in prefix_log.read_text().splitlines()]
            need(all(row['path'] in old.keys()|new.keys() for row in partial),'actual partial repair scope differs')
        receipt={'schema':'ar-local-native-checkout-primitive-v1','result':('PASS_ACTUAL_NATIVE_PRIMITIVE_ONLY' if partial else 'HOLD_NO_ACTUAL_PARTIAL_PREFIX_OBSERVED'),'previous':a.previous,'target':a.target,'uid':pi.pw_uid,'gid':pi.pw_gid,'ordinary_account':pi.pw_name,'interrupted_actual_path':observed,'previous_tracked':len(old),'target_tracked':len(new),'bundle_sha256':{k:v['sha256'] for k,v in refs.items()},'root_identity':inode,'actual_partial_prefix_repairs':partial,'partial_prefix_branch_observed':bool(partial),'macro_state':'NOT_EXERCISED_NO_GENUINE_HOST_STATE','full_admission':'NOT_ASSESSED'}
        guard()
        retained=work/'production-retained';need(not os.path.lexists(retained),'unexpected retained root')
        production.rename(retained)
        need(not os.path.lexists(production) and release.identity(retained/'AR-local')==inode,'actual isolated native checkout custody differs')
        result=observer.close();need(result['result']=='PASS','actual resource observer failed')
        receipt['resources']=result;release.write(work/'receipt.json',receipt)
        print(json.dumps(receipt,sort_keys=True));return 0 if partial else 2
    finally:
        if not observer.stop.is_set():observer.close()
if __name__=='__main__':raise SystemExit(main())
