"""Fixed-command client and installed control must agree about live PID 1."""
from types import SimpleNamespace

import pytest

import pi_ci_access as access
import pi_ci_activate as adapter
import pi_ci_client as client
import pi_ci_snapshot as status


OFF = {"RuntimeWatchdogUSec": "0", "RebootWatchdogUSec": "0"}
PLAN, HEAD, MANIFEST = "a" * 64, "b" * 40, "c" * 64


def approved_module(watchdogs):
    plan = dict(target_commit=HEAD, canary_manifest_sha256=MANIFEST, canary_release_tag="canary-reviewed")
    return SimpleNamespace(plan_context=lambda _: {"plan": plan}, require_code_only_profile=lambda _: None,
                           require_manager_watchdogs_off=watchdogs)


@pytest.mark.parametrize("raw,ok", [
    ("RuntimeWatchdogUSec=0\nRebootWatchdogUSec=0", True),
    ("RuntimeWatchdogUSec=20s\nRebootWatchdogUSec=0", False),
    ("RuntimeWatchdogUSec=0", False),
    ("RuntimeWatchdogUSec=0\nRebootWatchdogUSec=10min", False),
    ("RuntimeWatchdogUSec=0\nRebootWatchdogUSec=0\nRebootWatchdogUSec=0", False),
])
def test_installed_adapter_reads_only_bounded_manager_properties(monkeypatch, raw, ok):
    def read(argv, *, timeout):
        assert argv == ["/usr/bin/systemctl", "show", "--no-pager", "--property=RuntimeWatchdogUSec,RebootWatchdogUSec"]
        assert timeout == 8
        return SimpleNamespace(stdout=raw)
    monkeypatch.setattr(adapter, "command", read)
    if ok:
        assert adapter.require_manager_watchdogs_off() == OFF
    else:
        with pytest.raises(ValueError):
            adapter.require_manager_watchdogs_off()


@pytest.mark.parametrize("entry", [access.check_plan, access.activate])
def test_direct_request_to_installed_control_checks_before_claim_or_unit_start(monkeypatch, entry):
    def unavailable():
        raise ValueError("manager unavailable")
    monkeypatch.setattr(access, "load_runtime", lambda: {"pi_ci_activate": approved_module(unavailable)})
    monkeypatch.setattr(access, "require_root_path", lambda *a, **kw: pytest.fail("unexpected claim access"))
    with pytest.raises(ValueError, match="manager unavailable"):
        entry(PLAN)


def accepted():
    units = {unit: {field: {"LoadState": "loaded", "ActiveState": "active"}.get(field, "0")
                    for field in status.state_fields(unit)} for unit in status.PROFILE_UNITS}
    return dict(schema="ar-local-ci-snapshot-v1", result="OBSERVED", commit=HEAD, immutable_source_verified=True,
                effective_profile_verified=True, source_files_sha256="d" * 64, units=units,
                last_plan=PLAN, acceptance="POST_SWITCH_D027_VERIFIED", manager_watchdogs=dict(OFF))


@pytest.mark.parametrize("transition", ["stable", "missing", "mismatch", "pointer", "permanent"])
def test_installed_status_samples_manager_after_immutable_release_proof(tmp_path, monkeypatch, transition):
    receipts = tmp_path / "accepted"
    receipts.mkdir()
    (receipts / "current.json").touch()
    release_digest = "d" * 64
    reads = {
        status.RUNTIME: {},
        receipts / "current.json": dict(schema="ar-local-ci-accepted-v1", plan=PLAN, commit=HEAD,
                                        release_sha256=release_digest, acceptance="POST_SWITCH_D027_VERIFIED"),
        receipts / (release_digest + ".json"): dict(commit=HEAD, files={}),
        tmp_path / "completed" / (PLAN + ".json"): dict(plan=PLAN, result="PASS", restored_timers=True,
                                                         accepted_release_sha256=release_digest),
    }
    calls = []
    monkeypatch.setattr(status, "STATE", tmp_path)
    terminal = tmp_path / "completed" / (PLAN + ".json")
    pointer = receipts / "current.json"
    pauses = []

    def read(path, *args):
        if path == terminal and (not pauses or transition == "permanent"):
            if transition == "missing":
                raise FileNotFoundError(path)
            if transition in {"mismatch", "permanent"}:
                return reads[path] | {"accepted_release_sha256": "a" * 64}
        if path == pointer and transition == "pointer" and calls and not pauses:
            return reads[path] | {"plan": "e" * 64}
        return reads[path]

    monkeypatch.setattr(status.release, "read", read)
    monkeypatch.setattr(status.time, "sleep", pauses.append)
    monkeypatch.setattr(status, "check_profile", lambda profile: None)
    monkeypatch.setattr(status.release, "verify_tree", lambda *args: calls.append("tree"))
    units = accepted()["units"]
    monkeypatch.setattr(status, "properties", lambda unit, fields: units[unit])
    monkeypatch.setattr(status, "require_manager_watchdogs_off", lambda: calls.append("manager") or dict(OFF))
    if transition == "permanent":
        with pytest.raises(ValueError, match="terminal restoration proof"):
            status.snapshot()
        assert not calls and 0 < sum(pauses) <= 10
    else:
        assert status.check_snapshot(status.snapshot(), HEAD)["manager_watchdogs"] == OFF
        assert calls == ["tree", "manager"] * (2 if transition == "pointer" else 1)
        assert len(pauses) == (0 if transition == "stable" else 1)


@pytest.mark.parametrize("fault,expected", [
    ("none", ["check", "activate", "status"]),
    ("legacy-check", ["check"]),
    ("active-before", ["check"]),
    ("legacy-status", ["check", "activate", "status"]),
    ("active-after", ["check", "activate", "status"]),
])
def test_hosted_client_binds_precheck_and_accepted_status(monkeypatch, fault, expected):
    monkeypatch.setattr(access, "load_runtime", lambda: {"pi_ci_activate": approved_module(lambda: dict(OFF))})
    calls = []
    def call(command, **kwargs):
        action = command.split()[0]
        calls.append(action)
        if action == "check":
            value = access.check_plan(PLAN)
            if fault == "legacy-check":
                del value["manager_watchdogs"]
            if fault == "active-before":
                value["manager_watchdogs"]["RuntimeWatchdogUSec"] = "20s"
            return value
        if action == "activate":
            return {"result": "WORKER_COMPLETED", "plan": PLAN}
        value = accepted()
        if fault == "legacy-status":
            del value["manager_watchdogs"]
        if fault == "active-after":
            value["manager_watchdogs"]["RebootWatchdogUSec"] = "10min"
        return value
    monkeypatch.setattr(client, "call", call)
    args = SimpleNamespace(deploy=True, dry_run=False, allow_empty_rates=False, approved_plan=PLAN)
    def execute():
        return client.execute(args, host="test", expected_commit=HEAD, canary_sha256=MANIFEST, canary_tag="canary-reviewed")
    if fault == "none":
        assert execute() == 0
    else:
        with pytest.raises(ValueError):
            execute()
    assert calls == expected


def test_restricted_exit_codes_are_distinct_literals():
    import pi_ci_client as client
    import pi_deploy_verify as verify

    assert verify.EXIT_VERIFY_FAIL == 1
    assert verify.EXIT_SSH == 3
    assert client.EXIT_VERIFY_FAIL == 1
    assert client.EXIT_SSH == 3
    assert verify.EXIT_SSH != verify.EXIT_VERIFY_FAIL
    assert client.EXIT_SSH == verify.EXIT_SSH


def test_restricted_ci_maps_ssh_transport_255_to_exit_ssh(monkeypatch, capsys):
    """Hosted watchdog must not collapse SSH 255 into generic verify-fail (1)."""
    import subprocess

    import pi_ci_client as client
    import pi_deploy_verify as verify

    commit = "a" * 40
    monkeypatch.setattr(verify, "origin_main_sha_local", lambda: commit)

    def boom(*_a, **_k):
        raise subprocess.CalledProcessError(
            client.SSH_TRANSPORT_EXIT,
            ["ssh", "ar-local-pi5", "status"],
        )

    monkeypatch.setattr(client, "execute", boom)
    args = verify.build_parser().parse_args(["--restricted-ci", "--verify"])
    code = verify.cmd_restricted_ci(args)
    assert code == 3
    assert code == verify.EXIT_SSH
    assert code != verify.EXIT_VERIFY_FAIL
    err = capsys.readouterr().err
    assert "Restricted Pi verification failed" in err
    assert "EXIT_SSH=3" in err
    assert "CI_PI_ACCESS.md" in err
    assert "ar-local-watchdog for watchdog checks" in err
    assert "ar-local-ci for deployments" in err
    assert "Workflow User=ar-local-ci" not in err


def test_restricted_ci_protocol_errors_stay_verify_fail(monkeypatch):
    import pi_ci_client as client
    import pi_deploy_verify as verify

    commit = "a" * 40
    monkeypatch.setattr(verify, "origin_main_sha_local", lambda: commit)
    monkeypatch.setattr(
        client,
        "execute",
        lambda *_a, **_k: (_ for _ in ()).throw(ValueError("no")),
    )
    args = verify.build_parser().parse_args(["--restricted-ci", "--verify"])
    code = verify.cmd_restricted_ci(args)
    assert code == 1
    assert code == verify.EXIT_VERIFY_FAIL
    assert code != verify.EXIT_SSH


def test_git_ls_remote_timeout_is_verify_fail_not_ssh(monkeypatch, capsys):
    import subprocess

    import pi_deploy_verify as verify

    monkeypatch.setattr(
        verify,
        "origin_main_sha_local",
        lambda: (_ for _ in ()).throw(
            subprocess.TimeoutExpired(cmd=["git", "ls-remote", "origin", "refs/heads/main"], timeout=120)
        ),
    )
    args = verify.build_parser().parse_args(["--restricted-ci", "--verify"])
    code = verify.cmd_restricted_ci(args)
    assert code == 1
    assert "expected commit lookup failed" in capsys.readouterr().err


def test_activate_transport_loss_warns_ambiguous(monkeypatch, capsys):
    import subprocess

    import pi_ci_client as client

    err = subprocess.TimeoutExpired(
        cmd=["ssh", "ar-local-pi5", "activate " + ("a" * 64)],
        timeout=3900,
    )
    assert client.map_hosted_error(err) == 3
    text = capsys.readouterr().err
    assert "Ambiguous restricted activation outcome" in text
    assert "Do not retry the same plan" in text or "do not retry the same plan" in text
    assert "receipts" in text
