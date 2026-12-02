"""Deploy and observation require systemd's effective host watchdog policy."""

import pytest

import pi_deploy_verify as verify
from pi_deploy_service_snapshot import _dry_snapshot, _snapshot_script, pi_manager_watchdogs_off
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
