"""Archive protocol and real worker receipt contract, without a Pi, SSH, or Drive."""
from datetime import date, datetime, timedelta
import io
import json
import os
from pathlib import Path
import stat
import subprocess

import pytest

import pi_daily_cdr_day_archive as worker
from scripts import pi_archive_maintenance as api

NOW = datetime(2026, 12, 17, 5, tzinfo=api.HOBART)
PREFIX = "archive " + "c" * 64 + " "
DAY = "2026-12-16"
OBS = "obs-2026-12-16-adfd6c6b4db55121"


def receipt(**kw):
    row = dict(schema=worker.SCHEMA, series=worker.SERIES, kind="day", date=DAY, result="PASS",
               generation_id=OBS, remote_name=DAY + ".tar.zst", bytes=347981131,
               sha256="080d32b6f3f9bf9970a3cc185cc9e262b075a6a40f59f27fa9ec946d0644ff88")
    return {**row, **kw}


def wire(*rows):
    return "".join(json.dumps(r) + "\n" for r in rows).encode()


def test_ledger_matches_worker_and_separates_conflicts_gaps_and_failed_attempts(tmp_path):
    assert (api.SCHEMA, api.SERIES, api.FIRST, api.GAPS) == (
        worker.SCHEMA, worker.SERIES, worker.FIRST_DAY, worker.KNOWN_GAPS)
    gap = "2026-10-08"
    marker = receipt(kind="gap", date=gap, remote_name=gap + ".GAP.json")
    del marker["generation_id"]
    failed = dict(schema=api.SCHEMA, result="FAIL", date="2026-12-15", error="private diagnostic")
    for row in (marker, failed, receipt(), receipt(cleanup_warning="private diagnostic")):
        worker.record_progress(tmp_path, row)
    data = worker.progress_path(tmp_path).read_bytes()
    report, digest = api.proposal(PREFIX + "status", data, NOW)
    result = json.loads(report)
    assert api.sha(report.encode()) == digest and result["ledger_sha256"] == api.sha(data)
    assert result["result"] == "INVENTORY" and result["selected"] == []
    assert result["ledger_pass_days"] == 1 and result["failed"] == ["2026-12-15"]
    assert result["gap_receipts"] == [gap] and not set(result["missing"]) & api.GAPS
    assert result["gaps"] == sorted(api.GAPS) and result["disputed"] == []
    assert "private" not in report and OBS not in report and DAY not in result["missing"]
    assert NOW.date().isoformat() not in result["missing"]


def test_real_worker_dry_run_does_not_claim_or_hide_a_receipt():
    dry = receipt(result="DRY_RUN")
    del dry["remote_name"], dry["generation_id"]
    assert DAY in api.inventory(wire(dry), NOW.date())["missing"]
    for pair in [(dry, receipt()), (receipt(), dry)]:
        assert api.inventory(wire(*pair), NOW.date())["ledger_pass_days"] == 1
    with pytest.raises(ValueError):
        api.inventory(wire({**dry, "bytes": False}), NOW.date())


def test_failure_only_reconciles_with_a_pass_for_its_own_generation():
    failed = dict(schema=api.SCHEMA, date=DAY, generation_id=OBS, result="FAIL")
    with pytest.raises(ValueError):
        api.inventory(wire({**failed, "series": "daily-cdr-day-archives"}), NOW.date())
    assert api.inventory(wire(failed), NOW.date())["failed"] == [DAY]
    assert api.inventory(wire(failed, receipt()), NOW.date())["ledger_pass_days"] == 1
    other = OBS[:-1] + "2"
    data = wire(failed, receipt(generation_id=other))
    report = api.inventory(data, NOW.date())
    assert report["disputed"] == [DAY] and report["ledger_pass_days"] == 0
    with pytest.raises(ValueError):
        api.proposal(PREFIX + "plan-dates " + DAY, data, NOW)


def test_proposal_hash_includes_limit_even_if_fewer_dates_are_eligible():
    now = datetime(2026, 5, 16, 8, tzinfo=api.HOBART)
    data = wire(dict(schema=api.SCHEMA, date="2026-05-13", result="FAIL"))
    body, digest = api.proposal(PREFIX + "plan-backfill 2", data, now)
    larger, changed = api.proposal(PREFIX + "plan-backfill 3", data, now)
    assert json.loads(body)["selected"] == json.loads(larger)["selected"]
    assert json.loads(body)["max_days"] == 2 and digest != changed


@pytest.mark.skipif(os.name != "posix", reason="Linux spool permissions")
def test_installer_preserves_metadata_custody(tmp_path):
    script = Path("deploy/pi/install-day-archive.sh").read_text(encoding="utf-8")
    # Run the entire spool stage, without package installation or system services.
    stage, rest = script.split("# System python used by ar-local-daily", 1)
    assert "$SPOOL" not in rest and "/var/lib/ar-local-day-archives" not in rest
    stage = stage.replace("SPOOL=/var/lib/ar-local-day-archives", 'SPOOL="$TEST_SPOOL"')
    assert "/var/lib/" not in stage
    uid, gid = os.getuid(), os.getgid()
    stage = stage.replace("-o root -g root", f"-o {uid} -g {gid}")
    spool = tmp_path / "isolated-spool"
    env = dict(PATH="/usr/bin:/bin", AR_LOCAL_USER=str(uid), AR_LOCAL_GROUP=str(gid), TEST_SPOOL=str(spool))
    for existing in (False, True):
        if existing:
            (spool / "meta").chmod(0o775)
        subprocess.run(["bash", "-s"], input=stage, text=True, env=env, check=True, cwd=tmp_path)
        for name in ("meta", "requests", "work", "verify", "locks"):
            installed = (spool / name).lstat()
            assert stat.S_ISDIR(installed.st_mode)
            assert (installed.st_uid, installed.st_gid) == (uid, gid)
            assert stat.S_IMODE(installed.st_mode) == (0o700 if name == "meta" else 0o775)


@pytest.mark.skipif(os.name != "posix", reason="Linux receipt permissions")
def test_worker_creates_private_ledger_and_preserves_reviewed_read_access(tmp_path):
    worker.record_progress(tmp_path, receipt())
    path = worker.progress_path(tmp_path)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.parent.chmod(0o710)
    path.chmod(0o640)
    worker.record_progress(tmp_path, receipt())
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o710
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert len(path.read_bytes().splitlines()) == 2


def test_control_rows_cannot_carry_a_foreign_series():
    row = dict(schema=api.SCHEMA, kind="control", date="CONTROL", result="PASS")
    for control in (row, {**row, "series": api.SERIES}):
        assert api.inventory(wire(control, receipt()), NOW.date())["ledger_pass_days"] == 1
    with pytest.raises(ValueError):
        api.inventory(wire(receipt(), {**row, "series": "daily-cdr-day-archives"}), NOW.date())


def test_later_failures_cannot_turn_a_receipt_into_a_repair_candidate():
    failure = dict(schema=api.SCHEMA, date=DAY, result="FAIL")
    for trailing in ((failure,), (failure, failure), (failure, receipt())):
        data = wire(receipt(), *trailing)
        report = api.inventory(data, NOW.date())
        assert report["disputed"] == [DAY] and DAY not in report["failed"] + report["missing"]
        with pytest.raises(ValueError):
            api.proposal(PREFIX + "plan-dates " + DAY, data, NOW)


@pytest.mark.parametrize("action", ["status", "plan-dates 2026-05-13", "plan-backfill 1"])
def test_quiet_period_allows_inventory_without_a_maintenance_budget(action):
    body, digest = api.proposal(PREFIX + action, wire(receipt()), NOW.replace(hour=1))
    report = json.loads(body)
    assert api.sha(body.encode()) == digest and report["ledger_pass_days"] == 1
    assert report["max_runtime_seconds"] == report["wait_timeout_seconds"] == 0


def test_proposal_uses_only_missing_or_failed_days_and_binds_every_byte():
    data = wire(receipt())
    cmd = PREFIX + "plan-backfill 2"
    body, digest = api.proposal(cmd, data, NOW)
    assert json.loads(body)["selected"] == ["2026-05-13", "2026-05-15"]
    assert json.loads(body)["result"] == "PROPOSAL_ONLY"
    assert digest != api.proposal(cmd, data + data, NOW)[1]
    assert digest != api.proposal(cmd, data, NOW + timedelta(seconds=1))[1]
    assert digest != api.proposal(cmd.replace("cc", "dd"), data, NOW)[1]
    targets = ["2026-05-13", "2026-12-15"]
    named = api.proposal(PREFIX + "plan-dates " + ",".join(targets), data, NOW)
    assert json.loads(named[0])["selected"] == targets
    with pytest.raises(ValueError):
        api.proposal(PREFIX + "plan-dates " + DAY, data, NOW)


@pytest.mark.parametrize("bad", [
    "stop", "merge-report", "merge-apply", "dates 2026-05-13", "backfill 1", "status; id",
    "status\n", "status ", "-c status", "plan-dates 2026-02-29", "plan-dates 2026-05-12",
    "plan-dates 2026-12-17", "plan-dates 2026-12-18", "plan-dates 2026-12-12,2026-12-12",
    "plan-dates 2026-12-13,2026-12-12", "plan-dates 2026-12-12/../etc", "plan-backfill 0",
    "plan-backfill 41", "plan-backfill 01", "plan-backfill １", "plan-backfill -1",
    *("plan-dates " + day for day in sorted(api.GAPS)),
])
def test_unavailable_commands(bad):
    with pytest.raises(ValueError):
        api.parse(PREFIX + bad, NOW.date())


@pytest.mark.parametrize("update", [
    dict(series="daily-cdr-day-archives"), dict(schema="unknown"), dict(kind="gap"),
    dict(generation_id="obs-2026-12-15-adfd6c6b4db55121"), dict(bytes=True), dict(bytes=0),
    dict(sha256=""), dict(result="DEFERRED"), dict(remote_name="../" + DAY + ".tar.zst"),
])
def test_false_evidence_rejected(update):
    with pytest.raises(ValueError):
        api.inventory(wire(receipt(**update)), NOW.date())


def test_generations_and_clashing_evidence():
    other = OBS[:-1] + "2"
    revised = receipt(generation_id=other, remote_name=f"{DAY}.{other}.tar.zst", bytes=100)
    assert api.inventory(wire(receipt(), revised), NOW.date())["ledger_pass_days"] == 1
    for bad in (receipt(bytes=100), receipt(result="FAIL"), receipt(bytes=100, generation_id=other)):
        data = wire(receipt(), bad)
        assert api.inventory(data, NOW.date())["disputed"] == [DAY]
        with pytest.raises(ValueError):
            api.proposal(PREFIX + "plan-dates " + DAY, data, NOW)
    for malformed in (b"", wire(receipt())[:-1], wire(receipt()).replace(b"{", b'{"date":"2026-12-16",')):
        with pytest.raises(ValueError):
            api.inventory(malformed, NOW.date())


def test_transport_has_no_interpreter_or_production_operations(monkeypatch):
    workflow = Path(".github/workflows/pi-day-archive-backfill.yml").read_text()
    assert "python3 -ISB scripts/pi_archive_maintenance.py --client" in workflow
    assert "schedule:" not in workflow
    for fragment in ("bash -s", "systemd-run", "sudo ", "merge-apply", "ssh ar-local-pi5", "stop "):
        assert fragment not in workflow
    env = dict(MODE="plan-dates", DATES="2026-05-13 2026-05-15", MAX_DAYS="8")
    cmd = api.client_command(env, "c" * 64, NOW.date())
    assert cmd == PREFIX + "plan-dates 2026-05-13,2026-05-15"
    for changes in [dict(MODE="plan-backfill"), dict(MODE="status"), dict(DATES=";id"),
                    dict(MODE="status\n", DATES=""), dict(MAX_DAYS="-1")]:
        with pytest.raises(ValueError):
            api.client_command({**env, **changes}, "c" * 64, NOW.date())
    calls = []
    monkeypatch.setattr(api.sys, "argv", ["test", "--client"])
    monkeypatch.setattr(api, "datetime", type("Time", (), {"now": staticmethod(lambda tz: NOW)}))
    for k, v in {**env, "GITHUB_ACTIONS": "true"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: calls.append((args, kwargs)))
    assert api.main() == 0
    source = api.sha(Path(api.__file__).read_bytes())
    assert calls == [(["ssh", "-n", "-T", "ar-local-pi5", cmd.replace("c" * 64, source)],
                      dict(stdin=subprocess.DEVNULL, timeout=60, check=True))]


@pytest.mark.skipif(os.name != "posix", reason="Linux path containment and uid contract")
def test_file_controls(tmp_path, monkeypatch):
    # The test harness may have a writable /tmp, so evaluate relative to a held test root.
    original = os.open
    monkeypatch.setattr(os, "open", lambda name, *a, **kw: original(tmp_path if name == "/" else name, *a, **kw))
    ledger = tmp_path / "ledger"
    ledger.write_bytes(b"abc")
    ledger.chmod(0o640)
    read = lambda: api.checked_bytes(Path("/ledger"), os.getuid(), 3)
    assert read() == b"abc"
    ledger.chmod(0o751)
    with pytest.raises(ValueError):
        api.checked_bytes(Path("/ledger"), os.getuid(), 3, source=True)
    ledger.chmod(0o755)
    assert api.checked_bytes(Path("/ledger"), os.getuid(), 3, source=True) == b"abc"
    meta = tmp_path / "meta"
    meta.mkdir()
    monkeypatch.setattr(api, "LEDGER", Path("/meta/receipt"))
    (meta / "receipt").write_bytes(b"abc")
    (meta / "receipt").chmod(0o640)
    for mode in (0o775, 0o755, 0o751, 0o750, 0o711, 0o700):
        meta.chmod(mode)
        with pytest.raises(ValueError):
            api.checked_bytes(api.LEDGER, os.getuid(), 3)
    meta.chmod(0o710)
    assert api.checked_bytes(api.LEDGER, os.getuid(), 3) == b"abc"
    for mode in (0o600, 0o644, 0o660, 0o642, 0o4640, 0o2640):
        (meta / "receipt").chmod(mode)
        with pytest.raises(ValueError):
            api.checked_bytes(api.LEDGER, os.getuid(), 3)
    (meta / "receipt").chmod(0o640)
    with monkeypatch.context() as patch:
        wrong_group = os.getgid() + 1
        patch.setattr(os, "getgid", lambda: wrong_group)
        with pytest.raises(ValueError):
            api.checked_bytes(api.LEDGER, os.getuid(), 3)
    ledger.chmod(0o666)
    with pytest.raises(ValueError):
        read()
    ledger.chmod(0o640)
    with pytest.raises(ValueError):
        api.checked_bytes(Path("/ledger"), os.getuid(), 2)
    os.link(ledger, tmp_path / "extra")
    with pytest.raises(ValueError):
        read()
    (tmp_path / "link").symlink_to(ledger)
    with pytest.raises(OSError):
        api.checked_bytes(Path("/link"), os.getuid(), 3)
    os.mkfifo(tmp_path / "fifo")
    with pytest.raises(ValueError):
        api.checked_bytes(Path("/fifo"), os.getuid(), 3)


def test_session_only_accepts_login_shell_with_closed_stdin():
    argv = ["-c", PREFIX + "status"]
    api.require_session(argv, {}, io.BytesIO())
    for args, env, data in [([], {}, b""), (["-i", argv[1]], {}, b""), (argv + ["--client"], {}, b""),
                            (argv, {"SSH_TTY": "tty"}, b""), (argv, {"SSH_ORIGINAL_COMMAND": ""}, b""),
                            (argv, {}, b"ignored program")]:
        with pytest.raises(ValueError):
            api.require_session(args, env, io.BytesIO(data))
