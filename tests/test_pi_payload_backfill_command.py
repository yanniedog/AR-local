from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap

import pytest

from scripts import pi_payload_backfill_command as cmd


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/pi-payload-backfill.yml"
WORKER = ROOT / "deploy/pi/payload-backfill-worker.sh"
TODAY = date(2026, 12, 17)
SOURCE = "a" * 40
BUNDLE = cmd.fingerprint(path.read_bytes() for path in (
    ROOT / "scripts/pi_payload_backfill_command.py", WORKER, ROOT / "scripts/pi_population_waiver_publish.py"))
READ = f"payload-v1 inventory all 2026-12-15,2026-12-17 {BUNDLE}"
WRITE = f"payload-v1 publish all auto {BUNDLE}"


def policy(**options):
    return dict(dict(production=SOURCE, bundle=BUNDLE, modes=["inventory"], publications=[]), **options)


@pytest.mark.parametrize("request_text", [
    "", "id", "bash -s", "sftp", "payload-v2 inventory all 2026-12-17", READ + " --help",
    READ + "\n", READ.replace(" ", "\t", 1), READ.replace(" ", "  ", 1),
    READ.replace("inventory", "publish;echo"), READ.replace("inventory", "repair"),
    READ.replace("all", "*"), READ.replace("all", "ALL"), READ.replace("all", "population\n"),
    READ.replace("2026-12-15", "2026-10-28"), READ.replace("2026-12-17", "2026-12-18"),
    READ.replace("2026-12-15", "2026-11-31"), READ.replace("2026-12-15", "20261215"),
    READ.replace("2026-12-15", "2026-W48-1"), READ.replace("2026-12-15", "2026-12-17"),
    READ.replace("2026-12-15,2026-12-17", "auto"), READ.replace("2026-12-15", "２０２６-12-15"),
    READ.replace("2026-12-15", "2026-12-17,2026-12-14"), READ[:-1], READ + "f",
    READ.replace("2026-12-15", "2026-12-15," * 400),
], ids=lambda value: "invalid-" + str(len(value)))
def test_refuses_malformed_and_unbounded_requests(request_text):
    with pytest.raises(ValueError):
        cmd.parse(request_text, TODAY)


def test_inventory_only_does_not_grant_reports_or_publication():
    assert cmd.authorise(cmd.parse(READ, TODAY), BUNDLE, policy()) == SOURCE
    for text in (WRITE, READ.replace("inventory", "report"), READ.replace("inventory", "publish")):
        with pytest.raises(ValueError):
            cmd.authorise(cmd.parse(text, TODAY), BUNDLE, policy())


def test_reviewed_publication_is_bound_to_operation_policy_selection_and_code():
    approved = policy(publications=[hashlib.sha256(WRITE.encode()).hexdigest()])
    original = cmd.parse(WRITE, TODAY)
    assert cmd.authorise(original, BUNDLE, approved) == SOURCE
    for text in (WRITE.replace("auto", "2026-12-17"), WRITE.replace("all", "population"),
                 WRITE.replace(BUNDLE, "1"*64)):
        with pytest.raises(ValueError):
            cmd.authorise(cmd.parse(text, TODAY), BUNDLE, approved)
    for grant in (dict(approved, production="main"), dict(approved, modes=["publish"]),
                  dict(approved, extra=True), dict(approved, bundle="2"*64)):
        with pytest.raises(ValueError):
            cmd.authorise(original, BUNDLE, grant)
    with pytest.raises(ValueError):
        cmd.authorise(original, "3"*64, approved)
    with pytest.raises(ValueError):
        json.loads('{"modes":[],"modes":["report"]}', object_pairs_hook=cmd.unique_fields)


def at(hour, minute):
    return datetime(2026, 12, 17, hour, minute, tzinfo=cmd.HOBART)


def test_shared_queue_and_server_selected_execution():
    op = cmd.parse(READ, TODAY)
    args = cmd.queue_args(op, at(5, 45), SOURCE)
    assert args == [cmd.QUEUE, "--project", "ar-local", "--resource", "ar-local", "--cpu-slots", "2",
                    "--max-runtime", "1200", "--wait-timeout", "1800", "--", str(cmd.LOGIN),
                    "--queued", "1200", SOURCE, READ]
    run = cmd.worker_args(op, at(6, 0), 1200, 2)
    assert run[:6] == ["/bin/bash", str(cmd.WORKER), "inventory", "all", "-", str(cmd.RUNNER)]
    assert run[7:] == [cmd.FIRST, "1198", "2026-12-15", "2026-12-17"]
    auto = cmd.worker_args(cmd.parse(WRITE, TODAY), at(6, 0), 14400, 2)
    assert auto[4] == "2026-10-29" and auto[7:] == ["2026-10-29", "14398"]


@pytest.mark.parametrize("hour,minute", [(0, 15), (0, 30), (1, 0), (2, 30), (3, 29)])
def test_refuses_both_submission_and_delayed_execution(hour, minute):
    with pytest.raises(ValueError):
        cmd.budget("publish", at(hour, minute))
    with pytest.raises(ValueError):
        cmd.worker_args(cmd.parse(WRITE, TODAY), at(hour, minute), 14400, 1)


def test_budget_recomputed_after_wait_and_startup():
    assert cmd.budget("publish", at(3, 30)) == (14400, 1800)
    assert cmd.budget("publish", at(23, 55)) == (1200, 780)
    assert cmd.budget("inventory", at(23, 55)) == (1000, 980)
    op = cmd.parse(READ, TODAY)
    assert cmd.worker_args(op, at(0, 10), 1200, 1)[8] == "1080"
    for cap, elapsed in ((1201, 0), (1200, 211), (1200, -1)):
        with pytest.raises(ValueError):
            cmd.worker_args(op, at(0, 10), cap, elapsed)


def test_preinstalled_queue_worker_and_existing_recovery_guards():
    workflow = WORKFLOW.read_text(encoding="utf8")
    commands = [line.strip() for line in workflow.splitlines() if line.strip().startswith("ssh ")]
    assert commands == ['ssh -T ar-local-pi5 "payload-v1 $MODE $POLICY $selection $bundle" </dev/null']
    assert "sudo " not in workflow and "bash -s" not in workflow and "runner-" not in workflow
    assert "PUBLISH_OVER_ALL_POLICY" in workflow and "PUBLISH_OVER_POPULATION_GATE" in workflow
    assert workflow.count("- cron:") == 3
    body = WORKER.read_text(encoding="utf8")
    for flag in ("BindsTo=$QUNIT", "After=$QUNIT", "KillMode=control-group", "TimeoutStopSec=45",
                 "CPUQuota=200%", "REPORT_COMPLETE", '--expected-digest "$digest"', "--allow-digest",
                 "--ledger-fallback", "--daily-pass", "passes=(current history)", "unit 180 --verify-current"):
        assert flag in body


def test_workflow_and_server_agree_on_bundle_order():
    text = WORKFLOW.read_text(encoding="utf8")
    files = text.split('bundle="$(sha256sum ', 1)[1].split(" |", 1)[0].split(" ")
    assert len(files) == 3
    assert cmd.fingerprint((ROOT / name).read_bytes() for name in files) == BUNDLE
    assert cmd.fingerprint((ROOT / name).read_bytes() for name in reversed(files)) != BUNDLE


def test_shell_syntax_and_plan_selection():
    bash = shutil.which("bash")
    if sys.platform == "win32":
        git = shutil.which("git")
        bash = Path(git).resolve().parents[1] / "bin/bash.exe" if git else None
    if not bash or not Path(bash).exists():
        pytest.skip("Bash unavailable")
    body = WORKER.read_text(encoding="utf8")
    workflow = WORKFLOW.read_text(encoding="utf8")
    selection = workflow.split("      - name: Inventory, report", 1)[1].split("        run: |\n", 1)[1]
    for shell in (body, textwrap.dedent(selection.split("\n      - name:", 1)[0])):
        subprocess.run([bash, "-n"], input=shell.encode(), check=True)


def test_plan_is_all_or_nothing_across_a_complete_report():
    op = cmd.parse(READ.replace("inventory", "publish"), TODAY)
    def entry(day, digest, decision="waivable"):
        return "WAIVER " + json.dumps({"date": day, "contract_digest": digest, "decision": decision}) + "\n"
    complete = "REPORT_COMPLETE\n"
    first = entry("2026-12-15", BUNDLE)
    second = entry("2026-12-17", BUNDLE, "admitted")
    valid = first + entry("2026-12-16", None, "refused") + second + complete
    assert cmd.plan(valid, op, TODAY) == [f"2026-12-15 waivable {BUNDLE}", f"2026-12-17 admitted {BUNDLE}"]
    for invalid in (first, first + complete + complete, first + complete + "aborted",
                    first + first + complete, first + entry("2026-12-16", BUNDLE) + complete,
                    first + entry("2026-12-17", "not-a-digest") + complete):
        with pytest.raises(ValueError):
            cmd.plan(invalid, op, TODAY)
    with pytest.raises(ValueError):
        cmd.plan(valid, cmd.parse(READ, TODAY), TODAY)
    for day in ("2026-10-28", "2026-12-18", "2026-11-31"):
        with pytest.raises(ValueError):
            cmd.plan(entry(day, BUNDLE) + complete, cmd.parse(WRITE, TODAY), TODAY)


def test_server_revalidates_approval_and_checkout_on_each_unit(monkeypatch):
    # Use automatic selection to avoid making this clock-dependent.
    original = WRITE.replace("publish", "report")
    monkeypatch.setattr(cmd, "admitted", lambda request: SOURCE)
    assert cmd.check_request(original, SOURCE).mode == "report"
    monkeypatch.setattr(cmd, "admitted", lambda request: "b" * 40)
    with pytest.raises(ValueError):
        cmd.check_request(original, SOURCE)
    body = WORKER.read_text(encoding="utf8")
    start = body.index("unit() {")
    assert start < body.index('"$guard" --check', start) < body.index("SECONDS +", start)
    assert body.index("SECONDS +", start) < body.index("sudo -n systemd-run", start)
    assert body.index('"$guard" --plan') < body.index("unit 3000 --publish")


def test_checkout_must_be_clean_and_exact(monkeypatch):
    for head, dirty in ((SOURCE, b"?? sidecar"), ("b" * 40, b""), (SOURCE, b"")):
        def output(args, **kwargs):
            assert kwargs["cwd"] == cmd.REPO and kwargs["env"] == cmd.ENV
            return (head + "\n").encode() if args[-1] == "HEAD" else dirty
        monkeypatch.setattr(subprocess, "check_output", output)
        if dirty or head != SOURCE:
            with pytest.raises(ValueError):
                cmd.clean(SOURCE)
        else:
            cmd.clean(SOURCE)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux login pipe and process replacement")
def test_delegation_keeps_pid_and_replaces_remote_input():
    # Run the real pipe and process replacement in a fresh child, with a
    # harmless byte reader in place of sudo. No account, network or signals.
    probe = """
import os, runpy, sys
from datetime import date
module = runpy.run_path(sys.argv[1])
execve = os.execve
def surrogate(path, args, env):
    assert path == "/usr/bin/sudo"
    assert args == [path, "-n", "-u", "pi", "--", str(module["LOGIN"]), "--submit"]
    assert env == module["ENV"] and "SSH_ORIGINAL_COMMAND" not in env
    read = "import os,sys;print(os.getpid(),sys.stdin.buffer.read().decode('ascii'))"
    print(os.getpid(), flush=True)
    execve(sys.executable, [sys.executable, "-I", "-c", read], env)
os.execve = surrogate
module["submit"](module["parse"](sys.argv[2], date(2026, 12, 17)))
"""
    process = subprocess.run([sys.executable, "-I", "-c", probe, str(cmd.__file__), READ],
                             input="untrusted stream", capture_output=True, text=True,
                             check=True, timeout=15)
    pid, result = process.stdout.splitlines()
    assert result == pid + " " + READ
