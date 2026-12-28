#!/usr/bin/env bash
# Fresh standard public ARM runner only. No Pi, credentials, publication or upload.
set -euo pipefail
umask 077
test "$#" = 5
repo=$1; previous=$2; queue_commit=$3; out=$4; capture_budget=$5
[[ "$capture_budget" =~ ^[0-9]+$ ]]
test "$capture_budget" -ge 600 && test "$capture_budget" -le 2400
test "${GITHUB_ACTIONS:-}" = true
test "${GITHUB_REPOSITORY:-}" = yanniedog/AR-local
case "${GITHUB_EVENT_NAME:-}:${GITHUB_REF:-}" in
  pull_request:refs/pull/*/merge|push:refs/heads/main|workflow_dispatch:refs/heads/main|push:refs/heads/rehearsal/pi-arm64-20261228) ;;
  *) echo 'HOLD: unexpected actual workflow event/ref' >&2; exit 2 ;;
esac
test "$(uname -m)" = aarch64
test "$(cat /proc/1/comm)" = systemd
test "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs
test "$(id -u)" -ne 0
for commit in "$previous" "$queue_commit"; do [[ "$commit" =~ ^[0-9a-f]{40}$ ]]; done
test "$(realpath "$repo")" = "$(realpath "$RUNNER_TEMP/ar-rehearsal-source")"
test "$(realpath "$out")" = "$out"
test "$(dirname "$out")" = "$(realpath "$RUNNER_TEMP")"
[[ "$(basename "$out")" =~ ^ar-arm64-rehearsal\.[a-zA-Z0-9]+$ ]]
R=/srv/ar-local; prod=$R/AR-local; data=$R/data
for p in "$R" /etc/ar-local /var/lib/ar-local-drive-backup/credentials /usr/local/lib/shared-pi-queue /usr/local/bin/pi-shared-task /var/lib/shared-pi-queue; do
  test ! -e "$p" && test ! -L "$p"
done
sudo -n apt-get install -y --no-install-recommends git curl sudo sqlite3 rsync python3-jsonschema python3-referencing python3-venv python3-zstandard python3-pil python3-cryptography tzdata
sudo -n install -d -o "$(id -u)" -g "$(id -g)" -m 0700 "$R" "$data" "$data/runs" "$data/state" /var/lib/shared-pi-queue
git -C "$repo" -c core.hooksPath=/dev/null worktree add --detach "$prod" "$previous"
test "$(git -C "$prod" rev-parse HEAD)" = "$previous"
test -z "$(git -C "$prod" status --porcelain --untracked-files=all)"
sudo -n install -d -o root -g root -m 0755 /usr/local/lib/shared-pi-queue
mkdir -m 0700 "$out/native-queue-src"
for name in pi_shared_queue.py pi_shared_queue_store.py pi_shared_queue_policy.py pi_shared_queue_native.py pi_shared_queue_post_hooks.py pi_shared_task.py; do
  git -C "$repo" show "$queue_commit:$name" > "$out/native-queue-src/$name"
  sudo -n install -o root -g root -m 0644 "$out/native-queue-src/$name" "/usr/local/lib/shared-pi-queue/$name"
  cmp "$out/native-queue-src/$name" "/usr/local/lib/shared-pi-queue/$name"
done
git -C "$repo" show "$queue_commit:deploy/pi/pi-shared-task" > "$out/native-queue-src/pi-shared-task"
sudo -n install -o root -g root -m 0755 "$out/native-queue-src/pi-shared-task" /usr/local/bin/pi-shared-task
cmp "$out/native-queue-src/pi-shared-task" /usr/local/bin/pi-shared-task
# Same genuine baseline source and public network collection, on native ARM.
# Environment stripped; no GitHub token, owner credential, publisher or private data.
cd "$prod"
capture_limit=$((8*1024*1024*1024))
reserve=$((3*1024*1024*1024))
free=$(df -PB1 "$data" | awk 'NR==2 {print $4}')
printf 'native capture preflight free_bytes=%s scoped_logical_limit=%s minimum_reserve=%s\n' "$free" "$capture_limit" "$reserve"
test "$free" -ge "$((2*capture_limit+reserve))"
clean=(env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/nonexistent LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 TZ=Australia/Hobart AR_LOCAL_PORTABLE_ROOT="$R" AR_LOCAL_DATA_ROOT="$data")
# Use the exact predecessor project dependency declaration; Ubuntu system jsonschema 4.10.3 is below its >=4.23 requirement.
venv="$out/native-producer-venv"
test ! -e "$venv" && test ! -L "$venv"
"${clean[@]}" /usr/bin/python3 -m venv --system-site-packages "$venv"
producer_python="$venv/bin/python"
"${clean[@]}" "$producer_python" -m pip --isolated install --index-url https://pypi.org/simple --disable-pip-version-check --no-input --no-cache-dir --only-binary=:all: -r "$prod/requirements.txt"
# Direct real imports and actual existing schemas before any bank request.
"${clean[@]}" "$producer_python" -B - <<'PYIMPORT'
from importlib.metadata import version
import inspect
import cdr_daily, cdr_outputs, cdr_clean_export, app_payload_build, pi_cdr_quality_activate
from cdr_domain.contract_validation import load_schemas, _registry, contract_sha256
from jsonschema import Draft202012Validator
schemas=load_schemas()
assert "registry" in inspect.signature(Draft202012Validator).parameters
for schema in schemas.values(): Draft202012Validator.check_schema(schema)
_registry(schemas)
print("native production import preflight PASS", "jsonschema="+version("jsonschema"), "referencing="+version("referencing"), "zstandard="+version("zstandard"), "Pillow="+version("Pillow"), "contract_sha256="+contract_sha256(),flush=True)
PYIMPORT
free=$(df -PB1 "$data" | awk 'NR==2 {print $4}')
needed=$((2*capture_limit+reserve))
printf 'native immediate pre-GET storage free_bytes=%s required_bytes=%s logical_limit=%s reserve=%s\n' "$free" "$needed" "$capture_limit" "$reserve"
test "$free" -ge "$needed"
timeout --signal=TERM --kill-after=120s "$capture_budget" "${clean[@]}" /usr/local/bin/pi-shared-task --project ar-local --resource ar-local --mode exclusive --cpu-slots 2 --wait-timeout 10 --max-runtime 2400 -- "${clean[@]}" "$producer_python" -B "$prod/cdr_daily.py" --banks-only --runs "$data/runs" --state "$data/state" --no-ram-stage --workers 8 &
capture_pid=$!
verify_capture_terminal() {
  local units
  timeout 5s /usr/bin/python3 -B -c 'import json; assert json.load(open("/var/lib/shared-pi-queue/state.json"))["jobs"] == []' || return 1
  units=$(timeout 5s systemctl list-units --type=service --state=active,activating,deactivating,reloading --no-legend --plain "ar-local-queue-task-*.service") || return 1
  test -z "$units"
}
capture_failure_cleanup() {
  local rc=$?
  trap - EXIT
  kill -TERM "$capture_pid" 2>/dev/null || true
  wait "$capture_pid" 2>/dev/null || true
  if verify_capture_terminal; then echo "native capture terminal queue empty; no active queue units"; else echo "HOLD: native capture terminal queue/cgroup not proved" >&2; fi
  exit "$rc"
}
trap capture_failure_cleanup EXIT
while kill -0 "$capture_pid" 2>/dev/null; do
  free=$(df -PB1 "$data" | awk 'NR==2 {print $4}')
  measurement=$(timeout --signal=TERM --kill-after=5s 30s "${clean[@]}" /usr/bin/python3 -B "$repo/tools/pi_upgrade/capture-inventory.py" measure-live "$data" "$capture_limit") || { echo "HOLD: mutable capture size measurement failed" >&2; exit 2; }
  read -r bytes vanished extra <<< "$measurement"
  [[ "$bytes" =~ ^[0-9]+$ && "$vanished" =~ ^[0-9]+$ && -z "${extra:-}" ]] || { echo "HOLD: invalid mutable capture measurement" >&2; exit 2; }
  if [[ "$vanished" -gt 0 ]]; then
    printf 'native mutable inventory logical_bytes=%s vanished_temp_entries=%s (not frozen)\n' "$bytes" "$vanished"
    repeat=$(timeout --signal=TERM --kill-after=5s 30s "${clean[@]}" /usr/bin/python3 -B "$repo/tools/pi_upgrade/capture-inventory.py" measure-live "$data" "$capture_limit") || { echo "HOLD: mutable capture size repeat failed" >&2; exit 2; }
    read -r repeat_bytes repeat_vanished repeat_extra <<< "$repeat"
    [[ "$repeat_bytes" =~ ^[0-9]+$ && "$repeat_vanished" =~ ^[0-9]+$ && -z "${repeat_extra:-}" ]] || { echo "HOLD: invalid mutable capture repeat" >&2; exit 2; }
    printf 'native mutable inventory repeat logical_bytes=%s vanished_temp_entries=%s (not frozen)\n' "$repeat_bytes" "$repeat_vanished"
    if [[ "$repeat_bytes" -gt "$bytes" ]]; then bytes=$repeat_bytes; fi
  fi
  free_after=$(df -PB1 "$data" | awk 'NR==2 {print $4}')
  if [[ "$free_after" -lt "$free" ]]; then free=$free_after; fi
  needed=$((bytes+reserve))
  if [[ "$free" -lt "$needed" || "$bytes" -gt "$capture_limit" ]]; then
    printf 'HOLD: native capture storage bytes=%s logical_limit=%s host_free=%s required_copy_plus_reserve=%s\n' "$bytes" "$capture_limit" "$free" "$needed" >&2; exit 2
  fi
  sleep 10
done
set +e
wait "$capture_pid"
capture_rc=$?
set -e
trap - EXIT
verify_capture_terminal || { echo "HOLD: native capture terminal queue/cgroup not proved" >&2; exit 2; }
echo "native capture terminal queue empty; no active queue units"
printf 'native capture terminal storage logical_bytes=%s host_free=%s cap=%s reserve=%s\n' "$(du -sb --count-links "$data" | cut -f1)" "$(df -PB1 "$data" | awk 'NR==2 {print $4}')" "$capture_limit" "$reserve"
if [[ "$capture_rc" != 0 ]]; then echo "HOLD: native capture exit=$capture_rc" >&2; exit 2; fi
# Queue terminal and source bytes stable before transfer. No new ingest in guest.
"${clean[@]}" "$producer_python" -B - "$data" "$out/native-selected.json" <<'PY'
import json,os,sys
from pathlib import Path
from pi_cdr_quality_activate import current_state,_selection_budget,_selected_pointer,require_canary_register
from cdr_observation_selection import load_pointer_observation
from app_payload_observation_gate import contract_coverage
data,out=map(Path,sys.argv[1:])
queue=json.loads(Path('/var/lib/shared-pi-queue/state.json').read_bytes())
assert queue['jobs']==[] and not (data/'state/daily-ingest.lock').exists()
date,generation,exports=current_state(data)
budget=_selection_budget();pointer=_selected_pointer(data,budget)
selected=load_pointer_observation(data/'state',pointer,budget=budget);contract=selected['contract']
assert selected['export_root']==exports and contract['generation_id']==generation and contract['observation_date']==date
require_canary_register(contract_coverage(contract))
value={k:contract[k] for k in ('generation_id','observation_date','observation_state','contract_digest','source_path')}
value['ledger_event_digest']=selected['event']['event_digest']
with out.open('x') as f:
 json.dump(value,f,sort_keys=True);f.flush();os.fsync(f.fileno())
PY
test -z "$(git -C "$prod" status --porcelain --untracked-files=all)"
sudo -n mount --bind "$data" "$data"
sudo -n mount -o remount,bind,ro "$data"
findmnt -n -o OPTIONS --target "$data" | grep -Eq '(^|,)ro(,|$)'
"${clean[@]}" /usr/bin/python3 -B "$repo/tools/pi_upgrade/capture-inventory.py" seal "$data" "$out/native-capture-inventory.json" "$out/native-selected.json"
