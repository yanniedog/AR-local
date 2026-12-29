#!/usr/bin/env bash
# Actual isolated Debian ARM mount topology only. Empty real directories; no financial fixtures.
set -euo pipefail
umask 077
test "$#" = 0
test "$(id -u)" = 0
test "$(uname -m)" = aarch64
test "$(cat /proc/1/comm)" = systemd
case "$(systemd-detect-virt --vm)" in qemu|kvm) ;; *) exit 2;; esac
test "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs
test "$(id -u rehearsal)" = 1000 && test "$(id -g rehearsal)" = 1000
test ! -e /srv/ar-local && test ! -L /srv/ar-local
test ! -e /etc/ar-local && test ! -e /var/lib/ar-local-drive-backup/credentials
cloud-init status --wait
printf 'disposable guest kernel=%s Debian=%s findmnt=%s\n' "$(uname -r)" "$(cat /etc/debian_version)" "$(findmnt --version)"
R=/srv/ar-local; ctrl=$R/rehearsal-control; data=$R/data
immutable_state=$ctrl/retained-state; lease_state=$ctrl/native-lease-state
install -d -o rehearsal -g rehearsal -m 0700 "$R" "$ctrl" "$data" "$data/state"
test -z "$(ls -A "$data/state")"
# Observation only: no mount propagation change, no filters that hide duplicate target rows.
observe() {
  /usr/bin/python3 -B - "$1" "$data" "$immutable_state" "$lease_state" <<'PY'
import json,os,pathlib,subprocess,sys
stage,data,alias,lease=sys.argv[1:]
paths=[data,data+'/state',alias,lease]
ancestors={'/'}
for p in paths:ancestors.update(str(x) for x in pathlib.PurePosixPath(p).parents)
want=set(paths)|ancestors
rows=[]
for line in pathlib.Path('/proc/self/mountinfo').read_text().splitlines():
    left,right=line.split(' - ',1);a=left.split();b=right.split()
    if a[4] in want:
        rows.append({'id':a[0],'parent':a[1],'major_minor':a[2],'root':a[3],'target':a[4],'vfs_options':a[5],'propagation_fields':a[6:],'fstype':b[0],'source':b[1],'super_options':b[2]})
if len(rows)>64:raise RuntimeError('bounded mountinfo rows exceeded')
def run(args):
    p=subprocess.run(args,capture_output=True,timeout=10)
    if len(p.stdout)>4096 or len(p.stderr)>4096:raise RuntimeError('bounded findmnt output exceeded')
    return {'rc':p.returncode,'stdout_hex':p.stdout.hex(),'stdout_escaped':repr(p.stdout),'bytes':len(p.stdout),'rows':len(p.stdout.splitlines()),'stderr_escaped':repr(p.stderr)}
obs={}
for p in paths:
    target=['findmnt','-n','-o','TARGET','--mountpoint',p]
    a=run(target);a['bash_equality_rc']=subprocess.run(['bash','-c','test "$(findmnt -n -o TARGET --mountpoint "$1")" = "$1"','bash',p],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10).returncode
    try:
        st=os.stat(p);ident={'dev':st.st_dev,'inode':st.st_ino,'statvfs_ro':bool(os.statvfs(p).f_flag&os.ST_RDONLY)}
    except FileNotFoundError:ident=None
    obs[p]={'default_target':a,'list_target':run(['findmnt','--list','-n','-o','TARGET','--mountpoint',p]),'raw_target':run(['findmnt','--raw','-n','-o','TARGET','--mountpoint',p]),'options':run(['findmnt','-n','-o','OPTIONS','--mountpoint',p]),'exact_mountinfo_count':sum(x['target']==p for x in rows),'stat':ident}
print(json.dumps({'stage':stage,'mountinfo':rows,'observations':obs},sort_keys=True),flush=True)
PY
}
observe before-any-mount
# Isolate propagation within this already-guarded disposable VM, before binding state.
mount --make-rprivate /
test "$(findmnt -n --raw -o TARGET --mountpoint /)" = /
test "$(findmnt -n --raw -o PROPAGATION --mountpoint /)" = private
observe after-propagation-isolation
mount --bind "$data" "$data"
mount -o remount,bind,ro "$data"
findmnt -n -o OPTIONS --target "$data" | grep -Eq '(^|,)ro(,|$)'
observe after-parent-ro
original_state_id=$(stat -Lc '%d:%i' "$data/state")
[[ "$original_state_id" =~ ^[0-9]+:[1-9][0-9]*$ ]]
install -d -o rehearsal -g rehearsal -m 0700 "$immutable_state"
mount --bind "$data/state" "$immutable_state"
mount -o remount,bind,ro "$immutable_state"
test "$(stat -Lc '%d:%i' "$immutable_state")" = "$original_state_id"
findmnt -n -o OPTIONS --mountpoint "$immutable_state" | grep -Eq '(^|,)ro(,|$)'
observe after-immutable-ro
# Exactly the existing real copy/bind sequence; no fabricated files or data content.
cp -a --reflink=auto "$immutable_state" "$lease_state"
lease_state_id=$(stat -Lc '%d:%i' "$lease_state")
[[ "$lease_state_id" =~ ^[0-9]+:[1-9][0-9]*$ ]]
test "$lease_state_id" != "$original_state_id"
test -z "$(ls -A "$lease_state")"
observe before-lease-bind
mount --bind "$lease_state" "$data/state"
observe after-lease-bind
# Preserve the exact unmodified production predicate and all identity/RO/RW checks.
# A diagnostic HOLD is not a financial or full transaction result.
lease_mount_identity() {
  local parent_opts alias_opts lease_opts actual_id lease_id immutable_id
  test "$(findmnt -n -o TARGET --mountpoint "$data")" = "$data" || { echo 'HOLD_TOPOLOGY parent-mount-target'; return 1; }
  test "$(findmnt -n -o TARGET --mountpoint "$immutable_state")" = "$immutable_state" || { echo 'HOLD_TOPOLOGY immutable-mount-target'; return 1; }
  test "$(findmnt -n -o TARGET --mountpoint "$data/state")" = "$data/state" || { echo 'HOLD_TOPOLOGY lease-mount-target'; return 1; }
  parent_opts=$(findmnt -n -o OPTIONS --mountpoint "$data") || return 1
  alias_opts=$(findmnt -n -o OPTIONS --mountpoint "$immutable_state") || return 1
  lease_opts=$(findmnt -n -o OPTIONS --mountpoint "$data/state") || return 1
  printf '%s\n' "$parent_opts" | grep -Eq '(^|,)ro(,|$)' || return 1
  printf '%s\n' "$alias_opts" | grep -Eq '(^|,)ro(,|$)' || return 1
  printf '%s\n' "$lease_opts" | grep -Eq '(^|,)rw(,|$)' || return 1
  actual_id=$(stat -Lc '%d:%i' "$data/state") || return 1
  lease_id=$(stat -Lc '%d:%i' "$lease_state") || return 1
  immutable_id=$(stat -Lc '%d:%i' "$immutable_state") || return 1
  test "$actual_id" = "$lease_state_id" && test "$lease_id" = "$lease_state_id" &&
  test "$immutable_id" = "$original_state_id" && test "$actual_id" != "$immutable_id"
}
if lease_mount_identity; then
  echo 'PASS_ACTUAL_EMPTY_MOUNT_TOPOLOGY_ONLY; GENUINE FINANCIAL STATE NOT ASSESSED'
else
  echo 'HOLD_ACTUAL_EMPTY_MOUNT_TOPOLOGY; GENUINE FINANCIAL STATE NOT ASSESSED' >&2
  exit 2
fi
