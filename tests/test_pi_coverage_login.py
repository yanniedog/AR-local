"""The hosted account may request the installed coverage report and nothing else."""
import hashlib
import io
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import pytest

from scripts import pi_coverage_login as login
from scripts import pi_coverage_report as report

ROOT = Path(__file__).resolve().parents[1]
PINS = "a" * 64 + " " + "b" * 64
REQUEST = ["-c", "coverage 14 " + PINS]


@pytest.mark.parametrize("days", ("1", "14", "59", "60"))
def test_exact_grammar(days):
    assert login.parse(["-c", f"coverage {days} {PINS}"], {}) == (days, *PINS.split())


@pytest.mark.parametrize("argv", [
    [], ["-i"], ["-c", "status"], ["-c", "bash -s"], ["-c", "coverage 14"], REQUEST + ["more"],
    ["-c", "coverage 00 " + PINS], ["-c", "coverage 61 " + PINS], ["-c", "coverage 01 " + PINS],
    ["-c", "coverage 1 " + PINS.upper()], ["-c", "coverage 1 " + PINS + "\n"],
    ["-c", "coverage 1 " + PINS + "; date"], ["-c", "coverage 1 " + PINS[:-1]],
])
def test_reject_other_commands_before_inspecting_host(argv):
    with pytest.raises(ValueError):
        login.serve(argv, {}, io.BytesIO())


@pytest.mark.parametrize("env", [{"SSH_TTY": "pty"}, {"SSH_ORIGINAL_COMMAND": "coverage"}, {"SSH_ORIGINAL_COMMAND": ""}])
def test_reject_interactive_or_substituted_invocation(env):
    with pytest.raises(ValueError):
        login.parse(REQUEST, env)


def test_pin_and_no_stdin_before_reading_status(monkeypatch):
    checked = []
    monkeypatch.setattr(login, "check_identity", lambda: checked.append("identity"))
    monkeypatch.setattr(login, "trusted_file", lambda path, pin: checked.append((path, pin)))
    monkeypatch.setattr(login, "host_summary", lambda: pytest.fail("read host"))
    with pytest.raises(ValueError):
        login.serve(REQUEST, {}, io.BytesIO(b"body"))
    assert checked == ["identity", (login.LOGIN, "a" * 64), (login.REPORT, "b" * 64)]


@pytest.mark.parametrize("rc", (0, 2, 3))
def test_only_fixed_unprivileged_child_and_no_retry(monkeypatch, rc):
    calls = []
    monkeypatch.setattr(login, "check_identity", lambda: None)
    monkeypatch.setattr(login, "trusted_file", lambda path, pin: b"verified source")
    monkeypatch.setattr(login, "host_summary", lambda: None)

    def run(args, **kwargs):
        calls.append(args)
        assert kwargs["input"] == b"verified source"
        assert kwargs["env"] == login.ENV and kwargs["cwd"] == "/"
        assert kwargs["timeout"] == 150 and "shell" not in kwargs
        return SimpleNamespace(returncode=rc)

    monkeypatch.setattr(login.subprocess, "run", run)
    assert login.serve(REQUEST, {"PYTHONPATH": "never"}, io.BytesIO()) == rc
    assert calls == [["/usr/bin/python3", "-ISB", "-", "/srv/ar-local/data", "14"]]


@pytest.mark.parametrize("failure", ("pin", "parent", "owner", "linked", "write", "symlink", None))
def test_installed_custody(monkeypatch, tmp_path, failure):
    f = tmp_path / "installed"
    f.write_bytes(b"content")
    digest = hashlib.sha256(f.read_bytes()).hexdigest()

    def metadata(path):
        if path != f:
            mode = 0o777 if failure == "parent" else 0o755
            return SimpleNamespace(st_mode=stat.S_IFDIR | mode, st_uid=0)
        mode = stat.S_IFLNK if failure == "symlink" else stat.S_IFREG
        return SimpleNamespace(st_mode=mode | (0o775 if failure == "write" else 0o755),
                               st_uid=int(failure == "owner"), st_nlink=1 + int(failure == "linked"), st_size=7)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", metadata)
        if failure:
            with pytest.raises(ValueError):
                login.trusted_file(f, "0" * 64 if failure == "pin" else digest)
        else:
            assert login.trusted_file(f, digest) == b"content"


@pytest.mark.parametrize("uid,groups,group_name,members,allowed", [
    (0, [], login.ROLE, [], False),
    (1000, [1000, 27], login.ROLE, [], False),
    (1000, [0], login.ROLE, [], False),
    (1000, [1000], "sudo", [], False),
    (1000, [1000], login.ROLE, ["other"], False),
    (1000, [1000], login.ROLE, [], True),
    (1000, [], login.ROLE, [login.ROLE], True),
])
@pytest.mark.parametrize("other_gid", [1000, 1001])
def test_dedicated_login_identity(monkeypatch, uid, groups, group_name, members, allowed, other_gid):
    account = SimpleNamespace(pw_name=login.ROLE, pw_shell=str(login.LOGIN), pw_uid=uid, pw_gid=1000)
    other = SimpleNamespace(pw_name="other", pw_uid=1001, pw_gid=other_gid)
    group = SimpleNamespace(gr_name=group_name, gr_mem=members)
    fake_os = SimpleNamespace(getuid=lambda: uid, geteuid=lambda: uid, getgroups=lambda: groups,
                              getgid=lambda: 1000, getegid=lambda: 1000)
    monkeypatch.setattr(login, "os", fake_os)
    monkeypatch.setattr(login, "sys", SimpleNamespace(flags=SimpleNamespace(isolated=1, no_site=1, dont_write_bytecode=1)))
    monkeypatch.setattr(login, "__file__", str(login.LOGIN))
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwuid=lambda _: account, getpwall=lambda: [account, other]))
    monkeypatch.setitem(sys.modules, "grp", SimpleNamespace(getgrgid=lambda _: group))
    if allowed and other_gid != account.pw_gid:
        login.check_identity()
    else:
        with pytest.raises(ValueError):
            login.check_identity()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux file descriptor traversal")
def test_data_lookups_reject_substituted_directories_and_files(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    fixture = ROOT / "tests/fixtures/coverage-report-20261113.json"
    (real / "status").write_bytes(fixture.read_bytes())
    (real / "other").symlink_to(real / "status")
    (tmp_path / "alias").symlink_to(real, target_is_directory=True)
    os.mkfifo(real / "fifo")
    assert report.status_report(report.load(real / "status"))["total"] == 11
    for path in (real / "other", real / "fifo", tmp_path / "alias/status"):
        with pytest.raises(OSError):
            report.readonly_fd(path)
    with pytest.raises(OSError):
        report.run_names(tmp_path / "alias")


def test_no_client_shell_stream_sudo_or_report_upload():
    text = (ROOT / ".github/workflows/pi-coverage-report.yml").read_text()
    assert text.count("ssh -T -n ") == text.count("ar-local-pi5") == 1
    assert 'ar-local-pi5 "coverage $DAYS $login $report"' in text
    for forbidden in ("sudo", "bash -s", "python3 -", "scp ", "< scripts/"):
        assert forbidden not in text
    assert "::stop-commands::" in text
    for f in ("pi_coverage_login.py", "pi_coverage_report.py"):
        assert "sha256sum scripts/" + f in text


def test_status_limits_service_properties_and_drops_untrusted_output(monkeypatch, capsys):
    def run(args, **kwargs):
        assert args[:3] == ["/usr/bin/systemctl", "--no-pager", "show"]
        assert all(name.startswith("ar-local-") for name in args[4:])
        assert kwargs["stdin"] == login.subprocess.DEVNULL and kwargs["timeout"] == 12
        return SimpleNamespace(returncode=1, stdout=b"Result=failed\nEnvironment=SECRET\nId=::error::test\n")

    monkeypatch.setattr(login.os, "statvfs", lambda _: SimpleNamespace(f_frsize=4096, f_bavail=20), raising=False)
    monkeypatch.setattr(login.subprocess, "run", run)
    login.host_summary()
    assert capsys.readouterr().out.splitlines() == [
        "DISK_AVAILABLE_BYTES 81920", "UNIT Result failed", "HOST_STATE_INCOMPLETE",
    ]


def test_missing_population_does_not_claim_an_empty_result(tmp_path):
    root = tmp_path / "2026-11-13"
    exports = root / "_exports"
    exports.mkdir(parents=True)
    (exports / "ingest-status.json").write_bytes((ROOT / "tests/fixtures/coverage-report-20261113.json").read_bytes())
    assert report.day_report(root)[0]["population"] == "NOT_CHECKED"
    (exports / "provider-population-report.json").write_text(
        '{"run_date":"2026-11-12","provider_population":{"status":"unknown","findings":[]}}'
    )
    assert report.day_report(root)[0]["population"] == "NOT_CHECKED"


@pytest.mark.parametrize("contents", [b'{"total":', b"null", None])
def test_invalid_export_never_replaced_with_an_older_success(tmp_path, monkeypatch, capsys, contents):
    root = tmp_path / "runs" / "2026-11-13"
    exported = root / "_exports" / "ingest-status.json"
    legacy = root / "banks" / "ingest-status.json"
    exported.parent.mkdir(parents=True)
    legacy.parent.mkdir()
    legacy.write_bytes((ROOT / "tests/fixtures/coverage-report-20261113.json").read_bytes())
    assert report.main([str(tmp_path)]) == 0
    assert "failure_rows=11" in capsys.readouterr().out
    if contents is None:
        original = report.readonly_fd

        def denied(path, **kwargs):
            if Path(path) == exported:
                raise PermissionError
            return original(path, **kwargs)

        monkeypatch.setattr(report, "readonly_fd", denied)
    else:
        exported.write_bytes(contents)
    assert report.main([str(tmp_path)]) == (3 if contents is None else 2)
    assert "failure_rows=UNKNOWN" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform != "linux", reason="Linux directory handles")
def test_listing_requires_read_permission_only_on_final_directory(monkeypatch, tmp_path):
    original = os.open
    calls = []

    def opened(path, flags, **kwargs):
        calls.append((path, flags))
        return original(path, flags, **kwargs)

    (tmp_path / "runs").mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(report.os, "open", opened)
        assert report.run_names(tmp_path / "runs") == []
    assert all(flags & os.O_PATH for _, flags in calls[:-1])
    assert calls[-1][0] == "." and not calls[-1][1] & os.O_PATH
