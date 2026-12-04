"""Deploy and observation require systemd's effective host watchdog policy."""

import os
import shutil
import subprocess

import pytest

import pi_deploy_verify as verify
import pi_post_activation_check as post
from pi_deploy_service_snapshot import (
    MANAGER_WATCHDOG_QUERY, _dry_snapshot, _snapshot_script, guard_manager_watchdogs,
    pi_manager_watchdogs_off,
)
from tests.test_pi_deploy_documentation import prepare, snapshot
from tests.test_pi_deploy_verify import _verified_sync_snapshot


@pytest.mark.parametrize("property_name", ["RuntimeWatchdogUSec", "RebootWatchdogUSec"])
@pytest.mark.parametrize("value", ["20s", "n/a", "", None])
def test_verify_rejects_enabled_or_unknown_manager_watchdog(monkeypatch, capsys, property_name, value):
    commit = "a" * 40
    state = _verified_sync_snapshot(commit)
    if value is None:
        del state[property_name]
    else:
        state[property_name] = value
    monkeypatch.setattr(verify, "origin_main_sha_local", lambda: commit)
    monkeypatch.setattr(verify, "pi_remote_snapshot", lambda **kwargs: state)
    assert verify.verify_sync(allow_unarmed_ingest_timers=True) == verify.EXIT_VERIFY_FAIL
    assert f"{property_name}={value or '<unreadable>'}" in capsys.readouterr().err


def test_deploy_rejects_armed_manager_before_activation(monkeypatch):
    commit = "a" * 40
    state = _verified_sync_snapshot(commit)
    state["RuntimeWatchdogUSec"] = "20s"
    monkeypatch.setattr(verify, "origin_main_sha_local", lambda: commit)
    monkeypatch.setattr(verify, "pi_remote_snapshot", lambda **kwargs: state)
    monkeypatch.setattr(verify, "deployment_backup_gate", lambda *a, **kw: pytest.fail("unexpected activation"))
    args = verify.build_parser().parse_args(["--deploy", "--expected-commit", commit])
    assert verify.cmd_deploy(args) == verify.EXIT_VERIFY_FAIL


def test_manager_watchdog_change_during_documentation_proof_fails(monkeypatch):
    initial = snapshot()
    prepare(monkeypatch, initial)
    observed = iter([initial, dict(initial, RebootWatchdogUSec="10min")])
    monkeypatch.setattr(verify, "pi_remote_snapshot", lambda **kwargs: next(observed))
    assert verify.verify_sync() == verify.EXIT_VERIFY_FAIL


def test_snapshot_reads_manager_without_unit_and_dry_run_matches_policy():
    script = _snapshot_script("/ar", "/site", "/data", "origin", fetch=False)
    assert "timeout 8s systemctl show -p RuntimeWatchdogUSec -p RebootWatchdogUSec 2>/dev/null)" in script
    assert pi_manager_watchdogs_off(_dry_snapshot("/ar"))


@pytest.mark.parametrize("path", ["pi_ci_access.py", "pi_ci_activate.py", "pi_ci_snapshot.py",
                                  "pi_ci_client.py", "pi_deploy_cli.py", "pi_post_activation_check.py"])
def test_changed_deployment_helpers_require_pi_verification(path):
    assert verify.paths_touch_pi_deploy([path])


@pytest.mark.parametrize("code,value", [(0, "10min"), (0, ""), (1, "0")])
def test_matching_checkout_rechecks_manager_before_success(monkeypatch, code, value):
    state = snapshot()
    prepare(monkeypatch, state)
    monkeypatch.setattr(verify, "origin_main_sha_local", lambda: state["AR_HEAD"])
    def read_again(command):
        assert command == MANAGER_WATCHDOG_QUERY
        return code, "RuntimeWatchdogUSec=0\nRebootWatchdogUSec=" + value, ""
    monkeypatch.setattr(verify, "run_ssh", read_again)
    assert verify.verify_sync() == verify.EXIT_VERIFY_FAIL


@pytest.mark.parametrize("value,code", [("0", post.EXIT_OK), ("20s", post.EXIT_FAIL), (None, post.EXIT_FAIL)])
def test_post_activation_ssh_identity_requires_manager_policy(monkeypatch, value, code):
    state = _verified_sync_snapshot("a" * 40)
    if value is None:
        del state["RebootWatchdogUSec"]
    else:
        state["RuntimeWatchdogUSec"] = value
    monkeypatch.setattr(verify, "pi_remote_snapshot", lambda **kw: state)
    assert post.check_ssh_identity("a" * 40) == code


def test_all_forward_mutations_check_inside_queue(monkeypatch):
    commands = []
    def capture(script, **kwargs):
        commands.append(script)
        return 0, "", ""
    monkeypatch.setattr(verify, "run_deploy_mutation", capture)
    assert verify.deploy_pull_all("a" * 40) == verify.deploy_services() == verify.EXIT_OK
    for command, mutation in zip(commands, ("install-checkout", "apply-pi-runtime-units.sh", "nginx -t"), strict=True):
        assert command.index(MANAGER_WATCHDOG_QUERY) < command.index(mutation)
    commands.clear()
    assert verify.deploy_services(restoring_protected=True) == verify.EXIT_OK
    assert len(commands) == 2 and all(MANAGER_WATCHDOG_QUERY not in script for script in commands)


@pytest.mark.skipif(shutil.which("sh") is None, reason="Pi command shell unavailable")
@pytest.mark.parametrize("output,code,proceed", [
    ("RuntimeWatchdogUSec=0\nRebootWatchdogUSec=0", 0, True),
    ("RebootWatchdogUSec=0\nRuntimeWatchdogUSec=0", 0, True),
    ("RuntimeWatchdogUSec=20s\nRebootWatchdogUSec=0", 0, False),
    ("RuntimeWatchdogUSec=0\nRebootWatchdogUSec=10min", 0, False),
    ("RuntimeWatchdogUSec=0", 0, False),
    ("RuntimeWatchdogUSec=0\nRebootWatchdogUSec=0", 1, False),
])
def test_remote_guard_executes_only_after_two_current_zero_values(output, code, proceed):
    shell = 'timeout() { printf "%s\\n" "$PROPERTIES"; return "$QUERY_CODE"; }; '
    result = subprocess.run([shutil.which("sh"), "-c", shell + guard_manager_watchdogs("echo applied")],
                            env={**os.environ, "PROPERTIES": output, "QUERY_CODE": str(code)},
                            text=True, capture_output=True, timeout=10)
    assert (result.returncode == 0) is proceed
    assert ("applied" in result.stdout) is proceed
