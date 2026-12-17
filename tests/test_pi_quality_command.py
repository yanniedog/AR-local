"""Protocol and admission tests only. No live SSH, service changes or data access."""
from dataclasses import replace
from datetime import datetime, timedelta
import hashlib
import os
from pathlib import Path
import subprocess

import pytest

from scripts import pi_quality_command as q

ROOT = Path(__file__).parents[1]
WORKER = ROOT / "deploy/pi/quality-canary-worker.sh"
WORKFLOW = ROOT / ".github/workflows/pi-quality-canary.yml"
NOW = datetime(2026, 12, 17, 3, 30, tzinfo=q.HOBART)
REQUEST = q.Request("canary", "a"*40, "b"*64, "ef0123456789-20261216",
                    "gh-73-1", "allocation-v1", "150", "-", "-")


def policy():
    return {"bundle": REQUEST.bundle, "target": REQUEST.target, "runtime": REQUEST.runtime,
            "read": ["preflight", "inspect"], "grants": [REQUEST.grant()],
            "expires": int((NOW + timedelta(hours=5)).timestamp())}


def test_installed_only_and_no_deployment_authority():
    workflow = WORKFLOW.read_text()
    assert 'github.ref == \'refs/heads/main\'' in workflow
    assert '== "$GITHUB_SHA"' in workflow and 'test "$MAIN" = "$TARGET_COMMIT"' in workflow
    assert 'group: pi-production-deploy' in workflow and 'cancel-in-progress: false' in workflow
    assert 'environment: pi-quality' in workflow and 'PI_QUALITY_SSH_PRIVATE_KEY' in workflow
    assert 'configure_pi_workflow_ssh.sh ar-local-quality' in workflow
    assert 'quality-v1 stop $ARGS' in workflow and 'RUN_GUARDED_CANARY' in workflow
    assert 'SEAL_AUDIT_CACHE' in workflow
    ssh = [line.strip() for line in workflow.splitlines() if line.strip().startswith("ssh ")]
    assert len(ssh) == 3 and all('ar-local-pi5 "quality-v1 ' in x for x in ssh)
    for forbidden in ("<<", "operator-deploy", "install-gate", "prepare-python", "pi_deploy_verify",
                      "PI_SSH_USER", "bash -s", "sudo -n cat", "pip install"):
        assert forbidden not in workflow
    assert "declare -f" not in WORKER.read_text()
    assert "git ls-remote --exit-code" in WORKER.read_text()
    assert '"$C/pi_cdr_quality_activate.py" canary --hosted-quality' in WORKER.read_text()
    assert "GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null" in WORKER.read_text()
    assert "pi-shared-task" in q.queue_args(REQUEST)[0]


def test_pinned_dispositions_match_committed_lf():
    path = "docs/evidence/cdr-quality-20260912/historical-dispositions.json"
    digest = hashlib.sha256((ROOT / path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    for file in (WORKER, WORKFLOW):
        assert path in file.read_text() and digest in file.read_text()


@pytest.mark.parametrize("suffix", [" ", "\n", "\r", " ; ls", " --extra", " é", "\x00", "x"*1024])
def test_reject_malformed(suffix):
    with pytest.raises(ValueError):
        q.parse(REQUEST.wire() + suffix)


@pytest.mark.parametrize("change", [
    {"mode": "activate"}, {"mode": "install-gate"}, {"mode": "bash"}, {"operation": "gh-1-0"},
    {"mode": "seal-cache"}, {"mode": "preflight"}, {"operation": "gh-1-1/.."},
    {"operation": "gh-1-1.service"}, {"target": "A"*40}, {"bundle": "a"*63},
    {"profile": "default"}, {"minutes": "160"}, {"runtime": "/tmp/python"},
    {"cache": "gh-12-1"}, {"digest": "e"*64}, {"cache": REQUEST.operation, "digest": "a"*64},
])
def test_reject_unapproved_shapes(change):
    with pytest.raises(ValueError):
        q.parse(replace(REQUEST, **change).wire())


def test_hash_binding():
    assert q.parse(REQUEST.wire()) == REQUEST
    assert q.authorise(REQUEST, REQUEST.bundle, policy(), NOW) == policy()["expires"]
    for fields in ({"target": "c"*40}, {"bundle": "c"*64}, {"runtime": "da0123456789-20261216"},
                   {"minutes": "90"}, {"operation": "gh-73-2"}, {"profile": "legacy"},
                   {"cache": "gh-12-1", "digest": "a"*64}):
        other = q.parse(replace(REQUEST, **fields).wire())
        with pytest.raises(ValueError):
            q.authorise(other, REQUEST.bundle, policy(), NOW)
    assert q.fingerprint([b"one", b"two"]) != q.fingerprint([b"two", b"one"])
    with pytest.raises(ValueError):
        q.unique_fields([("target", "a"), ("target", "b")])
    for changes in ({"grants": []}, {"read": ["canary"]}, {"expires": True}, {"debug": True}):
        with pytest.raises(ValueError):
            q.authorise(REQUEST, REQUEST.bundle, {**policy(), **changes}, NOW)


def test_read_only_installation_cannot_start_or_stop():
    p = dict(policy(), grants=[])
    read = replace(REQUEST, mode="inspect", profile="-", minutes="-")
    assert q.authorise(q.parse(read.wire()), REQUEST.bundle, p, NOW)
    for mode in ("canary", "stop", "seal-cache"):
        r = replace(read if mode == "seal-cache" else REQUEST, mode=mode)
        with pytest.raises(ValueError):
            q.authorise(q.parse(r.wire()), REQUEST.bundle, p, NOW)
    for mode in ("preflight", "discover"):
        r = replace(read, operation="-", mode=mode)
        assert q.parse(r.wire()) == r
        with pytest.raises(ValueError):
            q.budget(r, NOW, policy()["expires"])


def test_cache_seal_separate_grant_and_single_slot():
    seal = replace(REQUEST, mode="seal-cache", profile="-", minutes="-")
    assert q.parse(seal.wire()) == seal
    with pytest.raises(ValueError):
        q.authorise(seal, REQUEST.bundle, policy(), NOW)
    assert q.authorise(seal, REQUEST.bundle, dict(policy(), grants=[seal.grant()]), NOW)
    assert q.queue_args(seal)[5:11] == ["--cpu-slots", "1", "--max-runtime", "1800", "--wait-timeout", "600"]


@pytest.mark.parametrize("clock", ["00:00", "00:29", "00:30", "01:00", "03:29", "21:19", "23:59"])
def test_quiet_period_and_cleanup(clock):
    hour, minute = map(int, clock.split(":"))
    now = NOW.replace(hour=hour, minute=minute)
    with pytest.raises(ValueError):
        q.budget(REQUEST, now, now.timestamp()+86400)


def test_expiry_is_rechecked_after_queueing_and_cleanup_survives_expiry():
    assert q.budget(REQUEST, NOW, policy()["expires"]) == (9600, 1800)
    for queued, seconds in [(True, 9720), (False, 11520)]:
        assert q.budget(REQUEST, NOW, NOW.timestamp()+seconds, queued) == (9600, 1800)
        with pytest.raises(ValueError):
            q.budget(REQUEST, NOW, NOW.timestamp()+seconds-1, queued)
    expired = NOW + timedelta(hours=8)
    with pytest.raises(ValueError):
        q.authorise(REQUEST, REQUEST.bundle, policy(), expired)
    stop = q.parse(replace(REQUEST, mode="stop").wire())
    assert q.authorise(stop, REQUEST.bundle, policy(), expired)
    with pytest.raises(ValueError):
        q.queue_args(stop)


def test_owner_proof_and_non_replay(monkeypatch, tmp_path):
    monkeypatch.setattr(q, "claim_path", lambda r: tmp_path / r.operation)
    monkeypatch.setattr(q, "ROOT", tmp_path)
    token = "a"*64
    q.claim(REQUEST, token)
    assert token not in (tmp_path / REQUEST.operation).read_text()
    with pytest.raises(FileExistsError):
        q.claim(REQUEST, token)
    cancel = replace(REQUEST, mode="stop")
    assert q.owned_claim(cancel, token) == q.owned_claim(REQUEST, token)
    assert q.owned_claim(cancel, "c"*64) != q.owned_claim(REQUEST, token)
    if os.name == "posix":
        q.claim(cancel, token)
        for r, key in [(cancel, "c"*64), (replace(cancel, minutes="90"), token)]:
            with pytest.raises(ValueError):
                q.claim(r, key)


def test_retry_claims_keep_both_attempt_numbers(monkeypatch, tmp_path):
    monkeypatch.setattr(q, "claim_path", lambda r: tmp_path / r.operation)
    retry = replace(REQUEST, operation="gh-73-2")
    assert q.cancellation_path(REQUEST) == tmp_path / "gh-73-1.cancelled"
    assert q.cancellation_path(retry) == tmp_path / "gh-73-2.cancelled"
    assert q.claim_path(REQUEST).with_suffix(".pid") == tmp_path / "gh-73-1.pid"
    assert q.claim_path(retry).with_suffix(".pid") == tmp_path / "gh-73-2.pid"


def test_queue_rejects_noncanonical_argv_before_launch(monkeypatch):
    monkeypatch.setattr(q.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected launch"))
    with pytest.raises(ValueError):
        q.queue_submission(REQUEST, [*q.queue_args(REQUEST), "other"])
    with pytest.raises(ValueError):
        q.sweep_canary(replace(REQUEST, mode="stop", operation="other"))


@pytest.mark.parametrize("corrupt", [False, True])
def test_stop_still_sweeps_queue_on_missing_or_ambiguous_pid(monkeypatch, tmp_path, corrupt):
    monkeypatch.setattr(q, "claim_path", lambda r: tmp_path / r.operation)
    stop = replace(REQUEST, mode="stop")
    calls = []
    monkeypatch.setattr(q.subprocess, "run", lambda args, **kw: calls.append((args, kw)))
    if corrupt:
        (tmp_path / "gh-73-1.pid").write_text("unknown")
        with pytest.raises(ValueError):
            q.stop_owned_canary(stop)
    else:
        assert q.stop_owned_canary(stop) == 0
    assert q.cancellation_path(stop).exists()
    assert calls == [(q.worker_args(stop), dict(check=True, shell=False, stdin=subprocess.DEVNULL,
                                              env=q.ENV, timeout=150))]
    assert calls[0][0][-1] == REQUEST.wire()


@pytest.mark.skipif(os.name == "nt", reason="Hosted Linux bash")
def test_worker_and_hosted_steps_parse():
    subprocess.run(["bash", "-n", str(WORKER)], check=True)
    for section in WORKFLOW.read_text().split("        run: |\n")[1:]:
        body = section.split("\n\n", 1)[0]
        subprocess.run(["bash", "-n"], input=body, text=True, check=True)


def test_stop_checks_ownership_before_recording_cancellation(monkeypatch, tmp_path):
    monkeypatch.setattr(q, "claim_path", lambda r: tmp_path / r.operation)
    monkeypatch.setattr(q, "ROOT", tmp_path)
    if os.name != "posix":
        pytest.skip("Requires O_NOFOLLOW")
    q.claim(REQUEST, "a"*64)
    stop = replace(REQUEST, mode="stop")
    with pytest.raises(ValueError):
        q.submit(stop, 0, "b"*64)
    assert not q.cancellation_path(stop).exists()
    assert q.submit(stop, 0, "a"*64) == q.worker_args(stop)
    assert q.cancellation_path(REQUEST).is_file()


@pytest.mark.skipif(os.name == "nt", reason="Linux hosted validation")
@pytest.mark.parametrize("cache", ["", "gh-123-1"])
def test_dispatch_parameters_round_trip_without_ssh(tmp_path, cache):
    workflow = WORKFLOW.read_text()
    script = workflow.split("        run: |\n", 1)[1].split("\n\n", 1)[0]
    path = tmp_path / "output"
    env = dict(os.environ, PY=REQUEST.python.as_posix(), OPID=REQUEST.operation, MODE="canary",
               DISP="retained", REVIEWED_DISPOSITIONS_PATH="retained", TARGET_COMMIT=REQUEST.target,
               DISP_SHA="", REVIEWED_DISPOSITIONS_SHA256="d"*64, PROFILE="allocation-v1",
               GITHUB_ENV=str(path), GITHUB_SHA=REQUEST.target, GITHUB_REPOSITORY="yanniedog/AR-local",
               VCACHE_SHA="a"*64 if cache else "", MINUTES="150", CONFIRM="RUN_GUARDED_CANARY",
               VCACHE=f"/srv/ar-local/quality-audit-cache-{cache}/manifest.json" if cache else "")
    script = 'gh() { echo "$TARGET_COMMIT"; }\n' + script
    subprocess.run(["bash", "-c", script], check=True, env=env)
    args = path.read_text().strip().split("=")[1]
    assert q.parse(f"quality-v1 canary {REQUEST.target} {REQUEST.bundle} {args}") == replace(
        REQUEST, cache=cache or "-", digest=env["VCACHE_SHA"] or "-")
    for changes in ({"PY": "/tmp/python3"}, {"OPID": "gh-1-2\nPATH=test"},
                    {"GITHUB_SHA": "f"*40}, {"CONFIRM": ""}, {"VCACHE_SHA": "incomplete"}):
        assert subprocess.run(["bash", "-c", script], env={**env, **changes}).returncode != 0


@pytest.mark.parametrize("phase", ["queued", "working"])
@pytest.mark.parametrize("kind", ["canary", "seal-cache"])
def test_ssh_hangup_relays_term_and_reaps_submitter(monkeypatch, tmp_path, phase, kind):
    # Exercise the registered handler without delivering signals on Windows.
    import signal
    from types import SimpleNamespace
    monkeypatch.setattr(q, "claim_path", lambda r: tmp_path / r.operation)
    calls, handlers = [], {}
    monkeypatch.setattr(q, "sweep_canary", lambda r: calls.append(r))

    def register(signum, callback):
        handlers[signum] = callback
        return None

    signals = SimpleNamespace(SIGHUP=1, SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT, signal=register)
    monkeypatch.setattr(q, "signal", signals)

    class Submitter:
        pid = 329

        def wait(self, timeout=None):
            if timeout:
                calls.append(phase)
                handlers[1]()
                raise subprocess.TimeoutExpired("submit", timeout)
            calls.append("reaped")
            return 143

        def poll(self):
            return None

        def terminate(self):
            calls.append("TERM")

    def launch(args, **kwargs):
        assert args == q.queue_args(request)
        assert kwargs == dict(start_new_session=True, env=q.ENV, stdin=subprocess.DEVNULL, shell=False)
        return Submitter()

    request = REQUEST if kind == "canary" else replace(REQUEST, mode=kind, minutes="-", profile="-")
    monkeypatch.setattr(q.subprocess, "Popen", launch)
    assert q.queue_submission(request, q.queue_args(request)) == 143
    assert calls == [phase, "TERM", "reaped"] + ([replace(request, mode="stop")] if kind == "canary" else [])
    assert not any(handlers.values())
    if kind == "canary":
        assert (tmp_path / "gh-73-1.pid").read_text() == "329\n"


@pytest.mark.skipif(os.name != "posix", reason="Pi atomic publication uses Linux renameat2")
def test_seal_retry_never_replaces_prior_cache(tmp_path):
    import sys
    if sys.platform != "linux":
        pytest.skip("Requires Linux")
    snippet = WORKER.read_text().split("import ctypes, os, pathlib, sys, tempfile\n", 1)[1].split("\nPY\n", 1)[0]
    cmd = [sys.executable, "-I", "-B", "-", str(tmp_path), str(tmp_path / "source"),
           str(tmp_path / "sealed"), REQUEST.target]
    script = "import ctypes, os, pathlib, sys, tempfile\n" + snippet
    # Force a verification interruption in staging, then exercise the same
    # destination with a successful proof and a conflicting second writer.
    stub = tmp_path / "cdr_quality_cache.py"
    stub.write_text(
        'def seal_cache(source, operation, cache, expected_commit, *, attest_closed):\n'
        '    cache.mkdir()\n    m = cache / "manifest.json"\n    m.write_bytes(b"first")\n'
        '    return dict(result="SEALED", manifest=str(m), sha256="a"*64)\n'
        'class VerifiedAuditCache:\n'
        '    def __init__(self, *args, **kwargs): raise ValueError("interrupted")\n'
        '    def close(self): pass\n')
    def run():
        return subprocess.run(cmd, input=script, text=True, capture_output=True, timeout=10)
    final = tmp_path / "sealed" / "manifest.json"
    assert run().returncode != 0 and not final.parent.exists()
    stub.write_text(stub.read_text().replace('raise ValueError("interrupted")', 'pass'))
    ok = run()
    assert ok.returncode == 0, ok.stderr
    assert f"VERIFIED_CACHE={final}\n" in ok.stdout and final.read_bytes() == b"first"
    stub.write_text(stub.read_text().replace("first", "second"))
    assert run().returncode != 0 and final.read_bytes() == b"first"
