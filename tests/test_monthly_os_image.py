"""Isolate the pack function. No service, network, production data or privilege."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess

import pytest


IMAGE = Path(__file__).resolve().parents[1] / "docs/pi-os-recovery-image"
CHECK = runpy.run_path(str(IMAGE / "pi-os-recovery-image-check.py"))
SCRIPT = (IMAGE / "pi-os-recovery-image.sh").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)


def marker():
    return dict(
        scope="monthly-os-recovery-v2", credentials_on_drive=False,
        completed_at=NOW.isoformat(), sha256sums_sha256="a" * 64,
        date="2026-12-01", host="host", remote="drive:dir/monthly-os-recovery/2026-12-01-host",
        compressed_bytes=1, verified="rclone check --download", state_compared=True, tar_exit_zero=True,
    )


def test_cutoff_and_receipt(tmp_path):
    status = tmp_path / "last-result.json"
    verdict = CHECK["verdict"]
    assert verdict(status, now=NOW) == "OS_IMAGE_NEVER_RAN"
    status.write_text("{", encoding="utf-8")
    assert verdict(status, now=NOW) == "OS_IMAGE_STATUS_UNREADABLE"
    status.write_text(json.dumps(marker()), encoding="utf-8")
    assert verdict(status, now=NOW + timedelta(days=35)) is None
    assert verdict(status, now=NOW + timedelta(days=35, seconds=1)) == "OS_IMAGE_STALE"
    assert verdict(status, now=NOW - timedelta(seconds=1)) == "OS_IMAGE_STATUS_UNREADABLE"


@pytest.mark.parametrize("bad", [
    {"compressed_bytes": True}, {"credentials_on_drive": 0}, {"result": "unknown"},
    {"remote": ""}, {"host": False}, {"date": "2026-12-02"},
    {"completed_at": "2026-12-01"}, {"sha256sums_sha256": "yes"},
    {"sha256sums_sha256": 7}, {"scope": None}, {"state_compared": 1},
    {"tar_exit_zero": False}, {"verified": "rclone check one-way size+hash"},
])
def test_incomplete_never_clears_incident(tmp_path, bad):
    status = tmp_path / "last-result.json"
    status.write_text(json.dumps(marker() | bad), encoding="utf-8")
    assert CHECK["verdict"](status, now=NOW)


@pytest.mark.parametrize("body, problem", [
    ("[]", "OS_IMAGE_STATUS_UNREADABLE"),
    ('{"result":"FAILED"}', "OS_IMAGE_RUN_FAILED"),
    ('{"credentials_on_drive":false}', "OS_IMAGE_UNCONFIRMED_CAPTURE"),
])
def test_legacy_and_failure(tmp_path, body, problem):
    status = tmp_path / "status"
    status.write_text(body, encoding="utf-8")
    assert CHECK["verdict"](status, now=NOW) == problem


# Shell doubles for command statuses. Run only the function under test. No run
# of this module can enter the script's host, scheduling, upload or cleanup code.
HARNESS = r"""
set -euo pipefail
STATE_WORK=private M=meta LEVEL=19 THREADS=3
mkdir private meta state
fail() { echo "FAILED $*"; exit 1; }
log() { echo "$*"; }
check_window() { echo "WINDOW"; }
check_activity() {
  if [ "$case" = busy ] && [ "$attempt" = 2 ]; then fail busy; fi
  if [ "$case" = added ] && [ -f "private/attempt-$attempt.tar.zst" ]; then
    echo new > "state/new-$attempt"
  fi
}
tar() {
  if [ "$1" = --compare ]; then
    cat >/dev/null
    if [ "$case" = differ ] || { [ "$case" = once ] && [ "$attempt" = 1 ]; }; then return 1; fi
    if [ "$case" = compare_error ]; then return 2; fi
    return 0
  fi
  echo "capture $attempt"
  if [ "$case" = socket ]; then echo "tar: ./socket: socket ignored" >&2; fi
  if [ "$case" = warn ]; then echo "tar: state: file changed as we read it" >&2; fi
  if [ "$case" = fatal ]; then return 2; fi
  if [ "$case" = churn ] || { [ "$attempt" = 1 ] && [[ "$case" = retry || "$case" = busy ]]; }; then
    echo "tar: state: file changed as we read it" >&2
    return 1
  fi
  return 0
}
zstd() {
  case "$1" in
    -t) [ "$case" != corrupt ];;
    -dcq) cat "$3"; [ "$case" != decompress ];;
    *) cat > "$6"; [ "$case" != compression ];;
  esac
}
"""


@pytest.mark.parametrize("name,case,expected", [
    ("ar-state", "retry", 2), ("ar-state", "once", 2), ("ar-state", "ok", 1),
    ("ar-state", "churn", 0), ("ar-state", "differ", 0), ("ar-state", "busy", 0),
    ("ar-state", "compare_error", 0), ("ar-state", "corrupt", 0),
    ("ar-state", "fatal", 0), ("ar-state", "compression", 0), ("ar-state", "decompress", 0),
    ("ar-state", "added", 0), ("ar-state", "warn", 0), ("ar-state", "socket", 0),
    ("ar-code", "churn", 0), ("ar-runs-last7", "churn", 0), ("os-boot-tar", "churn", 0),
    ("os-rootfs", "churn", 0), ("os-rootfs", "warn", 0), ("os-rootfs", "socket", 1),
])
def test_pack(tmp_path, name, case, expected):
    command = SCRIPT[SCRIPT.index("state_inventory() {"):SCRIPT.index("# ---- boot:")]
    command = command.replace("/srv/ar-local/data", '"$PWD"')
    command = HARNESS + "\n" + command + '\npack "$name" accepted\n'
    shell = Path("/bin/bash")
    if os.name == "nt":
        shell = Path(shutil.which("git") or "").parent.parent / "bin/bash.exe"
    if not Path(shell).exists():
        pytest.skip("requires bash")
    result = subprocess.run(
        [shell, "--noprofile", "--norc", "-c", command], cwd=tmp_path, timeout=15,
        env=dict(os.environ, case=case, name=name), text=True, capture_output=True,
    )
    assert result.returncode == (0 if expected else 1), (result.stdout, result.stderr)
    if expected:
        assert (tmp_path / "accepted").read_text().strip() == f"capture {expected}"
    else:
        assert "FAILED" in result.stdout
        if name == "ar-state":
            assert not (tmp_path / "accepted").exists()
    assert result.stdout.count("BEGIN ") <= 2
    if case == "added":
        assert result.stdout.count("BEGIN ") == 2
    if case in {"busy", "fatal", "corrupt", "compression", "decompress", "compare_error"}:
        assert result.stdout.count("BEGIN ") == 1


def test_receipt_emitted_by_builder(tmp_path):
    import sys
    meta = tmp_path / "_meta"
    meta.mkdir()
    sums = meta / "SHA256SUMS"
    code = SCRIPT.split("<<'PYTHON'\n", 1)[1].split("\nPYTHON\n", 1)[0]
    for count in [7, 8]:
        sums.write_bytes(b"a" * 64 + b"\n")
        sums.write_bytes(sums.read_bytes() * count)
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-", str(tmp_path), "2026-12-01",
             "host", "drive:dir/monthly-os-recovery/2026-12-01-host", NOW.isoformat()],
            input=code, text=True, capture_output=True, timeout=10,
        )
        assert result.returncode == (1 if count == 7 else 0), result.stderr
    status = meta / "COMPLETE.json"
    assert CHECK["verdict"](status, now=NOW) is None
    assert json.loads(status.read_bytes())["compressed_bytes"] == sums.stat().st_size


@pytest.mark.skipif(os.name != "posix" or not shutil.which("zstd"), reason="GNU tar and zstd")
def test_round_trip_and_real_state_mismatch(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    data = state / "status"
    data.write_text("immutable initial bytes", encoding="utf-8")
    capture = SCRIPT[SCRIPT.index("state_inventory() {"):SCRIPT.index("# ---- boot:")]
    capture = capture.replace("/srv/ar-local/data", '"$PWD"')
    for mode in ("clean", "changed", "added"):
        command = """
set -euo pipefail
LEVEL=19 THREADS=1
STATE_WORK=private-$mode M=meta-$mode
mkdir "$STATE_WORK" "$M"
fail() { echo "FAILED $*"; exit 1; }
log() { echo "$*"; }
check_window() { :; }
check_activity() {
    if [ "$mode" = added ] && [ -e "$STATE_WORK/attempt-$attempt.tar.zst" ]; then
        echo adding > "state/new-$attempt"
    fi
    if [ "$mode" = changed ] && [ -e "$STATE_WORK/attempt-$attempt.tar.zst" ]; then
        echo "appending $attempt" >> state/status
    fi
}
""" + capture + '\npack ar-state "$mode.tar.zst" -C "$PWD" state\n'
        result = subprocess.run(
            ["/bin/bash", "-c", command], cwd=tmp_path, env=dict(os.environ, mode=mode),
            text=True, capture_output=True, timeout=20,
        )
        assert result.returncode == (0 if mode == "clean" else 1), (result.stdout, result.stderr)
        assert (tmp_path / f"{mode}.tar.zst").exists() == (mode == "clean")
        if mode != "clean":
            assert result.stdout.count("BEGIN ") == 2
            assert "no clean comparison" in result.stdout
