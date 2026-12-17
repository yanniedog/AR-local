"""Exercise hosted worker edge conditions without a systemd host or network."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

WORKER = (Path(__file__).parents[1] / "deploy/pi/quality-canary-worker.sh").read_text()
LINUX = pytest.mark.skipif(sys.platform != "linux", reason="hosted worker requires Linux Bash")


def shell(script, root, **env):
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + script], cwd=root,
                          env={**os.environ, **env}, capture_output=True, text=True, timeout=12)


@pytest.mark.parametrize("status,commit,ok", [("BLOCKED", "a", True), ("PASS", "b", False),
                                              ("BLOCKED", "b", False), ("PARTIAL", "a", False)])
def test_inspection_checks_identity_even_on_blocked_receipts(tmp_path, status, commit, ok):
    source = tmp_path / "source"
    (tmp_path / "canary-unit.json").write_text(json.dumps(
        dict(operation=str(tmp_path), source=str(source), expected_commit="a"*40)))
    (tmp_path / "canary.json").write_text(json.dumps(
        dict(target_commit=commit*40, result=status, error="private detail")))
    inspect = WORKER.split('exec /usr/bin/python3 -I - "$OP" "$COMMIT" "$C"', 1)[1]
    snippet = inspect.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    result = subprocess.run([sys.executable, "-I", "-", str(tmp_path), "a"*40, str(source)],
                            input=snippet, text=True, capture_output=True, timeout=8)
    assert (result.returncode == 0) == ok
    assert "private detail" not in result.stdout
    assert result.stdout.startswith(status + " canary.json sha256 ") == ok


@LINUX
def test_empty_discovery_and_failed_discovery_are_distinct(tmp_path):
    start = WORKER.index("find /srv/ar-local -mindepth")
    pipeline = WORKER[start:WORKER.index("\n    fi", start)].replace("/srv/ar-local", ".")
    empty = shell(pipeline, tmp_path)
    assert empty.returncode == 0 and not empty.stdout
    (tmp_path / "quality-operation-gh-2-1").mkdir()
    (tmp_path / "private").mkdir()
    assert shell(pipeline, tmp_path).stdout == "quality-operation-gh-2-1\n"
    assert shell("find() { return 2; }\n" + pipeline, tmp_path).returncode
    assert shell("grep() { return 2; }\n" + pipeline, tmp_path).returncode


@LINUX
def test_staging_failure_cannot_occupy_final_name_or_replace_dirty_candidate(tmp_path):
    start = WORKER.index('DEST="$C"')
    checkout = WORKER[start:WORKER.index('DCOPY=', start)].replace("/srv/ar-local/", '"$PWD"/')
    driver = r'''
C="$PWD/candidate"
COMMIT=reviewed
git() {
  if [ "$1" = clone ]; then mkdir -p "$C/.git"; return 0; fi
  [ "$1" = -C ] && [ "$2" = "$C" ] || exit 99
  shift 2
  case "$*" in
    "-c core.hooksPath=/dev/null fetch "*) ;;
    "-c core.hooksPath=/dev/null checkout --quiet --detach reviewed")
      test "$C" != "$DEST" || exit 98
      echo staged > "$C/partial"
      test "$INTERRUPT" != 1 || exit 97 ;;
    "rev-parse FETCH_HEAD"|"rev-parse HEAD") echo reviewed ;;
    "rev-parse --show-toplevel") echo "$C" ;;
    "remote get-url origin") echo https://github.com/yanniedog/AR-local.git ;;
    "status --porcelain -uall") if [ -f "$C/dirty" ]; then echo dirty; fi ;;
    *) exit 96 ;;
  esac
}
''' + checkout
    final = tmp_path / "candidate"
    assert shell(driver, tmp_path, INTERRUPT="1").returncode == 97 and not final.exists()
    completed = shell(driver, tmp_path, INTERRUPT="0")
    assert completed.returncode == 0, completed.stderr
    assert (final / "partial").read_text().strip() == "staged"
    (final / "dirty").write_text("preserve")
    assert shell(driver, tmp_path, INTERRUPT="0").returncode == 1
    assert (final / "dirty").read_text() == "preserve"


@LINUX
def test_sweep_checks_exact_owner_before_accepting_absent_child(tmp_path):
    start = WORKER.index('if [ "$MODE" = stop ]; then')
    sweep = WORKER[start:WORKER.index("\ntest -x", start)]
    driver = r'''
MODE=stop
set -- 1 2 3 4 5 6 7 8 "quality-v1 canary matching"
GOOD=ar-local-queue-task-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.service
OTHER=ar-local-queue-task-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.service
systemctl() {
  if [ "$1" = list-units ]; then echo "$OTHER loaded"; echo "$GOOD loaded"; return; fi
  if [ "$5" = "$GOOD" ]; then request=matching; else request=matching-other; fi
  echo "argv[]=/usr/local/libexec/ar-local-quality/command --queued quality-v1 canary $request ;"
}
sudo() { test "$5" = "$GOOD" || exit 23; touch stopped; }
stopped() { test -f stopped; }
stop_child() { test -f stopped; echo verified; }
''' + sweep
    result = shell(driver, tmp_path)
    assert result.returncode == 0 and result.stdout.strip() == "verified", result.stderr


@LINUX
def test_term_reaps_launcher_and_retains_admission_until_child_stops(tmp_path):
    start = WORKER.index("finish_child() {")
    handlers = WORKER[start:WORKER.index("trap on_term", start)]
    driver = handlers + r'''
CTL="$PWD"
OP_ID="gh-1-1"
stop_child() {
  test -f reaped || exit 10
  if [ ! -f retry ]; then touch retry; return 1; fi
  echo stopped
}
(
  trap 'touch reaped; exit 0' TERM
  touch ready
  for _ in {1..50}; do sleep 0.1; done
) &
HELPER=$!
for _ in {1..100}; do [ -e ready ] && break; sleep 0.01; done
on_term
'''
    result = shell(driver, tmp_path)
    assert result.returncode == 143 and result.stdout.strip() == "stopped", result.stderr
    assert (tmp_path / "gh-1-1.cancelled").exists()
