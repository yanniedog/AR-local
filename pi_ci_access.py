#!/usr/bin/python3 -I
"""Fixed CI login protocol and root-owned deployment admission.

Installed copies must be root-owned. No repository code is imported at runtime.
Root imports only the independently approved installed coordinator closure.
Candidate code executes only in an unprivileged, read-only namespace.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

CONTROL = "/usr/local/sbin/ar-local-ci-control"
WATCHDOG_CONTROL = "/usr/local/sbin/ar-local-watchdog-control"
ADAPTER = Path("/usr/local/lib/ar-local-ci/pi_ci_activate.py")
RUNTIME = Path('/etc/ar-local/ci-runtime.json')
LIBRARY = Path('/usr/local/lib/ar-local-ci')
PLANS = Path("/etc/ar-local/ci-plans")
STATE = Path("/var/lib/ar-local-ci")
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX40 = re.compile(r"[0-9a-f]{40}")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "HOME": "/nonexistent"}
UNITS = ("ar-local-dashboard.service", "ar-local-daily.service", "ar-local-daily.timer")
# Commissioning binds the immutable production source and retained queue closure.
RUNTIME_MODULES = ('pi_ci_release', 'pi_ci_resources', 'pi_ci_activate', 'pi_ci_snapshot')


def parse_command(command: str) -> dict:
    if command == "status":
        return {"action": "status"}
    match = re.fullmatch(r"activate ([0-9a-f]{64})", command)
    if match:
        return {"action": "activate", "plan": match[1]}
    match = re.fullmatch(r"check ([0-9a-f]{64})", command)
    if match:
        return {"action": "check", "plan": match[1]}
    raise ValueError("only status, check <approved-plan-sha256> or activate <approved-plan-sha256> is permitted")


def request_from_json(body: str) -> dict:
    value = json.loads(body)
    if value == {"action": "status"}:
        return value
    if (isinstance(value, dict) and set(value) == {"action", "plan"}
            and value["action"] in {'activate', 'check'} and isinstance(value["plan"], str)
            and HEX64.fullmatch(value["plan"])):
        return value
    raise ValueError("invalid CI request")


def require_root_path(path: Path, *, directory: bool = False) -> None:
    """Reject writable/symlink ancestors, files and unexpected hard links."""
    if not path.is_absolute() or path != Path(os.path.normpath(path)):
        raise ValueError("trusted path must be canonical and absolute")
    for entry in (*reversed(path.parents), path):
        info = entry.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            raise ValueError("trusted path is not exclusively root controlled")
        last = entry == path
        if not last or directory:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("trusted ancestor is not a directory")
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("trusted file must be a regular file with one link")


def trusted_bytes(path: Path, *, limit: int = 1024 * 1024) -> bytes:
    require_root_path(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_nlink != 1 or info.st_size > limit):
            raise ValueError("invalid trusted file")
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise ValueError("trusted file too large")
    return body


def require_digest(body: bytes, digest: str) -> None:
    if not isinstance(digest, str) or not HEX64.fullmatch(digest):
        raise ValueError("invalid SHA-256")
    if hashlib.sha256(body).hexdigest() != digest:
        raise ValueError("approved file digest differs")


def validate_recovery(body: bytes) -> dict:
    """An operator approval binding real retained evidence, never a Drive probe."""
    value = json.loads(body)
    if (not isinstance(value, dict) or type(value.get("schema_version")) is not int
            or value["schema_version"] != 1 or value.get("result") != "PASS"):
        raise ValueError("offsite recovery approval is unavailable")
    required = {"raw_archive", "system_image", "restore_proof", "boot_structure_proof"}
    evidence = value.get("evidence")
    if not isinstance(evidence, dict) or set(evidence) != required:
        raise ValueError("complete offsite recovery evidence is required")
    for reference in evidence.values():
        if not isinstance(reference, dict) or set(reference) != {"path", "sha256"}:
            raise ValueError("invalid recovery evidence reference")
        # The activation unit runs with ProtectHome=yes; evidence there would be
        # unreadable at activation. Refuse it at installation and at check.
        if not isinstance(reference["path"], str) or any(
                reference["path"] == root or reference["path"].startswith(root + "/")
                for root in ("/home", "/root", "/run/user")):
            raise ValueError("recovery evidence must be outside /home, /root and /run/user")
        body = trusted_bytes(Path(reference["path"]))
        require_digest(body, reference["sha256"])
    return value


def validate_plan(plan_id: str, *, now: datetime | None = None) -> dict:
    if not HEX64.fullmatch(plan_id):
        raise ValueError("invalid plan identity")
    body = trusted_bytes(PLANS / (plan_id + ".json"))
    require_digest(body, plan_id)
    plan = json.loads(body)
    required = {"schema_version", "scope", "target_commit", "previous_commit", "expires_at",
                "sealed_manifest_sha256", "recovery_approval_sha256", "adapter_sha256"}
    if (not isinstance(plan, dict) or set(plan) != required or type(plan["schema_version"]) is not int
            or plan["schema_version"] != 1
            or plan["scope"] != "activate-sealed-d027"
            or not isinstance(plan["target_commit"], str) or not HEX40.fullmatch(plan["target_commit"])
            or not isinstance(plan["previous_commit"], str) or not HEX40.fullmatch(plan["previous_commit"])):
        raise ValueError("invalid root-approved deployment plan")
    expiry = datetime.fromisoformat(plan["expires_at"])
    if expiry.utcoffset() is None:
        raise ValueError("plan expiry must include a timezone")
    remaining = (expiry - (now or datetime.now(timezone.utc))).total_seconds()
    if not 1800 <= remaining <= 21600:
        raise ValueError("plan requires 30 minutes to 6 hours of remaining validity")
    for key, suffix in (("sealed_manifest_sha256", ".activation.json"),
                        ("recovery_approval_sha256", ".recovery.json")):
        require_digest(trusted_bytes(PLANS / (plan_id + suffix)), plan[key])
    validate_recovery(trusted_bytes(PLANS / (plan_id + ".recovery.json")))
    require_digest(trusted_bytes(ADAPTER), plan["adapter_sha256"])
    return plan


def run(argv: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, env=ENV, cwd="/", timeout=timeout,
                          shell=False, close_fds=True)


def status() -> dict:
    if RUNTIME.exists() or RUNTIME.is_symlink():
        return load_runtime()['pi_ci_snapshot'].snapshot()
    result = {}
    for unit in UNITS:
        response = run(["/usr/bin/systemctl", "show", unit,
                        "--property=LoadState,ActiveState,SubState,Result,MainPID", "--no-pager"])
        if response.returncode:
            raise RuntimeError("service status unavailable")
        result[unit] = dict(line.split("=", 1) for line in response.stdout.splitlines() if "=" in line)
    return {"result": "OBSERVED", "units": result, "deployment_acceptance": "NOT_ASSESSED"}


def load_runtime():
    """Import only the complete root-owned, independently approved installed closure."""
    profile = json.loads(trusted_bytes(RUNTIME))
    expected = {name + '.py' for name in (*RUNTIME_MODULES, 'pi_ci_worker','genuine_source_binding','genuine_app','pi_cdr_quality_activate_checks')}
    if (profile.get('schema') != 'ar-local-ci-runtime-v1' or set(profile.get('modules', {})) != expected
            or profile.get('queue_contract') != 'ci-retained-v1' or not profile.get('queue_files')):
        raise ValueError('complete commissioned immutable activation profile is unavailable')
    bodies = {}
    for name, digest in profile['modules'].items():
        bodies[name] = trusted_bytes(LIBRARY / name)
        require_digest(bodies[name], digest)
    queue = Path('/usr/local/lib/shared-pi-queue')
    required_queue = {'pi_shared_queue.py', 'pi_shared_queue_policy.py', 'pi_shared_queue_store.py',
                      'pi_shared_queue_native.py', 'pi_shared_queue_post_hooks.py', 'pi_shared_queue_stop_hook.py'}
    if not required_queue <= set(profile['queue_files']):
        raise ValueError('complete retained queue source closure is required')
    for name, digest in profile['queue_files'].items():
        if not re.fullmatch(r'pi_shared_queue(?:_[a-z_]+)?\.py', name):
            raise ValueError('unsupported installed queue source name')
        require_digest(trusted_bytes(queue / name), digest)
    result = {}
    for name in RUNTIME_MODULES:
        spec = importlib.util.spec_from_file_location(name, LIBRARY / (name + '.py'))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        # Execute exactly the verified bytes, never reopen an import via cwd/PATH.
        exec(compile(bodies[name + '.py'], str(LIBRARY / (name + '.py')), 'exec'), module.__dict__)
        result[name] = module
    return result


def check_plan(plan_id):
    module = load_runtime()['pi_ci_activate']
    context = module.plan_context(plan_id)
    module.require_code_only_profile(context)
    result=dict(result='APPROVED_PLAN', plan=plan_id,target_commit=context['plan']['target_commit'],manager_watchdogs=module.require_manager_watchdogs_off(),mutated=False)
    if context['plan']['scope']=='activate-immutable-d027g':result.update(qualification_sha256=context['plan']['qualification_sha256'],site_target_commit=context['plan']['site_target_commit'])
    else:result.update(canary_manifest_sha256=context['plan']['canary_manifest_sha256'],canary_release_tag=context['plan']['canary_release_tag'])
    return result


def activation_argv(plan_id: str) -> list[str]:
    # No executable, path, environment, service name or systemd property comes
    # from SSH input or from the plan. The root-approved adapter receives one ID.
    if not HEX64.fullmatch(plan_id):
        raise ValueError("invalid plan identity")
    return ["/usr/bin/systemd-run", "--wait", "--pipe", "--collect",
            "--unit=ar-local-ci-activate-" + plan_id,
            "--property=User=pi", "--property=Group=pi", "--property=NoNewPrivileges=no",
            '--property=Type=notify', '--property=NotifyAccess=main', '--property=CPUQuota=200%',
            '--property=TimeoutStartSec=960', '--property=TimeoutStopSec=900', '--property=SendSIGKILL=yes',
            "--property=ProtectSystem=strict", "--property=ProtectHome=yes",
            "--property=PrivateTmp=yes", "--property=PrivateDevices=yes",
            "--property=ProtectKernelTunables=yes", "--property=ProtectKernelModules=yes",
            "--property=ProtectControlGroups=yes",
            # The root worker runs bwrap, and sudo needs its identity-switch
            # capabilities: namespaces and the bounding set stay available.
            "--property=RestrictNamespaces=no",
            "--property=KillMode=control-group", "--property=RuntimeMaxSec=1800", '--property=LimitAS=2G',
            '--property=MemoryHigh=768M', '--property=MemoryMax=1G', '--property=MemorySwapMax=0',
            "--property=ReadWritePaths=/srv/ar-local /var/lib/ar-local-ci /var/lib/shared-pi-queue",
            '--property=ExecStopPost=+/usr/bin/python3 -I /usr/local/sbin/ar-local-ci-control --finalize ' + plan_id,
            "--property=WorkingDirectory=/", "--setenv=HOME=/nonexistent",
            "--setenv=PATH=/usr/sbin:/usr/bin:/sbin:/bin", "--",
            '/usr/bin/python3', '/usr/local/lib/shared-pi-queue/pi_shared_queue.py', 'run',
            '--project', 'ar-local', '--resource', 'ar-local', '--resource', 'host', '--mode', 'exclusive',
            '--cpu-slots', '2', '--wait-timeout', '900', '--max-runtime', '1800', '--',
            '/usr/bin/sudo', '-n', '--', '/usr/bin/python3', '-I', CONTROL, '--worker', plan_id]


def activate(plan_id: str, *, module=None, context=None) -> dict:
    # Internal owner entry can pass the exact already validated installed module
    # and context; untrusted request grammar still only permits a fixed plan ID.
    if (module is None) != (context is None):
        raise ValueError('incomplete internal activation context')
    if module is None:
        module = load_runtime()['pi_ci_activate']
        context = module.plan_context(plan_id)
    if context['id'] != plan_id:
        raise ValueError('activation context differs from fixed plan ID')
    module.require_code_only_profile(context)
    plan = context['plan']
    module.require_manager_watchdogs_off()
    require_root_path(STATE, directory=True)
    claim = STATE / (plan_id + ".claimed.json")
    descriptor = os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump({"plan": plan_id, "target_commit": plan["target_commit"],
                   "claimed_at": datetime.now(timezone.utc).isoformat()}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    argv = activation_argv(plan_id)
    start = argv[argv.index('--') + 1:]
    authority = {'schema': 'ar-local-ci-authority-v1', 'plan': plan_id,
        'unit': 'ar-local-ci-activate-' + plan_id + '.service', 'expires_at': plan['expires_at'],
        'target_commit': plan['target_commit'], 'scope': plan['scope'],
        'runtime_profile_sha256': plan['runtime_profile_sha256'], 'adapter_sha256': plan['adapter_sha256'],
        'control_sha256': hashlib.sha256(trusted_bytes(Path(CONTROL))).hexdigest(),
        'queue_argv_sha256': hashlib.sha256(json.dumps(start, separators=(',', ':')).encode()).hexdigest()}
    path = STATE / 'authority' / (plan_id + '.json')
    require_root_path(path.parent, directory=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    with os.fdopen(fd, 'w') as stream:
        json.dump(authority, stream, sort_keys=True); stream.flush(); os.fchmod(stream.fileno(), 0o444); os.fsync(stream.fileno())
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    directory = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    # A timeout/error consumes this plan. Never replay an ambiguous transaction.
    response = run(argv, timeout=3700)
    if response.returncode:
        raise RuntimeError("activation worker failed; plan consumed; operator must inspect retained receipts")
    # Worker exit 0 is not adequate proof of deployed code/data/public acceptance.
    return {"result": "WORKER_COMPLETED", "plan": plan_id, "acceptance": "REQUIRES_OPERATOR_VERIFICATION"}


def login_main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "-c":
        raise ValueError("interactive shells, file transfer and forwarding are unavailable")
    request = parse_command(argv[1])
    response = subprocess.run(["/usr/bin/sudo", "-n", "--", CONTROL],
                              input=json.dumps(request), env=ENV, cwd="/", text=True,
                              timeout=3800, shell=False, close_fds=True)
    return response.returncode


def prepare_genuine_intent(intent_id: str) -> tuple:
    """Construct one protected plan from the exact already-authorised intent.

    No candidate code import, arbitrary command, plan values from stdin, or
    additional human approval. The root-protected intent binds actual evidence
    and the existing immutable release inputs. Any failure leaves custody.
    """
    if os.geteuid()!=0 or os.environ.get('SUDO_USER')!='pi' or not HEX64.fullmatch(intent_id):raise ValueError('fixed ordinary owner genuine intent required')
    body=trusted_bytes(PLANS/(intent_id+'.genuine-intent.json'));require_digest(body,intent_id);intent=json.loads(body)
    fields={'schema','target_commit','previous_commit','site_target_commit','site_previous_commit','expires_at','files'}
    local=intent.get('schema')=='ar-local-ci-local-intent-v1'
    names={'recovery','release','previous','site-release','site-previous'}
    if local:fields.add('evidence')
    else:names|={'activation','qualification'}
    if (set(intent)!=fields or intent['schema'] not in ('ar-local-ci-genuine-intent-v1','ar-local-ci-local-intent-v1')
            or set(intent['files'])!=names or any(not HEX40.fullmatch(str(intent[k])) for k in ('target_commit','previous_commit','site_target_commit','site_previous_commit'))):
        raise ValueError('invalid fixed root-approved genuine intent')
    files={};digests={}
    for name in names:
        ref=intent['files'][name]
        if set(ref)!={'path','sha256'}:raise ValueError('fixed genuine intent reference malformed')
        files[name]=trusted_bytes(Path(ref['path']),limit=64*1024*1024);require_digest(files[name],ref['sha256']);digests[name]=ref['sha256']
    module=load_runtime()['pi_ci_activate']
    if local:
        # The owner need not manually create/seal another activation manifest.
        # Derive it once from actual exact root-approved genuine receipts.
        refs=intent['evidence']
        required={'source_binding','resources','producer_review','app_acceptance','arm_rehearsal','local_recovery'}
        if not isinstance(refs,dict) or set(refs)!=required or refs['local_recovery']!=intent['files']['recovery']:
            raise ValueError('explicit local genuine evidence inventory differs')
        for ref in refs.values():
            if set(ref)!={'path','sha256'}:raise ValueError('invalid exact local evidence reference')
            require_digest(trusted_bytes(Path(ref['path']),limit=64*1024*1024),ref['sha256'])
        binding=json.loads(trusted_bytes(Path(refs['source_binding']['path']),limit=64*1024*1024))
        if (binding.get('schema')!='ar-local-genuine-source-binding-v1'
                or binding.get('target_commit')!=intent['target_commit'] or binding.get('previous_commit')!=intent['previous_commit']
                or not binding.get('generation_id')):
            raise ValueError('actual local selected source identity differs')
        site=json.loads(files['site-release'])
        if site.get('commit')!=intent['site_target_commit'] or not isinstance(site.get('files'),dict):
            raise ValueError('exact local website release descriptor differs')
        metadata={k:intent[k] for k in ('target_commit','previous_commit','site_target_commit','site_previous_commit')}
        now=datetime.now(timezone.utc)
        expiry=datetime.fromisoformat(intent['expires_at'])
        if expiry.tzinfo is None or not 0<(expiry-now).total_seconds()<=21600:
            raise ValueError('invalid local intent lifetime')
        sealed={'schema':'ar-local-quality-genuine-activation-v1','authority':'D-027G','qualification_profile':'local-only-v1',
                **metadata,'created_at':now.isoformat(),'expires_at':expiry.isoformat(),
                'source_generation_id':binding['generation_id'],'verifier_interpreter':binding['python'],
                'site_source_files':{name:row['sha256'] for name,row in site['files'].items() if not name.startswith('.git/')},
                **{k:binding[k] for k in ('source_root','production_root','data_root','operation_root','source_files','protected_files','publication_controls','rollback_contract')},
                'evidence':refs,'backup':{'status':'UNVERIFIED','reason':'independent Drive/data restoration not inferred from exact code rollback'}}
        qualification={'schema':'ar-local-d027g-local-root-qualification-v1',**metadata,'evidence':refs}
        for name,value in (('activation',sealed),('qualification',qualification)):
            files[name]=(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
            digests[name]=hashlib.sha256(files[name]).hexdigest()
    else:
        sealed=json.loads(files['activation']);qualification=json.loads(files['qualification'])
    profile=trusted_bytes(RUNTIME);adapter=trusted_bytes(ADAPTER)
    plan={'schema_version':3,'scope':'activate-immutable-d027g','intent_sha256':intent_id,**{k:intent[k] for k in ('target_commit','previous_commit','site_target_commit','site_previous_commit','expires_at')},'sealed_manifest_sha256':digests['activation'],'recovery_approval_sha256':digests['recovery'],'qualification_sha256':digests['qualification'],'release_manifest_sha256':digests['release'],'predecessor_manifest_sha256':digests['previous'],'site_release_manifest_sha256':digests['site-release'],'site_predecessor_manifest_sha256':digests['site-previous'],'runtime_profile_sha256':hashlib.sha256(profile).hexdigest(),'adapter_sha256':hashlib.sha256(adapter).hexdigest()}
    if module.qualification_profile(sealed,qualification)=='local-only-v1':
        module.validate_local_recovery_approval(plan,sealed,qualification,json.loads(files['recovery']))
    else:validate_recovery(files['recovery'])
    module.validate_genuine_qualification(plan,sealed,qualification)
    if sealed.get('authority')!='D-027G' or sealed.get('schema')!='ar-local-quality-genuine-activation-v1':raise ValueError('not a distinct genuine seal')
    module.check_profile(json.loads(profile))
    module.require_code_only_profile({'profile':json.loads(profile)})
    # One root-owned machine-generated plan, immutable files and digest.
    plan_body=(json.dumps(plan,sort_keys=True,separators=(',',':'))+'\n').encode();plan_id=hashlib.sha256(plan_body).hexdigest()
    suffix={'activation':'.activation.json','recovery':'.recovery.json','qualification':'.qualification.json','release':'.release.json','previous':'.previous.json','site-release':'.site-release.json','site-previous':'.site-previous.json'}
    require_root_path(PLANS,directory=True)
    def create(path,data):
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o400)
        with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())
    for name in sorted(files):create(PLANS/(plan_id+suffix[name]),files[name])
    create(PLANS/(plan_id+'.json'),plan_body)
    context=module.plan_context(plan_id)
    # Fixed owner stage root derived from the sealed existing operation. Root
    # stage_input reads exact descriptor bytes without executing candidate code.
    input_root=Path(sealed['operation_root'])/'release-input'
    if input_root.resolve()!=input_root or not input_root.is_dir() or any(x.is_symlink() for x in (input_root,*input_root.parents)):raise ValueError('fixed release input missing')
    root_parent=context['stage'].parent;require_root_path(root_parent.parent,directory=True);root_parent.mkdir(mode=0o700)
    import time
    deadline=time.monotonic()+1200
    def guard():
        if time.monotonic()>=deadline:raise RuntimeError('bounded genuine root staging deadline reached')
    release=load_runtime()['pi_ci_release']
    release.stage_input(input_root/'producer',context['stage'],context['release'],guard)
    site=context['site']
    if plan['site_previous_commit']!=plan['site_target_commit']:release.stage_input(input_root/'website',site['stage'],site['release'],guard,project='website')
    return module,context


def owner_activate(plan_id: str, *, prepared=None) -> dict:
    """Fixed local owner entry; existing protected root plan is still sole authority.

    This cannot admit an old D-027 plan or self-certify a rehearsal result.
    Until the genuine plan validator and coordinated site transaction are
    commissioned, plan_context deliberately refuses the new scope.
    """
    if os.geteuid() != 0 or os.environ.get('SUDO_USER') != 'pi' or not HEX64.fullmatch(plan_id):
        raise ValueError('ordinary Pi owner fixed genuine plan entry required')
    if prepared is None:
        module=load_runtime()['pi_ci_activate'];context=module.plan_context(plan_id)
    else:
        module,context=prepared
        if context['id']!=plan_id:raise ValueError('genuine prepared plan identity differs')
    if context['plan'].get('scope') != 'activate-immutable-d027g' or context['sealed'].get('authority') != 'D-027G':
        raise ValueError('distinct root-approved genuine plan required; no legacy activation')
    # Existing activate() consumes the fixed claim and runs the existing retained
    # queue, trusted root transaction and independent stop-post finalizer.
    result = activate(plan_id, module=module, context=context)
    if result.get('result') != 'WORKER_COMPLETED' or result.get('plan') != plan_id:
        raise ValueError('root completion unavailable; do not retry consumed plan')
    snapshot = status()
    if (snapshot.get('result') != 'OBSERVED' or snapshot.get('last_plan') != plan_id
            or snapshot.get('acceptance') != 'POST_SWITCH_D027G_VERIFIED'
            or snapshot.get('commit') != context['plan']['target_commit']
            or snapshot.get('site_commit') != context['plan']['site_target_commit']
            or snapshot.get('qualification_profile') != context['sealed'].get('qualification_profile','full-public-v1')
            or (context['sealed'].get('qualification_profile')=='local-only-v1' and snapshot.get('local_tracked_source_verified') is not True)):
        raise ValueError('genuine producer/website terminal proof unavailable; never retry')
    return dict(snapshot,intent_sha256=context['plan']['intent_sha256'])


def control_main() -> int:
    if os.geteuid()==0 and len(sys.argv)==3 and sys.argv[1]=='--owner-activate-intent':
        prepared=prepare_genuine_intent(sys.argv[2]);print(json.dumps(owner_activate(prepared[1]['id'],prepared=prepared),sort_keys=True),flush=True);return 0
    if (os.geteuid() == 0 and len(sys.argv) == 4 and sys.argv[1] == '--stage'
            and HEX64.fullmatch(sys.argv[2])):
        modules = load_runtime()
        context = modules['pi_ci_activate'].plan_context(sys.argv[2])
        parent = context['stage'].parent
        require_root_path(parent.parent, directory=True)
        parent.mkdir(mode=0o700)
        import time
        deadline = time.monotonic() + 1200
        def guard():
            if time.monotonic() >= deadline:
                raise RuntimeError('bounded root staging deadline reached')
        modules['pi_ci_release'].stage_input(Path(sys.argv[3]), context['stage'], context['release'], guard)
        print(json.dumps({'result': 'STAGED', 'plan': sys.argv[2]}), flush=True)
        return 0
    if os.geteuid() == 0 and len(sys.argv) == 3 and sys.argv[1] in {'--worker', '--finalize'} and HEX64.fullmatch(sys.argv[2]):
        module = load_runtime()['pi_ci_activate']
        result = module.main([sys.argv[2]]) if sys.argv[1] == '--worker' else module.finalize(sys.argv[2])
        return result
    if os.geteuid() != 0 or len(sys.argv) != 1 or os.environ.get("SUDO_USER") != "ar-local-ci":
        raise ValueError("control requires the dedicated CI sudo entry without arguments")
    body = sys.stdin.buffer.read(4097)
    if len(body) > 4096:
        raise ValueError("request too large")
    request = request_from_json(body.decode("utf-8"))
    result = (status() if request['action'] == 'status' else check_plan(request['plan'])
              if request['action'] == 'check' else activate(request['plan']))
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0


def watchdog_login(argv: list[str]) -> int:
    """A separate login shell. Never parse requests using deployment grammar."""
    if argv != ["-c", "status"]:
        raise ValueError("watchdog accepts only status")
    result = subprocess.run(["/usr/bin/sudo", "-n", "--", WATCHDOG_CONTROL],
                            stdin=subprocess.DEVNULL, env=ENV, cwd="/", text=True,
                            timeout=120, shell=False, close_fds=True)
    return result.returncode


def watchdog_control() -> int:
    """No arguments, request body, plan selection or deployment dispatch."""
    if os.geteuid() != 0 or len(sys.argv) != 1 or os.environ.get("SUDO_USER") != "ar-local-watchdog":
        raise ValueError("status requires the dedicated watchdog sudo entry")
    print(json.dumps(status(), sort_keys=True), flush=True)
    return 0


def main() -> int:
    try:
        entry = Path(sys.argv[0]).name
        if entry == "ar-local-watchdog-login":
            return watchdog_login(sys.argv[1:])
        if entry == "ar-local-watchdog-control":
            return watchdog_control()
        return control_main() if entry == "ar-local-ci-control" else login_main(sys.argv[1:])
    except (ValueError, RuntimeError, OSError, TypeError, KeyError, subprocess.SubprocessError) as error:
        print(json.dumps({"result": "BLOCKED", "reason": str(error)}), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
