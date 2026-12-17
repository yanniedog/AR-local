"""Adversarial protocol and privilege-boundary tests; no Pi or sudo execution."""
import hashlib
import json
import stat
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import pi_ci_access as ci


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


def digest(body):
    return hashlib.sha256(body).hexdigest()


def approved_plan(monkeypatch):
    now = datetime(2026, 10, 24, 3, tzinfo=timezone.utc)
    proofs = {name: encoded({"retained_receipt": name}) for name in
              ("raw_archive", "system_image", "restore_proof", "boot_structure_proof")}
    recovery = encoded({"schema_version": 1, "result": "PASS", "evidence": {
        name: {"path": "/var/lib/ar-local-ci/recovery/" + name + ".json", "sha256": digest(body)}
        for name, body in proofs.items()}})
    manifest = encoded({"schema": "actual-sealed-manifest-validated-by-adapter"})
    adapter = b"# independently reviewed privilege-separated adapter\n"
    plan = {"schema_version": 1, "scope": "activate-sealed-d027", "target_commit": "a" * 40,
            "previous_commit": "b" * 40, "expires_at": (now + timedelta(hours=2)).isoformat(),
            "sealed_manifest_sha256": digest(manifest), "recovery_approval_sha256": digest(recovery),
            "adapter_sha256": digest(adapter)}
    files = {ci.ADAPTER: adapter, **{Path("/var/lib/ar-local-ci/recovery/" + name + ".json"): body
                                    for name, body in proofs.items()}}

    def install(value):
        body = encoded(value)
        plan_id = digest(body)
        files.update({ci.PLANS / (plan_id + ".json"): body,
                      ci.PLANS / (plan_id + ".activation.json"): manifest,
                      ci.PLANS / (plan_id + ".recovery.json"): recovery})
        return plan_id

    monkeypatch.setattr(ci, "trusted_bytes", lambda path, **kwargs: files[path])
    return plan, now, files, install


def test_only_exact_protocol_commands():
    assert ci.parse_command("status") == {"action": "status"}
    assert ci.parse_command("activate " + "a" * 64) == {"action": "activate", "plan": "a" * 64}


@pytest.mark.parametrize("command", ["", " status", "status\n", "status; id", "status && id",
    "$(id)", "`id`", "bash", "sh -c status", "sudo -n sh", "scp -t /tmp/x", "sftp", "env",
    "activate ../etc/passwd", "activate " + "a" * 40, "activate " + "A" * 64,
    "activate " + "a" * 64 + "\n", "activate " + "a" * 64 + " --source /tmp/x"])
def test_reject_shell_expansion_paths_and_file_transfer(command):
    with pytest.raises(ValueError):
        ci.parse_command(command)


@pytest.mark.parametrize("value", [None, [], True, {"action": "status", "command": "id"},
    {"action": "activate", "plan": 1}, {"action": "activate", "plan": "../x"},
    {"action": "activate", "plan": "a" * 64, "env": {"PYTHONPATH": "/tmp"}}])
def test_json_cannot_supply_paths_commands_or_environment(value):
    with pytest.raises(ValueError):
        ci.request_from_json(json.dumps(value))


def test_plan_binds_manifest_recovery_receipts_and_fixed_adapter(monkeypatch):
    plan, now, files, install = approved_plan(monkeypatch)
    plan_id = install(plan)
    assert ci.validate_plan(plan_id, now=now) == plan
    files[ci.ADAPTER] = b"modified adapter"
    with pytest.raises(ValueError, match="digest differs"):
        ci.validate_plan(plan_id, now=now)


@pytest.mark.parametrize("mutation", [
    {"scope": "root-shell"}, {"source": "/tmp/attacker"}, {"target_commit": "main"},
    {"expires_at": "2026-10-24T03:00:00+00:00"}, {"expires_at": "2026-10-24T03:15:00+00:00"},
    {"expires_at": "2026-10-25T03:00:00+00:00"}, {"expires_at": "2026-10-24T05:00:00"},
])
def test_plan_rejects_expiry_broad_scope_and_arbitrary_source(monkeypatch, mutation):
    plan, now, files, install = approved_plan(monkeypatch)
    plan.update(mutation)
    with pytest.raises(ValueError):
        ci.validate_plan(install(plan), now=now)


@pytest.mark.parametrize("suffix", [".json", ".activation.json", ".recovery.json"])
def test_changed_plan_or_evidence_is_rejected(monkeypatch, suffix):
    plan, now, files, install = approved_plan(monkeypatch)
    plan_id = install(plan)
    files[ci.PLANS / (plan_id + suffix)] += b" "
    with pytest.raises(ValueError, match="digest differs"):
        ci.validate_plan(plan_id, now=now)


def test_recovery_requires_all_evidence_and_checks_each_hash(monkeypatch):
    plan, now, files, install = approved_plan(monkeypatch)
    plan_id = install(plan)
    files[Path("/var/lib/ar-local-ci/recovery/boot_structure_proof.json")] = b"changed proof"
    with pytest.raises(ValueError, match="digest differs"):
        ci.validate_plan(plan_id, now=now)
    with pytest.raises(ValueError, match="complete offsite"):
        ci.validate_recovery(encoded({"schema_version": 1, "result": "PASS", "evidence": {}}))


def test_no_adapter_means_no_claim_or_worker(monkeypatch):
    monkeypatch.setattr(ci, "load_runtime", lambda: (_ for _ in ()).throw(FileNotFoundError("adapter missing")))
    monkeypatch.setattr(ci.os, "open", lambda *args: pytest.fail("no root write before admission"))
    monkeypatch.setattr(ci, "run", lambda *args, **kwargs: pytest.fail("no worker before admission"))
    with pytest.raises(FileNotFoundError, match="adapter missing"):
        ci.activate("a" * 64)


def test_root_bootstrap_and_retained_queue_have_only_fixed_executable_arguments():
    argv = ci.activation_argv("a" * 64)
    assert argv[-8:] == ['/usr/bin/sudo', '-n', '--', '/usr/bin/python3', '-I', ci.CONTROL, '--worker', 'a' * 64]
    assert '/usr/local/lib/shared-pi-queue/pi_shared_queue.py' in argv
    for property in ("User=pi", "Group=pi", "NoNewPrivileges=no", "ProtectSystem=strict", "ProtectHome=yes",
                     "ProtectControlGroups=yes", "KillMode=control-group", "TimeoutStopSec=900"):
        assert "--property=" + property in argv


def test_login_subprocess_never_uses_a_shell_or_caller_environment(monkeypatch):
    calls = []
    monkeypatch.setattr(ci.subprocess, "run", lambda argv, **kwargs:
                        calls.append((argv, kwargs)) or SimpleNamespace(returncode=0))
    assert ci.login_main(["-c", "status"]) == 0
    argv, options = calls[0]
    assert argv == ["/usr/bin/sudo", "-n", "--", ci.CONTROL]
    assert options["shell"] is False
    assert options["env"] == ci.ENV
    assert json.loads(options["input"]) == {"action": "status"}


@pytest.mark.parametrize("argv", [[], ["-l"], ["-c", "status", "extra"], ["--help"]])
def test_interactive_login_is_denied(argv):
    with pytest.raises(ValueError):
        ci.login_main(argv)


def test_replayed_plan_does_not_launch_worker(monkeypatch, tmp_path):
    # Exercise POSIX exclusive-creation semantics on Windows without claiming
    # to test its unavailable O_NOFOLLOW support. Linux ownership tests differ.
    if not hasattr(ci.os, "O_NOFOLLOW"):
        monkeypatch.setattr(ci.os, "O_NOFOLLOW", 0, raising=False)
    plan_id = "a" * 64
    monkeypatch.setattr(ci, 'load_runtime', lambda: {'pi_ci_activate': SimpleNamespace(
        plan_context=lambda value: {'plan': {'target_commit': 'b' * 40}}, require_code_only_profile=lambda _: None,
        require_manager_watchdogs_off=lambda: {'RuntimeWatchdogUSec': '0', 'RebootWatchdogUSec': '0'})})
    monkeypatch.setattr(ci, "require_root_path", lambda *args, **kwargs: None)
    monkeypatch.setattr(ci, "STATE", tmp_path)
    (tmp_path / (plan_id + ".claimed.json")).write_text("retained ambiguous transaction")
    monkeypatch.setattr(ci, "run", lambda *args, **kwargs: pytest.fail("no replay"))
    with pytest.raises(FileExistsError):
        ci.activate(plan_id)


@pytest.mark.parametrize("uid,mode,links", [(1000, stat.S_IFREG | 0o444, 1),
    (0, stat.S_IFREG | 0o664, 1), (0, stat.S_IFREG | 0o446, 1),
    (0, stat.S_IFLNK | 0o777, 1), (0, stat.S_IFREG | 0o444, 2)])
def test_trusted_file_rejects_nonroot_writable_symlink_and_hardlink(monkeypatch, tmp_path, uid, mode, links):
    path = tmp_path / "plan.json"
    def info(entry):
        if entry == path:
            return SimpleNamespace(st_uid=uid, st_mode=mode, st_nlink=links)
        return SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755, st_nlink=1)
    monkeypatch.setattr(Path, "lstat", info)
    with pytest.raises(ValueError):
        ci.require_root_path(path)


def test_writable_ancestor_is_rejected_even_if_leaf_is_root_owned(monkeypatch, tmp_path):
    path = tmp_path / "plan.json"
    def info(entry):
        if entry == path:
            return SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o444, st_nlink=1)
        return SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | (0o775 if entry == tmp_path else 0o755), st_nlink=1)
    monkeypatch.setattr(Path, "lstat", info)
    with pytest.raises(ValueError, match="exclusively root"):
        ci.require_root_path(path)


def test_status_does_not_claim_verified_deployment_or_expose_environment(monkeypatch, tmp_path):
    # Hermetic: the host's real /etc/ar-local/ci-runtime.json may exist or be
    # unreadable (Pi canary user); this test covers the uncommissioned path.
    monkeypatch.setattr(ci, "RUNTIME", tmp_path / "ci-runtime.json")
    calls = []
    monkeypatch.setattr(ci, "run", lambda argv, **kwargs:
                        calls.append(argv) or SimpleNamespace(returncode=0, stdout="LoadState=loaded\nActiveState=active\n"))
    result = ci.status()
    assert result["deployment_acceptance"] == "NOT_ASSESSED"
    assert set(result["units"]) == set(ci.UNITS)
    assert len(calls) == len(ci.UNITS)
    assert all("Environment" not in " ".join(argv) for argv in calls)


def test_uncommissioned_installation_cannot_admit_worker_or_write(monkeypatch):
    monkeypatch.setattr(ci, 'trusted_bytes', lambda *args: b'{"schema":"ar-local-ci-runtime-v1"}')
    monkeypatch.setattr(ci, "run", lambda *args, **kwargs: pytest.fail("foundation cannot launch worker"))
    with pytest.raises(ValueError, match="complete commissioned"):
        ci.activate("a" * 64)


@pytest.mark.parametrize('version', [True, False, 1.0, '1', None])
def test_root_approvals_require_exact_integer_schema_version(monkeypatch, version):
    plan, now, files, install = approved_plan(monkeypatch)
    plan['schema_version'] = version
    with pytest.raises(ValueError, match='deployment plan'):
        ci.validate_plan(install(plan), now=now)
    recovery = {'schema_version': version, 'result': 'PASS', 'evidence': {}}
    with pytest.raises(ValueError, match='recovery approval'):
        ci.validate_recovery(encoded(recovery))


def test_installer_entrypoint_rejects_before_payload_import_or_install(tmp_path):
    import os
    import shutil
    if os.name != 'posix' or not Path('/usr/bin/python3').exists() or not shutil.which('bash'):
        pytest.skip('actual POSIX bash installer entrypoint is qualified on Linux')
    source = Path(__file__).resolve().parents[1] / 'deploy/pi/install-ci-access.sh'
    fixture = tmp_path / 'install-ci-access.sh'
    fixture.write_bytes(source.read_bytes())
    (tmp_path / 'pi_ci_access.py').write_text("raise RuntimeError('PAYLOAD_IMPORTED_UNSAFELY')\n")
    # Missing/unprotected staging approval guarantees the pure trust validator
    # rejects. Even a regression skipping it encounters the sentinel exception
    # before any installation command; no real destination can be modified.
    response = subprocess.run(['bash', str(fixture), '--install', str(tmp_path / 'recovery.json'),
        'a' * 64, str(tmp_path / 'staging.json'), 'b' * 64], capture_output=True, text=True, timeout=15)
    assert response.returncode != 0
    assert 'staged files must be read-only and exclusively root controlled' in response.stderr
    assert 'PAYLOAD_IMPORTED_UNSAFELY' not in response.stdout + response.stderr
    assert 'Explicit installation requires root' not in response.stderr


@pytest.mark.skipif(os.name != 'posix', reason='native POSIX umask authority publication')
def test_authority_is_public_readonly_under_umask_0077_without_real_worker(tmp_path, monkeypatch):
    state = tmp_path / 'state'; state.mkdir(); (state / 'authority').mkdir()
    monkeypatch.setattr(ci, 'STATE', state)
    plan = {'target_commit': 'a' * 40, 'expires_at': '2026-10-24T20:00:00+00:00',
            'runtime_profile_sha256': 'b' * 64, 'adapter_sha256': 'c' * 64}
    monkeypatch.setattr(ci, 'load_runtime', lambda: {'pi_ci_activate': SimpleNamespace(
        plan_context=lambda _: {'plan': plan}, require_code_only_profile=lambda _: None,
        require_manager_watchdogs_off=lambda: {'RuntimeWatchdogUSec': '0', 'RebootWatchdogUSec': '0'})})
    monkeypatch.setattr(ci, 'require_root_path', lambda *args, **kwargs: None)
    monkeypatch.setattr(ci, 'trusted_bytes', lambda *args: b'reviewed installed control')
    calls = []
    monkeypatch.setattr(ci, 'run', lambda argv, **kwargs: calls.append(argv) or SimpleNamespace(returncode=0))
    previous = os.umask(0o077)
    try: result = ci.activate('d' * 64)
    finally: os.umask(previous)
    authority = state / 'authority' / ('d' * 64 + '.json')
    assert stat.S_IMODE(authority.stat().st_mode) == 0o444
    observed = json.loads(authority.read_bytes())
    assert observed['plan'] == 'd' * 64 and observed['scope'] == 'activate-immutable-d027'
    assert result['result'] == 'WORKER_COMPLETED' and len(calls) == 1


@pytest.fixture
def staging_validator(monkeypatch, tmp_path):
    """Exercise the actual inline validator with simulated POSIX ownership.

    No untrusted payload is imported. File bytes are real; metadata is injected
    so the root-only ownership contract is testable in unprivileged Linux CI and
    Windows, without claiming native installation or filesystem acceptance.
    """
    script = (Path(__file__).resolve().parents[1] / "deploy/pi/install-ci-access.sh").read_text()
    code = script.split("<<'TRUST_PY'\n", 1)[1].split("\nTRUST_PY", 1)[0]
    namespace = {"__name__": "ci_staging_validator_test"}
    exec(compile(code, "installer-inline-trust-validator", "exec"), namespace)
    installer = tmp_path / "install-ci-access.sh"
    payload = tmp_path / "pi_ci_access.py"
    installer.write_bytes(b"# reviewed installer bytes\n")
    payload.write_bytes(b"raise RuntimeError('payload must never execute during trust validation')\n")
    approval = tmp_path / "staging-approval.json"
    approval.write_bytes(encoded({"schema_version": 2, "account": "ar-local-ci",
        "ssh_connections": [{"host": "runner.test", "addr": "192.0.2.9", "laddr": "192.0.2.10", "lport": 22}],
        "source_commit": "a" * 40, "files": {
        installer.name: digest(installer.read_bytes()), payload.name: digest(payload.read_bytes())}}))
    files = {installer, payload, approval}
    overrides = {}

    def metadata(entry):
        default = {"st_uid": 0, "st_mode": stat.S_IFREG | 0o444 if entry in files else stat.S_IFDIR | 0o755,
                   "st_nlink": 1, "st_size": len(entry.read_bytes()) if entry in files else 0}
        return SimpleNamespace(**(default | overrides.get(entry, {})))

    monkeypatch.setattr(Path, "lstat", metadata)
    real_os = namespace["os"]
    namespace["os"] = SimpleNamespace(path=real_os.path, open=real_os.open, fdopen=real_os.fdopen,
        O_RDONLY=real_os.O_RDONLY, O_NOFOLLOW=getattr(real_os, "O_NOFOLLOW", 0),
        fstat=lambda fd: SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o444,
                                        st_nlink=1, st_size=real_os.fstat(fd).st_size))
    return namespace["validate_staging"], installer, payload, approval, overrides


def test_protected_staging_validates_bytes_without_importing_payload(staging_validator):
    validate, installer, payload, approval, overrides = staging_validator
    validate(str(installer), str(approval), digest(approval.read_bytes()))


@pytest.mark.parametrize("which,changes", [
    ("installer", {"st_uid": 1000}), ("payload", {"st_uid": 1000}),
    ("installer", {"st_mode": stat.S_IFREG | 0o644}),
    ("payload", {"st_mode": stat.S_IFREG | 0o444 | 0o020}),
    ("payload", {"st_mode": stat.S_IFLNK | 0o777}), ("payload", {"st_nlink": 2}),
    ("ancestor", {"st_uid": 1000}), ("ancestor", {"st_mode": stat.S_IFDIR | 0o775}),
    ("approval", {"st_mode": stat.S_IFREG | 0o644}),
])
def test_untrusted_staging_cannot_be_imported_or_installed(staging_validator, which, changes):
    validate, installer, payload, approval, overrides = staging_validator
    target = {"installer": installer, "payload": payload, "approval": approval, "ancestor": installer.parent}[which]
    overrides[target] = changes
    with pytest.raises(ValueError):
        validate(str(installer), str(approval), digest(approval.read_bytes()))


@pytest.mark.parametrize("which", ["installer", "payload"])
def test_staged_bytes_must_match_independent_review(staging_validator, which):
    validate, installer, payload, approval, overrides = staging_validator
    (installer if which == "installer" else payload).write_bytes(b"unreviewed replacement\n")
    with pytest.raises(ValueError, match="differ from independent review"):
        validate(str(installer), str(approval), digest(approval.read_bytes()))


def test_approval_itself_is_bound_to_external_operator_hash(staging_validator):
    validate, installer, payload, approval, overrides = staging_validator
    with pytest.raises(ValueError, match="approval hash differs"):
        validate(str(installer), str(approval), "0" * 64)


@pytest.mark.parametrize("path", ["/root/recovery/raw.json", "/home/pi/raw.json", "/run/user/1000/raw.json"])
def test_recovery_evidence_hidden_from_activation_is_refused(path):
    approval = {"schema_version": 1, "result": "PASS", "evidence": {
        name: {"path": "/var/lib/ar-local-ci/recovery/" + name + ".json", "sha256": "a" * 64}
        for name in ("raw_archive", "system_image", "restore_proof", "boot_structure_proof")}}
    approval["evidence"]["raw_archive"]["path"] = path
    with pytest.raises(ValueError, match="outside /home"):
        ci.validate_recovery(json.dumps(approval).encode())


@pytest.mark.parametrize("args", [[], ["-c"], ["-c", "id"], ["-c", "status\n"], ["-c", "status", "x"],
                                  ["-c", "activate " + "0" * 64], ["-c", "check " + "1" * 64],
                                  ["-c", "internal-sftp"], ["-c", "status; id"]])
def test_watchdog_login_never_accepts_a_plan_or_shell(monkeypatch, args):
    monkeypatch.setattr(ci.sys, "argv", ["/usr/local/sbin/ar-local-watchdog-login", *args])
    monkeypatch.setattr(ci.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected subprocess"))
    monkeypatch.setattr(ci, "parse_command", lambda *a: pytest.fail("deployment parser reached"))
    assert ci.main() == 2


def test_watchdog_only_forwards_a_fixed_status_operation(monkeypatch):
    monkeypatch.setattr(ci.sys, "argv", ["/usr/local/sbin/ar-local-watchdog-login", "-c", "status"])
    calls = []

    def invoke(command, **kw):
        calls.append(command)
        assert kw["stdin"] == ci.subprocess.DEVNULL and "input" not in kw
        assert kw["env"] == ci.ENV and kw["cwd"] == "/" and kw["shell"] is False
        return SimpleNamespace(returncode=7)

    monkeypatch.setattr(ci.subprocess, "run", invoke)
    assert ci.main() == 7
    assert calls == [["/usr/bin/sudo", "-n", "--", "/usr/local/sbin/ar-local-watchdog-control"]]


@pytest.mark.parametrize("user,euid,args", [
    ("ar-local-ci", 0, []), ("pi", 0, []), ("ar-local-watchdog", 1000, []),
    ("ar-local-watchdog", 0, ["--worker", "1" * 64]),
    ("ar-local-watchdog", 0, ["--stage", "1" * 64, "2" * 64]),
    ("ar-local-watchdog", 0, ["--finalize", "3" * 64]),
])
def test_watchdog_control_refuses_other_callers_and_all_arguments(monkeypatch, user, euid, args):
    monkeypatch.setattr(ci.sys, "argv", [ci.WATCHDOG_CONTROL, *args])
    monkeypatch.setattr(ci.os, "geteuid", lambda: euid, raising=False)
    monkeypatch.setenv("SUDO_USER", user)
    monkeypatch.setattr(ci, "control_main", lambda: pytest.fail("unexpected deployment dispatch"))
    monkeypatch.setattr(ci, "status", lambda: pytest.fail("unapproved status"))
    assert ci.main() == 2


def test_watchdog_control_does_not_read_deployment_input(monkeypatch, capsys):
    monkeypatch.setattr(ci.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setenv("SUDO_USER", "ar-local-watchdog")
    monkeypatch.setattr(ci.sys, "argv", [ci.WATCHDOG_CONTROL])
    monkeypatch.setattr(ci.sys, "stdin", None)
    monkeypatch.setattr(ci, "status", lambda: {"result": "OBSERVED", "deployment_acceptance": "NOT_ASSESSED"})
    assert ci.main() == 0
    assert json.loads(capsys.readouterr().out)["deployment_acceptance"] == "NOT_ASSESSED"


def test_watchdog_and_deployment_staging_approvals_are_not_interchangeable(staging_validator):
    validate, installer, _, approval, _ = staging_validator
    with pytest.raises(ValueError, match="account-bound staging approval"):
        validate(str(installer), str(approval), digest(approval.read_bytes()), "ar-local-watchdog")
    approval.write_bytes(encoded(dict(json.loads(approval.read_bytes()), account="ar-local-watchdog")))
    validate(str(installer), str(approval), digest(approval.read_bytes()), "ar-local-watchdog")
    with pytest.raises(ValueError, match="staging approval"):
        validate(str(installer), str(approval), digest(approval.read_bytes()), "ar-local-ci")


def test_installer_serializes_preflight_and_checks_real_groups_before_install():
    script = (Path(__file__).resolve().parents[1] / "deploy/pi/install-ci-access.sh").read_text()
    lock = script.index("/usr/bin/flock -xn 9")
    assert script.index("exec 9</etc/ssh") < lock < script.index("if path.exists()") < script.index("getent passwd")
    assert "exec 9<&-" not in script and "flock -u" not in script
    assert "sshd_config" not in script and "Match all" not in script
    assert "Match User $2" in script and "PermitUserEnvironment no" not in script
    check = 'verify_ssh_policy "$account" "$contexts"'
    assert script.index(check) < script.index('/usr/sbin/useradd --system') < script.index('--shell /usr/sbin/nologin')
    assert script.index('/usr/bin/id -Gn') < script.rindex(check) < script.index('install -o root')
    assert script.index('visudo -cf /etc/sudoers') < script.index('/usr/sbin/usermod --shell')
    assert '"/etc/ssh/{account}-authorized-keys"' in script
    assert '$account ALL=(root) NOPASSWD: /usr/local/sbin/$account-control ""' in script


@pytest.mark.skipif(not Path("/usr/bin/flock").is_file(), reason="native directory lock requires Linux flock")
def test_installation_lock_refuses_overlap_and_releases_on_exit(tmp_path):
    import fcntl

    source = (Path(__file__).resolve().parents[1] / "deploy/pi/install-ci-access.sh").read_text()
    lock = source[source.index("exec 9</etc/ssh"):source.index("staging=${0%/*}")]
    # Exercise only the real lock fragment on a temporary directory.
    argv = ["bash", "-ec", lock.replace("/etc/ssh", '"$1"'), "lock", str(tmp_path)]
    directory = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        denied = subprocess.run(argv, capture_output=True, text=True, timeout=5)
        assert denied.returncode == 2 and "exclusive CI access installation lock" in denied.stderr
    finally:
        os.close(directory)
    subprocess.run(argv, check=True, timeout=5)
    subprocess.run(argv, check=True, timeout=5)


@pytest.mark.parametrize("change", [
    {"addr": "127.0.0.1"}, {"addr": "::1"}, {"laddr": "0.0.0.0"}, {"laddr": "host.test"},
    {"addr": "fe80::1%lo"}, {"host": "runner.test,user=other"}, {"lport": True},
    {"lport": 0}, {"lport": 65536}, {"other": "unreviewed"},
])
def test_staging_requires_actual_reviewed_ssh_connections(staging_validator, change):
    validate, installer, _, approval, _ = staging_validator
    data = json.loads(approval.read_bytes())
    data["ssh_connections"][0].update(change)
    approval.write_bytes(encoded(data))
    with pytest.raises(ValueError):
        validate(str(installer), str(approval), digest(approval.read_bytes()))


def test_staging_binds_client_and_server_for_dns_and_numeric_matching(staging_validator):
    validate, installer, _, approval, _ = staging_validator
    assert validate(str(installer), str(approval), digest(approval.read_bytes())) == [
        "host=192.0.2.9,addr=192.0.2.9,laddr=192.0.2.10,lport=22",
        "host=runner.test,addr=192.0.2.9,laddr=192.0.2.10,lport=22",
    ]
    approved = json.loads(approval.read_bytes())
    for change in ({"ssh_connections": []}, {"schema_version": 1}):
        approval.write_bytes(encoded(approved | change))
        with pytest.raises(ValueError):
            validate(str(installer), str(approval), digest(approval.read_bytes()))


def test_watchdog_staging_approval_rejects_ambiguous_account(staging_validator):
    validate, installer, _, approval, _ = staging_validator
    duplicate = b'{"account":"ar-local-ci","account":"ar-local-watchdog",' + approval.read_bytes()[1:]
    approval.write_bytes(duplicate)
    with pytest.raises(ValueError, match="duplicate staging approval"):
        validate(str(installer), str(approval), digest(duplicate), "ar-local-watchdog")


@pytest.mark.parametrize("account", ["ar-local-ci", "ar-local-watchdog"])
def test_installer_requires_the_effective_account_policy(account):
    script = (Path(__file__).resolve().parents[1] / "deploy/pi/install-ci-access.sh").read_text()
    source = script.split("<<'SSH_POLICY'\n", 1)[1].split("\nSSH_POLICY", 1)[0]
    namespace = {"__name__": "test_policy"}
    exec(compile(source, "installer-effective-policy", "exec"), namespace)
    check = namespace["require_account_policy"]
    allowed = (
        "authenticationmethods publickey\npubkeyauthentication yes\n"
        "passwordauthentication no\nkbdinteractiveauthentication no\n"
        "disableforwarding yes\npermittunnel no\npermittty no\npermituserrc no\n"
        "permituserenvironment no\nforcecommand none\n"
        "authorizedkeyscommand none\ntrustedusercakeys none\n"
        f"authorizedkeysfile /etc/ssh/{account}-authorized-keys\n"
    )
    allowed += "subsystem sftp /usr/lib/openssh/sftp-server\n"
    check(account, allowed)
    check(None, allowed)
    for rule in ("subsystem sftp internal-sftp", "subsystem copy internal-sftp -d /", "subsystem sftp"):
        for role in (None, account):
            with pytest.raises(ValueError, match="effective SSH subsystem"):
                check(role, allowed + rule)
    other = "ar-local-watchdog" if account == "ar-local-ci" else "ar-local-ci"
    for policy in (
        allowed.replace(account, other),
        allowed.replace("trustedusercakeys none", "trustedusercakeys /etc/ssh/site-ca"),
        allowed.replace("permittty no", "permittty yes"),
        allowed.replace("permittunnel no", "permittunnel yes"),
        allowed.replace("disableforwarding yes\n", ""),
        allowed.replace("forcecommand none", "forcecommand internal-sftp"),
        allowed.replace("authorizedkeyscommand none", "authorizedkeyscommand /usr/local/bin/key"),
        allowed + "permittty no\n",
    ):
        with pytest.raises(ValueError, match="effective SSH"):
            check(account, policy)

    contexts = ["host=192.0.2.9,addr=192.0.2.9,laddr=192.0.2.10,lport=22",
                "host=runner.test,addr=192.0.2.9,laddr=192.0.2.10,lport=22"]
    calls = []

    def read(argv, *, text, timeout):
        assert text and timeout > 0
        calls.append(argv)
        return allowed.replace("permittty no", "permittty yes") if "host=runner.test," in argv[-1] else allowed

    namespace["subprocess"] = SimpleNamespace(check_output=read)
    with pytest.raises(ValueError, match="permittty"):
        namespace["verify_connections"](account, "\n".join(contexts))
    assert calls == [["/usr/sbin/sshd", "-T"]] + [
        ["/usr/sbin/sshd", "-T", "-C", f"user={account},{context}"] for context in contexts]
