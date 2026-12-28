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
UNIT = 'ar-local-upgrade-rehearsal.service'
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

def read_json(p, maximum=2*1024*1024):
    require(p.stat().st_size<=maximum, 'JSON exceeds bound')
    return json.loads(p.read_bytes(),object_pairs_hook=unique)

def write(p,value):
    with p.open('x',encoding='utf-8') as f:
        json.dump(value,f,sort_keys=True,indent=2,allow_nan=False); f.write('\n');f.flush();os.fsync(f.fileno())
    fd=os.open(p.parent,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)

def now(): return datetime.now(timezone.utc).isoformat()

class Run:
    def __init__(self, root, plan, plan_sha):
        self.root=root; self.plan=plan; self.started=time.monotonic();self.events=[]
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
        result=subprocess.run(list(map(str,args)),cwd=cwd,env=ENV,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=t,check=False)
        require(len(result.stdout)<=32*1024*1024 and len(result.stderr)<=1024*1024,'command output bound exceeded')
        require(result.returncode==0,f'{Path(str(args[0])).name} exited {result.returncode}')
        return result.stdout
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
        require(j['project']=='ar-local' and j['resources']==['ar-local'] and j['mode']=='exclusive' and j['state']=='running' and j['cgroup']=='/system.slice/'+self.queue and j['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'native exclusive queue identity differs')
        require(not any(x is not j and x.get('state')!='waiting' and ('ar-local' in x['resources'] or 'host' in x['resources']) for x in state['jobs']),'conflicting native queue')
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
               'elapsed_seconds':round(time.monotonic()-self.started,3),'operator_commands':1,'events':self.events,
               'live_deployment_authority':False,'finished_at':now(),**extra}
        write(self.root/'result.json',value);print(json.dumps(value,sort_keys=True),flush=True)
        return 0 if result=='PASS_OPERATIONAL_REHEARSAL' else 2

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

def public_qualification(run,candidate,q):
    require(set(q)=={'kind','manifest','manifest_sha256','core','core_sha256'} and q['kind'] in ('published-core','retained-source'),'unsupported qualification input')
    manifest=path(q['manifest'],directory=False);core=path(q['core'],directory=False)
    require(HEX64.fullmatch(q['manifest_sha256']) and HEX64.fullmatch(q['core_sha256']) and sha(manifest)==q['manifest_sha256'] and sha(core)==q['core_sha256'],'published input bytes differ')
    # Real existing producer functions in the exact candidate, ordinary UID only.
    result=json.loads(run.command([sys.executable,'-B',Path(__file__).with_name('public_core.py'),candidate,manifest,core],timeout=120))
    run.event('genuine-published-core',scope='published bytes, schema and internal financial reconciliation only',manifest_sha256=q['manifest_sha256'],core_sha256=q['core_sha256'],**result)
    return result

def service_state(run,service,production,*,rollback=False):
    require(service['unit']==UNIT and set(service)=={'unit','fragment_sha256','health_url'},'unsupported rehearsal service')
    raw=run.command(['/usr/bin/systemctl','show','--property=Id,LoadState,ActiveState,MainPID,WorkingDirectory,User,FragmentPath','--',UNIT],timeout=10,rollback=rollback).decode()
    x=dict(line.split('=',1) for line in raw.splitlines() if '=' in line)
    require(x.get('Id')==UNIT and x.get('LoadState')=='loaded' and x.get('WorkingDirectory')==str(production) and x.get('User') not in ('','root','0',None),'wrong isolated service identity')
    fragment=path(x['FragmentPath'],directory=False);st=fragment.stat();require(st.st_uid==0 and not st.st_mode&0o022 and sha(fragment)==service['fragment_sha256'],'service definition not root-controlled or changed')
    if x.get('ActiveState')=='active':
        pid=int(x['MainPID']);require(pid>1,'invalid actual service PID');proc=Path('/proc')/str(pid)
        argv=(proc/'cmdline').read_bytes().split(b'\0');require(proc.stat().st_uid!=0 and (proc/'cwd').resolve()==production,'actual native service UID/cwd differs')
        if run.plan['qualification']['kind']=='retained-source':require(str(production/'cdr_dashboard_server.py').encode() in argv,'actual process does not run deployed dashboard source')
        else:require(str(CONTROL/'tools/pi_upgrade/rehearsal_service.py').encode() in argv and b'--production-root' in argv and str(production).encode() in argv,'actual process does not run fixed source-bound rehearsal service')
    return x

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
                with opener.open(service['health_url']+'api/latest',timeout=2) as response:
                    require(response.status==200 and response.geturl()==service['health_url']+'api/latest','dashboard readiness redirect')
                    latest=json.loads(response.read(65537));require(latest.get('run_date')==expected['run_date'],'dashboard selected date differs')
                ready=True;break
            except (OSError,ValueError,Hold):time.sleep(.25)
        require(ready,'actual dashboard readiness unavailable')
        run.command([sys.executable,'-B',production/'verify_local.py','--base-url',service['health_url'],'--require-banks-rates','--expect-run-date',expected['run_date'],'--history-mode','compact'],timeout=120,rollback=rollback)
        state=service_state(run,service,production,rollback=rollback)
        require(state['ActiveState']=='active' and int(state['MainPID'])>0 and git(run,production,'rev-parse','HEAD',rollback=rollback).decode().strip()==commit,'actual dashboard or deployed commit differs')
        return {'commit':commit,'pid':int(state['MainPID']),'actual_dashboard_verified':True,'run_date':expected['run_date']}
    while time.monotonic()<end:
        try:
            with opener.open(service['health_url'],timeout=2) as response:
                require(response.geturl()==service['health_url'] and response.status==200,'health redirect or status')
                body=response.read(65537);require(len(body)<=65536,'health body exceeds bound');actual=json.loads(body)
            state=service_state(run,service,production,rollback=rollback)
            require(state['ActiveState']=='active' and int(state['MainPID'])>0 and actual['commit']==commit and actual['financial']==expected,'native running service or actual financial readback differs')
            return {'commit':commit,'pid':int(state['MainPID']),'financial':actual['financial']}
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

def execute(planfile):
    plan=read_json(planfile);require(plan['schema']==SCHEMA,'unknown upgrade plan')
    # Live production is paused and requires separately qualified genuine policy
    # and existing root-controlled transaction. Never reinterpret a rehearsal as live.
    require(plan['mode']=='rehearsal','live upgrade paused; existing trusted live activator not qualified by rehearsal')
    require(os.geteuid()!=0 and sys.platform=='linux','ordinary native Linux controller required')
    require(set(plan)=={'schema','mode','rehearsal_root','operation_root','source_repository','production_root','data_root','previous_commit','target_commit','site','qualification','service','deadline_utc'},'unexpected plan fields')
    root=path(plan['rehearsal_root']);require(root.stat().st_uid==os.geteuid() and stat.S_IMODE(root.stat().st_mode)==0o700,'isolated owner-private rehearsal root required')
    production=under(root,path(plan['production_root']));data=under(root,path(plan['data_root']));operation=under(root,path(plan['operation_root'],exists=False));source=path(plan['source_repository'])
    require(not any(x==y or x in y.parents or y in x.parents for i,x in enumerate((source,production,data,operation)) for y in (source,production,data,operation)[i+1:]),'overlapping roots')
    if any(x.is_relative_to(Path('/srv/ar-local')) for x in (production,data,operation)):
        vm=subprocess.run(['/usr/bin/systemd-detect-virt','--vm'],capture_output=True,text=True,timeout=5)
        require(vm.returncode==0 and vm.stdout.strip() in ('qemu','kvm') and os.uname().machine in ('aarch64','arm64') and not Path('/etc/ar-local').exists() and not Path('/var/lib/ar-local-drive-backup/credentials').exists(),'production-shaped paths require actual disposable isolated ARM VM without production credentials')
    lock=root/'upgrade.lock';fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600);fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    run=None; switched=[]; stopped=False; completed=False
    try:
        operation.mkdir(mode=0o700);run=Run(operation,plan,sha(planfile));run.event('preflight',root=str(root),platform=sys.platform,architecture=os.uname().machine);run.bind_native_queue()
        ar=stage_repo(run,'ar-local',source,production,plan['previous_commit'],plan['target_commit'],AR_ORIGIN);require(ar is not None,'no AR-local change to rehearse')
        records=[ar];site=plan['site'];require(isinstance(site,dict) and set(site)=={'source_repository','production_root','previous_commit','target_commit'},'site dependency must be explicitly bound')
        site_source=path(site['source_repository']);site_prod=under(root,path(site['production_root']));require(not any(site_prod==p or site_prod in p.parents or p in site_prod.parents for p in (source,production,data,operation)),'site production overlap')
        s=stage_repo(run,'website',site_source,site_prod,site['previous_commit'],site['target_commit'],SITE_ORIGIN)
        if s:records.append(s)
        require(all(path(plan['qualification'][k],directory=False).is_relative_to(data) for k in ('manifest','core')),'published evidence must remain in isolated data root')
        financial=public_qualification(run,ar['stage'],plan['qualification'])
        retained=plan['qualification']['kind']=='retained-source'
        if retained:
            run.command([sys.executable,'-B',Path(__file__).with_name('retained_source.py'),ar['stage'],production,data,operation],timeout=3600)
            real=read_json(operation/'retained-source-result.json');require(real['status']=='PASS_GENUINE_RETAINED_SOURCE' and real['target_commit']==ar['target'] and real['run_date']==financial['run_date'],'real retained source and baseline date differ')
            run.event('genuine-retained-source',**real)
        # Actual published proof is not original source audit, independent app
        # financial verification, off-device backup, or live Pi admission.
        run.event('scope',financial_source_audit='PASS_GENUINE_RETAINED_SOURCE' if retained else 'NOT_QUALIFIED_PUBLIC_CORE_ONLY',app_native_financial='NOT_QUALIFIED',off_device_recovery='NOT_QUALIFIED',live_activation='NOT_AUTHORIZED')
        run.queue_guard();service=plan['service'];before=probe(run,service,production,ar['previous'],financial);run.event('incumbent-ready',**before)
        run.queue_guard();run.event('exchange-intent',previous=ar['previous'],target=ar['target'],site_changed=bool(s))
        try:
            stopped=True;ensure_stopped(run,service,production)
            for item in reversed(records):
                switched.append(item);exchange(run,item)
            action(run,'start');stopped=False
            after=probe(run,service,production,ar['target'],financial);run.event('candidate-ready',**after)
        finally:
            # Rehearsal performs the actual inverse after a real switch or on
            # failure. A failed start/stop command cannot erase its intent.
            stopped=True;ensure_stopped(run,service,production,rollback=True)
            sys.path.insert(0,str(CONTROL));from pi_ci_release import identity
            for item in reversed(switched):
                actual=identity(item['production'])
                if actual==item['new_dir']:exchange(run,item,rollback=True)
                else:require(actual==item['old_dir'],'ambiguous exchange; retain operation and stop')
            action(run,'start',rollback=True);stopped=False
            restored=probe(run,service,production,ar['previous'],financial,rollback=True);run.event('real-inverse-restored',**restored)
        require(checkout_identity(run,production,ar['previous'],rollback=True)==ar['before'],'final predecessor mismatch')
        if s:require(checkout_identity(run,s['production'],s['previous'],rollback=True)==s['before'],'website predecessor mismatch')
        cleanup_owned(run,records);completed=True
        return run.finish('PASS_OPERATIONAL_REHEARSAL',full_live_qualification=False,original_source_audit=retained,app_native_financial=False,off_device_recovery=False)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
        if run:return run.finish('HOLD',reason=str(error),rollback_required=bool(switched),service_may_be_stopped=stopped,full_live_qualification=False)
        raise
    finally:
        if completed:
            st=os.fstat(fd);entry=lock.lstat();require((st.st_dev,st.st_ino)==(entry.st_dev,entry.st_ino),'operation lock identity changed');lock.unlink()
        os.close(fd) # ambiguous HOLD retains exact lock for investigation

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--plan',required=True,type=Path);args=parser.parse_args()
    try:return execute(path(args.plan,directory=False))
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
        print(json.dumps({'result':'HOLD','reason':str(error),'live_deployment_authority':False}),flush=True);return 2
if __name__=='__main__':raise SystemExit(main())
