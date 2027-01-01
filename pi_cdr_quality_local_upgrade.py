"""Owner-local D-027G: one existing entrypoint, genuine canary and paired inverse."""
from __future__ import annotations
import argparse,fcntl,hashlib,json,os,re,socket,sqlite3,stat,subprocess,sys,time,uuid
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace

import pi_cdr_quality_activate as D
from pi_cdr_quality_activate_evidence import checked,read,record,sha,source_acceptance
from pi_cdr_quality_runtime_state import require_controls,require_predecessor
from pi_code_first_publication_hold import BASE as CODE_FIRST_BASE, PREVIOUS as CODE_FIRST_PREVIOUS, OWNER_SHA as CODE_FIRST_OWNER, code_first, require_bound_hold, verify_public_head, qualification_plan, continuation_state, qualification_operation, require_prior_smoke_recovery, check_macro_read_sidecars, macro_durable_snapshot, record_native_start_failure, require_numa_unit
from pi_cdr_quality_read_io import require_dropbehind_reads
from pi_cdr_quality_local_checkout import PRODUCTION,SITE,local_checkout_owner,local_checkout,local_readback,local_switch_paths,local_recover_partial,private_read,private_write
from tools.pi_upgrade.prepare_release_input import prepare,map_digest
from ar_local_operation_lock import production_lock,FileLock,recovery_lock_path,_lock_values
from ar_local_backup_policy import fsync_directory
from pi_ci_resources import Observer,members
DATA=Path('/srv/ar-local/data')
TIMERS=D.TIMERS
QUEUE=Path('/usr/local/bin/pi-shared-task')
QUEUE_STATE=Path('/var/lib/shared-pi-queue/state.json')
DAILY_TIMER='ar-local-daily.timer'
UNIT_RE=r'ar-local-queue-task-[0-9a-f]{32}\.service'

def need(value,message):
    if not value:raise ValueError(message)

def require_local_canary_boundary(source,production,data):
    status=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    need(os.geteuid()!=0 and status.get('NoNewPrivs','').strip()=='1' and
         all(int(status.get(k,'-1').strip(),16)==0 for k in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb')),'ordinary protected canary authority differs')
    need(all(os.statvfs(p).f_flag&os.ST_RDONLY for p in (source,production,data)),'genuine canary mounts not read-only')
    need({name for _,name in socket.if_nameindex()}=={'lo'},'genuine canary network not isolated')

def bound_file(path,schema):
    path=Path(path);need(path.is_absolute() and path.resolve()==path and path.is_file(),'exact canonical local plan required')
    m=re.fullmatch(r'[a-z-]+-([0-9a-f]{64})\.json',path.name)
    need(m is not None and sha(path)==m.group(1),'local exact plan digest differs')
    value=private_read(path,m.group(1));need(value.get('schema')==schema,'wrong local plan scope')
    return value,m.group(1)

def safe_path(p):
    p=Path(p);need(p.is_absolute() and p.resolve()==p and re.fullmatch(r'/[A-Za-z0-9_.\-/]+',str(p)),'canonical non-shell local path required')
    return p

def interpreter_binding():
    # Keep the actual invoked spelling: resolving a venv's executable leaf
    # for launch would discard its site-packages/prefix context.
    path=Path(sys.executable).absolute()
    need(path.parent.resolve()==path.parent and str(path)==os.path.normpath(path) and re.fullmatch(r'/[A-Za-z0-9_.\-/]+',str(path)),'actual interpreter spelling/parent unsafe')
    target=path.resolve();info=target.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid in (0,os.geteuid()) and not info.st_mode&0o022 and os.access(target,os.X_OK),'actual interpreter target custody differs')
    digest=sha(target);after=target.lstat()
    need((info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_mode)==(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_mode),'actual interpreter changed during digest')
    return {'path':str(path),'resolved':str(target),'device':info.st_dev,'inode':info.st_ino,'bytes':info.st_size,'sha256':digest}


def plan_paths(plan):
    source,site_source,operation=map(safe_path,(plan['source_root'],plan['site_source_root'],plan['operation_root']))
    D.layout(source,PRODUCTION,DATA,operation)
    need(site_source.is_dir() and all(site_source!=x and site_source not in x.parents and x not in site_source.parents for x in (source,PRODUCTION,SITE,DATA,operation)),'site source must be isolated')
    need(operation.parent.stat().st_uid==os.geteuid() and not operation.parent.stat().st_mode&0o077,'owner-private operation parent required')
    if operation.exists():need(operation.is_dir() and operation.stat().st_uid==os.geteuid() and not operation.stat().st_mode&0o077,'private exact operation custody required')
    return source,site_source,operation

def commits(plan):
    for key in ('target_commit','previous_commit','site_target_commit','site_previous_commit'):
        need(re.fullmatch('[0-9a-f]{40}',plan.get(key,'')),'exact commit identity required')

def site_main(repo):
    origin=D.git(repo,'remote','get-url','origin')
    need(origin in ('https://github.com/yanniedog/AustralianRates.git','https://github.com/yanniedog/AustralianRates'),'authoritative site origin required')
    rows=D.git(repo,'ls-remote','--exit-code','origin','refs/heads/main').split()
    need(len(rows)==2 and rows[1]=='refs/heads/main','cannot verify actual site main')
    return rows[0]

def canary_budget(plan):
    minutes=plan.get('canary_minutes',90)
    need(type(minutes) is int and minutes in (90,150),'exact supported canary duration required')
    if minutes==150:
        need(isinstance(plan.get('verified_cache'),dict) and bool(plan['verified_cache'])
             and plan.get('window_authorization') is None,'150-minute continuation requires genuine verified cache and ordinary natural window')
    return minutes,6000 if minutes==90 else 9600


def canary_scope(plan,source,operation):
    value={'target_commit':plan['target_commit'],'previous_commit':plan['previous_commit'],
        'source':str(source),'production':str(PRODUCTION),'data':str(DATA),'operation':str(operation),
        'window_authorization':plan.get('window_authorization'),'dispositions':plan.get('dispositions'),
        'controlled':plan['controlled'],'owner_scope_authorization':plan['owner_scope_authorization'],
        'interpreter':interpreter_binding()}
    if code_first(plan):
        value['publication_hold']=require_bound_hold(plan)
    if plan.get('verified_cache'):
        value['verified_cache']=plan['verified_cache']
    minutes,_=canary_budget(plan)
    if minutes!=90:value['canary_minutes']=minutes
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def selected_canary(plan,source,operation,plan_path):
    _,runtime=canary_budget(plan);operation=qualification_operation(plan)
    path=operation/'canary.json'
    if not path.exists():
        need(not operation.exists(),'retained incomplete canary operation requires exact review; no duplicate launch')
        cmd=queue_launch_command(interpreter_binding()['path'],safe_path(source/'pi_cdr_quality_activate.py'),
                                 'upgrade-local-canary',safe_path(plan_path),runtime)
        D.run(cmd,timeout=runtime+750,output=operation.parent/('local-canary-queue-'+str(time.time_ns())+'.txt'))
    need(path.is_file() and (operation/'canary-queue.json').is_file(),'actual retained queued canary proof unavailable')
    return path

def queue_launch_command(executable,script,action,path,runtime):
    info=QUEUE.lstat();need(stat.S_ISREG(info.st_mode) and not QUEUE.is_symlink() and info.st_uid==0 and not info.st_mode&0o022 and os.access(QUEUE,os.X_OK),
                           'installed trusted shared queue launcher unavailable')
    need(not re.search(r'(?:ar-local-queue-task-|shared-pi-task-)[0-9a-f]{32}\.service',Path('/proc/self/cgroup').read_text()),
         'outer dispatch must not nest an existing queue')
    need((action=='upgrade-local-canary' and runtime in (6000,9600)) or (action=='upgrade-local-prepare' and runtime==3600) or (action in ('upgrade-local-worker','recover-local') and runtime==2700),'exact local queue action/runtime differs')
    return [str(QUEUE),'--project','ar-local','--resource','ar-local','--mode','exclusive','--cpu-slots','2',
        '--max-runtime',str(runtime),'--wait-timeout','600','--',str(executable),'-B',str(script),action,'--plan',str(path)]

def actual_canary_child(plan,source,operation,*,deadline):
    marker=operation/'canary-unit.json'
    if not marker.exists():return None
    row=private_read(marker);unit=row.get('unit')
    need(row.get('schema_version')==1 and row.get('source')==str(source) and row.get('operation')==str(operation)
         and row.get('expected_commit')==plan['target_commit'] and re.fullmatch(r'ar-local-quality-canary-[0-9a-f]{12}\.service',unit or ''),
         'actual protected canary unit identity differs')
    group='/system.slice/'+unit
    while True:
        result=subprocess.run(['/usr/bin/systemctl','show',unit,'-p','Id','-p','LoadState','-p','ActiveState','-p','MainPID','-p','ControlGroup'],
                              capture_output=True,text=True,timeout=10,check=False)
        values=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
        need(values.get('Id')==unit and (result.returncode==0 or result.returncode==1 and values.get('LoadState')=='not-found'),
             'actual protected canary unit observation unavailable')
        cgroup=Path('/sys/fs/cgroup')/group.lstrip('/')
        closed=values.get('LoadState') in ('loaded','not-found') and values.get('ActiveState') in ('inactive','failed') and values.get('MainPID')=='0' and values.get('ControlGroup','') in ('',group)
        if closed:
            if not cgroup.exists():return {'unit':unit,'manager':values}
            try:
                events=dict(line.split() for line in (cgroup/'cgroup.events').read_text().splitlines())
                if events.get('populated')=='0' and not members(group):return {'unit':unit,'manager':values}
            except FileNotFoundError:
                if not cgroup.exists():return {'unit':unit,'manager':values}
        need(time.monotonic()<deadline,'protected canary child closure not proved within admitting queue deadline')
        time.sleep(min(1,max(0,deadline-time.monotonic())))

def fresh_canary_worker(path):
    plan,plan_sha=bound_file(path,'ar-local-owner-local-upgrade-v1');commits(plan)
    source,site_source,operation=plan_paths(plan);binding=actual_queue_binding(idle=True)
    minutes,runtime=canary_budget(plan)
    need(binding['max_runtime']==runtime and not operation.exists(),'fresh exact admitted canary required')
    controlled_authority(plan,source)
    need(D.clean_commit(source)==plan['target_commit'] and D.main_commit(source)==plan['target_commit'],'exact current canary source required')
    disposition=plan.get('dispositions')
    if disposition:
        reviewed=checked(disposition)
        need(reviewed==source/'docs/evidence/cdr-quality-20260912/historical-dispositions.json'
             and D.source_files(source).get(reviewed.relative_to(source).as_posix())==disposition['sha256'],'historical disposition is not exact reviewed source')
    ref=plan.get('window_authorization') or {}
    cache=plan.get('verified_cache') or {}
    if cache:
        checked(cache)
    if minutes==150:
        from pi_cdr_quality_window import deadline
        current=datetime.now(D.TZ)
        need(deadline(current,None)-current>=timedelta(seconds=runtime),'insufficient ordinary natural window for full 150-minute continuation')
    args=argparse.Namespace(source=source,production=PRODUCTION,data_root=DATA,operation=operation,python=Path(sys.executable),
        expected_commit=plan['target_commit'],local_only=True,dispositions=Path(plan['dispositions']['path']) if plan.get('dispositions') else None,
        verified_cache=Path(cache['path']) if cache else None,verified_cache_sha256=cache.get('sha256'),pressure_profile='legacy',hosted_quality=True,canary_minutes=minutes,
        window_authorization=Path(ref['path']) if ref else None,window_authorization_sha256=ref.get('sha256'))
    end=time.monotonic()+runtime-100
    try:D.canary(args)
    finally:child=actual_canary_child(plan,source,operation,deadline=end)
    need(child is not None and actual_queue_binding(idle=True)==binding,'actual canary closure/admitting claim differs')
    canary=operation/'canary.json';actual=read(canary)
    need(actual.get('schema')=='ar-local-quality-local-canary-v1' and actual.get('result')=='PASS_GENUINE_RETAINED_SOURCE' and actual.get('target_commit')==plan['target_commit'],'actual genuine canary did not qualify')
    private_write(operation/'canary-queue.json',{'schema':'ar-local-owner-canary-queue-v1','original_plan_sha256':plan_sha,'scope_sha256':canary_scope(plan,source,operation),
        'binding':binding,'child':child,'canary_sha256':sha(canary),'command':[sys.executable,*sys.argv]})
    return {'result':'PASS','scope':'GENUINE_RETAINED_SOURCE_CANARY_ONLY'}

def validate_canary(plan,source,operation,path):
    operation=qualification_operation(plan);need(path==operation/'canary.json','exact original canary path differs')
    disposition=plan.get('dispositions')
    if disposition:
        reviewed=checked(disposition)
        need(reviewed==source/'docs/evidence/cdr-quality-20260912/historical-dispositions.json'
             and D.source_files(source).get(reviewed.relative_to(source).as_posix())==disposition['sha256'],'historical disposition is not exact reviewed source')
    minutes,runtime=canary_budget(plan);qualified=qualification_plan(plan);qualified_source=Path(qualified['source_root'])
    canary=read(path)
    queue=private_read(operation/'canary-queue.json');binding=queue['binding']
    need(queue.get('schema')=='ar-local-owner-canary-queue-v1' and queue.get('canary_sha256')==sha(path)
         and queue.get('scope_sha256')==canary_scope(qualified,qualified_source,operation) and binding.get('max_runtime')==runtime and canary.get('canary_minutes')==minutes,'actual admitted canary queue/duration proof differs')
    native_terminal(binding['unit']);claims=private_read(QUEUE_STATE)
    need(isinstance(claims.get('jobs'),list) and not any(j.get('unit')==binding['unit'] for j in claims['jobs']),'actual completed canary queue claim retained')
    child=actual_canary_child(qualified,qualified_source,operation,deadline=time.monotonic()+10)
    need(child is not None and child['unit']==queue['child']['unit'],'actual canary child closure differs')
    need(canary.get('schema')=='ar-local-quality-local-canary-v1' and canary.get('result')=='PASS_GENUINE_RETAINED_SOURCE' and canary.get('target_commit')==qualified['target_commit'] and 'tests' not in canary,'genuine retained-source canary unavailable')
    need(canary.get('window_authorization')==plan.get('window_authorization') and canary.get('dispositions')==(read(checked(disposition)) if disposition else {}),'canary window or reviewed dispositions differ')
    from pi_cdr_quality_resources import require_receipt
    res=read(checked(canary['resources']));require_receipt(res,expected_operation=operation,expected_commit=qualified['target_commit'],expected_profile=canary['pressure_profile'],expected_canary_minutes=canary['canary_minutes'],record_host_swap_out=True)
    cmd=res.get('command',[]);need(bool(cmd) and cmd[0]==interpreter_binding()['path'] and '--local-only' in cmd and 'canary-worker' in cmd and str(qualified_source/'pi_cdr_quality_activate.py') in cmd,'actual resource receipt does not bind genuine worker/interpreter')
    need(D.clean_commit(source)==plan['target_commit'] and D.protected_files(DATA)==canary['protected_files'],'actual source/protected observation changed')
    candidate_files,controls=continuation_state(plan,source,operation,canary);require_controls(DATA,controls,canary['rollback_contract']);require_predecessor(PRODUCTION,canary['rollback_contract'])
    source_acceptance(read(checked(canary['source_audit'])),canary['generation_id'],canary['dispositions'])
    manifest=read(checked(canary['candidate_manifest']))
    from app_payload_revisions_state import validate_manifest
    validate_manifest(manifest,checked(canary['candidate_manifest']).parent)
    need(manifest.get('run_date')==canary['run_date'] and manifest.get('source_observation',{}).get('generation_id')==canary['generation_id'],'actual private candidate observation differs')
    return canary,manifest,candidate_files,controls

def genuine_acceptance(plan,canary,payload):
    from pi_cdr_quality_activate_checks import producer_review_checks,private_app_payload_checks,merged_pr,raw
    ci=read(checked(plan['ci']));proof=ci['evidence']
    need(ci.get('result')=='PASS' and ci.get('repository')=='yanniedog/AR-local' and ci.get('merge_commit')==plan['target_commit'] and ci.get('merged') is True and ci.get('base')=='main' and ci.get('review_dispositions_complete') is True,'exact merged producer binding missing')
    producer_review_checks(ci,plan['target_commit'],runtime_checks={'genuine-rehearsal'})
    head=ci['head_commit'];head_obj=raw(proof['head_commit_object']);merge_obj=raw(proof['merge_commit_object'])
    need(head_obj.get('sha')==head and merge_obj.get('sha')==plan['target_commit'] and
         re.fullmatch('[0-9a-f]{40}',head_obj.get('tree',{}).get('sha','')) and
         head_obj['tree']==merge_obj.get('tree'),'exact reviewed head and merged source tree differ')
    protection=raw(proof['protection']).get('required_status_checks') or {}
    checks=raw(proof['check_runs'])['check_runs']
    need(protection.get('strict') is True and any(c.get('context')=='bot-feedback-gate' and c.get('app_id')==15368 for c in protection.get('checks',[]))
         and any(c.get('name')=='bot-feedback-gate' and c.get('app',{}).get('id')==15368 and c.get('head_sha')==head and c.get('status')=='completed' and c.get('conclusion')=='success' for c in checks),'actual required bot-feedback app identity differs')
    run=raw(proof['native_run']);job=raw(proof['native_job'])
    need(run.get('head_sha')==head and run.get('event')=='pull_request' and run.get('status')=='completed' and run.get('conclusion')=='success' and run.get('repository',{}).get('full_name')=='yanniedog/AR-local'
         and str(run.get('path','')).split('@',1)[0]=='.github/workflows/arm64-pi-upgrade-rehearsal.yml','actual exact-head ARM run differs')
    need(job.get('run_id')==run.get('id') and job.get('head_sha')==head and job.get('name')=='genuine-rehearsal' and job.get('status')=='completed' and job.get('conclusion')=='success' and any(s.get('name')=='Actual native in-place checkout and interruption recovery' and s.get('conclusion')=='success' for s in job.get('steps',[])),'actual native rollback job missing')
    log=checked(proof['native_log']);need(log.stat().st_size<=16*1024**2,'actual native log exceeds bound')
    receipts=[]
    for line in log.read_text(encoding='utf-8',errors='strict').splitlines():
        if '"schema": "ar-local-native-checkout-primitive-v1"' in line:
            try:receipts.append(json.loads(line[line.index('{'):]))
            except (ValueError,TypeError):raise ValueError('actual native checkout receipt malformed')
    need(len(receipts)==1,'unique actual native receipt required');native=receipts[0]
    need(native.get('result')=='PASS_ACTUAL_NATIVE_PRIMITIVE_ONLY' and native.get('target')==head and native.get('previous')==plan['previous_commit'] and native.get('partial_prefix_branch_observed') is True and native.get('resources',{}).get('result')=='PASS','actual interrupted rollback proof missing')
    app=read(checked(plan['app']))
    need(app.get('result')=='PASS' and app.get('producer_commit')==qualification_plan(plan)['target_commit'] and app.get('revision_protocol')==1 and app.get('candidate_core_sha256')==payload['files']['core']['sha256'],'actual private app candidate binding missing')
    merged_pr(raw(app['pull_request']),'yanniedog/AR-app',app['app_commit'])
    private_app_payload_checks(app,canary)
    import genuine_app
    genuine_app.validate_headless_reader(read(checked(app['headless_audit'])),manifest=payload,manifest_sha256=canary['candidate_manifest']['sha256'],app_commit=app['app_commit'])
    if code_first(plan):
        require_bound_hold(plan)
        need(app.get('reader_binding') is None and app.get('native_financial') is None
             and app.get('financial_scope')=='local-private-current-candidate-publication-held'
             and app.get('native_financial_status')=='NOT_ASSESSED_NO_PUBLIC_RELEASE'
             and app.get('shipping_reader_status')=='DEFERRED_PUBLIC_QUARANTINE',
             'code-first scope requires explicit unassessed public reader and native financial status')
        return
    need(app.get('reader_binding'),'actual applicable shipping reader evidence missing')
    if app['reader_binding'].get('kind')=='verified-github-reader-v1':
        from genuine_app_github_receipt import validate_github_reader_receipt
        validate_github_reader_receipt(app['reader_binding'],app_commit=app['app_commit'],checked=checked)
    else:
        genuine_app.validate_native_phase_chain(app['reader_binding'],app_commit=app['app_commit'],checked=checked)
        genuine_app.validate_reader_refusals(app['reader_binding'],app_commit=app['app_commit'],checked=checked)
    if app.get('native_financial') is not None:
        genuine_app.validate_rate_evidence(read(checked(app['native_financial'])),core_sha256=payload['files']['core']['sha256'],run_date=canary['run_date'])
    else:
        # Explicit owner-approved local-only scope: current actual private
        # candidate financial reconciliation/headless checks and genuine exact
        # shipping-reader behavior above; no public/native UI result claimed.
        need(app.get('financial_scope')=='local-private-current-candidate-and-shipping-reader'
             and app.get('native_financial_status')=='NOT_ASSESSED_NO_PUBLIC_RELEASE',
             'explicit local-only financial evidence scope missing; no native financial PASS inferred')

def macro_state():
    directory=PRODUCTION/'state';names={'local-macro.sqlite','macro-refresh-status.json','macro-refresh-status.lock'}
    need(directory.resolve()==directory,'unexpected actual code-root state');check_macro_read_sidecars(directory,names)
    result=macro_durable_snapshot(directory,names)
    conn=sqlite3.connect('file:'+str(directory/'local-macro.sqlite')+'?mode=ro&immutable=1',uri=True,timeout=2)
    try:need(conn.execute('PRAGMA quick_check(1)').fetchone()==('ok',),'actual macro SQLite integrity differs')
    finally:conn.close()
    check_macro_read_sidecars(directory,names);need(macro_durable_snapshot(directory,names)==result,'macro durable bytes changed during integrity check');return result

@contextmanager
def macro_lock():
    p=PRODUCTION/'state/macro-refresh-status.lock';fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        i=os.fstat(fd);j=p.lstat();need(stat.S_ISREG(i.st_mode) and i.st_nlink==1 and i.st_size==1 and (i.st_dev,i.st_ino)==(j.st_dev,j.st_ino),'actual macro writer lock differs')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);yield
    finally:os.close(fd)

LOCK=DATA/'state/daily-ingest.lock'

def boot():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()

def ticks(pid):
    return int(Path('/proc',str(pid),'stat').read_text().rsplit(')',1)[1].split()[19])

def actual_queue_binding(*,idle=False):
    group=Path('/proc/self/cgroup').read_text().strip().removeprefix('0::')
    unit=group.rsplit('/',1)[-1]
    need(re.fullmatch(UNIT_RE,unit) and group=='/system.slice/'+unit,'actual AR-local shared queue required')
    state=private_read(QUEUE_STATE);jobs=state.get('jobs')
    need(isinstance(jobs,list) and len(jobs)<=128,'actual queue state unavailable')
    rows=[j for j in jobs if j.get('unit')==unit]
    need(len(rows)==1,'actual queue claim not unique')
    job=rows[0];pid=job.get('pid')
    need(job.get('project')=='ar-local' and job.get('mode')=='exclusive' and job.get('state')=='running'
         and job.get('resources')==['ar-local'] and job.get('cpu_slots')==2 and job.get('max_duration_seconds') in (2700,3600,6000,9600) and job.get('boot_id')==boot()
         and type(pid) is int and pid==os.getppid() and job.get('cgroup')==group and job.get('start_ticks')==ticks(pid)
         and re.fullmatch('[0-9a-f]{32}',job.get('invocation_id','')),'actual admitting exclusive AR-local queue identity differs')
    status=D.run(['/usr/bin/systemctl','show',unit,'-p','Id','-p','MainPID','-p','InvocationID','-p','ControlGroup','-p','ActiveState','-p','LoadState'],timeout=10)
    values=dict(line.split('=',1) for line in status.splitlines() if '=' in line)
    need(values.get('Id')==unit and values.get('MainPID')==str(pid) and values.get('InvocationID')==job['invocation_id']
         and values.get('ControlGroup')==group and values.get('ActiveState')=='active' and values.get('LoadState')=='loaded',
         'actual admitting systemd invocation differs')
    actual=members(group);need({pid,os.getpid()}<=actual and (not idle or actual=={pid,os.getpid()}),'actual queue scope membership differs')
    return {'unit':unit,'cgroup':group,'owner_pid':pid,'owner_ticks':job['start_ticks'],'boot_id':job['boot_id'],
            'invocation_id':job['invocation_id'],'job_id':job['id'],'sequence':job['sequence'],'max_runtime':job['max_duration_seconds']}

def queue_attempt(operation,manifest_sha,action):
    binding=actual_queue_binding(idle=True)
    p=operation/('queue-attempt-'+binding['unit'].removesuffix('.service')+'.json')
    need(action in ('upgrade-local-worker','recover-local') and binding['max_runtime']==2700,'unknown exact queue action/runtime')
    private_write(p,{'schema':'ar-local-owner-queue-attempt-v1','manifest_sha256':manifest_sha,'action':action,'binding':binding,'command':[sys.executable,*sys.argv]})
    return binding

def local_idle_scope():
    return actual_queue_binding(idle=True)['cgroup']

def lock_record():
    info=LOCK.lstat()
    need(not LOCK.is_symlink() and stat.S_ISREG(info.st_mode) and info.st_uid==os.geteuid() and info.st_nlink==1 and info.st_size<=16384,'actual local lease custody differs')
    return {'inode':[info.st_dev,info.st_ino],'values':_lock_values(LOCK)}

def manual_record(work,current=None):
    current=lock_record() if current is None else current
    receipts=sorted(work.glob('manual-lease-*.json'));need(len(receipts)<=16,'manual lease journal exceeds bound')
    rows=[private_read(p) for p in receipts]
    matching=[r for r in rows if r.get('new')==current and r.get('schema')=='ar-local-owner-manual-lease-v1']
    need(len(matching)==1,'actual manual lease is not uniquely bound to this durable transaction')
    return matching[0]

def lease(role,work=None):
    value=_lock_values(LOCK)
    need(value.get('pid')==str(os.getpid()) and value.get('role')==role and value.get('boot_id')==boot(),'actual production lease ownership differs')
    if work is not None:
        need(value.get('recovery')=='manual','actual manually retained lease missing')
        manual_record(work)

def retain_manual(work,role,ownership=None):
    """Atomic successor of our exact existing D027 lock; no absent-path gap."""
    group=local_idle_scope()
    nonce=uuid.uuid4().hex;temporary=LOCK.with_name('.'+LOCK.name+'.owner-local-'+nonce)
    with FileLock(recovery_lock_path(LOCK)):
        previous=lock_record()
        if ownership is not None:
            need(previous['values']==ownership.verified_record() and previous['inode']==list(ownership.identity),'ordinary acquired lease differs before retention')
        else:
            old=manual_record(work,previous)
            values=previous['values'];need(values.get('recovery')=='manual','previous lease not manually retained')
            old_pid=int(values['pid'])
            if values.get('boot_id')==boot():
                try:alive=ticks(old_pid)==old['owner_ticks']
                except (FileNotFoundError,ProcessLookupError):alive=False
                need(not alive,'original actual lease owner remains alive')
            native_terminal(old['cgroup'].rsplit('/',1)[-1])
        values={'pid':str(os.getpid()),'role':role,'boot_id':boot(),'recovery':'manual'}
        body=''.join(k+'='+v+'\n' for k,v in values.items()).encode('ascii')
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            with os.fdopen(fd,'wb') as stream:
                stream.write(body);stream.flush();os.fsync(stream.fileno());info=os.fstat(stream.fileno())
            successor={'inode':[info.st_dev,info.st_ino],'values':values}
            receipt={'schema':'ar-local-owner-manual-lease-v1','nonce':nonce,'old':previous,'new':successor,'owner_ticks':ticks(os.getpid()),'cgroup':group}
            private_write(work/('manual-lease-'+nonce+'.json'),receipt)
            need(lock_record()==previous,'actual production lease changed before manual handoff')
            os.replace(temporary,LOCK);fsync_directory(LOCK.parent)
            need(lock_record()==successor,'actual manual handoff not retained')
        finally:
            if os.path.lexists(temporary):
                info=temporary.lstat();need(stat.S_ISREG(info.st_mode) and info.st_uid==os.geteuid() and info.st_nlink==1,'unexpected private lease temporary')
                temporary.unlink()
    return receipt

def terminal_path(work):
    original=work/'result.json';recovered=work/'recovery-result.json'
    if recovered.exists():
        intent=private_read(work/'finalization-inverse-intent.json')
        initial=private_read(original);inverse=private_read(recovered)
        need(initial.get('result')=='PASS' and intent.get('original_terminal_sha256')==sha(original)
             and inverse.get('result')=='RECOVERED','retained finalization inverse lineage differs')
        return recovered
    return original

def clear_manual(work,role):
    local_idle_scope()
    terminal=terminal_path(work);need(terminal.is_file(),'durable terminal required before lease release')
    with FileLock(recovery_lock_path(LOCK)):
        lease(role,work);current=lock_record();receipt=manual_record(work,current)
        release=work/('manual-release-'+receipt['nonce']+'.json')
        value={'lease':current,'terminal_sha256':sha(terminal)}
        if release.exists():need(private_read(release)==value,'manual release intent differs')
        else:private_write(release,value)
        need(lock_record()==current,'manual lease changed before exact release')
        LOCK.unlink();fsync_directory(LOCK.parent)

@contextmanager
def recovery_lease(work,role):
    # A manual lock blocks natural ingestion across an abrupt main-process
    # exit. Adopt only the recorded old owner after native scope closure.
    receipt=retain_manual(work,role)
    yield receipt
    # Deliberately never discard an ambiguous/failed inverse lease here.

@contextmanager
def native_backend(context,role):
    binding=actual_queue_binding(idle=True)
    monitor=Observer(binding)
    try:monitor.start()
    except BaseException as error:record_native_start_failure(context['work'],monitor,error);raise
    def guard():
        lease(role,context['work']);monitor.check()
        need(actual_queue_binding()==binding,'actual exclusive queue changed during checkout')
    def forward_guard():
        guard()
        need(D.active(DAILY_TIMER)=='active','mandatory daily timer unavailable')
        need(datetime.now(timezone.utc)<datetime.fromisoformat(context['expires_at']),'local forward checkout window expired')
    try:yield SimpleNamespace(binding=binding,monitor=monitor,guard=forward_guard,rollback_guard=guard)
    finally:
        observed=monitor.close();need(observed['result']=='PASS','actual checkout resource observer failed')

def recovery_refs(plan,source,site_source,operation,maps):
    directory=operation/'code-recovery';directory.mkdir(mode=0o700,exist_ok=True)
    refs={}
    for name,repo,commit in (('producer_candidate',source,plan['target_commit']),('producer_predecessor',PRODUCTION,plan['previous_commit']),('site_candidate',site_source,plan['site_target_commit']),('site_predecessor',SITE,plan['site_previous_commit'])):
        refs[name]=prepare(repo,commit,maps[name],directory,name)
    path=operation/'code-recovery.json'
    value={'evidence':refs}
    if path.exists():need(private_read(path)==value,'existing recovery bundle binding differs')
    else:private_write(path,value)
    return record(path)

def verify_recovery(manifest,operation):
    wrapper=checked(manifest['code_recovery'])
    need(wrapper==operation/'code-recovery.json','local code recovery binding outside operation')
    refs=private_read(wrapper,manifest['code_recovery']['sha256'])['evidence']
    expected={'producer_candidate':manifest['target_commit'],'producer_predecessor':manifest['previous_commit'],
              'site_candidate':manifest['site_target_commit'],'site_predecessor':manifest['site_previous_commit']}
    need(set(refs)==set(expected),'complete paired code rollback references required')
    for name,commit in expected.items():
        entry=refs[name];bundle=checked(entry);proof=private_read(checked(entry['verification']),entry['verification']['sha256'])
        need(bundle.is_relative_to(operation/'code-recovery') and proof.get('schema')=='ar-local-owner-bundle-closure-v1'
             and proof.get('result')=='FRESH_STANDALONE_IMPORT_VERIFIED' and proof.get('commit')==commit
             and proof.get('bundle_sha256')==entry['sha256'] and proof.get('source_files_sha256')==map_digest(manifest['maps'][name])
             and proof.get('source_files')==len(manifest['maps'][name]) and type(proof.get('objects')) is int and proof['objects']>0,
             'actual complete paired rollback bundle proof differs')

def validate_action(manifest,source,site_source,operation):
    verify_preparation(manifest);controlled_authority(manifest,source)
    from pi_cdr_quality_window import deadline
    now=datetime.now(timezone.utc);created=datetime.fromisoformat(manifest['created_at']);expires=datetime.fromisoformat(manifest['expires_at'])
    extension=D.operation_guard(DATA,PRODUCTION,manifest.get('window_authorization'),manifest['target_commit'],operation,'quality-activate')
    need(created.tzinfo is not None and expires.tzinfo is not None and created<=now<expires and expires-created<=timedelta(hours=6)
         and expires<=deadline(now,extension),'local activation lifetime/window differs')
    p=checked(manifest['canary']);need(p==qualification_operation(manifest)/'canary.json','exact local canary path differs')
    canary,payload,candidate_files,controls=validate_canary(manifest,source,operation,p)
    need(candidate_files==manifest['maps']['producer_candidate'] and controls==manifest['publication_controls'] and D.source_files(site_source)==manifest['maps']['site_candidate']
         and all(canary[k]==manifest[k] for k in ('protected_files','rollback_contract')),'local activation differs from actual canary/source')
    genuine_acceptance(manifest,canary,payload)
    verify_recovery(manifest,operation)


def context_for(manifest,work,manifest_sha256):
    context={'work':work,'operation':Path(manifest['operation_root']),'manifest_sha256':manifest_sha256,'expires_at':manifest['expires_at'],'sealed':{'evidence':{'local_recovery':manifest['code_recovery']}}}
    context['authorize_prior_checkout_scope']=lambda value:authorize_prior_checkout_scope(context,value)
    return context

def authorize_prior_checkout_scope(context,value):
    group=value['cgroup'];unit=group.rsplit('/',1)[-1]
    need(re.fullmatch(UNIT_RE,unit) and group=='/system.slice/'+unit,'prior checkout unit identity differs')
    path=context['operation']/('queue-attempt-'+unit.removesuffix('.service')+'.json')
    row=private_read(path);binding=row['binding']
    need(row.get('schema')=='ar-local-owner-queue-attempt-v1' and row.get('manifest_sha256')==context['manifest_sha256']
         and row.get('action') in ('upgrade-local-worker','recover-local') and binding.get('unit')==unit
         and all(binding.get(k)==value.get(k) for k in ('cgroup','owner_pid','owner_ticks','boot_id')),
         'prior checkout marker is not the exact admitted queue invocation')
    state=native_terminal(unit)
    need(state.get('LoadState')=='not-found' or state.get('InvocationID')==binding.get('invocation_id'),
         'actual prior queue invocation identity differs')
    claims=private_read(QUEUE_STATE)
    need(isinstance(claims.get('jobs'),list) and not any(j.get('unit')==unit for j in claims['jobs']),
         'actual prior queue claim still retained')
    if binding['boot_id']==boot():
        try:alive=ticks(binding['owner_pid'])==binding['owner_ticks']
        except (FileNotFoundError,ProcessLookupError):alive=False
        need(not alive,'actual prior queue owner remains alive')
    return True

def restore_pair(manifest,context,role):
    old,new=manifest['maps']['producer_predecessor'],manifest['maps']['producer_candidate']
    site_old,site_new=manifest['maps']['site_predecessor'],manifest['maps']['site_candidate']
    attempt='inverse' if role=='quality-local-activation' else 'recovery-'+manual_record(context['work'])['nonce']
    with native_backend(context,role) as backend:
        for repo,prefix,prior,target,old_files,new_files in ((PRODUCTION,'producer',manifest['previous_commit'],manifest['target_commit'],old,new),(SITE,'site',manifest['site_previous_commit'],manifest['site_target_commit'],site_old,site_new)):
            current=D.git(repo,'rev-parse','HEAD')
            need(current in (prior,target),'ambiguous actual checkout HEAD')
            try:
                local_readback(repo,current,old_files if current==prior else new_files,backend.rollback_guard)
                if current==prior:local_switch_paths(repo,old_files,new_files)
            except (ValueError,OSError,subprocess.SubprocessError):
                need(prior!=target,'unexpected unchanged checkout damage')
                local_recover_partial(context,backend,repo,prefix,prior,target,old_files,new_files,attempt+'-'+prefix)
            else:
                if current==target and target!=prior:
                    local_checkout(context,backend,repo,prefix+'_predecessor',prior,attempt+'-'+prefix,rollback=True)
            local_readback(repo,prior,old_files,backend.rollback_guard);local_switch_paths(repo,old_files,new_files)

def service_action(work,action,unit):
    need(action in ('start','stop') and unit in (*TIMERS,'ar-local-dashboard.service'),'unapproved local service action')
    argv=['/usr/bin/sudo','-n','/usr/bin/systemctl',action,unit];name='service-command-'+uuid.uuid4().hex
    private_write(work/(name+'.json'),{'argv':argv,'utc':datetime.now(timezone.utc).isoformat()})
    D.run(argv)
    private_write(work/(name+'-result.json'),{'result':'PASS','observed':D.active(unit),'utc':datetime.now(timezone.utc).isoformat()})

def restore_timers(timers,work):
    for unit,state in timers.items():
        if state=='active' and D.active(unit)!='active':service_action(work,'start',unit)
        need(D.active(unit)==state,'actual coordination timer restoration incomplete')

def protected(manifest,macro):
    need(D.protected_files(DATA)==manifest['protected_files'] and macro_state()==macro,'actual protected source or macro state changed')
    require_controls(DATA,manifest['publication_controls'],manifest['rollback_contract'])

def prepare_empty_transaction(work):
    if not work.exists():
        work.mkdir(mode=0o700);fsync_directory(work.parent);return
    info=work.lstat()
    need(stat.S_ISDIR(info.st_mode) and not work.is_symlink() and info.st_uid==os.geteuid() and not info.st_mode&0o077,
         'actual transaction directory custody differs')
    for p in work.iterdir():
        i=p.lstat()
        # Interruption before intent publication can leave only this exact
        # private incomplete journal temporary. Do not delete any file.
        need(re.fullmatch(r'\.intent\.json\.pending-[0-9a-f]{32}',p.name) and stat.S_ISREG(i.st_mode)
             and i.st_uid==os.geteuid() and i.st_nlink==1 and not i.st_mode&0o077,
             'transaction directory has unexplained prior evidence')

def no_mutation_terminal(manifest,work):
    need(not (work/'mutation-started.json').exists() and not (work/'switch-intent.json').exists(),'actual mutation intent exists')
    with production_lock(LOCK,'quality-local-no-mutation'):
        local_readback(PRODUCTION,manifest['previous_commit'],manifest['maps']['producer_predecessor'],lambda:lease('quality-local-no-mutation'))
        local_readback(SITE,manifest['site_previous_commit'],manifest['maps']['site_predecessor'],lambda:lease('quality-local-no-mutation'))
        need(D.active('ar-local-dashboard.service')=='active','predecessor dashboard not healthy')
        result=terminal_record(manifest,'NO_MUTATION',manifest['previous_commit'],manifest['site_previous_commit'],work,daily=D.active(DAILY_TIMER))
        private_write(work/'result.json',result)
        return result

def terminal_record(manifest,result,target,site,work,*,daily,public_head=None):
    queue=actual_queue_binding(idle=True)
    failures=[record(p) for p in sorted(work.glob('forward-failure-*.json'))]
    commands=[record(p) for p in sorted(work.glob('service-command-*.json'))]
    queue_records=[record(p) for p in sorted(Path(manifest['operation_root']).glob('queue-*.json'))]
    status='PASS' if result=='PASS' else 'ROLLED_BACK' if result=='RECOVERED' else 'BLOCKED'
    if code_first(manifest) and result=='PASS':
        need(isinstance(public_head,dict) and public_head.get('status')=='VERIFIED_RETAINED_PUBLIC_HEAD',
             'actual post-switch retained public head readback missing')
    if code_first(manifest) and result=='PASS':status='CODE_FIRST_PENDING_SHIPPING_READER'
    return {'result':result,'execution_status':status,
            **({'publication_hold':manifest['publication_hold'], 'shipping_reader_status':'NOT_ASSESSED',
                'retained_public_head':public_head,'qualification_continuation':manifest.get('code_first_continuation'),
                'publication_status':'HELD_NEW_CODE' if result=='PASS' else 'PREDECESSOR_RESTORED_OLD_CODE_NOT_QUARANTINED' if result=='RECOVERED' else 'NO_SWITCH_OLD_CODE_NOT_QUARANTINED'} if code_first(manifest) else {}),'target_commit':target,'site_commit':site,
            'candidate_code_sha':manifest['target_commit'],'controlled':manifest['controlled'],
            'operator':manifest['operator'],'started_at':manifest['created_at'],'completed_at':datetime.now(timezone.utc).isoformat(),
            'command':manifest['command'],'queue':queue,'evidence':{'canary':manifest['canary'],'ci':manifest['ci'],'app':manifest['app'],
                'rollback':manifest['code_recovery'],'authority':manifest['owner_scope_authorization'],'failures':failures,'service_commands':commands,'queue_records':queue_records,
                'unconfirmed_forward_inverse':record(work/'finalization-inverse-intent.json') if (work/'finalization-inverse-intent.json').exists() else None},
            'deviations':manifest['deviations'],'daily_timer_state':daily,
            'operational_status':'HEALTHY_DASHBOARD_DAILY_TIMER' if daily=='active' else 'HOLD_DAILY_TIMER_UNAVAILABLE',
            'protected_data':'UNCHANGED' if result!='NO_MUTATION' else 'NO_MUTATION_AUTHORIZED',
            'backup':'INDEPENDENT_DRIVE_RESTORE_UNVERIFIED'}

def activation_worker(path,recover=False):
    manifest,manifest_sha=bound_file(path,'ar-local-owner-local-activation-v1');commits(manifest)
    local_checkout_owner()
    admission_binding=actual_queue_binding(idle=True);require_numa_unit(manifest,admission_binding) if not recover else None
    source,site_source,operation=plan_paths(manifest);need(manifest.get('interpreter')==interpreter_binding(),'actual sealed interpreter differs');work=operation/'transaction';context=context_for(manifest,work,manifest_sha)
    if recover:
        verify_preparation(manifest);controlled_authority(manifest,source,recovery=True)
        need(D.clean_commit(source)==manifest['target_commit'] and D.source_files(source)==manifest['maps']['producer_candidate']
             and D.clean_commit(site_source)==manifest['site_target_commit'] and D.source_files(site_source)==manifest['maps']['site_candidate'],
             'retained sealed source identity differs')
    terminal=terminal_path(work);intent=work/'intent.json'
    queue_attempt(operation,manifest_sha,'recover-local' if recover else 'upgrade-local-worker')
    if recover and terminal.exists() and private_read(terminal).get('result')=='PASS' and not (work/'native-forward-success.json').exists():
        return finalize_unconfirmed_forward(manifest,context,terminal,path)
    if recover and not terminal.exists() and not (work/'mutation-started.json').exists():
        # If no actual manually retained lease was ever published, the sealed
        # predecessor can be proven under the ordinary lock and terminalized.
        # Never erase an ambiguous manual lock or a published mutation intent.
        need(intent.exists(),'no retained transaction intent')
        try:current=lock_record()
        except FileNotFoundError:current=None
        if current is None or current['values'].get('recovery')!='manual':
            return no_mutation_terminal(manifest,work)
        manual_record(work,current)
    if recover:
        need(intent.exists() and any(work.glob('manual-lease-*.json')),'retained recovery custody unavailable')
    if terminal.exists():
        result=private_read(terminal)
        if not recover:return result
        if result.get('result')=='NO_MUTATION':return result
        releases=[private_read(p) for p in work.glob('manual-release-*.json')]
        if any(r.get('terminal_sha256')==sha(terminal) for r in releases):
            try:current=lock_record()
            except FileNotFoundError:return {'result':'NO_RECOVERY_REQUIRED'}
            if not any(r.get('lease')==current for r in releases):
                # A prior recovery may have adopted this same manual inode
                # chain before its final release. Do not strand that owner.
                related=any(private_read(p).get('new')==current for p in work.glob('manual-lease-*.json'))
                if not related:return {'result':'NO_RECOVERY_REQUIRED'}
        # Terminal exists but exact manual lease remains: verify/clear it
        # through the same recorded recovery below, never switch again.
    role='quality-local-recovery' if recover else 'quality-local-activation'
    if not recover:require_prior_smoke_recovery(manifest,terminal_admission,native_terminal);need(not manifest.get('code_first_lease_retry') or (not LOCK.exists() and not LOCK.is_symlink()),'prior actual recovery lock path remains before fresh activation')
    lock_context=recovery_lease(work,role) if recover else production_lock(LOCK,role)
    with lock_context as ownership,macro_lock():
        if recover:
            observed=private_read(intent)
            need(observed.get('manifest')==str(path) and observed.get('previous_commit')==manifest['previous_commit'] and observed.get('site_previous_commit')==manifest['site_previous_commit'],'durable inverse intent differs')
            macro=observed['macro'];timers=observed['timers'];protected(manifest,macro);verify_recovery(manifest,operation)
            if terminal.exists():
                result=private_read(terminal)
                final_target=manifest['target_commit'] if result.get('result')=='PASS' else manifest['previous_commit']
                final_site=manifest['site_target_commit'] if result.get('result')=='PASS' else manifest['site_previous_commit']
                need(result.get('target_commit')==final_target and result.get('site_commit')==final_site,'retained terminal identity differs')
                local_readback(PRODUCTION,final_target,manifest['maps']['producer_candidate' if result['result']=='PASS' else 'producer_predecessor'],lambda:lease(role,work))
                local_readback(SITE,final_site,manifest['maps']['site_candidate' if result['result']=='PASS' else 'site_predecessor'],lambda:lease(role,work))
                need(D.active('ar-local-dashboard.service')=='active' and all(D.active(u)==v for u,v in timers.items()),'retained terminal service state differs')
                clear_manual(work,role);return {'result':'NO_RECOVERY_REQUIRED'}
            return recover_under_lease(manifest,context,role,macro,timers,terminal)
        need(not intent.exists(),'unfinished local intent requires actual recovery')
        lease(role);need(ownership.path==LOCK and ownership.role==role and ownership.pid==os.getpid() and lock_record()=={'inode':list(ownership.identity),'values':ownership.verified_record()} and actual_queue_binding(idle=True)==admission_binding,'fresh actual activation lock/queue ownership differs')
        with require_dropbehind_reads():validate_action(manifest,source,site_source,operation)
        need(lock_record()=={'inode':list(ownership.identity),'values':ownership.verified_record()} and actual_queue_binding(idle=True)==admission_binding,'fresh actual activation ownership changed during prior receipt validation')
        D.activation_admission(manifest)
        need(D.main_commit(source)==manifest['target_commit'] and site_main(site_source)==manifest['site_target_commit'],'authoritative main advanced')
        local_readback(PRODUCTION,manifest['previous_commit'],manifest['maps']['producer_predecessor'],lambda:lease(role))
        local_readback(SITE,manifest['site_previous_commit'],manifest['maps']['site_predecessor'],lambda:lease(role))
        local_switch_paths(PRODUCTION,manifest['maps']['producer_predecessor'],manifest['maps']['producer_candidate'])
        local_switch_paths(SITE,manifest['maps']['site_predecessor'],manifest['maps']['site_candidate'])
        timers={unit:D.active(unit) for unit in TIMERS};need(DAILY_TIMER not in TIMERS and D.active(DAILY_TIMER)=='active' and all(x in ('active','inactive') for x in timers.values()) and D.active('ar-local-dashboard.service')=='active','actual mandatory daily timer/coordination/dashboard state ambiguous before mutation')
        macro=macro_state();protected(manifest,macro)
        public_head_before=verify_public_head(manifest) if code_first(manifest) else None
        prepare_empty_transaction(work)
        private_write(intent,{'macro':macro,'timers':timers,'manifest':str(path),'previous_commit':manifest['previous_commit'],'site_previous_commit':manifest['site_previous_commit'],
                              'retained_public_head_before':public_head_before})
        retain_manual(work,role,ownership)
        private_write(work/'mutation-started.json',{'manifest':str(path)})
        phase='coordination-stop'
        try:
            for unit,state in timers.items():
                if state=='active':service_action(work,'stop',unit)
            need(all(D.active(unit) in ('inactive','failed') for unit in ('ar-local-daily-watchdog.service','ar-local-runtime-health.service')),'coordination service still running')
            phase='pre-switch-smoke'
            D.smoke(source,operation=work,phase='pre-switch',commit=manifest['target_commit'],files=manifest['maps']['producer_candidate'])
            protected(manifest,macro);D.activation_admission(manifest)
            phase='pre-native-resource-admission';require_numa_unit(manifest,actual_queue_binding(idle=True))
            with native_backend(context,role) as backend:
                backend.guard();private_write(work/'switch-intent.json',{'target':manifest['target_commit'],'site_target':manifest['site_target_commit']})
                phase='paired-switch';service_action(work,'stop','ar-local-dashboard.service')
                if manifest['site_target_commit']!=manifest['site_previous_commit']:
                    local_checkout(context,backend,SITE,'site_candidate',manifest['site_target_commit'],'forward-site')
                local_checkout(context,backend,PRODUCTION,'producer_candidate',manifest['target_commit'],'forward-producer')
                local_readback(PRODUCTION,manifest['target_commit'],manifest['maps']['producer_candidate'],backend.guard)
                local_readback(SITE,manifest['site_target_commit'],manifest['maps']['site_candidate'],backend.guard)
            phase='post-switch-smoke'
            protected(manifest,macro);service_action(work,'start','ar-local-dashboard.service')
            D.verify_runtime(PRODUCTION,manifest['target_commit'],manifest['maps']['producer_candidate'],DATA,manifest['protected_files'],operation=work,verifier_source=source)
            phase='restore-coordination'
            protected(manifest,macro);restore_timers(timers,work)
            require_controls(DATA,manifest['publication_controls'],manifest['rollback_contract'])
            need(D.active('ar-local-dashboard.service')=='active' and D.active('ar-local-daily.timer')=='active','actual final dashboard/daily timer not active')
            public_head_after=verify_public_head(manifest) if code_first(manifest) else None
            need(public_head_after==public_head_before,'retained public head changed across code-only switch')
        except BaseException as error:
            try:private_write(work/('forward-failure-'+uuid.uuid4().hex+'.json'),{'type':type(error).__name__,'message':str(error)[:1024],'phase':phase,'utc':datetime.now(timezone.utc).isoformat()})
            except (OSError,ValueError):pass  # Failure evidence cannot prevent the inverse.
            # Normal failure restores under the SAME manually retained lease.
            # If that inverse itself fails, the exact manual successor remains
            # held for the ordinary native stop hook; no natural ingest gap.
            return recover_under_lease(manifest,context,role,macro,timers,terminal)
        private_write(terminal,terminal_record(manifest,'PASS',manifest['target_commit'],manifest['site_target_commit'],work,daily=D.active(DAILY_TIMER),public_head=public_head_after))
        clear_manual(work,role);return private_read(terminal)

def finalize_unconfirmed_forward(manifest,context,original,manifest_path):
    work=context['work'];role='quality-local-recovery'
    need(original==work/'result.json' and private_read(original).get('result')=='PASS'
         and not (work/'native-forward-success.json').exists(),'unconfirmed forward finalization identity differs')
    observed=private_read(work/'intent.json')
    need(observed.get('manifest')==str(manifest_path) and observed.get('previous_commit')==manifest['previous_commit']
         and observed.get('site_previous_commit')==manifest['site_previous_commit']
         and (work/'mutation-started.json').is_file() and (work/'switch-intent.json').is_file(),
         'actual original forward intent unavailable')
    macro=observed['macro'];timers=observed['timers']
    final=work/'finalization-inverse-intent.json';value={'schema':'ar-local-unconfirmed-forward-inverse-v1',
        'original_terminal_sha256':sha(original),'reason':'Original durable worker result exists; native successful invocation receipt absent',
        'previous':manifest['previous_commit'],'site_previous':manifest['site_previous_commit']}
    if final.exists():need(private_read(final)==value,'retained finalization inverse intent differs')
    current=None
    try:current=lock_record()
    except FileNotFoundError:pass
    retained=False
    if current is not None and current['values'].get('recovery')=='manual':
        manual_record(work,current);retained=True
    if not retained:
        leases=[private_read(p) for p in work.glob('manual-lease-*.json')]
        releases=[private_read(p) for p in work.glob('manual-release-*.json')]
        need(any(r.get('terminal_sha256')==sha(original) and any(r.get('lease')==l.get('new') for l in leases) for r in releases),
             'original manual release evidence unavailable; no fresh inverse inferred')
    context_lock=recovery_lease(work,role) if retained else production_lock(LOCK,role)
    with context_lock as owner,macro_lock():
        # A released forward can only be inversed when the exact originally
        # protected observation/macro is still unchanged and both proved
        # original code sides are still present. Never touch advanced data.
        protected(manifest,macro);verify_recovery(manifest,context['operation'])
        if not retained:
            need(not (work/'recovery-result.json').exists(),'recovery terminal already present')
            local_readback(PRODUCTION,manifest['target_commit'],manifest['maps']['producer_candidate'],lambda:lease(role))
            local_readback(SITE,manifest['site_target_commit'],manifest['maps']['site_candidate'],lambda:lease(role))
            need(D.active('ar-local-dashboard.service')=='active','actual forward dashboard no longer healthy')
            if not final.exists():private_write(final,value)
            retain_manual(work,role,owner)
        elif not final.exists():private_write(final,value)
        # Never overwrite or relabel the original worker PASS. Persist a
        # distinct exact inverse result and release the new retained lease.
        return recover_under_lease(manifest,context,role,macro,timers,work/'recovery-result.json')

def recover_under_lease(manifest,context,role,macro,timers,terminal):
    work=context['work'];lease(role,work);protected(manifest,macro)
    if (work/'switch-intent.json').exists():
        for unit in timers:
            if D.active(unit)=='active':service_action(work,'stop',unit)
        need(all(D.active(unit) in ('inactive','failed') for unit in ('ar-local-daily-watchdog.service','ar-local-runtime-health.service')),'coordination service still running during inverse')
        need(private_read(work/'switch-intent.json')=={'target':manifest['target_commit'],'site_target':manifest['site_target_commit']},'durable switch intent differs')
        service_action(work,'stop','ar-local-dashboard.service');restore_pair(manifest,context,role)
        service_action(work,'start','ar-local-dashboard.service')
        require_predecessor(PRODUCTION,manifest['rollback_contract'])
        smoke_root=work/('rollback-smoke-'+manual_record(work)['nonce']);smoke_root.mkdir(mode=0o700)
        D.smoke(PRODUCTION,operation=smoke_root,phase='rollback',commit=manifest['previous_commit'],files=manifest['maps']['producer_predecessor'])
    else:
        local_readback(PRODUCTION,manifest['previous_commit'],manifest['maps']['producer_predecessor'],lambda:lease(role,work))
        local_readback(SITE,manifest['site_previous_commit'],manifest['maps']['site_predecessor'],lambda:lease(role,work))
        if D.active('ar-local-dashboard.service')!='active':
            service_action(work,'start','ar-local-dashboard.service')
            smoke_root=work/('rollback-smoke-'+manual_record(work)['nonce']);smoke_root.mkdir(mode=0o700)
            D.smoke(PRODUCTION,operation=smoke_root,phase='rollback',commit=manifest['previous_commit'],files=manifest['maps']['producer_predecessor'])
    protected(manifest,macro);restore_timers(timers,work)
    require_controls(DATA,manifest['publication_controls'],manifest['rollback_contract'])
    need(D.active('ar-local-dashboard.service')=='active','actual recovered dashboard not active')
    daily=D.active(DAILY_TIMER)
    # Restore and prove the predecessor first. Public read failure must not
    # prevent a verified local inverse or falsely imply the old publisher is
    # quarantined. Retain the actual independent public uncertainty separately.
    rollback_public_head=None
    if code_first(manifest):
        try:
            rollback_public_head=verify_public_head(manifest)
            need(rollback_public_head==private_read(work/'intent.json').get('retained_public_head_before'),
                 'retained public head changed across code-only rollback')
        except (OSError,ValueError,TypeError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
            rollback_public_head={'status':'PUBLIC_PRESERVATION_UNVERIFIED_AFTER_ROLLBACK','error_category':type(error).__name__}
    private_write(terminal,terminal_record(manifest,'RECOVERED',manifest['previous_commit'],manifest['site_previous_commit'],work,daily=daily,public_head=rollback_public_head))
    clear_manual(work,role);return private_read(terminal)

def native_terminal(unit):
    need(re.fullmatch(UNIT_RE,unit),'actual retained native queue unit identity differs')
    result=subprocess.run(['/usr/bin/systemctl','show',unit,'-p','Id','-p','LoadState','-p','ActiveState','-p','MainPID','-p','ControlGroup','-p','InvocationID'],
                          capture_output=True,text=True,timeout=10,check=False)
    values=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
    group='/system.slice/'+unit
    need((result.returncode==0 or result.returncode==1 and values.get('LoadState')=='not-found') and values.get('Id')==unit and values.get('LoadState') in ('loaded','not-found') and values.get('ActiveState') in ('inactive','failed')
         and values.get('MainPID')=='0' and values.get('ControlGroup','') in ('',group),
         'actual local native unit terminal identity unavailable')
    directory=Path('/sys/fs/cgroup')/group.lstrip('/')
    if directory.exists():
        try:
            events=dict(line.split() for line in (directory/'cgroup.events').read_text().splitlines())
            need(events.get('populated')=='0' and not members(group),'actual local native cgroup still owns processes')
        except FileNotFoundError:
            need(not directory.exists(),'actual native closure changed during read')
    return values

def terminal_admission(work,unit,*,record_forward=False):
    terminal=terminal_path(work)
    if not terminal.exists():return None
    result=private_read(terminal)
    native_state=native_terminal(unit)
    leases=[private_read(p) for p in work.glob('manual-lease-*.json')]
    releases=[private_read(p) for p in work.glob('manual-release-*.json')]
    matching=[row for row in releases if row.get('terminal_sha256')==sha(terminal)
              and any(row.get('lease')==owner.get('new') for owner in leases)]
    try:
        info=LOCK.lstat()
        need(stat.S_ISREG(info.st_mode) and not LOCK.is_symlink(),'actual retained lease path ambiguous')
        inode=[info.st_dev,info.st_ino]
        if any(owner.get('new',{}).get('inode')==inode for owner in leases):return None
    except FileNotFoundError:
        pass
    # A missing forward-success record never becomes PASS. If the old unit
    # is closed and release is proved, the standard new queue admission can
    # reconcile any stale old claim before a recovery-only attempt.
    if result.get('result')=='PASS' and not record_forward and not (work/'native-forward-success.json').exists():
        need(matching,'actual manual release journal does not bind original worker terminal')
        return None
    claim=private_read(QUEUE_STATE)
    need(isinstance(claim.get('jobs'),list) and not any(j.get('unit')==unit for j in claim['jobs']),'actual terminal queue claim still retained')
    if result.get('result')=='NO_MUTATION':
        need(not (work/'mutation-started.json').exists() and not (work/'switch-intent.json').exists(),'no-mutation terminal conflicts with durable intent')
        return result
    need(matching,'actual manual release journal does not bind terminal result')
    need(result.get('result') in ('PASS','RECOVERED'),'actual local terminal not successful or restored')
    if result['result']=='PASS':
        invocation=work/'native-forward-success.json'
        expected={'schema':'ar-local-native-invocation-success-v1','unit':unit,'terminal_sha256':sha(terminal),'service_exit':0,'result':'PASS'}
        if record_forward and not invocation.exists():
            need(result.get('queue',{}).get('unit')==unit and native_state.get('ActiveState')=='inactive','actual successful native unit did not finish inactive')
            private_write(invocation,{**expected,'native_state':native_state})
        if not invocation.exists():return None  # Exact controlled inverse, never infer successful forward.
        observed=private_read(invocation)
        need(all(observed.get(k)==v for k,v in expected.items()) and observed.get('native_state',{}).get('ActiveState')=='inactive'
             and observed.get('native_state',{}).get('MainPID')=='0','actual forward invocation receipt differs')
    return result


def controlled_identity(source):
    plan='docs/PI_INGEST_PAYLOAD_RECOVERY_RUNBOOK.md';handoff='docs/PI_INGEST_PAYLOAD_RECOVERY_HANDOFF.md'
    plan_path=source/plan;handoff_path=source/handoff
    raw=plan_path.read_bytes();text=raw.decode('utf-8').replace('\r\n','\n').replace('\r','\n')
    digest=re.search(r'Controlled plan SHA-256 \| `([0-9a-f]{64})`',text)
    need(digest is not None and text.count(digest[1])==2 and '| Document ID | `ARL-OPS-001` |' in text
         and '| Version | `1.5` |' in text,'controlled runbook identity unavailable')
    need(hashlib.sha256(text.replace(digest[1],'PLAN_SHA256_PENDING').encode()).hexdigest()==digest[1],'controlled runbook canonical digest differs')
    need(D.git(source,'rev-parse','--is-shallow-repository')=='false','complete document source history required')
    plan_commit=D.git(source,'log','-1','--format=%H','--',plan)
    handoff_commit=D.git(source,'log','-1','--format=%H','--',handoff)
    need(all(re.fullmatch('[0-9a-f]{40}',x) for x in (plan_commit,handoff_commit)),'controlled document commit unavailable')
    ledger=handoff_path.read_text(encoding='utf-8')
    need('append-only operational continuation ledger' in ledger and ledger.strip(),'actual latest recovery handoff unavailable')
    return {'document_id':'ARL-OPS-001','version':'1.5','document_commit':plan_commit,'controlled_sha256':digest[1],
            'raw_sha256':hashlib.sha256(raw).hexdigest(),'handoff_commit':handoff_commit,'handoff_raw_sha256':sha(handoff_path)}

def controlled_authority(plan,source,*,recovery=False):
    control=controlled_identity(source)
    need(plan.get('controlled')==control,'exact current controlled runbook/latest recovery handoff differs')
    ref=plan['owner_scope_authorization'];authorization=checked(ref);auth=private_read(authorization,ref['sha256'])
    # This exact amendment is exclusively the newly approved code-first lane.
    # The old owner decision cannot authorize a different publication policy.
    need(ref['sha256']==CODE_FIRST_OWNER and auth.get('schema')=='jan-code-first-publication-held-scope-v1'
         and auth.get('record_kind')=='verified_user_decision_receipt' and auth.get('selection')==0
         and auth.get('exact_user_choice')=='Yes, switch code first with publication held'
         and auth.get('scope')=='controlled-code-first-publication-held'
         and auth.get('base_qualified_target')==CODE_FIRST_BASE and auth.get('previous_commit')==CODE_FIRST_PREVIOUS
         and isinstance(auth.get('compensating_controls'),list) and len(auth['compensating_controls'])==5
         and plan['previous_commit']==CODE_FIRST_PREVIOUS and plan['target_commit']!=CODE_FIRST_BASE,
         'exact new owner code-first controlled decision unavailable')
    if not recovery:require_bound_hold(plan)
    D.git(source,'merge-base','--is-ancestor',CODE_FIRST_BASE,plan['target_commit'])
    changed=set(D.git(source,'diff','--name-only',CODE_FIRST_BASE,plan['target_commit']).splitlines())
    need(changed=={"pi_code_first_publication_hold.py","app_payload_secure_upload.py","app_payload_revisions_github.py","app_payload_public_github.py","app_payload_v3_github.py","app_payload_v2.py","app_payload_publish.py","app_payload_build.py","app_payload_observed.py","publication_status.py","pi_cdr_quality_local_upgrade.py","pi_publication_retry.py","pi_payload_daily_archive.py","pi_product_evidence_retry.py","scripts/lib/pr-product-ci-policy.mjs",".github/workflows/arm64-pi-upgrade-rehearsal.yml"}|({'pi_shared_task.py'} if plan.get('code_first_numa_retry') is not None else set()), 'code-first amendment source paths differ from reviewed scope')
    need(plan.get('operator')=='pi','ordinary owner operator identity required')
    return control,[plan['owner_scope_authorization']]+([plan['code_first_continuation']] if plan.get('code_first_continuation') else [])+([plan['code_first_smoke_retry']] if plan.get('code_first_smoke_retry') else [])+([plan['code_first_lease_retry']] if plan.get('code_first_lease_retry') else [])+([plan['code_first_resource_retry']] if plan.get('code_first_resource_retry') else [])+([plan['code_first_numa_retry']] if plan.get('code_first_numa_retry') else [])

def queue_attempts(operation,manifest_path):
    entries=sorted(operation.glob('queue-attempt-*.json'));need(len(entries)<=16,'actual queue attempt journal exceeds bound')
    rows=[]
    for path in entries:
        row=private_read(path)
        need(row.get('schema')=='ar-local-owner-queue-attempt-v1' and row.get('manifest_sha256')==sha(manifest_path)
             and row.get('action') in ('upgrade-local-worker','recover-local'),'actual queue attempt identity differs')
        binding=row['binding'];unit=binding['unit']
        need(re.fullmatch(UNIT_RE,unit) and path.name=='queue-attempt-'+unit.removesuffix('.service')+'.json'
             and binding['cgroup']=='/system.slice/'+unit,'actual queue attempt name differs')
        rows.append(row)
    return rows

def latest_attempt(operation,manifest_path):
    rows=queue_attempts(operation,manifest_path)
    need(len({r['binding']['sequence'] for r in rows})==len(rows),'actual queue attempt ordering ambiguous')
    return max(rows,key=lambda r:r['binding']['sequence']) if rows else None

def queue_submit(manifest,manifest_path,action):
    source,site_source,operation=plan_paths(manifest)
    execpath=Path(manifest['interpreter']['path']);script=safe_path(source/'pi_cdr_quality_activate.py')
    before={r['binding']['unit'] for r in queue_attempts(operation,manifest_path)}
    cmd=queue_launch_command(execpath,script,action,manifest_path,2700)
    private_write(operation/('queue-submission-'+uuid.uuid4().hex+'.json'),{'manifest_sha256':sha(manifest_path),'command':cmd,'action':action,'utc':datetime.now(timezone.utc).isoformat()})
    failed=None
    try:D.run(cmd,timeout=3450,output=operation/('local-service-'+str(time.time_ns())+'.txt'))
    except (RuntimeError,subprocess.SubprocessError) as error:failed=error
    new=[r for r in queue_attempts(operation,manifest_path) if r['binding']['unit'] not in before]
    need(len(new)==1 and new[0]['action']==action,'actual shared queue invocation unavailable or ambiguous')
    row=new[0];unit=row['binding']['unit'];native_terminal(unit)
    return unit,failed

def verify_preparation(manifest):
    binding=manifest.get('preparation_queue',{});unit=binding.get('unit','')
    need(re.fullmatch(UNIT_RE,unit) and binding.get('cgroup')=='/system.slice/'+unit and binding.get('max_runtime')==3600
         and manifest.get('preparation_command',[])[-3:-2]==['upgrade-local-prepare'],'actual admitted bundle preparation binding differs')
    command=manifest['preparation_command'];need(len(command)==5 and command[:4]==[manifest['interpreter']['path'],str(Path(manifest['source_root'])/'pi_cdr_quality_activate.py'),'upgrade-local-prepare','--plan'] and sha(safe_path(command[4]))==manifest['plan_sha256'],'actual preparation command/plan identity differs')
    state=native_terminal(unit)
    need(state.get('LoadState')=='not-found' or state.get('InvocationID')==binding.get('invocation_id'),'actual preparation queue invocation differs')
    claims=private_read(QUEUE_STATE)
    need(isinstance(claims.get('jobs'),list) and not any(j.get('unit')==unit for j in claims['jobs']),'actual bundle preparation claim remains')

def prepare_local_worker(path):
    plan,_=bound_file(path,'ar-local-owner-local-upgrade-v1');commits(plan)
    source,site_source,operation=plan_paths(plan);binding=actual_queue_binding(idle=True)
    need(binding['max_runtime']==3600 and operation.is_dir() and not list(operation.glob('local-activation-*.json')),
         'fresh exact admitted bundle preparation required')
    need(D.clean_commit(source)==plan['target_commit'] and D.main_commit(source)==plan['target_commit'] and D.clean_commit(site_source)==plan['site_target_commit'] and site_main(site_source)==plan['site_target_commit'],'exact clean authoritative source required')
    control,deviations=controlled_authority(plan,source)
    need(D.clean_commit(PRODUCTION)==plan['previous_commit'] and D.clean_commit(SITE)==plan['site_previous_commit'],'actual deployed predecessor differs')
    require_prior_smoke_recovery(plan,terminal_admission,native_terminal)
    canary,payload,candidate_files,controls=validate_canary(plan,source,operation,qualification_operation(plan)/'canary.json')
    ci=read(checked(plan['ci']));app=read(checked(plan['app']))
    need(ci.get('result')=='PASS' and ci.get('merge_commit')==plan['target_commit'] and app.get('result')=='PASS'
         and app.get('producer_commit')==qualification_plan(plan)['target_commit'] and app.get('candidate_core_sha256')==payload['files']['core']['sha256'],
         'actual exact producer/app evidence not yet available')
    maps={'producer_candidate':candidate_files,'producer_predecessor':D.source_files(PRODUCTION),'site_candidate':D.source_files(site_source),'site_predecessor':D.source_files(SITE)}
    need(maps['producer_candidate'].get('state/pi-dashboard-dom.html')==maps['producer_predecessor'].get('state/pi-dashboard-dom.html') and not any(n.startswith('state/') and n!='state/pi-dashboard-dom.html' for n in maps['producer_candidate']),'candidate changes actual ignored state boundary')
    recovery=recovery_refs(plan,source,site_source,operation,maps)
    from pi_cdr_quality_window import deadline
    extension=D.operation_guard(DATA,PRODUCTION,plan.get('window_authorization'),plan['target_commit'],operation,'quality-seal')
    created=datetime.now(timezone.utc);expires=min(created+timedelta(hours=6),deadline(created,extension));need(expires>created,'actual activation window expired')
    manifest={**plan,'schema':'ar-local-owner-local-activation-v1','plan_sha256':sha(path),'maps':maps,'code_recovery':recovery,
              'protected_files':canary['protected_files'],'publication_controls':controls,'rollback_contract':canary['rollback_contract'],
              'canary':record(qualification_operation(plan)/'canary.json'),'interpreter':interpreter_binding(),'created_at':created.isoformat(),'expires_at':expires.isoformat(),
              'controlled':control,'deviations':deviations,'preparation_queue':binding,'preparation_command':[sys.executable,*sys.argv],'command':[sys.executable,'-B',str(source/'pi_cdr_quality_activate.py'),'upgrade-local','--plan',str(path)]}
    body=(json.dumps(manifest,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode();digest=hashlib.sha256(body).hexdigest()
    need(actual_queue_binding(idle=True)==binding,'actual bundle preparation queue ownership changed')
    manifest_path=operation/('local-activation-'+digest+'.json');private_write(manifest_path,manifest)
    return {'result':'PASS','scope':'PREPARED_GENUINE_CODE_ROLLBACK_ONLY','manifest':record(manifest_path)}


def queue_prepare(plan,source,operation,path):
    cmd=queue_launch_command(interpreter_binding()['path'],safe_path(source/'pi_cdr_quality_activate.py'),
                             'upgrade-local-prepare',safe_path(path),3600)
    D.run(cmd,timeout=4350,output=operation/('local-prepare-queue-'+str(time.time_ns())+'.txt'))
    entries=list(operation.glob('local-activation-*.json'));need(len(entries)==1,'actual admitted activation manifest unavailable')
    manifest_path=entries[0];manifest,_=bound_file(manifest_path,'ar-local-owner-local-activation-v1')
    need(manifest['plan_sha256']==sha(path),'actual prepared manifest belongs to different plan')
    verify_preparation(manifest)
    return manifest_path,manifest

def dispatch(command,path):
    local_checkout_owner()
    os.umask(0o077)
    need(path is not None,'exact local plan required')
    if command=='upgrade-local-canary':return fresh_canary_worker(path)
    if command=='upgrade-local-prepare':return prepare_local_worker(path)
    if command!='upgrade-local':return activation_worker(path,recover=command=='recover-local')
    plan,_=bound_file(path,'ar-local-owner-local-upgrade-v1');commits(plan)
    source,site_source,operation=plan_paths(plan)
    existing=list(operation.glob('local-activation-*.json')) if operation.exists() else []
    need(len(existing)<=1,'ambiguous existing local manifests')
    if existing:
        manifest_path=existing[0];manifest,_=bound_file(manifest_path,'ar-local-owner-local-activation-v1')
        need(manifest['plan_sha256']==sha(path),'existing local activation belongs to different plan')
        # Actual source/integrity verification runs within the admitted
        # activation or retained-recovery task, never a second remote lookup here.
        verify_preparation(manifest)
    else:
        selected_canary(plan,source,operation,path)
        # Missing evidence must not consume a substantial queue slot. Only
        # these small receipt identities are read here; full qualification,
        # inventory and all bundle builds run inside the admitted task.
        ci=read(checked(plan['ci']));app=read(checked(plan['app']))
        need(ci.get('result')=='PASS' and ci.get('merge_commit')==plan['target_commit'] and app.get('result')=='PASS'
             and app.get('producer_commit')==qualification_plan(plan)['target_commit'],'actual exact producer/app evidence not yet available')
        manifest_path,manifest=queue_prepare(plan,source,operation,path)
    work=operation/'transaction';terminal=terminal_path(work)
    prior=latest_attempt(operation,manifest_path)
    if prior:native_terminal(prior['binding']['unit'])
    if terminal.exists():
        need(prior is not None,'actual terminal has no native queue invocation')
        accepted=terminal_admission(work,prior['binding']['unit'])
        if accepted is not None:return accepted
    recovering=(work/'intent.json').exists()
    if not recovering:
        # A previously prepared but never admitted forward plan must still
        # use current GitHub main. Retained inverse never consults remote main.
        need(D.main_commit(source)==manifest['target_commit'] and site_main(site_source)==manifest['site_target_commit'],'authoritative main advanced')
        D.activation_admission(manifest)
    need(manifest.get('interpreter')==interpreter_binding(),'actual sealed interpreter differs')
    unit,failed=queue_submit(manifest,manifest_path,'recover-local' if recovering else 'upgrade-local-worker')
    if failed is not None and not recovering and (work/'intent.json').exists() and (not terminal.exists() or terminal_admission(work,unit) is None):
        # One actual recovery invocation after exact original unit closure,
        # never a second forward switch. Manual lease retains protection.
        unit,failed=queue_submit(manifest,manifest_path,'recover-local');recovering=True
    accepted=terminal_admission(work,unit,record_forward=failed is None and not recovering)
    if accepted is None:
        raise RuntimeError('actual local terminal/owned manual lease closure unproven; retain intent for recovery') from failed
    if failed is not None and accepted['result']=='PASS':
        raise RuntimeError('actual native service failed despite written forward terminal; retain evidence, no PASS inferred') from failed
    return accepted
