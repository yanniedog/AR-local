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
if [ "$case" != empty ]; then echo present > state/status; fi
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
    ("ar-state", "added", 0), ("ar-state", "warn", 0), ("ar-state", "empty", 0), ("ar-state", "socket", 0),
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


@pytest.mark.parametrize("change", ["exact", "absent", "replaced", "duplicate", "empty", "metadata", "digest", "changed"])
def test_receipt_emitted_by_builder(tmp_path, change):
    import hashlib
    import sys
    meta = tmp_path / "_meta"
    meta.mkdir()
    (meta / "system.txt").write_bytes(b"metadata")
    code = SCRIPT.split("<<'PYTHON'\n", 1)[1].split("\nPYTHON\n", 1)[0]
    names = [
        "arlocal/srv-ar-local-code.tar.zst", "arlocal/srv-ar-local-data-runs-last7.tar.zst",
        "arlocal/srv-ar-local-data-state.tar.zst", "os/boot-firmware.tar.zst",
        "os/nvme0n1-first-4MiB.bin.zst", "os/nvme0n1.sfdisk",
        "os/nvme0n1p1-boot-firmware.img.zst", "os/rootfs-nvme0n1p2.tar.zst",
    ]
    if change == "absent":
        names.pop()
    if change == "duplicate":
        names[-1] = names[0]
    if change == "replaced":
        names[-1] = "os/unexpected"
    if change == "metadata":
        names.append("_meta/system.txt")
    lines = []
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        body = b"" if change == "empty" else name.encode()
        path.write_bytes(body)
        digest = "broken" if change == "digest" else hashlib.sha256(body).hexdigest()
        lines.append(f"{digest}  {name}\n")
    (meta / "SHA256SUMS").write_bytes("".join(lines).encode())
    if change == "changed":
        (tmp_path / names[0]).write_bytes(b"different bytes")
    size = sum(p.stat().st_size for p in tmp_path.rglob("*") if p.is_file())
    def inventory(mode):
        return subprocess.run(
            [sys.executable, "-I", "-S", "-", str(tmp_path), "2026-12-01",
             "host", "drive:dir/monthly-os-recovery/2026-12-01-host", NOW.isoformat(), mode],
            input=code, text=True, capture_output=True, timeout=10,
        )

    status = meta / "COMPLETE.json"
    assert inventory("inspect").returncode == int(change not in {"exact", "changed"})
    assert not status.exists()
    result = inventory("commit")
    if change != "exact":
        assert result.returncode == 1 and not status.exists()
        return
    assert result.returncode == 0, result.stderr
    assert CHECK["verdict"](status, now=NOW) is None
    assert json.loads(status.read_bytes())["compressed_bytes"] == size
    assert inventory("retry").returncode == 0
    (tmp_path / names[-1]).write_bytes(b"replaced")
    assert inventory("retry").returncode != 0


@pytest.mark.parametrize("case,expected", [
    ("partial", "failed"), ("duplicate", "failed"), ("changed", "failed"),
    ("missing", "fresh"), ("unavailable", "failed"), ("same", "verified"),
])
def test_retry_requires_complete_drive_comparison(tmp_path, case, expected):
    shell = "C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else "/bin/bash"
    if not Path(shell).exists():
        pytest.skip("requires bash")
    command = r"""
set -euo pipefail
WORK=. SET=local REMOTE=drive STAMP=day
mkdir -p local/_meta
echo previous > last-result.json
echo marker > local/_meta/COMPLETE.json
echo marker > day.readback-ok
fail() { echo "FAILED $*"; exit 1; }
log() { echo "$*"; }
check_window() { :; }
check_activity() { :; }
check_inventory() { [ "$1" = retry ]; }
rclone() {
  case "$1" in
    lsf)
      [ "$case" != missing ] || return 3
      [ "$case" != unavailable ] || return 1
      echo os/file
      if [ "$case" != partial ]; then echo _meta/COMPLETE.json; fi
      if [ "$case" = duplicate ]; then echo _meta/COMPLETE.json; fi ;;
    cat) echo marker ;;
    check)
      [ "$4" = --download ] || return 1
      echo checked > verified
      [ "$case" != changed ] ;;
    *) exit 71 ;;
  esac
}
""" + SCRIPT[SCRIPT.index("verify_drive() {"):SCRIPT.index("avail=$(df")] + '\necho FRESH\n'
    result = subprocess.run([shell, "--noprofile", "--norc", "-c", command],
                            env=dict(os.environ, case=case), cwd=tmp_path,
                            text=True, capture_output=True, timeout=15)
    assert result.returncode == int(expected == "failed"), result.stderr
    assert ("FRESH" in result.stdout) == (expected == "fresh")
    assert (tmp_path / "verified").exists() == (case in {"same", "changed"})
    assert (tmp_path / "last-result.json").read_text().strip() == (
        "marker" if expected == "verified" else "previous"
    )


def test_observation_order_and_interrupted_status(tmp_path):
    from pi_github_alerts import AlertStore
    store = AlertStore(tmp_path / "spool")
    status = tmp_path / "last-result.json"
    older = datetime.now(timezone.utc) - timedelta(seconds=1)
    status.write_text('{"result":"RUNNING"}', encoding="utf-8")
    assert CHECK["observe_transfer"](store, status) == "OS_IMAGE_INCOMPLETE"
    store.observe("os-recovery-image", CHECK["TITLE"], "OS_IMAGE_RUN_FAILED",
                  healthy=True, observation_at=older, recovery_started_at=older)
    assert store.read()["incidents"]["os-recovery-image"]["active"]
    assert SCRIPT.index('exec 9<') < SCRIPT.index("flock ") < SCRIPT.index("trap 'finish")
    assert SCRIPT.index('"result":"RUNNING"') < SCRIPT.index('install -m 600 "$SHARED_RCLONE_CONFIG"')


@pytest.mark.skipif(os.name != "posix", reason="Linux service lock")
def test_no_failure_during_live_capture(tmp_path):
    import fcntl
    from pi_github_alerts import AlertStore
    store = AlertStore(tmp_path / "spool")
    status = tmp_path / "last-result.json"
    status.write_text('{"result":"RUNNING"}', encoding="utf-8")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert CHECK["observe_when_idle"](store, status) == "OS_IMAGE_ACTIVE"
        assert not store.read()["incidents"]
    finally:
        os.close(fd)
    assert CHECK["observe_when_idle"](store, status) == "OS_IMAGE_INCOMPLETE"


@pytest.mark.skipif(os.name != "posix" or not shutil.which("zstd"), reason="GNU tar and zstd")
def test_round_trip_and_real_state_mismatch(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    data = state / "status"
    data.write_text("immutable initial bytes", encoding="utf-8")
    capture = SCRIPT[SCRIPT.index("state_inventory() {"):SCRIPT.index("# ---- boot:")]
    capture = capture.replace("/srv/ar-local/data", '"$PWD"')
    for mode in ("clean", "changed", "added", "symlink"):
        if mode == "symlink":
            state.rename(tmp_path / "real-state")
            state.symlink_to(tmp_path / "real-state", target_is_directory=True)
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
        if mode == "symlink":
            assert "cannot inventory application state" in result.stdout
            assert "BEGIN " not in result.stdout
        elif mode != "clean":
            assert result.stdout.count("BEGIN ") == 2
            assert "no clean comparison" in result.stdout
