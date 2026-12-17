#!/bin/bash
# Installed worker. The isolated quality gateway supplies every argument.
set -euo pipefail
umask 077
# Use the same hook policy for status, clone, checkout and helper Git reads.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null
MODE="$1"; COMMIT="$2"; PY="$3"; PROFILE="$4"; OP_ID="$5"
MINUTES="$6"; VCACHE="$7"; VCACHE_SHA="$8"
DISP=docs/evidence/cdr-quality-20260912/historical-dispositions.json
DISP_SHA=2992159f9e656a37a05c40c14a52a8e9b745c9f9841ccf289ef4a1c7986d46e9
CTL=/var/lib/ar-local-quality-ci
C="/srv/ar-local/quality-candidate-${COMMIT:0:12}"
OP="/srv/ar-local/quality-operation-$OP_ID"
for dir in /srv /srv/ar-local; do
  test -d "$dir" && test ! -L "$dir" && test "$(readlink -f "$dir")" = "$dir" || exit 1
done
test ! -L "$OP"

# Public workflow logs contain only bounded, allowlisted values.
case "$MODE" in
  preflight|discover)
    TZ=Australia/Hobart date -Is
    systemctl show ar-local-daily.service -p ActiveState -p Result -p ExecMainExitTimestamp
    systemctl show ar-local-drive-backup.service -p ActiveState -p Result -p ExecMainExitTimestamp
    systemctl show ar-local-daily.timer -p UnitFileState -p NextElapseUSecRealtime
    df -h /srv/ar-local | tail -1
    test -x /usr/local/bin/pi-shared-task
    test -x "$PY"
    echo "reviewed interpreter present"
    if [ -d "$C" ] && [ ! -L "$C" ]; then
      echo "candidate present"
    fi
    if [ "$MODE" = discover ]; then
      find /srv/ar-local -mindepth 1 -maxdepth 1 -type d -printf '%f\n' |
        { LC_ALL=C grep -Ex 'quality-(python-[0-9a-f]{12}-[0-9]{8}|operation-gh-[0-9]{1,20}-[0-9]{1,4}|candidate-[0-9a-f]{12})' || test "$?" = 1; } |
        LC_ALL=C sort | tail -100
    fi
    exit 0 ;;
  inspect)
    test -d "$OP"
    exec /usr/bin/python3 -I - "$OP" "$COMMIT" "$C" <<'PY'
from hashlib import sha256
import json, pathlib, sys
op = pathlib.Path(sys.argv[1])
def read(name):
    path = op / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
        raise SystemExit(1)
    return path.read_bytes()
unit = json.loads(read("canary-unit.json"))
if (unit.get("operation"), unit.get("expected_commit"), unit.get("source")) != tuple(sys.argv[1:]):
    raise SystemExit(1)
data = read("canary.json")
r = json.loads(data)
if r.get("target_commit") != sys.argv[2] or r.get("result") not in ("PASS", "FAIL", "BLOCKED"):
    raise SystemExit(1)
print(r["result"], "canary.json sha256", sha256(data).hexdigest())
PY
    ;;
esac

child_unit() {
  test ! -L "$OP/canary-unit.json" || return 1
  if [ ! -e "$OP/canary-unit.json" ]; then return 0; fi
  test -f "$OP/canary-unit.json" || return 1
  /usr/bin/python3 -I - "$OP/canary-unit.json" "$OP" "$COMMIT" "$C" <<'PY'
import json, re, sys
r = json.load(open(sys.argv[1]))
ok = (r.get("schema_version") == 1 and r.get("operation") == sys.argv[2]
      and r.get("source") == sys.argv[4]
      and r.get("expected_commit") == sys.argv[3]
      and re.fullmatch(r"ar-local-quality-canary-[0-9a-f]{12}\.service", r.get("unit", "")))
print(r["unit"] if ok else "MISMATCH")
PY
}
stop_child() {
  local U
  U="$(child_unit)" || return 1
  [ -n "$U" ] || return 0
  [ "$U" != MISMATCH ] || return 1
  stopped "$U" && return 0
  local spec
  spec="$(systemctl show -p ExecStart --value "$U")" || return 1
  [[ "$spec" == *" $C/pi_cdr_quality_activate.py canary-worker "*" --operation $OP --python "* ]] || return 1
  sudo -n systemctl stop --no-block "$U" || return 1
  for _ in $(seq 1 12); do
    stopped "$U" && return 0
    sleep 2
  done
  sudo -n systemctl kill --kill-whom=all --signal=SIGKILL "$U" || return 1
  sleep 2
  stopped "$U"
}
stopped() {
  local state
  state="$(systemctl is-active "$1" 2>/dev/null || true)"
  case "$state" in
    inactive|failed) return 0 ;;
    unknown) [ "$(systemctl show -p LoadState --value "$1")" = not-found ] ;;
    *) return 1 ;;
  esac
}

if [ "$MODE" = stop ]; then
  # Stop the exact queue owner before treating a missing child as terminal.
  # The launcher can still create that child until its queue unit is stopped.
  WANTED="${9:?missing exact canary request}"
  units="$(systemctl list-units --all --plain --no-legend 'ar-local-queue-task-*.service')"
  while read -r unit _; do
    [[ "$unit" =~ ^ar-local-queue-task-[0-9a-f]{32}\.service$ ]] || continue
    stopped "$unit" && continue
    spec="$(systemctl show -p ExecStart --value "$unit")"
    [[ "$spec" == *"/usr/local/libexec/ar-local-quality/command --queued $WANTED "* ]] || continue
    sudo -n systemctl stop --no-block "$unit"
    for _ in $(seq 1 45); do stopped "$unit" && break; sleep 2; done
    stopped "$unit" || exit 1
  done <<< "$units"
  stop_child
  exit 0
fi

test -x "$PY"
# Check current upstream again after waiting for the exclusive queue.
test "$(timeout 45 git ls-remote --exit-code https://github.com/yanniedog/AR-local.git refs/heads/main | cut -f1)" = "$COMMIT"
if [ "$MODE" = seal-cache ]; then
  OUT="/srv/ar-local/quality-audit-cache-$OP_ID"
  test -d "$OP"
  test -f "$OP/canary-unit.json" && test ! -L "$OP/canary-unit.json" || exit 1
  test ! -L "$OP/source-audit" && test ! -L "$OP/source-audit/index.sqlite" || exit 1
  test ! -e "$OUT" && test ! -L "$OUT" || exit 1
  test -d "$C" && test ! -L "$C" && test ! -L "$C/cdr_quality_cache.py" || exit 1
  test "$(git -C "$C" rev-parse HEAD)" = "$COMMIT"
  git -C "$C" ls-files --error-unmatch cdr_quality_cache.py >/dev/null
  status="$(git -C "$C" status --porcelain -uall)"
  test -z "$status"
  unit="$(child_unit)"
  test -n "$unit" && test "$unit" != MISMATCH && stopped "$unit" || exit 1
  # Interrupted staging directories remain private and cannot block a retry.
  nice -n 10 "$PY" -I -B - "$C" "$OP" "$OUT" "$COMMIT" <<'PY'
import ctypes, os, pathlib, sys, tempfile
source, operation, output = map(pathlib.Path, sys.argv[1:4])
sys.path.insert(0, str(source))
from cdr_quality_cache import VerifiedAuditCache, seal_cache

def publish(directory, destination):
    # Linux renameat2 RENAME_NOREPLACE also rejects an empty existing directory.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(directory), -100, os.fsencode(destination), 1):
        raise OSError(ctypes.get_errno(), "cache promotion failed")

stage = pathlib.Path(tempfile.mkdtemp(prefix=".quality-cache-stage-", dir=output.parent))
cache = stage / "cache"
result = seal_cache(source, operation, cache, sys.argv[4], attest_closed=True)
if result["result"] != "SEALED" or result["manifest"] != str(cache / "manifest.json"):
    raise SystemExit(1)
proof = VerifiedAuditCache(cache / "manifest.json", result["sha256"], source_root=source)
proof.close()
publish(cache, output)
stage.rmdir()
print("VERIFIED_CACHE=" + str(output / "manifest.json"))
print("VERIFIED_CACHE_SHA256=" + result["sha256"])
PY
  exit 0
fi

test "$MODE" = canary
HELPER=""
finish_child() {
  # Retain ownership on uncertain state. The queue's hard deadline and
  # systemd binding remain effective even if the worker itself is killed.
  local failed=0
  until stop_child; do
    if [ "$failed" = 0 ]; then echo "child shutdown unconfirmed; retaining admission" >&2; fi
    failed=1
    sleep 1
  done
  return "$failed"
}
on_term() {
  trap '' TERM INT HUP
  touch -- "$CTL/$OP_ID.cancelled" || echo "cancellation marker could not be saved" >&2
  # The helper is the only background job. Use its job identity even if
  # interrupted between the fork and the assignment of HELPER.
  kill -TERM %+ 2>/dev/null || true
  wait || true
  finish_child || true
  exit 143
}
trap on_term TERM INT HUP
NOW_HM="$(TZ=Australia/Hobart date +%H%M)"
{ [ "$NOW_HM" -ge 0330 ] || [ "$NOW_HM" -lt 0030 ]; } || { echo "inside 00:30-03:30 Hobart quiet window"; exit 1; }
D_ACTIVE="$(systemctl show ar-local-daily.service -p ActiveState --value)"
D_RESULT="$(systemctl show ar-local-daily.service -p Result --value)"
D_EXIT="$(systemctl show ar-local-daily.service -p ExecMainExitTimestamp --value)"
[ "$D_ACTIVE" = inactive ] && [ "$D_RESULT" = success ] || { echo "daily ingest not terminally successful ($D_ACTIVE/$D_RESULT)"; exit 1; }
# An inactive unit can report success with no exit timestamp after a reboot.
# GNU date parses an empty string as midnight today. Require a dated exit.
[[ "$D_EXIT" =~ [0-9]{4}-[0-9]{2}-[0-9]{2}[[:space:]][0-9]{2}:[0-9]{2}:[0-9]{2} ]] \
  || { echo "daily ingest exit timestamp missing or incomplete"; exit 1; }
D_DAY="$(TZ=Australia/Hobart date -d "$D_EXIT" +%F 2>/dev/null)" || exit 1
D_NOW="$(TZ=Australia/Hobart date '+%F %H%M')"
D_EXPECTED="${D_NOW% *}"
D_HM="${D_NOW#* }"
# Before the next 01:00 natural ingest, the last due date is yesterday.
if [ "$D_HM" -lt 0100 ]; then
  D_EXPECTED="$(TZ=Australia/Hobart date -d "$D_EXPECTED -1 day" +%F)"
fi
[ "$D_DAY" = "$D_EXPECTED" ] || { echo "latest due natural ingest/validation has not completed (last exit: $D_EXIT)"; exit 1; }
# Parents must be canonical, symlink-free real directories before any
# clone can write through them.
for P in /srv /srv/ar-local; do
  [ -d "$P" ] && [ ! -L "$P" ] && [ "$(readlink -f "$P")" = "$P" ] \
    || { echo "candidate parent $P is not canonical; refusing"; exit 1; }
done
test ! -e "$OP" && test ! -L "$OP" || { echo "operation $OP already exists"; exit 1; }
DEST="$C"
if [ ! -e "$C" ] && [ ! -L "$C" ]; then
  # A disconnect during clone or checkout leaves only private staging.
  STAGE="$(mktemp -d /srv/ar-local/.quality-candidate-stage-XXXXXXXX)"
  C="$STAGE/candidate"
  git clone --quiet --no-checkout https://github.com/yanniedog/AR-local.git "$C"
  git -C "$C" -c core.hooksPath=/dev/null fetch --quiet https://github.com/yanniedog/AR-local.git refs/heads/main
  test "$(git -C "$C" rev-parse FETCH_HEAD)" = "$COMMIT" || { echo "fetched main != $COMMIT"; exit 1; }
  git -C "$C" -c core.hooksPath=/dev/null checkout --quiet --detach "$COMMIT"
fi
# Never switch an existing candidate or repair a dirty tree in place.
[ -d "$C" ] && [ ! -L "$C" ] && [ "$(readlink -f "$C")" = "$C" ] \
  || { echo "candidate path is not a canonical real directory; refusing"; exit 1; }
test -d "$C/.git" && test ! -L "$C/.git" || exit 1
test "$(git -C "$C" rev-parse --show-toplevel)" = "$C"
case "$(git -C "$C" remote get-url origin)" in
  https://github.com/yanniedog/AR-local.git|https://github.com/yanniedog/AR-local|git@github.com:yanniedog/AR-local.git) ;;
  *) echo "candidate origin is not the canonical AR-local URL"; exit 1 ;;
esac
test "$(git -C "$C" rev-parse HEAD)" = "$COMMIT"
status="$(git -C "$C" status --porcelain -uall)"
test -z "$status" || { echo "candidate checkout is dirty after checkout; refusing"; exit 1; }
if [ "$C" != "$DEST" ]; then
  mv --no-clobber --no-target-directory -- "$C" "$DEST"
  test ! -e "$C" && test ! -L "$C" || exit 1
  C="$DEST"
  rmdir -- "$STAGE"
fi
DCOPY="$CTL/$OP_ID.dispositions.json"
test ! -e "$DCOPY" && test ! -L "$DCOPY" || { echo "dispositions copy already exists"; exit 1; }
DSRC="$C/$DISP"
test -f "$DSRC" && test ! -L "$DSRC" || exit 1
(umask 077; cp --no-preserve=all "$DSRC" "$DCOPY")
chmod 0400 "$DCOPY"
test "$(sha256sum "$DCOPY" | cut -d' ' -f1)" = "$DISP_SHA" || { echo "dispositions SHA-256 differs from reviewed value; refusing"; exit 1; }
echo "operation: $OP"
# The helper prints its full result (including dispositions) on
# stdout. Keep failure details private as well.
HLOG="$CTL/$OP_ID.helper-stdout.json"
test ! -e "$CTL/$OP_ID.cancelled"
(set -C; : > "$HLOG"; : > "$HLOG.stderr")
"$PY" "$C/pi_cdr_quality_activate.py" canary --hosted-quality \
  --source "$C" \
  --production /srv/ar-local/AR-local --data-root /srv/ar-local/data \
  --operation "$OP" --expected-commit "$COMMIT" --python "$PY" \
  --dispositions "$DCOPY" --pressure-profile "$PROFILE" --canary-minutes "$MINUTES" \
  ${VCACHE:+--verified-cache "$VCACHE" --verified-cache-sha256 "$VCACHE_SHA"} > "$HLOG" 2> "$HLOG.stderr" &
HELPER=$!
set +e
wait "$HELPER"; RC=$?
set -e
finish_child || exit 1
if [ -f "$OP/canary.json" ] && [ ! -L "$OP/canary.json" ]; then
  sha256sum "$OP/canary.json"
else
  exit 1
fi
exit "$RC"
