"""Fixed root CI transaction coordinator. No candidate code is imported as root.

Only a protected plan ID selects staged bytes and fixed existing service actions.
The installed queue handoff keeps the native lease until the root terminal proof
and empty-cgroup checks succeed. Failed/ambiguous work is never replayed.
"""
from __future__ import annotations

import argparse
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import time

import pi_ci_release as release

LIB = Path('/usr/local/lib/ar-local-ci')
PLANS = Path('/etc/ar-local/ci-plans')
STATE = Path('/var/lib/ar-local-ci')
RUNTIME = Path('/etc/ar-local/ci-runtime.json')
PRODUCTION = Path('/srv/ar-local/AR-local')
SITE = Path('/srv/ar-local/australianrates')
DATA = Path('/srv/ar-local/data')
QUEUE = Path('/usr/local/lib/shared-pi-queue')
ARCHIVE_PIN = Path('/etc/systemd/system/ar-local-daily.service.d/zzz-archive-readback-20261024.conf')
TIMERS = ('ar-local-daily-watchdog.timer', 'ar-local-runtime-health.timer',
          'ar-local-deploy-watchdog.timer', 'ar-local-capacity-monitor.timer')
IDLE = ('ar-local-daily.service', 'ar-local-ingest-now.service', 'ar-local-daily-watchdog.service',
        'ar-local-runtime-health.service', 'ar-local-deploy-watchdog.service', 'ar-local-capacity-monitor.service')
PROFILE_UNITS = ('ar-local-dashboard.service', *IDLE, *TIMERS, 'ar-local-daily.timer')
NATIVE_PROPERTIES = ('ExecStartEx', 'ExecConditionEx', 'ExecStartPreEx', 'ExecStartPostEx', 'ExecStopEx', 'ExecStopPostEx')
HUMAN_EXEC_PROPERTIES = {'ExecStart', 'ExecCondition', 'ExecStartPre', 'ExecStartPost', 'ExecStop', 'ExecStopPost'}
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'HOME': '/nonexistent',
       'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_OPTIONAL_LOCKS': '0',
       'PYTHONDONTWRITEBYTECODE': '1'}


def command(argv, *, timeout=30):
    return subprocess.run(list(map(str, argv)), env=ENV, cwd='/', stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, check=True, timeout=timeout, shell=False, close_fds=True)


def require_code_only_profile(context):
    """The narrow predecessor pin needs its own reviewed unit cutover first."""
    commands = context['profile'].get('unit_native', {}).get('ar-local-daily.service', {}).get('ExecStartEx', {})
    if (ARCHIVE_PIN.exists() or ARCHIVE_PIN.is_symlink()
            or 'pi_payload_archive_launcher.py' in json.dumps(commands)):
        raise ValueError('pinned archive launcher requires the owner-reviewed atomic retire/exchange/reload cutover; code-only CI activation refused')


def properties(unit, fields):
    subject = [unit] if unit is not None else []
    body = command(['/usr/bin/systemctl', 'show', *subject, '--no-pager', '--property=' + ','.join(fields)], timeout=8).stdout
    value = release.unique(line.split('=', 1) for line in body.splitlines() if '=' in line)
    if set(value) != set(fields):
        raise ValueError('incomplete native service properties')
    return value


MANAGER_WATCHDOGS_OFF = {'RuntimeWatchdogUSec': '0', 'RebootWatchdogUSec': '0'}


def require_manager_watchdogs_off():
    values = properties(None, MANAGER_WATCHDOGS_OFF)
    if values != MANAGER_WATCHDOGS_OFF:
        raise ValueError('systemd manager watchdogs must both be off')
    return values


HIDDEN_FROM_ACTIVATION = tuple(Path(p) for p in ('/home', '/root', '/run/user'))


def hidden_from_activation(path):
    """True when ProtectHome=yes makes ``path`` (or its resolved target) invisible."""
    candidates = {Path(os.path.abspath(path)), Path(path).resolve()}
    return any(root == c or root in c.parents for root in HIDDEN_FROM_ACTIVATION for c in candidates)


def worker_evidence_access(path):
    """Exact root-owned evidence must remain visible to ordinary pi in bwrap."""
    import pwd
    path=release.protected(path)
    hidden=tuple(Path(p) for p in ('/run','/tmp','/home','/root','/etc/ar-local','/var/lib/ar-local-drive-backup/credentials'))
    if any(root==path or root in path.parents for root in hidden):
        raise ValueError('genuine evidence lies under a hidden verifier mount')
    gid=pwd.getpwnam('pi').pw_gid
    for entry in (*reversed(path.parents),path):
        info=entry.lstat()
        bit=(0o040 if entry==path else 0o010) if info.st_gid==gid else (0o004 if entry==path else 0o001)
        # POSIX selects the matching primary group class, otherwise other.
        # No chmod, chown, or privileged read on pi's behalf.
        if not info.st_mode & bit:
            raise ValueError('genuine evidence is not readable/traversable by the ordinary verifier')


def plan_context(plan_id, *, now=None, allow_expired=False):
    if not release.HEX.fullmatch(plan_id):
        raise ValueError('invalid plan ID')
    plan = release.read(PLANS / (plan_id + '.json'), plan_id)
    fields = {'schema_version', 'scope', 'target_commit', 'previous_commit', 'expires_at',
              'sealed_manifest_sha256', 'recovery_approval_sha256', 'adapter_sha256',
              'runtime_profile_sha256', 'release_manifest_sha256', 'predecessor_manifest_sha256',
              'canary_manifest_sha256', 'canary_release_tag'}
    genuine=plan.get('scope')=='activate-immutable-d027g'
    if genuine:
        fields=(fields-{'canary_manifest_sha256','canary_release_tag'})|{'qualification_sha256','intent_sha256','site_target_commit','site_previous_commit','site_release_manifest_sha256','site_predecessor_manifest_sha256'}
    if (set(plan) != fields or type(plan['schema_version']) is not int or plan['schema_version'] != (3 if genuine else 2)
            or plan['scope'] not in ('activate-immutable-d027','activate-immutable-d027g')
            or any(not release.COMMIT.fullmatch(str(plan[k])) for k in ('target_commit', 'previous_commit'))
            or (genuine and (not release.HEX.fullmatch(str(plan['intent_sha256'])) or any(not release.COMMIT.fullmatch(str(plan[k])) for k in ('site_target_commit','site_previous_commit'))))
            or (not genuine and not re.fullmatch('[A-Za-z0-9._-]+', str(plan['canary_release_tag'])))):
        raise ValueError('invalid immutable deployment approval')
    expiry = datetime.fromisoformat(plan['expires_at'])
    current = now or datetime.now(timezone.utc)
    if expiry.utcoffset() is None or not allow_expired and not 0 < (expiry - current).total_seconds() <= 21600:
        raise ValueError('deployment approval expired or exceeds six hours')
    sealed = release.read(PLANS / (plan_id + '.activation.json'), plan['sealed_manifest_sha256'])
    if (sealed.get('authority') != ('D-027G' if genuine else 'D-027') or (genuine and sealed.get('schema')!='ar-local-quality-genuine-activation-v1') or sealed.get('target_commit') != plan['target_commit']
            or sealed.get('previous_commit') != plan['previous_commit']
            or sealed.get('production_root') != str(PRODUCTION) or sealed.get('data_root') != str(DATA)
            or datetime.fromisoformat(sealed['expires_at']) < expiry):
        raise ValueError('sealed D-027 intent differs from root approval')
    profile = release.read(RUNTIME, plan['runtime_profile_sha256'])
    if profile.get('schema') != 'ar-local-ci-runtime-v1' or set(profile.get('unit_properties', {})) != set(PROFILE_UNITS):
        raise ValueError('complete fixed runtime profile is required')
    approval = release.read(PLANS / (plan_id + '.recovery.json'), plan['recovery_approval_sha256'])
    qualification=release.read(PLANS/(plan_id+'.qualification.json'),plan['qualification_sha256']) if genuine else None
    local=bool(genuine and qualification_profile(sealed,qualification)=='local-only-v1')
    if local:
        validate_local_recovery_approval(plan,sealed,qualification,approval)
    else:
        expected_evidence = {'raw_archive', 'system_image', 'restore_proof', 'boot_structure_proof'}
        if (type(approval.get('schema_version')) is not int or approval['schema_version'] != 1
                or approval.get('result') != 'PASS' or set(approval.get('evidence', {})) != expected_evidence):
            raise ValueError('accepted offsite recovery approval is required')
        for evidence in approval['evidence'].values():
            if hidden_from_activation(Path(evidence['path'])):
                raise ValueError('recovery evidence must be outside /home, /root and /run/user')
            release.read(Path(evidence['path']), evidence['sha256'])
    if genuine:
        validate_genuine_qualification(plan,sealed,qualification)
    else:
        canary = release.read(PLANS / (plan_id + '.canary-acceptance.json'), plan['canary_manifest_sha256'])
        gates = {'preservation_restore', 'historical_integrity', 'shadow_ingest', 'producer_contracts',
                 'stable_app_compatibility', 'candidate_emulator_matrix', 'candidate_device_matrix', 'public_candidate_bytes'}
        if (canary.get('target_commit') != plan['target_commit'] or canary.get('status') != 'passed'
                or canary.get('repository') != 'yanniedog/AR-local' or type(canary.get('schema_version')) is not int
                or canary['schema_version'] != 1
                or set(canary.get('acceptance_gates', {})) != gates
                or any(result is not True for result in canary['acceptance_gates'].values())):
            raise ValueError('root-approved public canary identity differs')
    descriptor = release.read(PLANS / (plan_id + '.release.json'), plan['release_manifest_sha256'])
    release.descriptor(descriptor, plan['target_commit'], sealed['source_files'])
    previous = release.read(PLANS / (plan_id + '.previous.json'), plan['predecessor_manifest_sha256'])
    if (set(previous) != {'schema', 'commit', 'source_files'} or previous['schema'] != 'ar-local-ci-predecessor-v1'
            or previous['commit'] != plan['previous_commit'] or not previous['source_files']):
        raise ValueError('root-approved predecessor source inventory required')
    if release.sha(release.protected(LIB / 'pi_ci_activate.py')) != plan['adapter_sha256']:
        raise ValueError('root coordinator differs from approved source')
    # Resolve the verifier interpreter before any plan state is consumed.
    approved_interpreter(sealed)
    result=dict(id=plan_id, plan=plan, sealed=sealed, profile=profile, release=descriptor, previous=previous,
                stage=STATE / 'staging' / plan_id / 'tree', work=STATE / 'transactions' / plan_id,
                exchanged=STATE / 'releases' / plan_id)
    if genuine:
        site_release=release.read(PLANS/(plan_id+'.site-release.json'),plan['site_release_manifest_sha256'])
        release.descriptor(site_release,plan['site_target_commit'],sealed['site_source_files'],project='website')
        site_previous=release.read(PLANS/(plan_id+'.site-previous.json'),plan['site_predecessor_manifest_sha256'])
        if set(site_previous)!={'schema','commit','source_files'} or site_previous['schema']!='ar-local-ci-predecessor-v1' or site_previous['commit']!=plan['site_previous_commit'] or not site_previous['source_files']:
            raise ValueError('root-approved website predecessor source inventory required')
        result['site']={'stage':STATE/'staging'/plan_id/'site-tree','exchanged':STATE/'releases'/(plan_id+'-website'),'release':site_release,'previous':site_previous}
        fixed_site(result)
    return result


def qualification_profile(sealed,qualification):
    """Owner-authorized local-only D027G is disjoint from full-public D027G."""
    schema=qualification.get('schema')
    if schema=='ar-local-d027g-local-root-qualification-v1':
        if sealed.get('qualification_profile')!='local-only-v1':
            raise ValueError('explicit local-only root qualification is required')
        return 'local-only-v1'
    if schema=='ar-local-d027g-root-qualification-v1' and sealed.get('qualification_profile','full-public-v1')=='full-public-v1':
        return 'full-public-v1'
    raise ValueError('unrecognized or mixed genuine qualification profile')


def validate_local_recovery_approval(plan,sealed,qualification,approval):
    """Root binds actual local recovery evidence; semantic restore uses ordinary worker."""
    if qualification_profile(sealed,qualification)!='local-only-v1':
        raise ValueError('local recovery cannot replace full public recovery')
    ref=qualification['evidence']['local_recovery']
    if (ref.get('sha256')!=plan['recovery_approval_sha256']
            or approval!=release.read(Path(ref['path']),ref['sha256'])
            or approval.get('schema')!='ar-local-local-code-rollback-v1'
            or any(approval.get(k)!=plan[k] for k in ('target_commit','previous_commit','site_target_commit','site_previous_commit'))
            or approval.get('generation_id')!=sealed.get('source_generation_id')
            or set(approval.get('evidence',{}))!={'producer_candidate','producer_predecessor','site_candidate','site_predecessor'}):
        raise ValueError('exact owner-approved local code-rollback binding missing')
    exact={
        'producer_candidate':('ar-local','target_commit','release_manifest_sha256'),
        'producer_predecessor':('ar-local','previous_commit','predecessor_manifest_sha256'),
        'site_candidate':('website','site_target_commit','site_release_manifest_sha256'),
        'site_predecessor':('website','site_previous_commit','site_predecessor_manifest_sha256')}
    for name,entry in approval['evidence'].items():
        if set(entry)!={'path','sha256','verification'} or not release.HEX.fullmatch(str(entry['sha256'])):
            raise ValueError('invalid local recovery evidence reference')
        path=release.protected(Path(entry['path']));worker_evidence_access(path)
        if release.sha(path)!=entry['sha256']:raise ValueError('local recovery evidence digest differs')
        proof=entry['verification']
        if set(proof)!={'path','sha256'} or not release.HEX.fullmatch(str(proof['sha256'])):
            raise ValueError('actual standalone bundle import proof reference missing')
        proof_path=release.protected(Path(proof['path']));worker_evidence_access(proof_path)
        observed=release.read(proof_path,proof['sha256'])
        project,commit_key,manifest_key=exact[name]
        if (observed.get('schema')!='ar-local-bundle-import-closure-v1' or observed.get('result')!='EXACT_IMMUTABLE_RELEASE_INPUT'
                or observed.get('object_closure')!='FRESH_STANDALONE_IMPORT_VERIFIED' or observed.get('project')!=project
                or observed.get('commit')!=plan[commit_key] or observed.get('bundle_sha256')!=entry['sha256']
                or observed.get('descriptor_sha256')!=plan[manifest_key] or not release.HEX.fullmatch(str(observed.get('source_files_sha256','')))
                or type(observed.get('source_files')) is not int or observed['source_files']<=0
                or type(observed.get('all_files')) is not int or observed['all_files']<observed['source_files']):
            raise ValueError('actual complete standalone bundle import receipt differs')


def validate_genuine_qualification(plan,sealed,qualification):
    """Root validates exact protected evidence references, no candidate imports.

    Semantic source/resource and private app checks run once in the existing
    ordinary pre-switch worker. A real ARM rehearsal is scoped evidence, not
    permission to deploy or a substitute for live source/recovery/app proof.
    """
    if (set(qualification)!={'schema','target_commit','previous_commit','site_target_commit','site_previous_commit','evidence'}
            or any(qualification.get(k)!=plan[k] or sealed.get(k)!=plan[k] for k in ('target_commit','previous_commit','site_target_commit','site_previous_commit'))):
        raise ValueError('genuine root qualification identity differs')
    selected_profile=qualification_profile(sealed,qualification)
    required={'source_binding','resources','producer_review','app_acceptance','arm_rehearsal'}
    required.add('local_recovery' if selected_profile=='local-only-v1' else 'unchanged_canary_gates')
    refs=qualification['evidence']
    if set(refs)!=required or not required<=set(sealed.get('evidence',{})) or any(refs[k]!=sealed['evidence'][k] for k in required):
        raise ValueError('actual genuine qualification evidence references incomplete')
    for name,entry in refs.items():
        if not isinstance(entry,dict) or set(entry)!={'path','sha256'}:raise ValueError('invalid genuine evidence reference')
        path=release.protected(Path(entry['path']))
        if hidden_from_activation(path) or not release.HEX.fullmatch(str(entry['sha256'])) or release.sha(path)!=entry['sha256']:
            raise ValueError('root-approved genuine evidence digest differs')
        if name!='arm_rehearsal':worker_evidence_access(path)
    arm=release.read(Path(refs['arm_rehearsal']['path']),refs['arm_rehearsal']['sha256'])
    validate_arm_rehearsal(plan,arm)
    # The root plan also retains existing off-device recovery approval; no
    # replacement by local code bundles or an ARM receipt is permitted here.


def validate_arm_rehearsal(plan,arm):
    # Exact corrected shared controller schema (PR #1365 202571ad). A genuine
    # rehearsal PASS is intentionally not a full live qualification or app proof.
    if (arm.get('schema')!='ar-local-pi-upgrade-result-v1' or arm.get('result')!='PASS' or arm.get('mode')!='rehearsal'
            or arm.get('candidate_code_sha')!=plan['target_commit'] or arm.get('original_source_audit') is not True
            or any(arm.get(k) is not False for k in ('full_live_qualification','live_deployment_authority','app_native_financial','off_device_recovery'))):
        raise ValueError('actual complete scoped ARM source/transaction rehearsal missing')
    rows=arm['events'];events={row['phase']:row for row in rows}
    # Controller phase names are unique for its normal transaction; ambiguity
    # or a recovery-only receipt does not qualify the forward and inverse.
    required=('preflight','native-queue-bound','ar-local-staged','genuine-published-core','genuine-retained-source','incumbent-ready','exchange-intent','exchange-ar-local','candidate-ready','real-inverse-restored','cleanup')
    ordered=[row['phase'] for row in rows]
    if any(ordered.count(k)!=1 for k in required) or [ordered.index(k) for k in required]!=sorted(ordered.index(k) for k in required):
        raise ValueError('actual ARM transaction evidence absent, ambiguous or unordered')
    ar=events['ar-local-staged'];retained=events['genuine-retained-source'];published=events['genuine-published-core']
    if (events['preflight'].get('architecture') not in ('aarch64','arm64') or ar['previous']['commit']!=plan['previous_commit'] or ar['candidate']['commit']!=plan['target_commit']
            or retained.get('status')!='PASS_GENUINE_RETAINED_SOURCE' or retained.get('target_commit')!=plan['target_commit']
            or retained.get('run_date')!=published.get('run_date') or retained.get('source_observation')!=published.get('source_observation')
            or retained.get('section_rate_digests')!={k:v['rate_digest'] for k,v in published['sections'].items()}
            or not release.HEX.fullmatch(str(retained.get('banks_sha256','')))):
        raise ValueError('actual ARM source/identity evidence does not bind exact plan')
    for name,commit in (('incumbent-ready',plan['previous_commit']),('candidate-ready',plan['target_commit']),('real-inverse-restored',plan['previous_commit'])):
        observed=events[name]
        if observed.get('commit')!=commit or observed.get('actual_dashboard_verified') is not True or observed.get('run_date')!=retained['run_date'] or observed.get('banks_sha256')!=retained['banks_sha256']:
            raise ValueError('actual ARM dashboard verification differs')
    if plan['site_previous_commit']==plan['site_target_commit']:
        if ordered.count('website-unchanged')!=1 or events['website-unchanged']['identity']['commit']!=plan['site_target_commit'] or 'exchange-website' in events:raise ValueError('ARM website no-op differs')
    elif (ordered.count('website-staged')!=1 or events['website-staged']['previous']['commit']!=plan['site_previous_commit'] or events['website-staged']['candidate']['commit']!=plan['site_target_commit']
            or ordered.count('exchange-website')!=1 or not ordered.index('exchange-intent')<ordered.index('exchange-website')<ordered.index('exchange-ar-local')):
        raise ValueError('ARM changed website transaction differs')


def check_profile(profile):
    if profile.get('schema') != 'ar-local-ci-runtime-v1' or set(profile.get('unit_properties', {})) != set(PROFILE_UNITS):
        raise ValueError('complete fixed runtime profile required')
    require_core_paths(profile)
    git_configuration = profile.get('git_configuration')
    if (not isinstance(git_configuration, dict) or set(git_configuration) != {'path', 'sha256'}
            or git_configuration['path'] != '/etc/gitconfig'):
        raise ValueError('root-approved system Git safe-directory configuration required')
    git_path = release.protected(Path('/etc/gitconfig'), readonly=False)
    if git_path.stat().st_size > 65536 or release.sha(git_path) != git_configuration['sha256']:
        raise ValueError('system Git configuration differs from approved profile')
    section = ''; safe = False
    for line in git_path.read_text().splitlines():
        line = line.strip()
        if line.startswith('['): section = line.lower()
        elif section == '[safe]' and '=' in line:
            key, value = line.split('=', 1)
            if key.strip().lower() == 'directory' and shlex.split(value.strip()) == [str(PRODUCTION)]: safe = True
    if not safe:
        raise ValueError('immutable production is not a protected Git safe directory')
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        observed = dict(zip(profile['unit_properties'], pool.map(
            lambda item: properties(item[0], tuple(item[1])), profile['unit_properties'].items())))
    for unit, expected in profile['unit_properties'].items():
        required = {'FragmentPath', 'DropInPaths', 'NeedDaemonReload'}
        if unit.endswith('.service'):
            required |= {'User', 'Group', 'WorkingDirectory', 'Environment', 'EnvironmentFiles', 'NoNewPrivileges',
                         'CapabilityBoundingSet', 'AmbientCapabilities'}
        else:
            required |= {'Unit', 'TimersCalendar', 'TimersMonotonic', 'AccuracyUSec', 'RandomizedDelayUSec', 'Persistent'}
        if not required <= set(expected) or expected['NeedDaemonReload'] != 'no':
            raise ValueError('runtime profile omits a mandatory execution or schedule property')
        if not expected or any(k in {'ActiveState', 'SubState', 'MainPID', 'InvocationID', 'ControlGroup'} for k in expected):
            raise ValueError('runtime profile must bind effective definitions rather than transient state')
        if any(key in expected.get('Environment', '') for key in ('GIT_CONFIG_NOSYSTEM=', 'GIT_CONFIG_SYSTEM=')):
            raise ValueError('service overrides protected system Git configuration')
        if unit_properties_definition(unit, observed[unit]) != unit_properties_definition(unit, expected):
            raise ValueError('effective service definition differs from approved runtime profile')
        # Fragment/drop-in paths are evidence only; never executed or installed.
        paths = [expected['FragmentPath'], *shlex.split(expected['DropInPaths'])]
        if not paths[0]:
            raise ValueError('root-controlled native unit fragment is required')
        for path in paths:
            release.protected(Path(path), readonly=False)
    services = {unit for unit in PROFILE_UNITS if unit.endswith('.service')}
    native = profile.get('unit_native')
    if not isinstance(native, dict) or set(native) != services:
        raise ValueError('complete typed native execution flags required')
    jobs = [(unit, prop) for unit in sorted(services) for prop in NATIVE_PROPERTIES]
    with ThreadPoolExecutor(max_workers=8) as pool:
        observed = dict(zip(jobs, pool.map(lambda job: native_property(*job), jobs)))
    for unit in services:
        if set(native[unit]) != set(NATIVE_PROPERTIES):
            raise ValueError('native execution property inventory differs')
        for prop in NATIVE_PROPERTIES:
            if execution_definition(observed[unit, prop]) != execution_definition(native[unit][prop]):
                raise ValueError('native command or privilege flags differ from approved profile')


def require_core_paths(profile):
    """An accepted production tree must be the tree the core services execute."""
    scripts = {'ar-local-dashboard.service': 'cdr_dashboard_server.py',
               'ar-local-daily.service': 'pi_daily_sync.py',
               'ar-local-ingest-now.service': 'pi_daily_sync.py'}
    for unit, script in scripts.items():
        properties = profile.get('unit_properties', {}).get(unit, {})
        native = profile.get('unit_native', {}).get(unit, {}).get('ExecStartEx')
        if properties.get('WorkingDirectory') != str(PRODUCTION):
            raise ValueError('core service must use the canonical immutable production working directory')
        commands = execution_definition(native)
        if len(commands) != 1 or commands[0][1].count(str(PRODUCTION / script)) != 1:
            raise ValueError('core service must execute the canonical immutable production script')


def unit_properties_definition(unit, values):
    """Schedules are configuration; next-elapse instants are runtime state."""
    result = dict(values)
    if unit.endswith('.service') and HUMAN_EXEC_PROPERTIES & set(result):
        raise ValueError('human execution properties include transient state; bind typed native Ex definitions instead')
    if unit.endswith('.timer'):
        for prop in ('TimersCalendar', 'TimersMonotonic'):
            raw = result[prop]
            if not isinstance(raw, str): raise ValueError('native timer definition must be text')
            pattern = re.compile(r'\{\s*(OnCalendar|On(?:Active|Boot|Startup|UnitActive|UnitInactive)USec)=([^{}]*?)\s*;\s*next_elapse=[^{}]*\}', re.DOTALL)
            rows = pattern.findall(raw)
            if pattern.sub('', raw).strip(): raise ValueError('unknown native timer definition format')
            if any((key == 'OnCalendar') != (prop == 'TimersCalendar') for key, _ in rows):
                raise ValueError('native timer base differs from property type')
            result[prop] = sorted((key, value.strip()) for key, value in rows)
    return result


def execution_definition(value):
    if (not isinstance(value, dict) or set(value) != {'type', 'data'}
            or value['type'] != 'a(sasasttttuii)' or not isinstance(value['data'], list)):
        raise ValueError('typed native execution property unavailable')
    result = []
    for row in value['data']:
        if (not isinstance(row, list) or len(row) != 10 or not isinstance(row[0], str)
                or not isinstance(row[1], list) or not all(isinstance(x, str) for x in row[1])
                or not isinstance(row[2], list) or not all(isinstance(x, str) for x in row[2])
                or any(type(x) is not int for x in row[3:])):
            raise ValueError('malformed native command or privilege flags')
        result.append(row[:3])
    return result


def native_property(unit, prop):
    if unit not in PROFILE_UNITS or not unit.endswith('.service') or prop not in NATIVE_PROPERTIES:
        raise ValueError('unsupported typed service query')
    encoded = ''.join(char if char.isalnum() else f'_{ord(char):02x}' for char in unit)
    response = command(['/usr/bin/busctl', '--system', '--json=short', '--timeout=3', 'get-property',
                        'org.freedesktop.systemd1', '/org/freedesktop/systemd1/unit/' + encoded,
                        'org.freedesktop.systemd1.Service', prop], timeout=4)
    return json.loads(response.stdout, object_pairs_hook=release.unique)


def native_values(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4096
                or info.st_mode & 0o022):
            raise ValueError('invalid native host lease')
        body = os.read(descriptor, 4097)
        current = path.lstat()
        if len(body) > 4096 or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino):
            raise ValueError('native lease changed during bounded read')
        values = release.unique(line.split('=', 1) for line in body.decode().splitlines())
        return info, values
    finally:
        os.close(descriptor)


def queue_binding(plan_id):
    group = [line[3:] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::')]
    unit = 'ar-local-ci-activate-' + plan_id + '.service'
    if len(group) != 1 or group[0].rsplit('/', 1)[-1] != unit:
        raise ValueError('coordinator must run inside its fixed admitted queue unit')
    native = DATA / 'state/daily-ingest.lock'
    info, values = native_values(native)
    with Path('/var/lib/shared-pi-queue/state.json').open('rb') as stream:
        body = stream.read(1024 * 1024 + 1)
    if len(body) > 1024 * 1024:
        raise ValueError('queue state exceeds inspection bound')
    state = json.loads(body, object_pairs_hook=release.unique)
    matches = [job for job in state['jobs'] if job.get('unit') == unit and job.get('state') == 'running']
    if len(matches) != 1:
        raise ValueError('exclusive running queue job is unavailable')
    job = matches[0]
    observed = properties(unit, ('MainPID', 'InvocationID', 'ControlGroup'))
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    expected = {'pid': str(job['pid']), 'boot_id': boot, 'role': 'shared-pi-host-task:' + job['id'], 'recovery': 'manual'}
    if (values != expected or job['boot_id'] != boot or job['mode'] != 'exclusive'
            or not {'host', 'ar-local'} <= set(job['resources']) or job['cgroup'] != group[0]
            or observed != {'MainPID': str(job['pid']), 'InvocationID': job['invocation_id'], 'ControlGroup': group[0]}):
        raise ValueError('native host lease, invocation or queue job differs')
    ticks = int((Path('/proc') / str(job['pid']) / 'stat').read_text().rsplit(')', 1)[1].split()[19])
    if ticks != job['start_ticks']:
        raise ValueError('queue owner PID was reused')
    return dict(job_id=job['id'], unit=unit, invocation=job['invocation_id'], cgroup=group[0],
                native_device=info.st_dev, native_inode=info.st_ino, owner_pid=job['pid'], owner_ticks=ticks, boot_id=boot)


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


class Native:
    def __init__(self, context, binding, *, finalizing=False):
        import pwd
        self.context, self.binding = context, binding
        self.deadline = time.monotonic() + (750 if finalizing else 1800)
        self.pi = pwd.getpwnam('pi')
        self.finalizing = finalizing
        from pi_ci_resources import Observer
        resource_binding = binding
        if finalizing:
            ticks = int(Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19])
            resource_binding = {**binding, 'owner_pid': os.getpid(), 'owner_ticks': ticks}
        self.monitor = Observer(resource_binding).start()
        self.next_lease = 0

    def lease(self):
        self.monitor.check()
        if time.monotonic() < self.next_lease: return
        if self.finalizing:
            finish_binding(self.context['id'], self.binding)
        elif queue_binding(self.context['id']) != self.binding:
            raise ValueError('host admission changed during deployment')
        self.next_lease = time.monotonic() + 1

    def guard(self):
        if time.monotonic() >= self.deadline:
            raise RuntimeError('bounded deployment deadline reached')
        now = datetime.now(timezone.utc)
        if now >= datetime.fromisoformat(self.context['plan']['expires_at']):
            raise RuntimeError('approved deployment expired')
        from zoneinfo import ZoneInfo
        local = now.astimezone(ZoneInfo('Australia/Hobart'))
        # Opens at 03:30 like the recovery window; the queue's own protected
        # window ends earlier and does not cover 03:00-03:30.
        if (0, 30) <= (local.hour, local.minute) < (3, 30):
            raise RuntimeError('deployment is inside the protected 00:30-03:30 ingest window')
        self.lease()

    def rollback_guard(self):
        # Expiry cannot prevent restoration of the already consumed plan.
        if time.monotonic() >= self.deadline + (0 if self.finalizing else 900):
            raise ValueError('rollback ownership or cleanup budget unavailable')
        self.lease()

    def state(self, unit):
        return properties(unit, ('ActiveState',))['ActiveState']

    def action(self, action, unit):
        if (action, unit) not in {*(('stop', x) for x in TIMERS), *(('start', x) for x in TIMERS),
                                 ('stop', 'ar-local-dashboard.service'), ('start', 'ar-local-dashboard.service')}:
            raise ValueError('unsupported root service action')
        self.rollback_guard()
        command(['/usr/bin/systemctl', action, unit], timeout=45)
        self.rollback_guard()

    def worker(self, phase):
        guard = self.rollback_guard if phase.startswith('rollback') else self.guard
        guard()
        work = self.context['work'] / (('finalize-' if self.finalizing else 'worker-') + phase)
        work.mkdir(mode=0o700); os.chown(work, self.pi.pw_uid, self.pi.pw_gid)
        original_source = release.canonical(self.context['sealed']['source_root'])
        if original_source in (PRODUCTION, DATA) or any(p in original_source.parents for p in (PRODUCTION, DATA)):
            raise ValueError('sealed verifier source must be separate from production/data')
        namespace = self.context['work'] / (work.name + '-namespace.json')
        release.write(namespace, {'schema': 'ar-local-ci-namespace-v1', 'uid': self.pi.pw_uid, 'gid': self.pi.pw_gid,
            'namespaces': {name: Path('/proc/self/ns/' + name).stat().st_ino for name in ('user', 'pid', 'mnt')},
            'cgroup': self.binding['cgroup']})
        os.chmod(namespace, 0o444)
        # The approved manifests may be root-only (0400); after setpriv the worker
        # is pi with no capabilities. Publish hash-verified world-readable copies
        # in this private work tree (the worker re-checks the sealed digest).
        readable = {}
        for key, suffix, digest in (('sealed', '.activation.json', self.context['plan']['sealed_manifest_sha256']),
                                    ('previous', '.previous.json', self.context['plan']['predecessor_manifest_sha256'])):
            body = release.protected(PLANS / (self.context['id'] + suffix)).read_bytes()
            if hashlib.sha256(body).hexdigest() != digest:
                raise ValueError('approved manifest digest differs')
            copy = self.context['work'] / (work.name + '-' + key + '.json')
            copy.write_bytes(body); os.chmod(copy, 0o444)
            readable[key] = copy
        argv = ['/usr/bin/bwrap', '--die-with-parent', '--new-session', '--unshare-pid',
                # Host network stays: the smoke checks must reach the dashboard.
                # --disable-userns needs --unshare-user, which would break the
                # setpriv identity switch; the worker runs as pi with no caps/NNP.
                '--unshare-ipc', '--unshare-uts', '--ro-bind', '/', '/', '--proc', '/proc', '--dev', '/dev',
                '--tmpfs', '/run', '--tmpfs', '/tmp', '--tmpfs', '/home', '--tmpfs', '/root',
                '--ro-bind', str(self.context['stage']), '/candidate',
                '--ro-bind', str(self.context['stage']), str(original_source),
                '--ro-bind', str(readable['sealed']), '/sealed.json',
                '--ro-bind', str(readable['previous']), '/previous.json',
                '--ro-bind', str(LIB / 'pi_ci_worker.py'), '/worker.py',
                '--ro-bind', str(LIB/'genuine_source_binding.py'), '/genuine_source_binding.py',
                '--ro-bind', str(LIB/'genuine_app.py'), '/genuine_app.py',
                '--ro-bind', str(LIB/'pi_cdr_quality_activate_checks.py'), '/genuine_checks.py', '--bind', str(work), '/work',
                '--ro-bind', str(namespace), '/namespace.json',
                '--tmpfs', '/etc/ar-local', '--tmpfs', '/var/lib/ar-local-drive-backup/credentials',
                '--clearenv']
        for key, value in ENV.items():
            argv += ['--setenv', key, value]
        for key, value in {'GIT_CONFIG_COUNT': '2', 'GIT_CONFIG_KEY_0': 'safe.directory',
                           'GIT_CONFIG_VALUE_0': str(PRODUCTION), 'GIT_CONFIG_KEY_1': 'safe.directory',
                           'GIT_CONFIG_VALUE_1': str(original_source)}.items():
            argv += ['--setenv', key, value]
        argv += ['--setenv', 'TMPDIR', '/work', '--setenv', 'SQLITE_TMPDIR', '/work', '--', '/usr/bin/setpriv',
                 '--reuid=' + str(self.pi.pw_uid), '--regid=' + str(self.pi.pw_gid), '--clear-groups',
                 '--no-new-privs', '--bounding-set=-all', '--inh-caps=-all', '--ambient-caps=-all', '--',
                 approved_interpreter(self.context['sealed']), '-I', '-B', '/worker.py', phase,
                 '--sealed-sha256', self.context['plan']['sealed_manifest_sha256'], '--work', '/work']
        # Match the qualified root-bwrap→setpriv kernel boundary. Root launcher
        # preserves identity capabilities until setpriv drops identity/caps/NNP.
        monitored_worker(argv, self.binding, guard, self.context['work'] / (work.name + '.log'), self.monitor)
        path = work / 'result.json'
        if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode) or path.stat().st_size > 16384:
            raise ValueError('invalid verifier result')
        result = json.loads(path.read_text(), object_pairs_hook=release.unique)
        if result.get('result') != 'PASS' or result.get('phase') != phase:
            raise ValueError('runtime verification phase did not pass')
        guard()
        # The independent finalizer may repeat a phase (rollback-check): receipts
        # are named after their own worker directory, never shared.
        release.write(self.context['work'] / (work.name + '-verified.json'), result)
        return result


def approved_interpreter(sealed):
    """The exact interpreter the sealed canary suite ran under.

    The verifier re-checks canary evidence against sys.executable, so it must
    run under the recorded path, and that binary must still hash to the
    recorded digest; a prepared environment is supported, a swap is not.
    """
    if sealed.get('authority') == 'D-027G' and sealed.get('schema') == 'ar-local-quality-genuine-activation-v1':
        # This value is permitted only from the distinct root-approved genuine
        # manifest, bound to the actual source worker receipt by its validator.
        python = sealed.get('verifier_interpreter') or {}
    else:
        proof = json.loads((Path(sealed['operation_root']) / 'pytest-suite.json').read_bytes(),
                           object_pairs_hook=release.unique)
        python = proof.get('python') or {}
    path, digest = python.get('path'), python.get('sha256')
    if (not isinstance(path, str) or not path.startswith('/') or '..' in Path(path).parts
            or not isinstance(digest, str) or not release.HEX.fullmatch(digest)):
        raise ValueError('sealed suite interpreter is not recorded')
    resolved = Path(path).resolve(strict=True)
    # ProtectHome=yes and the worker's tmpfs mounts hide these trees: an
    # interpreter (or its venv target) there could never launch the verifier.
    masked = [Path(p) for p in ('/home', '/root', '/run', '/tmp')]
    if any(root == candidate or root in candidate.parents for root in masked for candidate in (Path(path), resolved)):
        raise ValueError('sealed suite interpreter is inside a tree hidden from the verifier')
    if hashlib.sha256(resolved.read_bytes()).hexdigest() != digest:
        raise ValueError('sealed suite interpreter changed since the canary')
    return path


def fixed_site(context):
    """Optional site participant, only from a separately root-approved genuine plan.

    The legacy root plan never supplies this. A genuine plan constructor must
    bind exact root-owned descriptor, previous inventory and fixed stage paths.
    No arbitrary path from an operator or candidate is admitted.
    """
    site = context.get('site')
    if site is None:
        if context['plan'].get('scope') == 'activate-immutable-d027g':
            raise ValueError('genuine plan must bind the website revision')
        return None
    plan = context['plan']; pid = context['id']
    if (plan.get('scope') != 'activate-immutable-d027g' or set(site) != {'stage','exchanged','release','previous'}
            or site['stage'] != STATE/'staging'/pid/'site-tree' or site['exchanged'] != STATE/'releases'/(pid+'-website')
            or site['release']['commit'] != plan['site_target_commit'] or site['previous']['commit'] != plan['site_previous_commit']):
        raise ValueError('fixed website participant differs from root plan')
    native=context['profile'].get('unit_native',{}).get('ar-local-dashboard.service',{}).get('ExecStartEx')
    commands=execution_definition(native)
    if len(commands)!=1 or commands[0][1].count('--site-root')!=1:
        raise ValueError('genuine dashboard profile must bind the fixed site root')
    args=commands[0][1];index=args.index('--site-root')
    if index+1>=len(args) or args[index+1]!=str(SITE/'site'):
        raise ValueError('genuine dashboard profile site root differs')
    code = {k:v['sha256'] for k,v in site['release']['files'].items() if not k.startswith('.git/')}
    release.descriptor(site['release'], plan['site_target_commit'], code, project='website')
    if not site['previous'].get('source_files'):
        raise ValueError('website predecessor inventory absent')
    return site


def check_site_predecessor(site, path, guard):
    # Root never executes website Git/candidate code. The complete approved
    # regular-file inventory and actual HEAD are checked, not merely a subset.
    root=release.canonical(path);metadata=root/'.git'
    if metadata.resolve()!=metadata or not metadata.is_dir():raise ValueError('website Git metadata not actual directory')
    def text_file(file,limit=65536):
        if file.resolve()!=file or not file.is_file() or file.is_symlink() or file.stat().st_nlink!=1:raise ValueError('website Git metadata not regular')
        with file.open('rb') as stream:raw=stream.read(limit+1)
        if len(raw)>limit:raise ValueError('website Git metadata exceeds bound')
        return raw.decode('ascii').strip()
    head=text_file(metadata/'HEAD')
    if head.startswith('ref: '):
        ref=head[5:]
        if not re.fullmatch(r'refs/heads/[A-Za-z0-9_.-]+',ref) or '..' in ref:raise ValueError('website HEAD ref unsupported')
        refpath=metadata/ref
        if refpath.exists():head=text_file(refpath)
        else:
            rows=[line.split(' ',1)[0] for line in text_file(metadata/'packed-refs',4*1024*1024).splitlines() if line.endswith(' '+ref)]
            if len(rows)!=1:raise ValueError('website packed HEAD ref ambiguous')
            head=rows[0]
    if head!=site['previous']['commit']:raise ValueError('website predecessor HEAD differs')
    expected=site['previous']['source_files'];observed=set()
    expected_dirs={str(parent) for name in expected for parent in Path(name).parents if str(parent)!='.'}
    for folder,dirs,names in os.walk(root,followlinks=False):
        here=Path(folder)
        if here==root and '.git' in dirs:dirs.remove('.git')
        for name in dirs:
            item=here/name
            if item.relative_to(root).as_posix() not in expected_dirs or item.resolve()!=item or not item.is_dir():raise ValueError('website extra or linked directory')
        for name in names:
            item=here/name;rel=item.relative_to(root).as_posix();release.relative(rel);info=item.lstat()
            if rel not in expected or item.resolve()!=item or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or release.sha(item,guard)!=expected[rel]:raise ValueError('website predecessor changed or has extra code')
            observed.add(rel);guard()
    if observed!=set(expected):raise ValueError('website predecessor inventory incomplete')


def site_swap_state(site, swap):
    actual = release.identity(SITE)
    if actual not in (swap['previous_identity'],swap['target_identity']):
        raise ValueError('website directory identity ambiguous; retain admission')
    return actual == swap['target_identity']



def local_profile(context):
    return context['sealed'].get('qualification_profile')=='local-only-v1'


def local_checkout_owner(owner=None):
    import pwd
    if owner is None:return pwd.getpwnam('pi')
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


def local_git_args(repo,*args,file_transport=False,owner=None):
    pi=local_checkout_owner(owner)
    if repo not in (PRODUCTION,SITE) or release.canonical(repo)!=repo:
        raise ValueError('local checkout must be a fixed canonical production root')
    return ['/usr/bin/setpriv',f'--reuid={pi.pw_uid}',f'--regid={pi.pw_gid}',
            '--clear-groups','--no-new-privs','--bounding-set=-all','--inh-caps=-all','--ambient-caps=-all',
            '--','/usr/bin/git','--no-replace-objects','--no-optional-locks','--literal-pathspecs',
            '-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-c','maintenance.auto=false','-c','gc.auto=0','-c','checkout.workers=1','-c','protocol.allow=never',
            '-c','protocol.file.allow='+('always' if file_transport else 'never'),'-C',str(repo),*map(str,args)]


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


def local_macro_state(guard):
    """Exact existing ignored runtime state stays in its original inode."""
    directory=PRODUCTION/'state'
    names={'local-macro.sqlite','macro-refresh-status.json','macro-refresh-status.lock'}
    if directory.resolve()!=directory or not directory.is_dir() or {p.name for p in directory.iterdir()}!=names|{'pi-dashboard-dom.html'}:
        raise ValueError('unexpected actual code-root runtime state; do not displace it')
    result={}
    for name in sorted(names):
        p=directory/name;i=p.lstat()
        before=(i.st_dev,i.st_ino,i.st_size,i.st_mtime_ns,i.st_mode,i.st_uid,i.st_nlink)
        if p.resolve()!=p or not stat.S_ISREG(i.st_mode) or i.st_nlink!=1 or i.st_size>16*1024**2:
            raise ValueError('actual local runtime state is not a bounded regular file')
        digest=release.sha(p,guard);after=p.lstat()
        if before!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_mode,after.st_uid,after.st_nlink):
            raise ValueError('actual local runtime state changed during read')
        result[name]={'device':i.st_dev,'inode':i.st_ino,'size':i.st_size,'mtime_ns':i.st_mtime_ns,
                      'mode':stat.S_IMODE(i.st_mode),'uid':i.st_uid,'sha256':digest}
    import pwd
    pi=pwd.getpwnam('pi')
    check="import sqlite3; from pathlib import Path; p=Path('/srv/ar-local/AR-local/state/local-macro.sqlite'); c=sqlite3.connect('file:'+str(p)+'?mode=ro&immutable=1',uri=True,timeout=2); r=c.execute('PRAGMA quick_check(1)').fetchone(); c.close(); raise SystemExit(0 if r==('ok',) else 2)"
    command(['/usr/bin/setpriv',f'--reuid={pi.pw_uid}',f'--regid={pi.pw_gid}','--clear-groups','--no-new-privs','--bounding-set=-all','--inh-caps=-all','--ambient-caps=-all','--','/usr/bin/python3','-I','-B','-c',check],timeout=10)
    guard()
    return result


def local_macro_lock():
    """Existing persistent macro writer lock, never unlink or replace it."""
    import fcntl
    path=PRODUCTION/'state/macro-refresh-status.lock'
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        i=os.fstat(fd);p=path.lstat()
        if not stat.S_ISREG(i.st_mode) or i.st_nlink!=1 or i.st_size!=1 or (i.st_dev,i.st_ino)!=(p.st_dev,p.st_ino):
            raise ValueError('actual macro lock is not the existing persistent file')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd);raise


def local_checkout(context,backend,repo,which,commit,label,*,rollback=False,owner=None):
    guard=backend.rollback_guard if rollback else backend.guard
    refs=release.read(Path(context['sealed']['evidence']['local_recovery']['path']),
                      context['sealed']['evidence']['local_recovery']['sha256'])['evidence']
    ref=refs[which];bundle=release.protected(Path(ref['path']))
    if release.sha(bundle,guard)!=ref['sha256']:raise ValueError('approved local code bundle changed')
    # Original D027 mechanism; no force, overwrite ignored, Git clean, root Git.
    monitored_worker(local_git_args(repo,'fetch','--no-tags','--no-write-fetch-head',bundle,'HEAD',file_transport=True,owner=owner),
                     backend.binding,guard,context['work']/(label+'-fetch.log'),backend.monitor,timeout=300)
    if os.path.lexists(repo/'.git/index.lock'):raise ValueError('local Git index lock appeared before checkout')
    release.write(context['work']/(label+'-checkout-intent.json'),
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
    intent=release.read(context['work']/('forward-'+prefix+'-checkout-intent.json'))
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
        monitored_worker(['/usr/bin/setpriv',f'--reuid={pi.pw_uid}',f'--regid={pi.pw_gid}',
                          '--clear-groups','--no-new-privs','--bounding-set=-all','--inh-caps=-all','--ambient-caps=-all',
                          '--','/usr/bin/rm','--',str(lock)],backend.binding,guard,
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
        monitored_worker(['/usr/bin/setpriv',f'--reuid={pi.pw_uid}',f'--regid={pi.pw_gid}',
                          '--clear-groups','--no-new-privs','--bounding-set=-all','--inh-caps=-all','--ambient-caps=-all',
                          '--','/usr/bin/rm','--',str(path)],backend.binding,guard,
                         context['work']/(label+'-orphan-'+hashlib.sha256(name.encode()).hexdigest()+'.log'),backend.monitor,timeout=10)
    restore=sorted(name for name in changed if name in old or name in index)
    if restore:
        monitored_worker(local_git_args(repo,'restore','--source='+previous,'--staged','--worktree','--',*restore,owner=owner),
                         backend.binding,guard,context['work']/(label+'-restore.log'),backend.monitor,timeout=300)
    if command(local_git_args(repo,'rev-parse','HEAD',owner=owner),timeout=10).stdout.strip()!=previous:
        monitored_worker(local_git_args(repo,'checkout','--no-overwrite-ignore','--detach',previous,owner=owner),
                         backend.binding,guard,context['work']/(label+'-head.log'),backend.monitor,timeout=300)
    local_readback(repo,previous,old_files,guard,owner=owner)


def local_inverse(context,backend,state,label):
    plan=context['plan'];site=fixed_site(context)
    backend.worker('rollback-check')
    if local_macro_state(backend.rollback_guard)!=state:raise ValueError('local runtime state changed; no blind rollback')
    backend.action('stop','ar-local-dashboard.service')
    for repo,prefix,previous,target,old_files,new_files in (
        (PRODUCTION,'producer',plan['previous_commit'],plan['target_commit'],context['previous']['source_files'],context['sealed']['source_files']),
        (SITE,'site',plan['site_previous_commit'],plan['site_target_commit'],site['previous']['source_files'],context['sealed']['site_source_files'])):
        current=command(local_git_args(repo,'rev-parse','HEAD'),timeout=10).stdout.strip()
        if current not in (previous,target):raise ValueError('ambiguous actual local checkout; retain admission')
        try:
            local_readback(repo,current,old_files if current==previous else new_files,backend.rollback_guard)
            if current==previous:local_switch_paths(repo,old_files,new_files)
        except (ValueError,FileNotFoundError,subprocess.CalledProcessError):
            if previous==target:raise
            local_recover_partial(context,backend,repo,prefix,previous,target,old_files,new_files,label+'-'+prefix)
        else:
            if current==target and target!=previous:
                local_checkout(context,backend,repo,prefix+'_predecessor',previous,label+'-'+prefix,rollback=True)
                local_readback(repo,previous,old_files,backend.rollback_guard)
        local_switch_paths(repo,old_files,new_files)
    if local_macro_state(backend.rollback_guard)!=state:raise ValueError('local runtime state changed during rollback')
    backend.action('start','ar-local-dashboard.service')
    backend.worker('rollback')
    if local_macro_state(backend.rollback_guard)!=state:raise ValueError('local runtime state changed during rollback smoke')



def transaction_local(context,backend):
    """Supported local D027 in-place checkout with durable paired recovery."""
    work=context['work'];work.mkdir(mode=0o700);plan=context['plan'];site=fixed_site(context)
    timers={u:backend.state(u) for u in TIMERS}
    if any(v not in ('active','inactive') for v in timers.values()) or backend.state('ar-local-dashboard.service')!='active':
        raise ValueError('ambiguous initial service/timer state')
    accepted=STATE/'accepted/current.json'
    prior=release.read(accepted) if accepted.exists() else None
    release.write(work/'intent.json',{'plan':context['id'],'timers':timers,
        'previous_identity':release.identity(PRODUCTION),'website_previous_identity':release.identity(SITE),
        'binding':backend.binding,'previous_accepted':prior,'result':'RUNNING','local_checkout':True})
    safe=True;stopped=False;attempted=False;fd=None
    try:
        backend.guard();check_profile(context['profile']);require_manager_watchdogs_off()
        if backend.state('ar-local-daily.service')=='failed':raise RuntimeError('latest natural ingest failed')
        release.verify_tree(context['stage'],context['release'],backend.guard)
        if plan['site_previous_commit']!=plan['site_target_commit']:release.verify_tree(site['stage'],site['release'],backend.guard)
        local_readback(PRODUCTION,plan['previous_commit'],context['previous']['source_files'],backend.guard)
        local_readback(SITE,plan['site_previous_commit'],site['previous']['source_files'],backend.guard)
        local_switch_paths(PRODUCTION,context['previous']['source_files'],context['sealed']['source_files'])
        local_switch_paths(SITE,site['previous']['source_files'],context['sealed']['site_source_files'])
        tracked_state='state/pi-dashboard-dom.html'
        if (context['previous']['source_files'].get(tracked_state)!=context['sealed']['source_files'].get(tracked_state)
                or any(name.startswith('state/') and name!=tracked_state for name in context['sealed']['source_files'])):
            raise ValueError('candidate would alter actual preserved code-root runtime state')
        for unit,state in timers.items():
            if state=='active':backend.action('stop',unit)
        if any(backend.state(unit) not in ('inactive','failed') for unit in IDLE) or backend.state('ar-local-daily.timer')!='active':
            raise RuntimeError('collector coordination not idle and armed')
        fd=local_macro_lock();state=local_macro_state(backend.guard)
        release.write(work/'local-state-before.json',state)
        backend.worker('pre')
        local_switch_paths(PRODUCTION,context['previous']['source_files'],context['sealed']['source_files'])
        local_switch_paths(SITE,site['previous']['source_files'],context['sealed']['site_source_files'])
        release.write(work/'local-switch-intent.json',{'previous':plan['previous_commit'],'target':plan['target_commit'],
            'site_previous':plan['site_previous_commit'],'site_target':plan['site_target_commit']})
        stopped=True;backend.action('stop','ar-local-dashboard.service')
        attempted=True;safe=False
        if plan['site_previous_commit']!=plan['site_target_commit']:
            local_checkout(context,backend,SITE,'site_candidate',plan['site_target_commit'],'forward-site')
        local_checkout(context,backend,PRODUCTION,'producer_candidate',plan['target_commit'],'forward-producer')
        local_readback(PRODUCTION,plan['target_commit'],context['sealed']['source_files'],backend.guard)
        local_readback(SITE,plan['site_target_commit'],context['sealed']['site_source_files'],backend.guard)
        if local_macro_state(backend.guard)!=state:raise ValueError('local runtime state changed during checkout')
        backend.action('start','ar-local-dashboard.service');stopped=False
        backend.worker('post')
        if local_macro_state(backend.guard)!=state:raise ValueError('local runtime state changed during smoke')
        require_manager_watchdogs_off()
        safe=True;result={'result':'PASS','target_commit':plan['target_commit']}
    except BaseException as error:
        if attempted:
            local_inverse(context,backend,state,'inverse')
            safe=True;stopped=False;result={'result':'ROLLED_BACK','error_type':type(error).__name__}
        else:
            if stopped:backend.action('start','ar-local-dashboard.service')
            result={'result':'FAILED_BEFORE_SWITCH','error_type':type(error).__name__}
    finally:
        try:
            if not safe:raise RuntimeError('safe local restoration unproven; retain admission')
            for unit,state in timers.items():
                if state=='active':backend.action('start',unit)
                if backend.state(unit)!=state:raise RuntimeError('coordination restoration incomplete')
        finally:
            if fd is not None:os.close(fd)
    result.update(schema='ar-local-ci-terminal-v1',plan=context['id'],binding=backend.binding,
                  restored_timers=True,qualification_profile='local-only-v1',
                  backup='INDEPENDENT_DRIVE_RESTORE_UNVERIFIED')
    if result['result']=='PASS':
        result['accepted_release_sha256']=accept_release(context)
        result['accepted_website_sha256']=hashlib.sha256((json.dumps(site['release'],sort_keys=True,separators=(',',':'))+'\n').encode()).hexdigest()
    release.write(work/'terminal.json',result)
    return result


def transaction(context, backend):
    """Functional transaction; distinct owner-local code-only uses in-place checkout."""
    if local_profile(context):return transaction_local(context,backend)
    work = context['work']; work.mkdir(mode=0o700)
    timers = {unit: backend.state(unit) for unit in TIMERS}
    if any(state not in ('active', 'inactive') for state in timers.values()):
        raise ValueError('ambiguous coordination timer state')
    if backend.state('ar-local-dashboard.service') != 'active':
        raise ValueError('accepted dashboard must be active before deployment')
    old = release.identity(PRODUCTION)
    site = fixed_site(context)
    site_changed = site is not None and site['release']['commit'] != site['previous']['commit']
    site_old = release.identity(SITE) if site is not None else None
    accepted = STATE / 'accepted/current.json'
    prior_accepted = release.read(accepted) if accepted.exists() else None
    release.write(work / 'intent.json', {'plan': context['id'], 'timers': timers, 'previous_identity': old,
                  'binding': backend.binding, 'previous_accepted': prior_accepted, 'result': 'RUNNING',
                  **({'website_previous_identity':site_old} if site is not None else {})})
    switched = False
    switch_intended = False
    dashboard_stopped = False
    restoration_safe = True
    website_intended = False; website_switched = False; website_swap = None
    try:
        backend.guard(); check_profile(context['profile'])
        if backend.state('ar-local-daily.service') == 'failed':
            # A failed natural ingest is not idle: deploying would replace the code
            # before its production validation is proven or the failure triaged.
            raise RuntimeError('latest natural ingest failed; deployment needs a successful run')
        release.protected(PRODUCTION.parent, directory=True)
        release.verify_tree(context['stage'], context['release'], backend.guard)
        if site is not None:
            check_site_predecessor(site,SITE,backend.guard)
            if site_changed: release.verify_tree(site['stage'],site['release'],backend.guard)
            else: release.verify_tree(SITE,site['release'],backend.guard)
        require_manager_watchdogs_off()
        for unit, state in timers.items():
            if state == 'active': backend.action('stop', unit)
        if any(backend.state(unit) not in ('inactive', 'failed') for unit in IDLE):
            raise RuntimeError('another production code consumer is still running')
        if backend.state('ar-local-daily.timer') != 'active':
            raise RuntimeError('natural ingest timer must remain active')
        backend.worker('pre')
        new = release.materialize(context['stage'], context['exchanged'], context['release'], backend.guard)
        release.write(work / 'exchange-intent.json', {'previous_identity': old, 'target_identity': new})
        if site_changed:
            site_new=release.materialize(site['stage'],site['exchanged'],site['release'],backend.guard)
            website_swap={'previous_identity':site_old,'target_identity':site_new}
            release.write(work/'website-exchange-intent.json',website_swap)
        # Record intent first: if the stop succeeds but its trailing readback
        # raises, restoration must still restart the dashboard.
        dashboard_stopped = True
        backend.action('stop', 'ar-local-dashboard.service')
        backend.guard()
        require_manager_watchdogs_off()
        restoration_safe = False
        if site_changed:
            website_intended=True
            release.exchange(SITE,site['exchanged'],site_old,website_swap['target_identity']);website_switched=True
        switch_intended = True
        release.exchange(PRODUCTION, context['exchanged'], old, new); switched = True
        backend.action('start', 'ar-local-dashboard.service'); dashboard_stopped = False
        backend.worker('post')
        if site is not None:release.verify_tree(SITE,site['release'],backend.guard)
        require_manager_watchdogs_off()
        restoration_safe = True
        result = {'result': 'PASS', 'target_commit': context['plan']['target_commit']}
    except BaseException as error:
        if switch_intended:
            actual = release.identity(PRODUCTION)
            if actual not in (old, new):
                raise RuntimeError('release exchange state is ambiguous; retain admission') from error
            switched = actual == new
            restoration_safe = not switched and not website_switched
        if website_intended:
            website_switched=site_swap_state(site,website_swap)
            restoration_safe=not switched and not website_switched
        if switched or website_switched:
            backend.worker('rollback-check')
            backend.action('stop', 'ar-local-dashboard.service')
            if switched:release.exchange(PRODUCTION, context['exchanged'], new, old)
            if website_switched:
                check_site_predecessor(site,site['exchanged'],backend.rollback_guard)
                release.exchange(SITE,site['exchanged'],website_swap['target_identity'],website_swap['previous_identity'])
            backend.action('start', 'ar-local-dashboard.service'); dashboard_stopped = False
            backend.worker('rollback')
            if site is not None:check_site_predecessor(site,SITE,backend.rollback_guard)
            restoration_safe = True
            result = {'result': 'ROLLED_BACK', 'error_type': type(error).__name__}
        else:
            if dashboard_stopped:
                backend.action('start', 'ar-local-dashboard.service'); dashboard_stopped = False
            result = {'result': 'FAILED_BEFORE_SWITCH', 'error_type': type(error).__name__}
    finally:
        if not restoration_safe:
            raise RuntimeError('safe code restoration unproven; keep coordination stopped and retain admission')
        for unit, state in timers.items():
            if state == 'active': backend.action('start', unit)
            if backend.state(unit) != state:
                raise RuntimeError('coordination restoration incomplete; retain admission')
    result.update(schema='ar-local-ci-terminal-v1', plan=context['id'], binding=backend.binding,
                  restored_timers=True, previous_checkout='RETAINED_COMPLETE',
                  protected_data='UNCHANGED' if result['result'] in ('PASS', 'ROLLED_BACK') else 'NOT_MODIFIED_BY_COORDINATOR')
    if site is not None:result['qualification_profile']=context['sealed'].get('qualification_profile','full-public-v1')
    if result['result'] == 'PASS':
        result['accepted_release_sha256'] = accept_release(context)
        if site is not None:result['accepted_website_sha256']=hashlib.sha256((json.dumps(site['release'],sort_keys=True,separators=(',',':'))+'\n').encode()).hexdigest()
    release.write(work / 'terminal.json', result)
    return result


def accept_release(context):
    """Publish only root-owned code identity after real post-switch checks pass."""
    directory = STATE / 'accepted'
    release.protected(directory, directory=True)
    body = (json.dumps(context['release'], sort_keys=True, separators=(',', ':')) + '\n').encode()
    import hashlib
    digest = hashlib.sha256(body).hexdigest()
    path = directory / (digest + '.json')
    if path.exists():
        release.read(path, digest)
    else:
        release.write(path, context['release'])
    value = dict(schema='ar-local-ci-accepted-v1', commit=context['plan']['target_commit'],
                 release_sha256=digest, plan=context['id'], acceptance='POST_SWITCH_D027_VERIFIED')
    site=fixed_site(context)
    if site is not None:
        site_body=(json.dumps(site['release'],sort_keys=True,separators=(',',':'))+'\n').encode()
        site_digest=hashlib.sha256(site_body).hexdigest();site_path=directory/(site_digest+'.json')
        if site_path.exists():release.read(site_path,site_digest)
        else:release.write(site_path,site['release'])
        value.update(site_commit=site['release']['commit'],website_release_sha256=site_digest,acceptance='POST_SWITCH_D027G_VERIFIED',qualification_profile=context['sealed'].get('qualification_profile','full-public-v1'))
    temporary = directory / (context['id'] + '.current.json')
    release.write(temporary, value)
    current = directory / 'current.json'
    if current.exists() or current.is_symlink():
        release.protected(current)
    os.replace(temporary, current); release.sync_directory(directory)
    return digest


def finish_binding(plan_id, binding):
    """Root stop-post proves this exact invocation and retained native inode."""
    unit = 'ar-local-ci-activate-' + plan_id + '.service'
    group = [line[3:] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::')]
    details = properties(unit, ('MainPID', 'ControlPID', 'InvocationID', 'ControlGroup', 'ActiveState'))
    if (group != [binding['cgroup']] or details['ControlGroup'] != binding['cgroup']
            or details['InvocationID'] != binding['invocation'] or details['MainPID'] != '0'
            or details['ControlPID'] != str(os.getpid()) or details['ActiveState'] != 'deactivating'):
        raise ValueError('root finalizer is not the exact stopped invocation control process')
    native = DATA / 'state/daily-ingest.lock'; info, values = native_values(native)
    if ([info.st_dev, info.st_ino] != [binding['native_device'], binding['native_inode']]
            or values != {'pid': str(binding['owner_pid']), 'boot_id': binding['boot_id'],
                          'role': 'shared-pi-host-task:' + binding['job_id'], 'recovery': 'manual'}
            or Path('/proc/sys/kernel/random/boot_id').read_text().strip() != binding['boot_id']):
        raise ValueError('retained native ownership changed during cleanup')


def restore_accepted(context, intent):
    current = STATE / 'accepted/current.json'
    previous = intent['previous_accepted']
    if previous is None:
        if current.exists():
            release.protected(current)
            retained = context['work'] / 'unaccepted-target-pointer.json'
            if retained.exists(): raise ValueError('uncertain acceptance pointer restoration')
            current.rename(retained); release.sync_directory(current.parent)
        return
    if current.exists() and release.read(current) == previous: return
    temporary = context['work'] / 'previous-accepted.json'
    release.write(temporary, previous)
    os.replace(temporary, current); release.sync_directory(current.parent)



def restore_local_after_abort(context,intent,binding):
    work=context['work'];backend=Native(context,binding,finalizing=True);fd=None
    try:
        if intent.get('local_checkout') is not True:raise ValueError('local recovery intent differs')
        state_path=work/'local-state-before.json'
        if (work/'local-switch-intent.json').exists():
            state=release.read(state_path);fd=local_macro_lock()
            local_inverse(context,backend,state,'abort-inverse')
        else:
            # No checkout was authorized yet; verify both actual original trees.
            if state_path.exists():
                state=release.read(state_path);fd=local_macro_lock()
                if local_macro_state(backend.rollback_guard)!=state:raise ValueError('local runtime state changed')
            local_readback(PRODUCTION,context['plan']['previous_commit'],context['previous']['source_files'],backend.rollback_guard)
            local_readback(SITE,context['plan']['site_previous_commit'],fixed_site(context)['previous']['source_files'],backend.rollback_guard)
            backend.action('start','ar-local-dashboard.service')
        for unit,state in intent['timers'].items():
            if unit not in TIMERS or state not in ('active','inactive'):raise ValueError('invalid local timer restoration state')
            if state=='active':backend.action('start',unit)
            if backend.state(unit)!=state:raise ValueError('independent local timer restoration incomplete')
        result=dict(schema='ar-local-ci-terminal-v1',plan=context['id'],binding=binding,
                    result='ABORTED_RESTORED',restored_timers=True,qualification_profile='local-only-v1',
                    backup='INDEPENDENT_DRIVE_RESTORE_UNVERIFIED')
    finally:
        if fd is not None:os.close(fd)
        resources=backend.monitor.close();release.write(work/'finalize-resources.json',resources)
    if resources['result']!='PASS':raise RuntimeError('local restoration resource proof incomplete')
    restore_accepted(context,intent)
    return result


def restore_after_abort(context, intent, binding):
    if local_profile(context):return restore_local_after_abort(context,intent,binding)
    plan_id = context['id']; work = context['work']
    backend = Native(context, binding, finalizing=True)
    try:
        exchange_intent = work / 'exchange-intent.json'
        swap = release.read(exchange_intent) if exchange_intent.exists() else None
        producer_restore=False
        if swap is not None:
            actual=release.identity(PRODUCTION)
            if actual not in (swap['target_identity'],swap['previous_identity']):raise ValueError('ambiguous production inode; manual inspection required')
            producer_restore=actual==swap['target_identity']
        site=fixed_site(context);site_intent=work/'website-exchange-intent.json'
        website_swap=release.read(site_intent) if site is not None and site_intent.exists() else None
        website_restore=website_swap is not None and site_swap_state(site,website_swap)
        if producer_restore or website_restore:
            backend.worker('rollback-check')
            if producer_restore:
                for name,digest in context['previous']['source_files'].items():
                    release.relative(name)
                    if release.sha(context['exchanged']/name,backend.rollback_guard)!=digest:raise ValueError('retained predecessor changed before emergency restoration')
            if website_restore:check_site_predecessor(site,site['exchanged'],backend.rollback_guard)
            backend.action('stop','ar-local-dashboard.service')
            if producer_restore:release.exchange(PRODUCTION,context['exchanged'],swap['target_identity'],swap['previous_identity'])
            if website_restore:release.exchange(SITE,site['exchanged'],website_swap['target_identity'],website_swap['previous_identity'])
        if site is not None:check_site_predecessor(site,SITE,backend.rollback_guard)
        backend.action('start', 'ar-local-dashboard.service')
        for unit, state in intent['timers'].items():
            if unit not in TIMERS or state not in ('active', 'inactive'):
                raise ValueError('invalid retained timer restoration state')
            if state == 'active': backend.action('start', unit)
            if backend.state(unit) != state:
                raise ValueError('independent timer restoration incomplete')
        result = dict(schema='ar-local-ci-terminal-v1', plan=plan_id, binding=binding,
                      result='ABORTED_RESTORED', restored_timers=True,
                      previous_checkout='RETAINED_COMPLETE', acceptance='NOT_GRANTED_RUNTIME_RECHECK_REQUIRED')
    finally:
        resources = backend.monitor.close()
        release.write(work / 'finalize-resources.json', resources)
    if resources['result'] != 'PASS':
        raise RuntimeError('restoration resource proof incomplete; retain admission')
    restore_accepted(context, intent)
    return result


def finalize(plan_id):
    """Independent stop-post restoration; ambiguous outcomes retain admission."""
    context = plan_context(plan_id, allow_expired=True)
    work = context['work']
    intent = release.read(work / 'intent.json')
    binding = intent['binding']; finish_binding(plan_id, binding)
    terminal = work / 'terminal.json'
    proved = False
    if terminal.exists() and (work / 'resources.json').exists():
        result = release.read(terminal)
        proved = release.read(work / 'resources.json').get('result') == 'PASS'
    if not proved:
        result = restore_after_abort(context, intent, binding)
        if terminal.exists():
            retained = work / 'terminal-before-independent-restoration.json'
            if retained.exists(): raise ValueError('ambiguous previous restoration attempt')
            terminal.rename(retained); release.sync_directory(work)
        release.write(terminal, result)
    if result.get('result')=='PASS' and fixed_site(context) is not None and result.get('qualification_profile')!=context['sealed'].get('qualification_profile','full-public-v1'):
        raise ValueError('independent terminal qualification profile differs')
    if (result.get('binding') != binding or result.get('plan') != plan_id
            or result.get('restored_timers') is not True or result.get('result') not in
            ('PASS', 'ROLLED_BACK', 'FAILED_BEFORE_SWITCH', 'ABORTED_RESTORED')):
        raise ValueError('terminal restoration proof is incomplete')
    expected_identity = intent['previous_identity']
    if result['result'] == 'PASS' and not local_profile(context):
        expected_identity = release.read(work / 'exchange-intent.json')['target_identity']
    if release.identity(PRODUCTION) != expected_identity:
        raise ValueError('terminal production directory identity differs')
    site=fixed_site(context)
    if site is not None:
        website_expected=intent['website_previous_identity']
        if result['result']=='PASS' and not local_profile(context) and (work/'website-exchange-intent.json').exists():website_expected=release.read(work/'website-exchange-intent.json')['target_identity']
        if release.identity(SITE)!=website_expected:raise ValueError('terminal website directory identity differs')
    if local_profile(context):
        deadline=time.monotonic()+75
        def guard():
            if time.monotonic()>=deadline:raise RuntimeError('local terminal readback deadline exceeded')
        passed=result['result']=='PASS';plan=context['plan']
        local_readback(PRODUCTION,plan['target_commit'] if passed else plan['previous_commit'],
                       context['sealed']['source_files'] if passed else context['previous']['source_files'],guard)
        local_readback(SITE,plan['site_target_commit'] if passed else plan['site_previous_commit'],
                       context['sealed']['site_source_files'] if passed else site['previous']['source_files'],guard)
        if (work/'local-state-before.json').exists():
            fd=local_macro_lock()
            try:
                if local_macro_state(guard)!=release.read(work/'local-state-before.json'):raise ValueError('independent local runtime state readback differs')
            finally:os.close(fd)
    for unit, state in intent['timers'].items():
        if unit not in TIMERS or properties(unit, ('ActiveState',))['ActiveState'] != state:
            raise ValueError('independent timer state readback differs')
    if properties('ar-local-dashboard.service', ('ActiveState',))['ActiveState'] != 'active':
        raise ValueError('dashboard is not active after independent cleanup')
    finish_binding(plan_id, binding)
    from pi_ci_resources import members
    if members(binding['cgroup']) != {os.getpid()}:
        raise ValueError('another process remains in invocation at root completion')
    result.update(untrusted_processes_gone=True, code_restore_proved=True)
    completed = STATE / 'completed'
    release.protected(completed, directory=True)
    release.write(completed / (plan_id + '.json'), result)
    os.chmod(completed / (plan_id + '.json'), 0o444)
    release.sync_directory(completed)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan')
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise ValueError('root coordinator required')
    context = plan_context(args.plan)
    require_code_only_profile(context)
    binding = queue_binding(args.plan)
    remaining = (datetime.fromisoformat(context['plan']['expires_at']) - datetime.now(timezone.utc)).total_seconds()
    if remaining < 1800:
        raise ValueError('full thirty-minute activation margin is required after admission')
    backend = Native(context, binding)
    try:
        result = transaction(context, backend)
    finally:
        resources = backend.monitor.close()
        if context['work'].is_dir(): release.write(context['work'] / 'resources.json', resources)
    if resources['result'] != 'PASS':
        raise RuntimeError('whole-transaction resource proof failed; independent restoration required')
    print(json.dumps(result, sort_keys=True))
    return 0 if result['result'] == 'PASS' else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({'result': 'FAIL', 'error_type': type(error).__name__}))
        raise SystemExit(2)
