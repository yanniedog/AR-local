#!/usr/bin/env bash
# Fresh standard public ARM runner only. No Pi, credentials, publication or upload.
set -euo pipefail
umask 077
test "$#" = 6
repo=$1; previous=$2; queue_commit=$3; out=$4; capture_budget=$5; latest_get_start=$6
[[ "$capture_budget" =~ ^[0-9]+$ && "$latest_get_start" =~ ^[0-9]+$ ]]
test "$capture_budget" -eq 3600
test "${GITHUB_ACTIONS:-}" = true
test "${GITHUB_REPOSITORY:-}" = yanniedog/AR-local
test "${GITHUB_REF:-}" = refs/heads/main
test "${GITHUB_EVENT_NAME:-}" = workflow_dispatch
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
for p in "$R" /etc/ar-local /var/lib/ar-local-drive-backup/credentials /var/lib/ar-local-day-archives /usr/local/lib/shared-pi-queue /usr/local/bin/pi-shared-task /var/lib/shared-pi-queue; do
  test ! -e "$p" && test ! -L "$p"
done
sudo -n apt-get install -y --no-install-recommends git curl sudo sqlite3 rsync rclone python3-jsonschema python3-referencing python3-venv python3-zstandard python3-pil python3-cryptography tzdata
sudo -n install -d -o "$(id -u)" -g "$(id -g)" -m 0700 "$R" "$data" "$data/runs" "$data/state" "$R/canary" /var/lib/shared-pi-queue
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
clean=(env -i PATH=/usr/local/lib/ar-rehearsal-node24/bin:/usr/local/bin:/usr/bin:/bin HOME=/nonexistent LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 TZ=Australia/Hobart AR_LOCAL_PORTABLE_ROOT="$R" AR_LOCAL_DATA_ROOT="$data")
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
from app_payload_bank_history_ready_asset import node_runtime,compiler_identity
assert node_runtime()=="/usr/local/lib/ar-rehearsal-node24/bin/node"
compiler,identity=compiler_identity()
print("native actual production compiler identity",identity,flush=True)
schemas=load_schemas()
assert "registry" in inspect.signature(Draft202012Validator).parameters
for schema in schemas.values(): Draft202012Validator.check_schema(schema)
_registry(schemas)
print("native production import preflight PASS", "jsonschema="+version("jsonschema"), "referencing="+version("referencing"), "zstandard="+version("zstandard"), "Pillow="+version("Pillow"), "contract_sha256="+contract_sha256(),flush=True)
PYIMPORT
# Real predecessor local archive path used by normal evening capture. No production spool, Drive or credentials.
archive_env=$("${clean[@]}" "$producer_python" -B - "$capture_budget" <<'PYARCHIVE'
import os,stat,sys
from datetime import datetime,timedelta
from pathlib import Path
from ar_local_ingest_schedule import DAILY_INGEST_TZ
from pi_daily_cdr_day_archive import in_quiet_window
from pi_evening_ingest import configure_local_archive
from pi_daily_cdr_day_archive_transport import DayArchiveRclone
now=datetime.now(DAILY_INGEST_TZ)
quiet=now.replace(hour=0,minute=30,second=0,microsecond=0)
if quiet<=now: quiet+=timedelta(days=1)
assert not in_quiet_window(now) and (quiet-now).total_seconds()>int(sys.argv[1])+120, "local archive window too short before source GET"
assert not Path('/etc/ar-local').exists() and not Path('/var/lib/ar-local-drive-backup/credentials').exists()
rclone=Path('/usr/bin/rclone');st=rclone.lstat()
assert rclone.resolve()==rclone and stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022 and os.access(rclone,os.X_OK)
root=configure_local_archive(now.date().isoformat())
assert root.parent==Path('/srv/ar-local/canary') and root.resolve()==root and root.stat().st_uid==os.geteuid()
spool=root/'spool'
spool.mkdir(mode=0o700)
for name in ('requests','work','verify','locks','meta','blocked'):
 p=spool/name;p.mkdir(mode=0o700)
 assert p.resolve()==p and p.stat().st_uid==os.geteuid() and os.access(p,os.R_OK|os.W_OK|os.X_OK)
env=root/'config/day-archive.env';conf=root/'config/rclone.conf'
assert env.resolve()==env and conf.resolve()==conf
assert conf.read_text()=='[evening]\ntype = local\n'
assert os.environ['AR_LOCAL_DAY_ARCHIVE_SPOOL']==str(spool) and os.environ['RCLONE_CONFIG']==str(conf)
backend=DayArchiveRclone(conf,os.environ['AR_LOCAL_DAY_ARCHIVE_REMOTE'],'')
assert backend.local_backend and backend.remote==f'evening:{root}/archive/daily-cdr-raw-records'
backend.ensure_folder()
destination=root/'archive/daily-cdr-raw-records'
assert destination.resolve()==destination and destination.is_dir() and destination.stat().st_uid==os.geteuid()
print(env)
PYARCHIVE
)
archive_root=$(dirname "$(dirname "$archive_env")")
test "$(realpath "$archive_env")" = "$archive_env"
test "$(dirname "$archive_root")" = "$R/canary"
test "$(stat -c %d "$data")" = "$(stat -c %d "$archive_root")"
clean+=(AR_LOCAL_DAY_ARCHIVE_ENV="$archive_env")
echo "native genuine isolated local rclone archive preflight PASS; no Drive or credentials"
free=$(df -PB1 "$data" | awk 'NR==2 {print $4}')
needed=$((2*capture_limit+reserve))
printf 'native immediate pre-GET storage free_bytes=%s required_bytes=%s logical_limit=%s reserve=%s\n' "$free" "$needed" "$capture_limit" "$reserve"
test "$free" -ge "$needed"
now=$(date +%s)
printf 'native independent budget capture_seconds=%s external_grace_seconds=120 latest_get_start=%s actual_get_start=%s headroom_seconds=%s\n' "$capture_budget" "$latest_get_start" "$now" "$((latest_get_start-now))"
test "$now" -le "$latest_get_start" || { echo "HOLD: actual setup exhausted complete independent capture/transfer/guest reserve before GET" >&2; exit 2; }
timeout --signal=TERM --kill-after=120s "$capture_budget" "${clean[@]}" /usr/local/bin/pi-shared-task --project ar-local --resource ar-local --mode exclusive --cpu-slots 2 --wait-timeout 10 --max-runtime "$capture_budget" -- "${clean[@]}" "$producer_python" -B "$prod/cdr_daily.py" --banks-only --runs "$data/runs" --state "$data/state" --no-ram-stage --workers 8 &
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
  measurement=$(timeout --signal=TERM --kill-after=5s 30s "${clean[@]}" /usr/bin/python3 -B "$repo/tools/pi_upgrade/capture-inventory.py" measure-live "$data" "$capture_limit" "$archive_root") || { echo "HOLD: mutable capture size measurement failed" >&2; exit 2; }
  read -r bytes vanished extra <<< "$measurement"
  [[ "$bytes" =~ ^[0-9]+$ && "$vanished" =~ ^[0-9]+$ && -z "${extra:-}" ]] || { echo "HOLD: invalid mutable capture measurement" >&2; exit 2; }
  if [[ "$vanished" -gt 0 ]]; then
    printf 'native mutable inventory logical_bytes=%s vanished_temp_entries=%s (not frozen)\n' "$bytes" "$vanished"
    repeat=$(timeout --signal=TERM --kill-after=5s 30s "${clean[@]}" /usr/bin/python3 -B "$repo/tools/pi_upgrade/capture-inventory.py" measure-live "$data" "$capture_limit" "$archive_root") || { echo "HOLD: mutable capture size repeat failed" >&2; exit 2; }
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
data_bytes=$(du -sb --count-links -- "$data" | cut -f1)
archive_bytes=$(du -sb --count-links -- "$archive_root" | cut -f1)
free=$(df -PB1 "$data" | awk 'NR==2 {print $4}')
bytes=$((data_bytes+archive_bytes))
printf 'native capture terminal storage data_bytes=%s archive_bytes=%s logical_total=%s host_free=%s cap=%s reserve=%s\n' "$data_bytes" "$archive_bytes" "$bytes" "$free" "$capture_limit" "$reserve"
test "$bytes" -le "$capture_limit" && test "$free" -ge "$reserve" || { echo "HOLD: frozen capture+archive storage bound" >&2; exit 2; }
if [[ "$capture_rc" != 0 ]]; then echo "HOLD: native capture exit=$capture_rc" >&2; exit 2; fi
# Queue terminal and source bytes stable before transfer. No new ingest in guest.
"${clean[@]}" "$producer_python" -B - "$data" "$out/native-selected.json" <<'PY'
import json,os,sys
from pathlib import Path
from pi_cdr_quality_activate import current_state,_selection_budget,_selected_pointer,require_canary_register
from cdr_observation_selection import load_pointer_observation
from app_payload_observation_gate import contract_coverage
from app_payload_build import build_payload
from pi_daily_cdr_day_archive import progress_path
from pi_daily_cdr_day_archive_ingest import generation_progress, load_day_archive_env
data,out=map(Path,sys.argv[1:])
queue=json.loads(Path('/var/lib/shared-pi-queue/state.json').read_bytes())
assert queue['jobs']==[] and not (data/'state/daily-ingest.lock').exists()
date,generation,exports=current_state(data)
budget=_selection_budget();pointer=_selected_pointer(data,budget)
selected=load_pointer_observation(data/'state',pointer,budget=budget);contract=selected['contract']
assert selected['export_root']==exports and contract['generation_id']==generation and contract['observation_date']==date
coverage=contract_coverage(contract)
require_canary_register(coverage)
load_day_archive_env()
archive=generation_progress(progress_path(Path(os.environ['AR_LOCAL_DAY_ARCHIVE_SPOOL']))).get(f'{date}#{generation}')
assert archive and archive.get('result')=='PASS' and archive.get('generation_id')==generation and isinstance(archive.get('sha256'),str) and len(archive['sha256'])==64
print("native genuine local archive PASS", "generation="+generation, "sha256="+archive['sha256'], flush=True)
identity={k:contract[k] for k in ('generation_id','observation_date','observation_state','contract_digest','source_path')}
# Build the genuine exact predecessor baseline once, on the native host
# after full selected-contract verification. All generated files enter the
# same frozen inventory and are independently byte-verified in the guest.
output=data/'rehearsal-baseline-payload'
output.mkdir(mode=0o700)
manifest=build_payload(exports,output,contract_coverage=coverage,source_observation=identity)
assert (output/'manifest.json').is_file() and manifest.get('source_observation')==identity
x={'baseline_generation':generation,'run_date':date,'manifest':str(output/'manifest.json'),'export_root':str(exports)}
marker=output/'selected-export.json'
fd=os.open(marker,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o400)
with os.fdopen(fd,'w') as f:
 json.dump(x,f,sort_keys=True);f.flush();os.fsync(f.fileno())
print("native genuine predecessor baseline build PASS",json.dumps(x,sort_keys=True),flush=True)
value={**identity,'ledger_event_digest':selected['event']['event_digest']}
with out.open('x') as f:
 json.dump(value,f,sort_keys=True);f.flush();os.fsync(f.fileno())
PY
# The baseline publisher output is part of the transferred data, not extra
# unmetered storage. Recheck both owned trees after it is fully durable.
data_bytes=$(du -sb --count-links -- "$data" | cut -f1)
archive_bytes=$(du -sb --count-links -- "$archive_root" | cut -f1)
free=$(df -PB1 "$data" | awk 'NR==2 {print $4}')
bytes=$((data_bytes+archive_bytes))
printf 'native frozen capture+baseline+archive storage data_bytes=%s archive_bytes=%s logical_total=%s host_free=%s cap=%s reserve=%s\n' "$data_bytes" "$archive_bytes" "$bytes" "$free" "$capture_limit" "$reserve"
test "$bytes" -le "$capture_limit" && test "$free" -ge "$reserve" || { echo "HOLD: completed native baseline storage bound" >&2; exit 2; }
test -z "$(git -C "$prod" status --porcelain --untracked-files=all)"
sudo -n mount --bind "$data" "$data"
sudo -n mount -o remount,bind,ro "$data"
findmnt -n -o OPTIONS --target "$data" | grep -Eq '(^|,)ro(,|$)'
"${clean[@]}" /usr/bin/python3 -B "$repo/tools/pi_upgrade/capture-inventory.py" seal "$data" "$out/native-capture-inventory.json" "$out/native-selected.json"
