#!/usr/bin/env bash
# Only within the ephemeral Debian ARM64 QEMU guest constructed by the workflow.
set -euo pipefail
umask 077
test "$#" = 7
previous=$1; target=$2; queue_commit=$3; site_previous=$4; site_target=$5; orchestration_commit=$6
capture_sha=$7
for commit in "$previous" "$target" "$queue_commit" "$site_previous" "$site_target" "$orchestration_commit"; do [[ "$commit" =~ ^[0-9a-f]{40}$ ]]; done
[[ "$capture_sha" =~ ^[0-9a-f]{64}$ ]]
test "$(id -u)" = 0
test "$(uname -m)" = aarch64
test "$(cat /proc/1/comm)" = systemd
case "$(systemd-detect-virt --vm)" in qemu|kvm) ;; *) echo 'HOLD: not a QEMU/KVM rehearsal guest'; exit 2;; esac
test "$(id -u rehearsal)" = 1000
test "$(id -g rehearsal)" = 1000
test ! -e /srv/ar-local
test ! -L /srv/ar-local
test ! -e /etc/ar-local
test ! -e /var/lib/ar-local-drive-backup/credentials
printf 'Actual guest architecture=%s kernel=%s systemd=%s virtualization=%s\n' "$(uname -m)" "$(uname -r)" "$(systemctl --version | head -1)" "$(systemd-detect-virt --vm)"
test "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs
cloud-init status --wait
apt-get update
apt-get install -y --no-install-recommends git curl sudo sqlite3 rsync python3-jsonschema python3-referencing python3-zstandard python3-pil python3-cryptography tzdata bubblewrap
R=/srv/ar-local
prod=$R/AR-local
bundle_store=$R/rehearsal-source.git
src=$R/rehearsal-target
ctrl=$R/rehearsal-control
orchestrator=$ctrl/orchestrator
site_store=$ctrl/site.git
site_src=$ctrl/site-source
site=$R/australianrates
data=$R/data
owner=(runuser -u rehearsal -- env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/home/rehearsal LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 TZ=Australia/Hobart AR_LOCAL_PORTABLE_ROOT="$R" AR_LOCAL_DATA_ROOT="$data")
install -d -o rehearsal -g rehearsal -m 0700 "$R" "$ctrl"
test -f /home/rehearsal/source.bundle && test ! -L /home/rehearsal/source.bundle
"${owner[@]}" git init --bare "$bundle_store"
"${owner[@]}" git --git-dir="$bundle_store" bundle verify /home/rehearsal/source.bundle
"${owner[@]}" git --git-dir="$bundle_store" fetch --no-tags /home/rehearsal/source.bundle 'refs/heads/*:refs/heads/*'
for commit in "$previous" "$target" "$queue_commit" "$orchestration_commit"; do
  "${owner[@]}" git --git-dir="$bundle_store" cat-file -e "$commit^{commit}"
done
"${owner[@]}" git --git-dir="$bundle_store" remote add origin https://github.com/yanniedog/AR-local.git
"${owner[@]}" git --git-dir="$bundle_store" worktree add --detach "$orchestrator" "$orchestration_commit"
"${owner[@]}" git --git-dir="$bundle_store" worktree add --detach "$src" "$target"
test "$("${owner[@]}" git -C "$src" rev-parse HEAD)" = "$target"
test "$("${owner[@]}" git -C "$src" remote get-url origin)" = https://github.com/yanniedog/AR-local.git
"${owner[@]}" git init "$prod"
"${owner[@]}" git -C "$prod" fetch --no-tags "$bundle_store" "$previous"
"${owner[@]}" git -C "$prod" checkout --detach "$previous"
test "$("${owner[@]}" git -C "$prod" rev-parse HEAD)" = "$previous"
# Exact actual site source is a separate public repository. The site revision is
# changes from the actual deployed predecessor to the current exact site main.
"${owner[@]}" git init --bare "$site_store"
"${owner[@]}" git --git-dir="$site_store" fetch --no-tags https://github.com/yanniedog/AustralianRates.git "$site_previous" "$site_target"
"${owner[@]}" git --git-dir="$site_store" update-ref refs/heads/rehearsal-site-previous "$site_previous"
"${owner[@]}" git --git-dir="$site_store" update-ref refs/heads/rehearsal-site-target "$site_target"
"${owner[@]}" git --git-dir="$site_store" remote add origin https://github.com/yanniedog/AustralianRates.git
"${owner[@]}" git --git-dir="$site_store" worktree add --detach "$site_src" "$site_target"
test "$("${owner[@]}" git -C "$site_src" remote get-url origin)" = https://github.com/yanniedog/AustralianRates.git
"${owner[@]}" git init "$site"
"${owner[@]}" git -C "$site" fetch --no-tags "$site_store" "$site_previous"
"${owner[@]}" git -C "$site" checkout --detach "$site_previous"
test "$("${owner[@]}" git -C "$site" rev-parse HEAD)" = "$site_previous"
# Install exact known genuine deployed queue closure, inside this fresh guest only.
install -d -o root -g root -m 0755 /usr/local/lib/shared-pi-queue
for name in pi_shared_queue.py pi_shared_queue_store.py pi_shared_queue_policy.py pi_shared_queue_native.py pi_shared_queue_post_hooks.py pi_shared_task.py; do
  "${owner[@]}" git --git-dir="$bundle_store" show "$queue_commit:$name" > "/usr/local/lib/shared-pi-queue/$name"
  chown root:root "/usr/local/lib/shared-pi-queue/$name"
  chmod 0644 "/usr/local/lib/shared-pi-queue/$name"
done
"${owner[@]}" git --git-dir="$bundle_store" show "$queue_commit:deploy/pi/pi-shared-task" > /usr/local/bin/pi-shared-task
chown root:root /usr/local/bin/pi-shared-task
chmod 0755 /usr/local/bin/pi-shared-task
install -d -o rehearsal -g rehearsal -m 0700 /var/lib/shared-pi-queue
cd "$prod"
# Verify actual Debian system-Python imports and schema support before consuming captured baseline.
"${owner[@]}" /usr/bin/python3 -B - <<'PYIMPORT'
import inspect
import cdr_daily, cdr_outputs, cdr_clean_export, app_payload_build, pi_cdr_quality_activate
from cdr_domain.contract_validation import load_schemas, _registry, contract_sha256
from jsonschema import Draft202012Validator
from app_payload_bank_history_ready_asset import node_runtime,compiler_identity
assert node_runtime()=="/usr/bin/node"
compiler,identity=compiler_identity()
print("guest actual predecessor production compiler identity",identity,flush=True)
schemas=load_schemas()
assert "registry" in inspect.signature(Draft202012Validator).parameters
for schema in schemas.values(): Draft202012Validator.check_schema(schema)
_registry(schemas)
print("guest production import preflight PASS", "contract_sha256="+contract_sha256(),flush=True)
PYIMPORT
# One actual complete native-runner baseline captured against public Product APIs.
# No second bank GET; complete verified original raw/SQLite/ledger tree is reused.
capture=/home/rehearsal/native-capture
receipt=/home/rehearsal/native-capture-inventory.json
test -d "$capture" && test ! -L "$capture"
test ! -e "$data" && test ! -L "$data"
test "$(stat -Lc '%d' "$capture")" = "$(stat -Lc '%d' "$R")"
test "$(sha256sum "$receipt" | cut -d' ' -f1)" = "$capture_sha"
mv -T "$capture" "$data"
test "$(df -PB1 "$data" | awk 'NR==2 {print $4}')" -ge 3221225472
"${owner[@]}" /usr/bin/python3 -B /home/rehearsal/capture-inventory.py verify "$data" "$receipt" "$capture_sha"
# The exact genuine predecessor selection and publisher build ran on the
# native ARM host and every resulting file was just byte-verified above.
# Bind the same selected pointer/marker and manifest locally in the guest;
# do not duplicate slow predecessor cryptographic/semantic validation. The
# unchanged controller independently audits the candidate's actual source
# and rebuilds/reconciles the financial payload before any exchange.
"${owner[@]}" /usr/bin/python3 -B - "$data" "$data/rehearsal-baseline-payload" "$receipt" <<'PY'
import json, os, stat, sys
from pathlib import Path
from pi_cdr_quality_activate import current_state, _selection_budget, _selected_pointer
from cdr_observation_selection import safe_child, read_json
data,output,transfer_receipt=map(Path,sys.argv[1:])
date,generation,exports=current_state(data)
received=json.loads(transfer_receipt.read_bytes())["selected"]
keys=("generation_id","observation_date","observation_state","contract_digest","source_path")
identity={k:received[k] for k in keys}
assert identity["generation_id"]==generation and identity["observation_date"]==date
pointer=_selected_pointer(data,_selection_budget())
assert pointer.get("generation_id")==generation and pointer.get("observation_date")==date and pointer.get("observation_state")==identity["observation_state"]
assert pointer.get("export_path")==identity["source_path"] and pointer.get("ledger_event_digest")==received["ledger_event_digest"]
assert safe_child(data,identity["source_path"])==exports
completion=read_json(safe_child(data/"state",pointer.get("marker_path")),budget=_selection_budget(),max_bytes=65536)
assert completion.get("generation_id")==generation and completion.get("run_date")==date and completion.get("observation_state")==identity["observation_state"]
assert completion.get("ledger_state")=="finalized" and completion.get("finalization_schema_version")==2 and completion.get("ledger_event_digest")==received["ledger_event_digest"] and completion.get("export_contract_digest")==identity["contract_digest"]
marker=output/"selected-export.json";manifest_path=output/"manifest.json"
assert output.resolve()==output and output.is_dir() and output.stat().st_uid==os.geteuid()
assert marker.is_file() and not marker.is_symlink() and marker.stat().st_uid==os.geteuid() and stat.S_IMODE(marker.stat().st_mode)==0o400 and marker.stat().st_size<8192
assert manifest_path.is_file() and not manifest_path.is_symlink() and manifest_path.stat().st_size<=2*1024*1024
x=json.loads(marker.read_bytes());manifest=json.loads(manifest_path.read_bytes())
assert x=={"baseline_generation":generation,"run_date":date,"manifest":str(manifest_path),"export_root":str(exports)} and manifest.get("source_observation")==identity
print("guest exact native predecessor bytes and pointer binding PASS",json.dumps(x,sort_keys=True),flush=True)
PY
# Keep the original verified native capture on a real read-only VFS mount.
# The exact deployed host guard must nevertheless create/remove its real O_EXCL
# lease in the configured /srv/ar-local/data/state. Use a distinct exact state
# copy for that single host-side writable mount; the original state remains
# visible at the immutable alias and is rebound read-only inside Bwrap workers.
# Isolate propagation within this already-guarded disposable VM, before binding state.
mount --make-rprivate /
test "$(findmnt -n --raw -o TARGET --mountpoint /)" = /
test "$(findmnt -n --raw -o PROPAGATION --mountpoint /)" = private
mount --bind "$data" "$data"
mount -o remount,bind,ro "$data"
findmnt -n -o TARGET,OPTIONS --target "$data"
findmnt -n -o OPTIONS --target "$data" | grep -Eq '(^|,)ro(,|$)'
immutable_state=$ctrl/retained-state
lease_state=$ctrl/native-lease-state
test -d "$data/state" && test ! -L "$data/state"
test ! -e "$immutable_state" && test ! -L "$immutable_state"
test ! -e "$lease_state" && test ! -L "$lease_state"
original_state_id=$(stat -Lc '%d:%i' "$data/state")
[[ "$original_state_id" =~ ^[0-9]+:[1-9][0-9]*$ ]]
install -d -o rehearsal -g rehearsal -m 0700 "$immutable_state"
mount --bind "$data/state" "$immutable_state"
mount -o remount,bind,ro "$immutable_state"
test "$(stat -Lc '%d:%i' "$immutable_state")" = "$original_state_id"
findmnt -n -o OPTIONS --mountpoint "$immutable_state" | grep -Eq '(^|,)ro(,|$)'
# Reuse the exact existing capture-inventory implementation; compare the
# state-only projection of the real, SHA-bound full transfer inventory.
state_inventory() {
  "${owner[@]}" /usr/bin/python3 -B - "$1" "$receipt" "$capture_sha" <<'PYSTATE'
import hashlib,importlib.util,json,os,sys
from pathlib import Path
root,receipt=map(Path,sys.argv[1:3]); expected_sha=sys.argv[3]
try:
    spec=importlib.util.spec_from_file_location("capture_inventory","/home/rehearsal/capture-inventory.py")
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    raw,doc=m.bounded_json(receipt,m.MAX_RECEIPT)
    assert hashlib.sha256(raw).hexdigest()==expected_sha
    inv=doc["inventory"]
    prefix="state/"
    files=[[x[0][len(prefix):],*x[1:]] for x in inv["files"] if x[0].startswith(prefix)]
    directories=[[x[0][len(prefix):],*x[1:]] for x in inv["directories"] if x[0].startswith(prefix)]
    groups=[]
    for group in inv["hardlinks"]:
        if any(x.startswith(prefix) for x in group):
            assert all(x.startswith(prefix) for x in group),"state hardlink crosses immutable boundary"
            groups.append([x[len(prefix):] for x in group])
    size=sum(x[2] for x in files)
    expected={"files":files,"directories":directories,"hardlinks":groups,"bytes":size,
              "count":len(files),"root_mode":dict(inv["directories"])["state"]}
    assert all(not (x[0] in ("daily-ingest.lock",".daily-ingest.lock.recovery-lock") or x[0].startswith(".daily-ingest.lock.stale-")) for x in (*files,*directories))
    actual=m.inventory(root)
    assert actual==expected
    assert inv["bytes"]+size<=m.LIMIT
    print(json.dumps({"status":"PASS_EXACT_STATE_INVENTORY","sha256":hashlib.sha256(json.dumps(actual,sort_keys=True,separators=(",",":")).encode()).hexdigest(),"bytes":size,"files":len(files)},sort_keys=True))
except (OSError,ValueError,AssertionError,KeyError,TypeError,ImportError) as exc:
    print(json.dumps({"status":"HOLD_EXACT_STATE_INVENTORY","error_class":type(exc).__name__},sort_keys=True))
    raise SystemExit(2)
PYSTATE
}
before_state=$(state_inventory "$immutable_state")
printf 'immutable state before lease %s\n' "$before_state"
# Fixed fail-closed diagnostics only: never emit raw command substitution output.
lease_diag() {
  printf 'HOLD_LEASE_CUSTODY stage=%s rc=%s\n' "$1" "$2" >&2
}
lease_fail() {
  local rc=$2
  lease_diag "$1" "$rc"
  exit "$rc"
}
lease_inventory_observation() {
  local digest
  digest=$(printf '%s' "$3" | sha256sum) || digest=UNAVAILABLE
  digest=${digest%% *}
  [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || digest=UNAVAILABLE
  printf 'HOLD_LEASE_INVENTORY stage=%s rc=%s stdout_sha256=%s\n' "$1" "$2" "$digest" >&2
}
lease_inventory_equal() {
  local observed rc
  if observed=$(state_inventory "$2"); then
    if test "$observed" = "$before_state"; then
      return 0
    fi
    lease_inventory_observation "$1" 1 "$observed"
    return 1
  else
    rc=$?
    lease_inventory_observation "$1" "$rc" "$observed"
    return 1
  fi
}
state_bytes=$(/usr/bin/python3 -B -c 'import json,sys;print(json.loads(sys.argv[1])["bytes"])' "$before_state") || lease_fail state-bytes-parse "$?"
[[ "$state_bytes" =~ ^[0-9]+$ ]] || lease_fail state-bytes-format "$?"
test "$(df -PB1 "$ctrl" | awk 'NR==2 {print $4}')" -ge "$((state_bytes+3221225472))" || lease_fail lease-storage-reserve "$?"
cp -a --reflink=auto "$immutable_state" "$lease_state" || lease_fail lease-copy "$?"
lease_state_id=$(stat -Lc '%d:%i' "$lease_state") || lease_fail lease-copy-stat "$?"
[[ "$lease_state_id" =~ ^[0-9]+:[1-9][0-9]*$ ]] || lease_fail lease-copy-id-format "$?"
test "$lease_state_id" != "$original_state_id" || lease_fail lease-copy-distinct-id "$?"
lease_inventory_equal lease-copy-inventory "$lease_state" || lease_fail lease-copy-inventory "$?"
mount --bind "$lease_state" "$data/state" || lease_fail lease-bind "$?"
# Exact host mount identities before submission and again after closure.
# A reverted original RO state could otherwise match the copied inventory.
lease_mount_identity() {
  local parent_opts alias_opts lease_opts actual_id lease_id immutable_id
  test "$(findmnt -n -o TARGET --mountpoint "$data")" = "$data" ||
    { lease_diag parent-mount-target "$?"; return 1; }
  test "$(findmnt -n -o TARGET --mountpoint "$immutable_state")" = "$immutable_state" ||
    { lease_diag immutable-mount-target "$?"; return 1; }
  test "$(findmnt -n -o TARGET --mountpoint "$data/state")" = "$data/state" ||
    { lease_diag lease-mount-target "$?"; return 1; }
  parent_opts=$(findmnt -n -o OPTIONS --mountpoint "$data") ||
    { lease_diag parent-mount-options "$?"; return 1; }
  alias_opts=$(findmnt -n -o OPTIONS --mountpoint "$immutable_state") ||
    { lease_diag immutable-mount-options "$?"; return 1; }
  lease_opts=$(findmnt -n -o OPTIONS --mountpoint "$data/state") ||
    { lease_diag lease-mount-options "$?"; return 1; }
  printf '%s\n' "$parent_opts" | grep -Eq '(^|,)ro(,|$)' ||
    { lease_diag parent-mount-ro "$?"; return 1; }
  printf '%s\n' "$alias_opts" | grep -Eq '(^|,)ro(,|$)' ||
    { lease_diag immutable-mount-ro "$?"; return 1; }
  printf '%s\n' "$lease_opts" | grep -Eq '(^|,)rw(,|$)' ||
    { lease_diag lease-mount-rw "$?"; return 1; }
  actual_id=$(stat -Lc '%d:%i' "$data/state") ||
    { lease_diag mounted-lease-stat "$?"; return 1; }
  lease_id=$(stat -Lc '%d:%i' "$lease_state") ||
    { lease_diag lease-copy-stat-after-bind "$?"; return 1; }
  immutable_id=$(stat -Lc '%d:%i' "$immutable_state") ||
    { lease_diag immutable-stat-after-bind "$?"; return 1; }
  test "$actual_id" = "$lease_state_id" ||
    { lease_diag mounted-lease-id "$?"; return 1; }
  test "$lease_id" = "$lease_state_id" ||
    { lease_diag lease-copy-id-after-bind "$?"; return 1; }
  test "$immutable_id" = "$original_state_id" ||
    { lease_diag immutable-original-id "$?"; return 1; }
  test "$actual_id" != "$immutable_id" ||
    { lease_diag mounted-lease-distinct-id "$?"; return 1; }
}
lease_mount_identity || lease_fail initial-mount-identity "$?"
lease_inventory_equal mounted-lease-inventory "$data/state" || lease_fail mounted-lease-inventory "$?"
printf 'real host writable lease-state and original immutable state custody PASS\n'
exports=$(/usr/bin/python3 -B - "$data" <<'PY'
import json,os,pathlib,stat,sys
data=pathlib.Path(sys.argv[1])
marker=data/"rehearsal-baseline-payload"/"selected-export.json"
assert marker.is_file() and not marker.is_symlink() and marker.stat().st_uid==1000 and stat.S_IMODE(marker.stat().st_mode)==0o400 and marker.stat().st_size<8192
x=json.loads(marker.read_bytes())
p=pathlib.Path(x["export_root"])
assert p.is_absolute() and p.resolve()==p and p.is_dir() and p.is_relative_to(data/"runs") and not any(q.is_symlink() for q in (p,*p.parents))
assert p.as_posix().isascii() and all(c.isalnum() or c in "/-_.:" for c in p.as_posix())
print(p)
PY
)
# The deployed host guard recognizes the actual canonical dashboard unit.
# This is the existing hardened isolated loopback service, not a live unit.
# Render the exact predecessor's real daily service, with real fixed roots,
# solely as loaded/inactive deployment metadata; never start/enable its timer
# or create optional credential environment files.
daily_template="$prod/deploy/pi/ar-local-daily.service"
test "$("${owner[@]}" git -C "$prod" rev-parse "HEAD:deploy/pi/ar-local-daily.service")" = 5d5f26f0cba1b26be3d27780dd665ba2e4f9e848
test "$("${owner[@]}" git -C "$prod" hash-object --no-filters "$daily_template")" = 5d5f26f0cba1b26be3d27780dd665ba2e4f9e848
test ! -e /etc/systemd/system/ar-local-daily.service
test ! -e /etc/systemd/system/ar-local-daily.timer
test ! -e /etc/ar-local
/usr/bin/python3 -B - "$daily_template" <<'PYDAILY'
import os,sys
from pathlib import Path
text=Path(sys.argv[1]).read_text()
values={"AR_LOCAL_USER":"rehearsal","AR_LOCAL_GROUP":"rehearsal",
        "AR_LOCAL_REPO":"/srv/ar-local/AR-local","AR_LOCAL_PORTABLE_ROOT":"/srv/ar-local",
        "AR_LOCAL_DATA_ROOT":"/srv/ar-local/data","AR_LOCAL_HOME":"/home/rehearsal"}
for key,value in values.items():
    marker="{{"+key+"}}";assert marker in text;text=text.replace(marker,value)
assert "{{" not in text and "}}" not in text
p=Path("/etc/systemd/system/ar-local-daily.service")
fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
with os.fdopen(fd,"w") as f:f.write(text);f.flush();os.fsync(f.fileno())
PYDAILY
unit=ar-local-dashboard.service
test ! -e "/etc/systemd/system/$unit"
cat >"/etc/systemd/system/$unit" <<UNIT
[Unit]
Description=Isolated genuine AR-local dashboard rehearsal
After=local-fs.target

[Service]
Type=simple
User=rehearsal
Group=rehearsal
WorkingDirectory=$prod
Environment=AR_LOCAL_PORTABLE_ROOT=$R
Environment=AR_LOCAL_DATA_ROOT=$data
ExecStart=/usr/bin/python3 -B $prod/cdr_dashboard_server.py --exports $exports --runs $data/runs --host 127.0.0.1 --port 18808 --site-root $site/site --preload
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
BindReadOnlyPaths=$immutable_state:$data/state
RestrictSUIDSGID=true
Restart=no
KillMode=control-group
TimeoutStopSec=45s
UNIT
chmod 0644 "/etc/systemd/system/$unit"
systemctl daemon-reload
test "$(systemctl show ar-local-daily.service --property=LoadState --value)" = loaded
test "$(systemctl show ar-local-daily.service --property=ActiveState --value)" = inactive
test "$(systemctl show ar-local-daily.timer --property=LoadState --value)" = not-found
test ! -e /etc/ar-local
# Bounded, public-safe service diagnostics; never emit raw journal messages.
# Preserve the existing exact preload argv, readiness polls and terminal exit.
readiness_diagnostics() {
  local phase="$1" status="$2" elapsed="$3"
  /usr/bin/timeout --kill-after=1s 8s /usr/bin/python3 -B - "$unit" "$phase" "$status" "$elapsed" <<'PYDIAG' || printf 'dashboard readiness diagnostic unavailable\n'
import collections, hashlib, json, re, subprocess, sys
unit,phase,status,elapsed=sys.argv[1:]
fields=("LoadState","ActiveState","SubState","MainPID","Result","ExecMainCode","ExecMainStatus","NRestarts")
out={"phase":phase,"exit":int(status),"elapsed_seconds":int(elapsed)}
try:
    raw=subprocess.check_output(["/usr/bin/systemctl","show","--all","--property="+",".join(fields),"--",unit],timeout=2)
    pairs=dict(line.split("=",1) for line in raw.decode().splitlines() if "=" in line)
    out["systemd"]={k:pairs[k] for k in fields if k in pairs and re.fullmatch(r"[A-Za-z0-9_-]{0,40}",pairs[k])}
except (OSError,ValueError,subprocess.SubprocessError) as exc:
    out["systemd_unavailable"]=type(exc).__name__
p=None
try:
    p=subprocess.Popen(["/usr/bin/journalctl","--no-pager","--quiet","--unit="+unit,"--lines=24","--output=json","--output-fields=MESSAGE,PRIORITY"],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    raw=p.stdout.read(65537)
    if len(raw)>65536:
        p.kill();p.wait(timeout=1)
        out["journal_unavailable"]="byte_bound"
    else:
        rc=p.wait(timeout=1)
        if rc:out["journal_unavailable"]="exit_"+str(rc)
        else:
            classes=collections.Counter()
            for line in raw.splitlines():
                row=json.loads(line);msg=row.get("MESSAGE","")
                if not isinstance(msg,str):classes["nontext"]+=1;continue
                if msg.startswith("Local CDR dashboard:"):classes["listener_announced"]+=1
                elif msg.startswith("Dashboard exports:"):classes["exports_announced"]+=1
                elif msg.startswith("Site static root:"):classes["site_announced"]+=1
                elif "Traceback (most recent call last)" in msg:classes["traceback"]+=1
                else:
                    found=re.search(r"(?m)^(PermissionError|FileNotFoundError|ModuleNotFoundError|ImportError|OSError|ValueError|RuntimeError|TypeError|AssertionError|sqlite3\.OperationalError|sqlite3\.DatabaseError):",msg)
                    classes[found.group(1) if found else "other"]+=1
            out["journal"]={"bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest(),"classes":dict(sorted(classes.items()))}
except (OSError,ValueError,subprocess.SubprocessError) as exc:
    out["journal_unavailable"]=type(exc).__name__
finally:
    if p is not None:
        if p.poll() is None:p.kill();p.wait(timeout=1)
        if p.stdout is not None:p.stdout.close()
print("dashboard readiness diagnostics",json.dumps(out,sort_keys=True),flush=True)
PYDIAG
}
readiness_start=$SECONDS
if systemctl start "$unit"; then
  :
else
  readiness_status=$?
  readiness_diagnostics start_failed "$readiness_status" "$((SECONDS-readiness_start))"
  exit "$readiness_status"
fi
for _ in $(seq 1 30); do
  if curl -fsS --max-time 2 http://127.0.0.1:18808/api/latest -o /dev/null; then break; fi
  sleep 1
done
if curl -fsS --max-time 5 http://127.0.0.1:18808/api/latest -o /dev/null; then
  if systemctl is-active "$unit"; then
    readiness_diagnostics ready 0 "$((SECONDS-readiness_start))"
  else
    readiness_status=$?
    readiness_diagnostics service_inactive "$readiness_status" "$((SECONDS-readiness_start))"
    exit "$readiness_status"
  fi
else
  readiness_status=$?
  readiness_diagnostics readiness_failed "$readiness_status" "$((SECONDS-readiness_start))"
  exit "$readiness_status"
fi
# Build exact immutable plan from actual source and local baseline output.
install -d -o root -g root -m 0755 /etc/ar-local-upgrade-rehearsal
/usr/bin/python3 -B - "$R" "$ctrl" "$src" "$prod" "$data" "$previous" "$target" "$site_src" "$site" "$site_previous" "$site_target" "$unit" "$orchestrator" "$orchestration_commit" "$original_state_id" "$lease_state_id" <<'PY'
import datetime, hashlib, json, os, pathlib, subprocess, sys
R,ctrl,src,prod,data,previous,target,site_src,site,site_previous,site_target,unit,orchestrator,controller_commit,original_state_id,lease_state_id=sys.argv[1:]
assert original_state_id != lease_state_id
for identity in (original_state_id,lease_state_id):
    assert __import__("re").fullmatch(r"[0-9]+:[1-9][0-9]*",identity)
base=pathlib.Path(data)/"rehearsal-baseline-payload"
manifest=base/"manifest.json"
raw=manifest.read_bytes()
m=json.loads(raw)
entry=m["files"]["core"]
name=entry["name"]
assert pathlib.PurePath(name).name == name
core=base/name
assert core.is_file() and not core.is_symlink()
core_hash=hashlib.sha256(core.read_bytes()).hexdigest()
assert core_hash == entry["sha256"] and core.stat().st_size == entry["bytes"]
fragment=pathlib.Path("/etc/systemd/system")/unit
def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
doc=pathlib.Path(orchestrator)/"docs/PI_INGEST_PAYLOAD_RECOVERY_RUNBOOK.md"
assert doc.is_file() and not doc.is_symlink()
body=doc.read_bytes()
controlled="a512b7424de16dabf7d0b71db00539b4b0b653d1239749bceda6b27e05bd7ada"
canonical=body.decode("utf-8").replace("\r\n","\n").replace("\r","\n")
assert canonical.count(controlled)==2 and hashlib.sha256(canonical.replace(controlled,"PLAN_SHA256_PENDING").encode()).hexdigest()==controlled
git=["/usr/sbin/runuser","-u","rehearsal","--","/usr/bin/env","-i","PATH=/usr/bin:/bin","HOME=/nonexistent","GIT_NO_LAZY_FETCH=1","GIT_NO_REPLACE_OBJECTS=1","GIT_CONFIG_NOSYSTEM=1","GIT_CONFIG_GLOBAL=/dev/null","/usr/bin/git","-c","core.hooksPath=/dev/null","-c","protocol.allow=never","--no-optional-locks","-C",orchestrator]
assert subprocess.check_output(git+["rev-parse","HEAD"],timeout=5,text=True).strip()==controller_commit
containing=subprocess.check_output(git+["log","-1","--format=%H","--","docs/PI_INGEST_PAYLOAD_RECOVERY_RUNBOOK.md"],timeout=5,text=True).strip()
assert len(containing)==40 and all(c in "0123456789abcdef" for c in containing)
record={"document_id":"ARL-OPS-001","document_version":"1.5","document_containing_commit":containing,"controlled_plan_sha256":controlled,"raw_file_sha256":hashlib.sha256(body).hexdigest(),"operator":"rehearsal"}
plan={"schema":"ar-local-pi-upgrade-plan-v1","mode":"rehearsal","rehearsal_root":R,"operation_root":str(pathlib.Path(ctrl)/"transaction"),"state_binding":{"original":original_state_id,"lease":lease_state_id},"source_repository":src,"production_root":prod,"data_root":data,"previous_commit":previous,"target_commit":target,"site":{"source_repository":site_src,"production_root":site,"previous_commit":site_previous,"target_commit":site_target},"qualification":{"kind":"retained-source","manifest":str(manifest),"manifest_sha256":digest(manifest),"core":str(core),"core_sha256":core_hash,"provenance":{"kind":"retained-predecessor-build","source_commit":previous,"manifest_sha256":digest(manifest),"core_sha256":core_hash}},"record":record,"service":{"unit":unit,"fragment_sha256":digest(fragment),"health_url":"http://127.0.0.1:18808/"},"deadline_utc":(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(minutes=18)).isoformat()}
path=pathlib.Path("/etc/ar-local-upgrade-rehearsal/approved-plan.json")
fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o400)
os.fchmod(fd,0o444)
with os.fdopen(fd,"w") as f:
 json.dump(plan,f,sort_keys=True,separators=(",",":"));f.flush();os.fsync(f.fileno())
print(json.dumps({"actual_plan_sha256":digest(path),"qualification":"retained-source","previous":previous,"target":target},sort_keys=True))
PY
# Read-only actual deployed native host guard prerequisites, before submitting.
# No raw systemd environment, journal, lock content or exception text is emitted.
"${owner[@]}" /usr/bin/timeout --kill-after=1s 25s /usr/bin/python3 -B - <<'PYGUARD'
import json,os,subprocess,sys
from pathlib import Path
sys.path.insert(0,"/usr/local/lib/shared-pi-queue")
from pi_shared_queue_native import native_lock_factory,legacy_host_ready
stage="native-lock-factory"
known={"producer environment inspection unavailable":"producer-environment-unavailable",
       "explicit fixed producer data root required":"fixed-data-root-required",
       "unsupported native bridge data configuration":"fixed-root-mismatch",
       "unsupported producer environment file configuration":"environment-file-config",
       "deployed production lock helper is unavailable":"lock-helper-unavailable",
       "production helper dependency source collision":"lock-helper-source-collision"}
try:
    assert callable(native_lock_factory())
    stage="host-legacy-readiness"
    assert legacy_host_ready(set())
    stage="actual-lock-state-mount"
    p=Path("/srv/ar-local/data/state")
    assert p.resolve()==p and p.stat().st_uid==os.geteuid()
    assert not os.statvfs(p).f_flag&os.ST_RDONLY and os.access(p,os.W_OK)
    assert not (p/"daily-ingest.lock").exists()
    print(json.dumps({"stage":stage,"status":"PASS_NATIVE_HOST_READONLY_PREREQUISITES"},sort_keys=True))
except (OSError,ValueError,AssertionError,ImportError,subprocess.SubprocessError) as exc:
    print(json.dumps({"stage":stage,"status":"HOLD_NATIVE_HOST_PREREQUISITES","class":type(exc).__name__,"category":known.get(str(exc),"unclassified")},sort_keys=True))
    raise SystemExit(2)
PYGUARD
# One reviewed genuine native queue; preserve host resource and deployed guard.
# Controller and Bwrap worker independently overlay original immutable state.
cd "$orchestrator"
lease_mount_identity
transaction_rc=0
if "${owner[@]}" /usr/local/bin/pi-shared-task --project ar-local --resource ar-local --resource host --mode exclusive --cpu-slots 2 --wait-timeout 10 --max-runtime 1200 -- /usr/bin/python3 -B "$orchestrator/tools/pi_upgrade/pi_upgrade.py" --plan /etc/ar-local-upgrade-rehearsal/approved-plan.json; then
  :
else
  transaction_rc=$?
fi
post_rc=0
if lease_mount_identity && after_original=$(state_inventory "$immutable_state") && after_lease=$(state_inventory "$data/state") && test "$after_original" = "$before_state" && test "$after_lease" = "$before_state" && lease_mount_identity; then
  printf 'post-transaction original and lease-state exact inventory PASS %s\n' "$after_original"
else
  printf 'HOLD post-transaction exact state inventory or native lease closure differs\n'
  post_rc=2
fi
if queue_state=$("${owner[@]}" /usr/bin/python3 /usr/local/lib/shared-pi-queue/pi_shared_queue.py status); then
  printf 'actual post-transaction queue %s\n' "$queue_state"
  /usr/bin/python3 -B -c 'import json,sys; assert json.loads(sys.argv[1])["jobs"]==[]' "$queue_state" || post_rc=2
else
  post_rc=2
fi
systemctl show "$unit" --property=ActiveState,SubState,MainPID || post_rc=2
if test "$transaction_rc" -ne 0; then exit "$transaction_rc"; fi
exit "$post_rc"
