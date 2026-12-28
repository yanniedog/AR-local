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
from pi_cdr_quality_read_io import require_dropbehind_reads
from pi_cdr_quality_local_checkout import PRODUCTION,SITE,local_checkout_owner,local_checkout,local_readback,local_switch_paths,local_recover_partial,private_read,private_write
from tools.pi_upgrade.prepare_release_input import prepare,map_digest
from ar_local_operation_lock import production_lock,FileLock,recovery_lock_path,_lock_values
from ar_local_backup_policy import fsync_directory
from pi_ci_resources import Observer,members
DATA=Path('/srv/ar-local/data')
TIMERS=D.TIMERS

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

def selected_canary(plan,source,operation):
    path=operation/'canary.json'
    disposition=plan.get('dispositions')
    if disposition:
        reviewed=checked(disposition)
        need(reviewed==source/'docs/evidence/cdr-quality-20260912/historical-dispositions.json'
             and D.source_files(source).get(reviewed.relative_to(source).as_posix())==disposition['sha256'],'historical disposition is not exact reviewed source')
    if not path.exists():
        ref=plan.get('window_authorization') or {}
        args=argparse.Namespace(source=source,production=PRODUCTION,data_root=DATA,operation=operation,python=Path(sys.executable),
            expected_commit=plan['target_commit'],local_only=True,dispositions=Path(plan['dispositions']['path']) if plan.get('dispositions') else None,
            verified_cache=None,verified_cache_sha256=None,pressure_profile='legacy',hosted_quality=False,canary_minutes=90,
            window_authorization=Path(ref['path']) if ref else None,window_authorization_sha256=ref.get('sha256'))
        D.canary(args)
    return validate_canary(plan,source,operation,path)

def validate_canary(plan,source,operation,path):
    disposition=plan.get('dispositions')
    if disposition:
        reviewed=checked(disposition)
        need(reviewed==source/'docs/evidence/cdr-quality-20260912/historical-dispositions.json'
             and D.source_files(source).get(reviewed.relative_to(source).as_posix())==disposition['sha256'],'historical disposition is not exact reviewed source')
    canary=read(path)
    need(canary.get('schema')=='ar-local-quality-local-canary-v1' and canary.get('result')=='PASS_GENUINE_RETAINED_SOURCE' and canary.get('target_commit')==plan['target_commit'] and 'tests' not in canary,'genuine retained-source canary unavailable')
    need(canary.get('window_authorization')==plan.get('window_authorization') and canary.get('dispositions')==(read(checked(disposition)) if disposition else {}),'canary window or reviewed dispositions differ')
    from pi_cdr_quality_resources import require_receipt
    res=read(checked(canary['resources']));require_receipt(res,expected_operation=operation,expected_commit=plan['target_commit'],expected_profile=canary['pressure_profile'],expected_canary_minutes=canary['canary_minutes'],record_host_swap_out=True)
    cmd=res.get('command',[]);need(bool(cmd) and cmd[0]==interpreter_binding()['path'] and '--local-only' in cmd and 'canary-worker' in cmd and str(source/'pi_cdr_quality_activate.py') in cmd,'actual resource receipt does not bind genuine worker/interpreter')
    need(D.clean_commit(source)==plan['target_commit'] and D.source_files(source)==canary['source_files'] and D.protected_files(DATA)==canary['protected_files'],'actual source/protected observation changed')
    require_controls(DATA,canary['publication_controls'],canary['rollback_contract']);require_predecessor(PRODUCTION,canary['rollback_contract'])
    source_acceptance(read(checked(canary['source_audit'])),canary['generation_id'],canary['dispositions'])
    manifest=read(checked(canary['candidate_manifest']))
    from app_payload_revisions_state import validate_manifest
    validate_manifest(manifest,checked(canary['candidate_manifest']).parent)
    need(manifest.get('run_date')==canary['run_date'] and manifest.get('source_observation',{}).get('generation_id')==canary['generation_id'],'actual private candidate observation differs')
    return canary,manifest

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
    need(app.get('result')=='PASS' and app.get('producer_commit')==plan['target_commit'] and app.get('revision_protocol')==1 and app.get('candidate_core_sha256')==payload['files']['core']['sha256'],'actual private app candidate binding missing')
    merged_pr(raw(app['pull_request']),'yanniedog/AR-app',app['app_commit'])
    private_app_payload_checks(app,canary)
    import genuine_app
    genuine_app.validate_headless_reader(read(checked(app['headless_audit'])),manifest=payload,manifest_sha256=canary['candidate_manifest']['sha256'],app_commit=app['app_commit'])
    need(app.get('reader_binding'),'actual applicable shipping reader evidence missing')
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
    need(directory.resolve()==directory and {p.name for p in directory.iterdir()}==names|{'pi-dashboard-dom.html'},'unexpected actual code-root state')
    result={}
    for name in sorted(names):
        p=directory/name;i=p.lstat()
        need(p.resolve()==p and stat.S_ISREG(i.st_mode) and i.st_nlink==1 and i.st_uid==os.geteuid() and i.st_size<=16*1024**2,'actual macro state custody differs')
        value=[i.st_dev,i.st_ino,i.st_size,i.st_mtime_ns,i.st_mode,i.st_uid,sha(p)]
        j=p.lstat();need(value[:6]==[j.st_dev,j.st_ino,j.st_size,j.st_mtime_ns,j.st_mode,j.st_uid],'macro state changed during read')
        result[name]=value
    conn=sqlite3.connect('file:'+str(directory/'local-macro.sqlite')+'?mode=ro&immutable=1',uri=True,timeout=2)
    try:need(conn.execute('PRAGMA quick_check(1)').fetchone()==('ok',),'actual macro SQLite integrity differs')
    finally:conn.close()
    return result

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
    group=Path('/proc/self/cgroup').read_text().strip().removeprefix('0::')
    need(members(group)=={os.getpid()},'actual owned scope not empty for manual lease handoff')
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

def clear_manual(work,role):
    group=Path('/proc/self/cgroup').read_text().strip().removeprefix('0::')
    need(members(group)=={os.getpid()},'actual owned scope not empty at terminal lease release')
    terminal=work/'result.json';need(terminal.is_file(),'durable terminal required before lease release')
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
    group=Path('/proc/self/cgroup').read_text().strip().removeprefix('0::')
    need(re.fullmatch(r'/system.slice/ar-local-owner-local-[0-9a-f]{24}\.service',group),'fixed actual local systemd unit required')
    ticks=int(Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]);binding={'cgroup':group,'owner_pid':os.getpid(),'owner_ticks':ticks}
    need(members(group)=={os.getpid()},'unexpected actual worker scope before checkout')
    monitor=Observer(binding).start()
    def guard():
        lease(role,context['work']);monitor.check()
        need(D.active('ar-local-daily.timer')=='active','mandatory daily timer unavailable')
    def forward_guard():
        guard()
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
    from pi_cdr_quality_window import deadline
    now=datetime.now(timezone.utc);created=datetime.fromisoformat(manifest['created_at']);expires=datetime.fromisoformat(manifest['expires_at'])
    extension=D.operation_guard(DATA,PRODUCTION,manifest.get('window_authorization'),manifest['target_commit'],operation,'quality-activate')
    need(created.tzinfo is not None and expires.tzinfo is not None and created<=now<expires and expires-created<=timedelta(hours=6)
         and expires<=deadline(now,extension),'local activation lifetime/window differs')
    p=checked(manifest['canary']);need(p==operation/'canary.json','exact local canary path differs')
    canary,payload=validate_canary(manifest,source,operation,p)
    need(canary['source_files']==manifest['maps']['producer_candidate'] and D.source_files(site_source)==manifest['maps']['site_candidate']
         and all(canary[k]==manifest[k] for k in ('protected_files','publication_controls','rollback_contract')),'local activation differs from actual canary/source')
    genuine_acceptance(manifest,canary,payload)
    verify_recovery(manifest,operation)


def context_for(manifest,work):
    return {'work':work,'operation':Path(manifest['operation_root']),'expires_at':manifest['expires_at'],'sealed':{'evidence':{'local_recovery':manifest['code_recovery']}}}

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

def restore_timers(timers):
    for unit,state in timers.items():
        if state=='active' and D.active(unit)!='active':D.run(['sudo','-n','systemctl','start',unit])
        need(D.active(unit)==state,'actual coordination timer restoration incomplete')

def protected(manifest,macro):
    need(D.protected_files(DATA)==manifest['protected_files'] and macro_state()==macro,'actual protected source or macro state changed')
    require_controls(DATA,manifest['publication_controls'],manifest['rollback_contract'])

def activation_worker(path,recover=False):
    manifest,manifest_sha=bound_file(path,'ar-local-owner-local-activation-v1');commits(manifest)
    local_checkout_owner()
    need(Path('/proc/self/cgroup').read_text().strip()=='0::/system.slice/ar-local-owner-local-'+manifest_sha[:24]+'.service','exact actual ordinary owner service required before any live action')
    source,site_source,operation=plan_paths(manifest);need(manifest.get('interpreter')==interpreter_binding(),'actual sealed interpreter differs');work=operation/'transaction';context=context_for(manifest,work)
    terminal=work/'result.json';intent=work/'intent.json'
    if recover and (not intent.exists() or not any(work.glob('manual-lease-*.json'))):
        # No durable manual handoff means no live mutation was authorized.
        need(not (work/'mutation-started.json').exists(),'mutation without manual lease evidence')
        return {'result':'NO_RECOVERY_REQUIRED'}
    if recover and not (work/'mutation-started.json').exists():
        try:current=lock_record()
        except FileNotFoundError:return {'result':'NO_RECOVERY_REQUIRED'}
        if current['values'].get('recovery')!='manual':
            # Crash before atomic manual handoff: original ordinary lock may
            # be stale or already recovered, but no live change was started.
            return {'result':'NO_RECOVERY_REQUIRED'}
    if terminal.exists():
        result=private_read(terminal)
        if not recover:return result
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
        with require_dropbehind_reads():validate_action(manifest,source,site_source,operation)
        D.activation_admission(manifest)
        need(D.main_commit(source)==manifest['target_commit'] and site_main(site_source)==manifest['site_target_commit'],'authoritative main advanced')
        local_readback(PRODUCTION,manifest['previous_commit'],manifest['maps']['producer_predecessor'],lambda:lease(role))
        local_readback(SITE,manifest['site_previous_commit'],manifest['maps']['site_predecessor'],lambda:lease(role))
        local_switch_paths(PRODUCTION,manifest['maps']['producer_predecessor'],manifest['maps']['producer_candidate'])
        local_switch_paths(SITE,manifest['maps']['site_predecessor'],manifest['maps']['site_candidate'])
        timers={unit:D.active(unit) for unit in TIMERS};need(all(x in ('active','inactive') for x in timers.values()) and D.active('ar-local-dashboard.service')=='active','actual production timer/dashboard state ambiguous')
        macro=macro_state();protected(manifest,macro);work.mkdir(mode=0o700,exist_ok=False)
        private_write(intent,{'macro':macro,'timers':timers,'manifest':str(path),'previous_commit':manifest['previous_commit'],'site_previous_commit':manifest['site_previous_commit']})
        retain_manual(work,role,ownership)
        private_write(work/'mutation-started.json',{'manifest':str(path)})
        try:
            for unit,state in timers.items():
                if state=='active':D.run(['sudo','-n','systemctl','stop',unit])
            need(all(D.active(unit) in ('inactive','failed') for unit in ('ar-local-daily-watchdog.service','ar-local-runtime-health.service')),'coordination service still running')
            D.smoke(source,operation=work,phase='pre-switch',commit=manifest['target_commit'],files=manifest['maps']['producer_candidate'])
            protected(manifest,macro);D.activation_admission(manifest)
            private_write(work/'switch-intent.json',{'target':manifest['target_commit'],'site_target':manifest['site_target_commit']})
            D.run(['sudo','-n','systemctl','stop','ar-local-dashboard.service'])
            with native_backend(context,role) as backend:
                if manifest['site_target_commit']!=manifest['site_previous_commit']:
                    local_checkout(context,backend,SITE,'site_candidate',manifest['site_target_commit'],'forward-site')
                local_checkout(context,backend,PRODUCTION,'producer_candidate',manifest['target_commit'],'forward-producer')
                local_readback(PRODUCTION,manifest['target_commit'],manifest['maps']['producer_candidate'],backend.guard)
                local_readback(SITE,manifest['site_target_commit'],manifest['maps']['site_candidate'],backend.guard)
            protected(manifest,macro);D.run(['sudo','-n','systemctl','start','ar-local-dashboard.service'])
            D.verify_runtime(PRODUCTION,manifest['target_commit'],manifest['maps']['producer_candidate'],DATA,manifest['protected_files'],operation=work,verifier_source=source)
            protected(manifest,macro);restore_timers(timers)
            require_controls(DATA,manifest['publication_controls'],manifest['rollback_contract'])
            need(D.active('ar-local-dashboard.service')=='active' and D.active('ar-local-daily.timer')=='active','actual final dashboard/daily timer not active')
        except BaseException:
            # Normal failure restores under the SAME manually retained lease.
            # If that inverse itself fails, the exact manual successor remains
            # held for the ordinary native stop hook; no natural ingest gap.
            return recover_under_lease(manifest,context,role,macro,timers,terminal)
        private_write(terminal,{'result':'PASS','target_commit':manifest['target_commit'],'site_commit':manifest['site_target_commit'],'protected_data':'UNCHANGED','backup':'INDEPENDENT_DRIVE_RESTORE_UNVERIFIED'})
        clear_manual(work,role);return private_read(terminal)

def recover_under_lease(manifest,context,role,macro,timers,terminal):
    work=context['work'];lease(role,work);protected(manifest,macro)
    if (work/'switch-intent.json').exists():
        need(private_read(work/'switch-intent.json')=={'target':manifest['target_commit'],'site_target':manifest['site_target_commit']},'durable switch intent differs')
        D.run(['sudo','-n','systemctl','stop','ar-local-dashboard.service']);restore_pair(manifest,context,role)
        D.run(['sudo','-n','systemctl','start','ar-local-dashboard.service'])
        require_predecessor(PRODUCTION,manifest['rollback_contract'])
        smoke_root=work/('rollback-smoke-'+manual_record(work)['nonce']);smoke_root.mkdir(mode=0o700)
        D.smoke(PRODUCTION,operation=smoke_root,phase='rollback',commit=manifest['previous_commit'],files=manifest['maps']['producer_predecessor'])
    else:
        local_readback(PRODUCTION,manifest['previous_commit'],manifest['maps']['producer_predecessor'],lambda:lease(role,work))
        local_readback(SITE,manifest['site_previous_commit'],manifest['maps']['site_predecessor'],lambda:lease(role,work))
        if D.active('ar-local-dashboard.service')!='active':
            D.run(['sudo','-n','systemctl','start','ar-local-dashboard.service'])
            smoke_root=work/('rollback-smoke-'+manual_record(work)['nonce']);smoke_root.mkdir(mode=0o700)
            D.smoke(PRODUCTION,operation=smoke_root,phase='rollback',commit=manifest['previous_commit'],files=manifest['maps']['producer_predecessor'])
    protected(manifest,macro);restore_timers(timers)
    require_controls(DATA,manifest['publication_controls'],manifest['rollback_contract'])
    need(D.active('ar-local-dashboard.service')=='active' and D.active('ar-local-daily.timer')=='active','actual recovered dashboard/daily timer not active')
    private_write(terminal,{'result':'RECOVERED','target_commit':manifest['previous_commit'],'site_commit':manifest['site_previous_commit'],'protected_data':'UNCHANGED','backup':'INDEPENDENT_DRIVE_RESTORE_UNVERIFIED'})
    clear_manual(work,role);return private_read(terminal)

def native_terminal(unit):
    result=subprocess.run(['/usr/bin/systemctl','show',unit,'-p','LoadState','-p','ActiveState','-p','MainPID','-p','ControlGroup'],
                          capture_output=True,text=True,timeout=10,check=False)
    values=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
    group='/system.slice/'+unit
    need(values.get('LoadState') in ('loaded','not-found') and values.get('ActiveState') in ('inactive','failed')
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
    terminal=work/'result.json'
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
    need(matching,'actual manual release journal does not bind terminal result')
    need(result.get('result') in ('PASS','RECOVERED'),'actual local terminal not successful or restored')
    if result['result']=='PASS':
        invocation=work/'native-forward-success.json'
        expected={'schema':'ar-local-native-invocation-success-v1','unit':unit,'terminal_sha256':sha(terminal),'service_exit':0,'result':'PASS'}
        if record_forward and not invocation.exists():
            need(native_state.get('ActiveState')=='inactive','actual successful native unit did not finish inactive')
            private_write(invocation,{**expected,'native_state':native_state})
        need(invocation.exists(),'actual successful forward native invocation receipt missing; no PASS inferred')
        observed=private_read(invocation)
        need(all(observed.get(k)==v for k,v in expected.items()) and observed.get('native_state',{}).get('ActiveState')=='inactive'
             and observed.get('native_state',{}).get('MainPID')=='0','actual forward invocation receipt differs')
    return result


def dispatch(command,path):
    local_checkout_owner()
    os.umask(0o077)
    need(path is not None,'exact local plan required')
    if command!='upgrade-local':return activation_worker(path,recover=command=='recover-local')
    plan,_=bound_file(path,'ar-local-owner-local-upgrade-v1');commits(plan)
    source,site_source,operation=plan_paths(plan)
    need(D.clean_commit(source)==plan['target_commit'] and D.main_commit(source)==plan['target_commit'] and D.clean_commit(site_source)==plan['site_target_commit'] and site_main(site_source)==plan['site_target_commit'],'exact clean authoritative source required')
    existing=list(operation.glob('local-activation-*.json')) if operation.exists() else []
    need(len(existing)<=1,'ambiguous existing local manifests')
    if existing:
        manifest_path=existing[0];manifest,_=bound_file(manifest_path,'ar-local-owner-local-activation-v1')
        need(manifest['plan_sha256']==sha(path),'existing local activation belongs to different plan')
    else:
        need(D.clean_commit(PRODUCTION)==plan['previous_commit'] and D.clean_commit(SITE)==plan['site_previous_commit'],'actual deployed predecessor differs')
        canary,payload=selected_canary(plan,source,operation)
        # Fail before bundle preparation if required receipts are unavailable;
        # the ordinary action-time worker performs the full semantic checks once.
        ci=read(checked(plan['ci']));app=read(checked(plan['app']))
        need(ci.get('result')=='PASS' and ci.get('merge_commit')==plan['target_commit'] and app.get('result')=='PASS'
             and app.get('producer_commit')==plan['target_commit'] and app.get('candidate_core_sha256')==payload['files']['core']['sha256'],
             'actual exact producer/app evidence not yet available')
        maps={'producer_candidate':canary['source_files'],'producer_predecessor':D.source_files(PRODUCTION),'site_candidate':D.source_files(site_source),'site_predecessor':D.source_files(SITE)}
        need(maps['producer_candidate'].get('state/pi-dashboard-dom.html')==maps['producer_predecessor'].get('state/pi-dashboard-dom.html') and not any(n.startswith('state/') and n!='state/pi-dashboard-dom.html' for n in maps['producer_candidate']),'candidate changes actual ignored state boundary')
        recovery=recovery_refs(plan,source,site_source,operation,maps)
        from pi_cdr_quality_window import deadline
        extension=D.operation_guard(DATA,PRODUCTION,plan.get('window_authorization'),plan['target_commit'],operation,'quality-seal')
        created=datetime.now(timezone.utc);expires=min(created+timedelta(hours=6),deadline(created,extension));need(expires>created,'actual activation window expired')
        manifest={**plan,'schema':'ar-local-owner-local-activation-v1','plan_sha256':sha(path),'maps':maps,'code_recovery':recovery,
                  'protected_files':canary['protected_files'],'publication_controls':canary['publication_controls'],'rollback_contract':canary['rollback_contract'],
                  'canary':record(operation/'canary.json'),'interpreter':interpreter_binding(),'created_at':created.isoformat(),'expires_at':expires.isoformat()}
        body=(json.dumps(manifest,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode();digest=hashlib.sha256(body).hexdigest()
        manifest_path=operation/('local-activation-'+digest+'.json');private_write(manifest_path,manifest)
    work=operation/'transaction';terminal=work/'result.json'
    unit='ar-local-owner-local-'+sha(manifest_path)[:24]+'.service'
    if terminal.exists():
        accepted=terminal_admission(work,unit)
        if accepted is not None:return accepted
        # The exact prior unit is closed but its own durable manual lease
        # remains. Resume only the existing inverse/final release path.
    recovering=(work/'intent.json').exists()
    if recovering:native_terminal(unit)
    need(manifest.get('interpreter')==interpreter_binding(),'actual sealed interpreter differs');execpath=Path(manifest['interpreter']['path']);script=safe_path(source/'pi_cdr_quality_activate.py');manifest_path=safe_path(manifest_path)
    # No retained root foundation, no SSH changes, no nested queue lease.
    action='recover-local' if recovering else 'upgrade-local-worker'
    if not recovering:D.activation_admission(manifest)
    final=f'{execpath} -B {script} recover-local --plan {manifest_path}'
    cmd=['sudo','-n','/usr/bin/systemd-run','--wait','--pipe','--collect',f'--unit={unit}',
         '--property=User=pi',f'--property=WorkingDirectory={source}','--property=KillMode=control-group',
         '--property=RuntimeMaxSec=1800','--property=TimeoutStopSec=900','--property=CPUQuota=200%','--property=IOWeight=10']
    if not recovering:cmd.append(f'--property=ExecStopPost={final}')
    cmd += [str(execpath),'-B',str(script),action,'--plan',str(manifest_path)]
    D.run(['sudo','-n','-l','--',*cmd[2:]],timeout=10)
    failed=None
    try:D.run(cmd,timeout=2760,output=operation/('local-service-'+str(time.time_ns())+'.txt'))
    except RuntimeError as error:failed=error
    accepted=terminal_admission(work,unit,record_forward=failed is None and not recovering)
    if accepted is None:
        raise RuntimeError('actual local terminal/owned manual lease closure unproven; retain intent for recovery') from failed
    if failed is not None and accepted['result']=='PASS':
        raise RuntimeError('actual native service failed despite written forward terminal; retain evidence, no PASS inferred') from failed
    return accepted
