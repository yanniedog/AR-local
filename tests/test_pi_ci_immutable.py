"""File-only transaction fault tests; no Pi, service, SSH, sudo or cloud calls."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
from types import SimpleNamespace

import pytest

import pi_ci_access as access
import pi_ci_activate as activate
import pi_ci_client as client
import pi_ci_release as release
import pi_ci_snapshot as snapshot
import pi_deploy_service_snapshot as legacy


def digest(body):
    return hashlib.sha256(body).hexdigest()


def descriptor():
    files = {'program.py': b'print("approved source")\n', '.git/HEAD': b'a' * 40 + b'\n',
             '.git/config': release.SAFE_GIT_CONFIG, '.git/index': b'bounded test index bytes'}
    value = {'schema': 'ar-local-ci-release-v1', 'commit': 'a' * 40, 'files': {
        name: {'sha256': digest(body), 'bytes': len(body), 'mode': 0o444} for name, body in files.items()}}
    return value, files


@pytest.fixture
def portable_writes(monkeypatch):
    # POSIX root ownership and directory-fsync need separate Linux qualification.
    # File bytes, create-only semantics and directory identities stay real.
    if not hasattr(os, 'O_NOFOLLOW'): monkeypatch.setattr(os, 'O_NOFOLLOW', 0, raising=False)
    monkeypatch.setattr(release, 'sync_directory', lambda path: None)


@pytest.fixture
def transaction(tmp_path, monkeypatch, portable_writes):
    old = tmp_path / 'production'; old.mkdir()
    (old / 'tracked.py').write_bytes(b'previous approved source')
    (old / 'untracked-work').mkdir(); (old / 'untracked-work' / 'unique.txt').write_bytes(b'irreplaceable')
    (old / '.env').write_bytes(b'preserved private configuration')
    stage = tmp_path / 'stage'; stage.mkdir(); (stage / 'tracked.py').write_bytes(b'target approved source')
    context = dict(id='1' * 64, plan={'target_commit': 'a' * 40}, profile={}, stage=stage,
                   release={}, exchanged=tmp_path / 'retained', work=tmp_path / 'transaction')
    identities = {'old': release.identity(old)}
    monkeypatch.setattr(activate, 'PRODUCTION', old)
    monkeypatch.setattr(activate, 'check_profile', lambda value: None)
    monkeypatch.setattr(activate, 'require_manager_watchdogs_off', lambda: dict(activate.MANAGER_WATCHDOGS_OFF))
    monkeypatch.setattr(release, 'protected', lambda path, **kwargs: path)
    monkeypatch.setattr(release, 'verify_tree', lambda root, value, guard: guard())
    def materialize(source, target, value, guard):
        guard(); shutil.copytree(source, target)
        identities['new'] = release.identity(target)
        return identities['new']
    monkeypatch.setattr(release, 'materialize', materialize)
    def exchange(first, second, one, two):
        assert release.identity(first) == one and release.identity(second) == two
        temporary = tmp_path / 'exchanging'
        first.rename(temporary); second.rename(first); temporary.rename(second)
    monkeypatch.setattr(release, 'exchange', exchange)
    monkeypatch.setattr(activate, 'accept_release', lambda value: 'd' * 64)
    class Backend:
        binding = {'job_id': 'admitted-existing-host-job'}
        fail = set()
        def __init__(self):
            self.states = {name: 'active' if i == 0 else 'inactive' for i, name in enumerate(activate.TIMERS)}
            self.states.update({name: 'inactive' for name in activate.IDLE})
            self.states.update({'ar-local-dashboard.service': 'active', 'ar-local-daily.timer': 'active'})
            self.actions = []; self.phases = []
        def guard(self): pass
        def state(self, unit): return self.states[unit]
        def action(self, action, unit):
            self.actions.append((action, unit)); self.states[unit] = 'active' if action == 'start' else 'inactive'
        def worker(self, phase):
            self.phases.append(phase)
            if phase in self.fail: raise RuntimeError('injected ' + phase)
    return context, Backend(), old, identities


@pytest.mark.parametrize("read,expected", [(1, "FAILED_BEFORE_SWITCH"), (2, "FAILED_BEFORE_SWITCH"), (3, "ROLLED_BACK")])
def test_watchdog_change_during_queued_transaction_restores_previous_checkout(transaction, monkeypatch, read, expected):
    context, backend, old, identities = transaction
    sequence = iter(range(1, 4))
    def watchdogs():
        if next(sequence) == read:
            raise ValueError("manager watchdog changed")
        return activate.MANAGER_WATCHDOGS_OFF
    monkeypatch.setattr(activate, "require_manager_watchdogs_off", watchdogs)
    result = activate.transaction(context, backend)
    assert result['result'] == expected
    assert release.identity(old) == identities['old']
    assert result['restored_timers'] is True


def test_success_retains_whole_previous_tree_and_only_restores_original_timers(transaction):
    context, backend, old, ids = transaction
    backend.binding['cgroup'] = '/system.slice/test-ci-transaction.service'
    result = activate.transaction(context, backend)
    assert result['result'] == 'PASS' and result['previous_checkout'] == 'RETAINED_COMPLETE'
    assert (old / 'tracked.py').read_bytes() == b'target approved source'
    assert (context['exchanged'] / 'untracked-work/unique.txt').read_bytes() == b'irreplaceable'
    assert (context['exchanged'] / '.env').read_bytes() == b'preserved private configuration'
    assert backend.phases == ['pre', 'post']
    assert all(unit == activate.TIMERS[0] for action, unit in backend.actions if unit.endswith('.timer'))
    assert all(action in ('stop', 'start') for action, unit in backend.actions)


def test_failed_natural_ingest_refuses_before_any_action(transaction):
    context, backend, old, ids = transaction
    before = release.identity(old)
    backend.states['ar-local-daily.service'] = 'failed'
    result = activate.transaction(context, backend)
    assert result['result'] == 'FAILED_BEFORE_SWITCH'
    assert not any(action == 'stop' for action, unit in backend.actions)
    assert backend.phases == []
    assert release.identity(old) == before


@pytest.mark.parametrize('phase,expected', [('pre', 'FAILED_BEFORE_SWITCH'), ('post', 'ROLLED_BACK')])
def test_verifier_failure_restores_previous_identity_and_untracked_bytes(transaction, phase, expected):
    context, backend, old, ids = transaction; backend.fail = {phase}
    result = activate.transaction(context, backend)
    assert result['result'] == expected and release.identity(old) == ids['old']
    assert (old / 'untracked-work/unique.txt').read_bytes() == b'irreplaceable'
    assert backend.states[activate.TIMERS[0]] == 'active'
    if phase == 'post': assert backend.phases == ['pre', 'post', 'rollback-check', 'rollback']


def test_exchange_completed_but_fsync_readback_failed_is_rolled_back(transaction, monkeypatch):
    context, backend, old, ids = transaction
    real = release.exchange; calls = []
    def fail_after_exchange(*args):
        real(*args); calls.append(True)
        if len(calls) == 1: raise OSError('injected post-exchange fsync failure')
    monkeypatch.setattr(release, 'exchange', fail_after_exchange)
    assert activate.transaction(context, backend)['result'] == 'ROLLED_BACK'
    assert release.identity(old) == ids['old'] and len(calls) == 2


def test_unproven_rollback_keeps_coordination_stopped_and_no_terminal_claim(transaction):
    context, backend, old, ids = transaction; backend.fail = {'post', 'rollback-check'}
    with pytest.raises(RuntimeError, match='keep coordination stopped'):
        activate.transaction(context, backend)
    assert not (context['work'] / 'terminal.json').exists()
    assert backend.states[activate.TIMERS[0]] == 'inactive'


def test_resource_failure_after_exchange_requires_fresh_independent_finalizer(transaction, monkeypatch, tmp_path):
    context, backend, old, ids = transaction
    backend.binding['cgroup'] = '/system.slice/test-ci-transaction.service'
    state = tmp_path / 'ci-state'; state.mkdir(); (state / 'accepted').mkdir(); (state / 'completed').mkdir()
    monkeypatch.setattr(activate, 'STATE', state)
    context['previous'] = {'source_files': {'tracked.py': digest(b'previous approved source')}}
    failed = {'value': False}
    class Monitor:
        def __init__(self, fresh=False): self.fresh = fresh
        def check(self):
            if failed['value'] and not self.fresh: raise RuntimeError('whole-transaction host_swap_out_activity')
        def close(self): return {'result': 'PASS' if self.fresh else 'FAIL'}
    backend.monitor = Monitor(); backend.deadline = __import__('time').monotonic() + 1800
    backend.next_lease = 0; backend.finalizing = False
    backend.lease = lambda: activate.Native.lease(backend)
    original_native = activate.Native
    def worker(phase):
        backend.phases.append(phase)
        if phase == 'post': failed['value'] = True; backend.monitor.check()
        if phase.startswith('rollback'): original_native.rollback_guard(backend)
    backend.worker = worker
    with pytest.raises(RuntimeError, match='keep coordination stopped'):
        activate.transaction(context, backend)
    assert release.identity(old) == ids['new'] and not (context['work'] / 'terminal.json').exists()
    assert backend.states[activate.TIMERS[0]] == 'inactive'
    release.write(context['work'] / 'resources.json', {'result': 'FAIL', 'reason': 'host_swap_out_activity'})
    fresh = SimpleNamespace(binding=backend.binding, monitor=Monitor(fresh=True),
        action=backend.action, state=backend.state, rollback_guard=lambda: None,
        worker=lambda phase: backend.phases.append('fresh-' + phase))
    monkeypatch.setattr(activate, 'Native', lambda context, binding, finalizing: fresh)
    monkeypatch.setattr(activate, 'plan_context', lambda *args, **kwargs: context)
    monkeypatch.setattr(activate, 'finish_binding', lambda *args: None)
    monkeypatch.setattr(activate, 'properties', lambda unit, fields: {'ActiveState': backend.state(unit)})
    monkeypatch.setattr('pi_ci_resources.members', lambda group: {os.getpid()})
    # Queue/native admission is injected; actual finalizer filesystem decisions,
    # retained predecessor hashes/exchange, timer restoration and proof run.
    assert activate.finalize(context['id']) == 0
    assert release.identity(old) == ids['old']
    assert (old / 'untracked-work/unique.txt').read_bytes() == b'irreplaceable'
    assert backend.states[activate.TIMERS[0]] == 'active'
    result = release.read(state / 'completed' / (context['id'] + '.json'))
    assert result['result'] == 'ABORTED_RESTORED'
    assert result['acceptance'] == 'NOT_GRANTED_RUNTIME_RECHECK_REQUIRED'
    assert 'fresh-rollback-check' in backend.phases


def test_source_hash_inventory_detects_extra_changed_and_symlink_inputs(tmp_path):
    value, files = descriptor()
    for name, body in files.items():
        path = tmp_path / name; path.parent.mkdir(exist_ok=True, parents=True); path.write_bytes(body)
    release.descriptor(value, 'a' * 40, {'program.py': digest(files['program.py'])})
    release.verify_tree(tmp_path, value, lambda: None, trusted=False)
    (tmp_path / 'unapproved').write_bytes(b'extra')
    with pytest.raises(ValueError, match='extra'):
        release.verify_tree(tmp_path, value, lambda: None, trusted=False)
    (tmp_path / 'unapproved').unlink()
    (tmp_path / 'program.py').write_bytes(b'corrupted approved source')
    with pytest.raises(ValueError): release.verify_tree(tmp_path, value, lambda: None, trusted=False)


@pytest.mark.parametrize('name', ['../x', '/etc/passwd', '.git/hooks/post-checkout', '.git/objects/info/alternates'])
def test_release_rejects_external_paths_git_hooks_and_config(name):
    value, files = descriptor(); value['files'][name] = copy.deepcopy(value['files']['program.py'])
    with pytest.raises(ValueError): release.descriptor(value, 'a' * 40, {'program.py': digest(files['program.py'])})


def test_native_command_flags_preserved_while_runtime_timestamps_may_advance():
    value = {'type': 'a(sasasttttuii)', 'data': [['/usr/bin/python3', ['python3', '/source.py'], [], 0, 0, 0, 0, 0, 0, 0]]}
    changed = copy.deepcopy(value); changed['data'][0][3:] = [1, 2, 3, 4, 5, 1, 0]
    assert activate.execution_definition(value) == activate.execution_definition(changed)
    changed['data'][0][2] = ['privileged']
    assert activate.execution_definition(value) != activate.execution_definition(changed)
    changed['data'][0][3] = True
    with pytest.raises(ValueError): activate.execution_definition(changed)


def test_timer_configuration_ignores_only_next_elapse_and_binds_monotonic_cadence():
    value = {'TimersCalendar': '{ OnCalendar=*-*-* 00:30:00 ; next_elapse=Sat 2026-10-24 00:30:00 AEDT }',
             'TimersMonotonic': '{ OnBootUSec=15s ; next_elapse=15s }\n{ OnUnitInactiveUSec=30s ; next_elapse=2h }',
             'Persistent': 'yes'}
    later = {**value, 'TimersCalendar': value['TimersCalendar'].replace('24', '25'),
             'TimersMonotonic': value['TimersMonotonic'].replace('next_elapse=2h', 'next_elapse=3h')}
    before = activate.unit_properties_definition('fixed.timer', value)
    assert before == activate.unit_properties_definition('fixed.timer', later)
    changed = {**later, 'TimersMonotonic': later['TimersMonotonic'].replace('OnUnitInactiveUSec=30s', 'OnUnitInactiveUSec=90s')}
    assert before != activate.unit_properties_definition('fixed.timer', changed)
    with pytest.raises(ValueError, match='unknown native timer'):
        activate.unit_properties_definition('fixed.timer', {**value, 'TimersCalendar': 'ignored unknown schedule'})


def test_service_profile_uses_typed_native_execution_instead_of_human_pid_records():
    assert activate.unit_properties_definition('fixed.service', {'User': 'pi'}) == {'User': 'pi'}
    with pytest.raises(ValueError, match='transient state'):
        activate.unit_properties_definition('fixed.service', {'ExecStart': '{ path=/usr/bin/python3 ; pid=42 ; status=0 }'})


def test_core_services_execute_the_tree_whose_release_is_accepted():
    profile = {'unit_properties': {}, 'unit_native': {}}
    for unit, script in [('ar-local-dashboard.service', 'cdr_dashboard_server.py'),
                         ('ar-local-daily.service', 'pi_daily_sync.py'),
                         ('ar-local-ingest-now.service', 'pi_daily_sync.py')]:
        profile['unit_properties'][unit] = {'WorkingDirectory': str(activate.PRODUCTION)}
        # Both direct and fixed queue-wrapped forms retain the exact script token.
        argv = ['/usr/bin/python3', str(activate.PRODUCTION / script)]
        if unit != 'ar-local-dashboard.service':
            argv = ['/usr/bin/python3', '/usr/local/lib/shared-pi-queue/pi_shared_queue.py', 'run', '--', *argv]
        profile['unit_native'][unit] = {'ExecStartEx': {'type': 'a(sasasttttuii)',
            'data': [[argv[0], argv, [], 0, 0, 0, 0, 0, 0, 0]]}}
    activate.require_core_paths(profile)
    stale = copy.deepcopy(profile)
    stale['unit_properties']['ar-local-dashboard.service']['WorkingDirectory'] = '/srv/old-release'
    with pytest.raises(ValueError, match='production working directory'): activate.require_core_paths(stale)
    for script in ['/srv/old-release/cdr_dashboard_server.py',
                   '/bin/sh -c ' + str(activate.PRODUCTION / 'cdr_dashboard_server.py')]:
        stale = copy.deepcopy(profile)
        stale['unit_native']['ar-local-dashboard.service']['ExecStartEx']['data'][0][1][-1] = script
        with pytest.raises(ValueError, match='production script'): activate.require_core_paths(stale)


def test_code_only_deploy_refuses_existing_or_still_loaded_predecessor_archive_pin(tmp_path, monkeypatch):
    pin = tmp_path / 'archive-pin.conf'; monkeypatch.setattr(activate, 'ARCHIVE_PIN', pin)
    context = {'profile': {}}
    activate.require_code_only_profile(context)
    pin.write_bytes(b'protected exact predecessor launcher')
    with pytest.raises(ValueError, match='atomic retire/exchange/reload'):
        activate.require_code_only_profile(context)
    pin.unlink()
    context['profile'] = {'unit_native': {'ar-local-daily.service': {'ExecStartEx': {
        'type': 'a(sasasttttuii)', 'data': [['python3', ['python3', '/protected/pi_payload_archive_launcher.py'], []]]}}}}
    with pytest.raises(ValueError, match='atomic retire/exchange/reload'):
        activate.require_code_only_profile(context)


def test_real_worker_launcher_has_private_pid_ro_sources_and_fixed_privilege_drop(tmp_path, monkeypatch, portable_writes):
    work = tmp_path / 'transaction'; work.mkdir()
    source = tmp_path / 'sealed-source'; source.mkdir()
    context = {'id': 'a' * 64, 'work': work, 'stage': tmp_path / 'stage',
               'sealed': {'source_root': str(source), 'operation_root': str(tmp_path)}}
    import hashlib
    plans = tmp_path / 'plans'; plans.mkdir()
    bodies = {'.activation.json': b'{"sealed":1}', '.previous.json': b'{"previous":1}'}
    for suffix, body in bodies.items():
        (plans / ('a' * 64 + suffix)).write_bytes(body); (plans / ('a' * 64 + suffix)).chmod(0o400)
    context['plan'] = {'sealed_manifest_sha256': hashlib.sha256(bodies['.activation.json']).hexdigest(),
                       'predecessor_manifest_sha256': hashlib.sha256(bodies['.previous.json']).hexdigest()}
    monkeypatch.setattr(activate, 'PLANS', plans)
    monkeypatch.setattr(activate.release, 'protected', lambda path, **kw: Path(path))
    monkeypatch.setattr(activate, 'approved_interpreter', lambda sealed: '/usr/bin/python3')
    native = activate.Native.__new__(activate.Native)
    native.context = context; native.binding = {'cgroup': '/system.slice/fixed-ci.service'}
    native.pi = SimpleNamespace(pw_uid=1000, pw_gid=1000); native.finalizing = False
    native.guard = native.rollback_guard = lambda: None; native.monitor = object()
    monkeypatch.setattr(os, 'chown', lambda *args: None, raising=False)
    real_stat = Path.stat
    monkeypatch.setattr(Path, 'stat', lambda path, **kw: SimpleNamespace(st_ino=123)
        if path.as_posix().startswith('/proc/self/ns/') else real_stat(path, **kw))
    calls = []
    def worker(argv, binding, guard, output, observer):
        calls.append(argv)
        (work / 'worker-pre/result.json').write_text(json.dumps({'result': 'PASS', 'phase': 'pre'}))
    monkeypatch.setattr(activate, 'monitored_worker', worker)
    assert native.worker('pre')['result'] == 'PASS'
    argv = calls[0]
    assert '--unshare-pid' in argv and '--unshare-user' not in argv and '--cap-add' not in argv
    assert argv[argv.index('--ro-bind'):argv.index('--ro-bind') + 3] == ['--ro-bind', '/', '/']
    assert all(option in argv for option in ('--no-new-privs', '--bounding-set=-all', '--inh-caps=-all', '--ambient-caps=-all', '--clear-groups'))
    assert argv[argv.index('/usr/bin/python3') + 1:][:3] == ['-I', '-B', '/worker.py']
    assert '/namespace.json' in argv and 'GIT_CONFIG_VALUE_0' in argv
    # Root-only 0400 manifests reach the unprivileged worker as verified 0444 copies.
    for target, body in (('/sealed.json', bodies['.activation.json']), ('/previous.json', bodies['.previous.json'])):
        copy = Path(argv[argv.index(target) - 1])
        assert copy.parent == work and copy.read_bytes() == body and copy.stat().st_mode & 0o777 == 0o444
    assert not any('PYTHONPATH' in token or 'LD_PRELOAD' in token for token in argv)


@pytest.mark.parametrize('repo', ['/srv/ar local/repo', '/srv/ar; echo injection/repo', "/srv/ar'$(echo injection)/repo"])
def test_verifier_path_is_one_literal_shell_argument_without_executing_it(repo):
    script = legacy._post_start_shell(repo)
    command = shlex.split(script[script.index('/usr/bin/python3 '):])
    assert command[:2] == ['/usr/bin/python3', repo + '/verify_local.py']
    assert command[2] == '--base-url=http://127.0.0.1:8808/'
    for name in ('ar-local-daily.service', 'ar-local-ingest-now.service'):
        unit = (Path(__file__).resolve().parents[1] / 'deploy/pi' / name).read_text()
        line = next(line for line in unit.splitlines() if line.startswith('ExecStartPost=/bin/sh'))
        assert '{{AR_LOCAL_REPO}}' not in line
        decoded = shlex.split(line.split('=', 1)[1])[2].replace('$$', '$').replace('%%', '%')
        assert decoded == legacy._post_start_shell(repo, working_directory=True)


def test_legacy_native_reads_are_parallel_bounded_and_keep_ex_flags(monkeypatch):
    argv = shlex.split(legacy._ingest_definition_script('DAILY', 'ar-local-daily.service').removesuffix('; '))
    code = argv[-1]; calls = []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps({'type': 'a(sasasttttuii)', 'data': [['flags-retained']]}))
    monkeypatch.setattr('subprocess.run', run)
    namespace = {}; exec(compile(code, 'actual-remote-native-read-program', 'exec'), namespace)
    assert len(calls) == 13 and all(options['timeout'] == 4 and options['shell'] is False for _, options in calls)
    native = [command for command, _ in calls if command[0] == 'busctl']
    assert len(native) == 8 and all('--timeout=3' in command for command in native)
    assert any(command[-1] == 'ExecStopPostEx' for command in native)


def test_restricted_client_mismatch_never_activates(monkeypatch):
    calls = []
    monkeypatch.setattr(client, 'call', lambda command, **kwargs: calls.append(command) or {'result': 'APPROVED_PLAN'})
    args = SimpleNamespace(allow_empty_rates=False, dry_run=False, deploy=True, approved_plan='a' * 64)
    with pytest.raises(ValueError, match='differs'):
        client.execute(args, host='ar-local-pi5', expected_commit='b' * 40, canary_sha256='c' * 64, canary_tag='canary-approved')
    assert calls == ['check ' + 'a' * 64]


def test_restricted_client_never_sends_shell_scripts_or_owner_identity(monkeypatch):
    calls = []
    monkeypatch.setattr(client.subprocess, 'run', lambda argv, **kw: calls.append((argv, kw)) or SimpleNamespace(stdout='{"result":"OBSERVED"}'))
    assert client.call('status', host='ar-local-pi5')['result'] == 'OBSERVED'
    assert calls[0][0][-2:] == ['ar-local-pi5', 'status'] and calls[0][1]['shell'] is False
    for text in ('status; id', 'bash -c status', 'activate ../x'):
        with pytest.raises(ValueError): client.call(text, host='ar-local-pi5')


@pytest.mark.parametrize('version', [True, False, 2.0, '2', None])
def test_v2_plan_rejects_noninteger_schema_before_any_other_reads(monkeypatch, version):
    keys = {'schema_version', 'scope', 'target_commit', 'previous_commit', 'expires_at',
            'sealed_manifest_sha256', 'recovery_approval_sha256', 'adapter_sha256', 'runtime_profile_sha256',
            'release_manifest_sha256', 'predecessor_manifest_sha256', 'canary_manifest_sha256', 'canary_release_tag'}
    value = dict.fromkeys(keys, 'x'); value['schema_version'] = version
    monkeypatch.setattr(release, 'read', lambda *args: value)
    with pytest.raises(ValueError, match='invalid immutable'):
        activate.plan_context('a' * 64)


@pytest.mark.skipif(os.name != 'posix', reason='openat dir_fd/no-follow qualification runs on Linux')
@pytest.mark.parametrize('mutation', ['none', 'changed_bytes', 'symlink', 'fifo', 'raced_symlink'])
def test_untrusted_input_is_only_read_beneath_held_fds_and_never_executed(tmp_path, monkeypatch, mutation):
    value, files = descriptor()
    source = tmp_path / 'input'; source.mkdir()
    target = tmp_path / 'root-stage'
    for name, body in files.items():
        path = source / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(body)
    outside = tmp_path / 'outside-private'; outside.write_bytes(b'never copy this unapproved data')
    if mutation == 'changed_bytes': (source / 'program.py').write_bytes(b'wrong bytes')
    if mutation in ('symlink', 'fifo'):
        (source / 'program.py').unlink()
        if mutation == 'symlink': (source / 'program.py').symlink_to(outside)
        else: os.mkfifo(source / 'program.py')
    real_open = os.open
    if mutation == 'raced_symlink':
        def raced(path, flags, *args, **kwargs):
            if path == 'program.py' and kwargs.get('dir_fd') is not None:
                (source / 'program.py').unlink(); (source / 'program.py').symlink_to(outside)
            return real_open(path, flags, *args, **kwargs)
        monkeypatch.setattr(os, 'open', raced)
    monkeypatch.setattr(release, 'protected', lambda path, **kwargs: path)
    real_verify = release.verify_tree
    monkeypatch.setattr(release, 'verify_tree', lambda root, value, guard: real_verify(root, value, guard, trusted=False))
    if mutation == 'none':
        release.stage_input(source, target, value, lambda: None)
        assert (target / 'program.py').read_bytes() == files['program.py']
    else:
        with pytest.raises((ValueError, OSError)): release.stage_input(source, target, value, lambda: None)
        assert target.stat().st_mode & 0o777 == 0o700
    assert outside.read_bytes() == b'never copy this unapproved data'


@pytest.mark.skipif(os.name != 'posix', reason='native POSIX directory umask semantics')
def test_materialized_nested_release_is_traversable_with_umask_0077(tmp_path, monkeypatch):
    import stat
    value, files = descriptor()
    files['package/nested/module.py'] = b'VALUE = 42\n'
    value['files']['package/nested/module.py'] = {'sha256': digest(files['package/nested/module.py']), 'bytes': 11, 'mode': 0o444}
    source = tmp_path / 'source'; source.mkdir()
    for name, body in files.items():
        path = source / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(body)
    monkeypatch.setattr(release, 'protected', lambda path, **kwargs: path)
    actual = release.verify_tree
    monkeypatch.setattr(release, 'verify_tree', lambda root, value, guard: actual(root, value, guard, trusted=False))
    destination = tmp_path / 'release'
    previous = os.umask(0o077)
    try: release.materialize(source, destination, value, lambda: None)
    finally: os.umask(previous)
    for directory, _, _ in os.walk(destination): assert stat.S_IMODE(Path(directory).stat().st_mode) == 0o755
    assert (destination / 'package/nested/module.py').read_bytes() == b'VALUE = 42\n'


def test_commissioned_runtime_before_first_acceptance_is_reported_but_never_accepted(tmp_path, monkeypatch):
    (tmp_path / 'accepted').mkdir()
    monkeypatch.setattr(snapshot, 'STATE', tmp_path)
    monkeypatch.setattr(snapshot.release, 'read', lambda path, *a: {'schema': 'runtime'})
    checked = []
    monkeypatch.setattr(snapshot, 'check_profile', lambda profile: checked.append(profile))
    value = snapshot.snapshot()
    assert checked and value['result'] == 'COMMISSIONED_NOT_ACCEPTED'
    with pytest.raises(ValueError):
        snapshot.check_snapshot(value, 'a' * 40)


def test_verifier_runs_under_the_sealed_suite_interpreter(tmp_path):
    import hashlib, sys
    binary = Path(sys.executable).resolve()
    proof = {'python': {'path': str(Path(sys.executable).absolute()),
                        'sha256': hashlib.sha256(binary.read_bytes()).hexdigest()}}
    (tmp_path / 'pytest-suite.json').write_text(json.dumps(proof))
    sealed = {'operation_root': str(tmp_path)}
    assert activate.approved_interpreter(sealed) == proof['python']['path']
    proof['python']['sha256'] = '0' * 64
    (tmp_path / 'pytest-suite.json').write_text(json.dumps(proof))
    with pytest.raises(ValueError, match='changed since the canary'):
        activate.approved_interpreter(sealed)
    (tmp_path / 'pytest-suite.json').write_text(json.dumps({'python': {'path': 'python3', 'sha256': 'a' * 64}}))
    with pytest.raises(ValueError, match='not recorded'):
        activate.approved_interpreter(sealed)


@pytest.mark.parametrize('phase,required', [('pre', True), ('post', True), ('rollback-check', False), ('rollback', False)])
def test_forward_verification_requires_dropbehind_reads(monkeypatch, phase, required):
    import contextlib, sys, types
    import pi_ci_worker as worker
    entered = []
    @contextlib.contextmanager
    def require():
        entered.append(True); yield
    monkeypatch.setitem(sys.modules, 'pi_cdr_quality_read_io', types.SimpleNamespace(require_dropbehind_reads=require))
    monkeypatch.setattr(worker, 'boundary', lambda *a: None)
    monkeypatch.setattr(worker, '_verify', lambda *a: {'result': 'PASS'})
    assert worker.verify(phase, None, None, None, None) == {'result': 'PASS'}
    assert bool(entered) is required


@pytest.mark.parametrize('hour,minute,allowed', [(3, 0, False), (3, 29, False), (3, 30, True), (21, 59, True), (22, 0, True), (0, 29, True), (0, 30, False)])
def test_deployment_window_opens_at_0330(monkeypatch, hour, minute, allowed):
    from datetime import datetime as real, timezone, timedelta
    from zoneinfo import ZoneInfo
    local = real(2026, 11, 7, hour, minute, tzinfo=ZoneInfo('Australia/Hobart'))
    class Clock(real):
        @classmethod
        def now(cls, tz=None): return local.astimezone(tz)
    monkeypatch.setattr(activate, 'datetime', Clock)
    native = activate.Native.__new__(activate.Native)
    native.deadline = float('inf'); native.lease = lambda: None
    native.context = {'plan': {'expires_at': (local + timedelta(hours=1)).astimezone(timezone.utc).isoformat()}}
    if allowed:
        native.guard()
    else:
        with pytest.raises(RuntimeError, match='protected 00:30-03:30'):
            native.guard()


@pytest.mark.parametrize('location', ['/home/pi/venv/bin/python3', '/root/py/bin/python3', '/run/py/python3', '/tmp/py/python3'])
def test_interpreter_hidden_from_the_verifier_is_refused_before_consumption(tmp_path, monkeypatch, location):
    import hashlib
    (tmp_path / 'pytest-suite.json').write_text(json.dumps({'python': {'path': location, 'sha256': 'a' * 64}}))
    monkeypatch.setattr(activate.Path, 'resolve', lambda self, strict=False: self)
    with pytest.raises(ValueError, match='hidden from the verifier'):
        activate.approved_interpreter({'operation_root': str(tmp_path)})
