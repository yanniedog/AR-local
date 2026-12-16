#!/bin/bash
# Monthly Pi OS recovery set -> Google Drive (file-level, zstd --long=27).
# Rebuilds this Pi on new hardware together with the daily CDR archives that
# are already on Drive. Same layout as the manual 2026-10-28 set.
# Installed as /usr/local/sbin/pi-os-recovery-image; run by pi-os-recovery-image.timer.
# Never deletes anything on Drive. Drive/restic credentials are excluded.
set -euo pipefail
umask 077
export LC_ALL=C TZ=Australia/Hobart

ENVFILE=/etc/ar-local/day-archive.env
DISK=/dev/nvme0n1
BOOT_PART=${DISK}p1
STAMP=$(date +%Y-%m-%d)
WORK=/var/lib/pi-os-recovery-image
SET=$WORK/$STAMP
LEVEL=19
THREADS=3

log() { echo "$(date -Is) $*" | tee -a "$WORK/run.log"; }
fail() { failure_reason=$*; exit 1; }

[ "$(id -u)" = 0 ] || { echo "must run as root" >&2; exit 2; }
mkdir -p "$WORK"; chmod 755 "$WORK"
failure_reason="unexpected command failure"
shared_owner=
finish() {
  local rc=$1
  trap - EXIT
  set +e
  rm -f "$WORK/.rclone-private.conf"
  if [ -n "$shared_owner" ] && [ "$(stat -c %u:%g:%a "$SHARED_RCLONE_CONFIG")" != "$shared_owner" ]; then
    log "WARNING shared rclone config ownership changed"
  fi
  if [ "$rc" -ne 0 ]; then
    log "FAILED: $failure_reason (exit $rc)"
    printf '{"date":"%s","result":"FAILED","reason":"%s","at":"%s"}\n' \
      "$STAMP" "$failure_reason" "$(date -Is)" > "$WORK/.last-result.tmp" &&
      chmod 644 "$WORK/.last-result.tmp" &&
      mv -f "$WORK/.last-result.tmp" "$WORK/last-result.json"
  fi
  exit "$rc"
}
trap 'finish "$?"' EXIT
trap 'failure_reason="terminated"; exit 143' TERM

# Stay clear of the protected ingest window (00:30-03:30) and of queued/live AR-local work.
check_window() {
  local m=$((10#$(date +%H) * 60 + 10#$(date +%M)))
  if [ "$m" -ge 30 ] && [ "$m" -lt 215 ]; then
    fail "entered protected 00:30-03:30 Hobart ingest window"
  fi
  if [ "$m" -ge 15 ] && [ "$m" -lt 30 ]; then
    fail "reached 00:15 Hobart pre-ingest cleanup reserve"
  fi
}
check_activity() {
  local active
  active=$(systemctl list-units --type=service --state=active,activating,deactivating,reloading \
    --no-legend --plain --no-pager ar-local-daily.service ar-local-ingest-now.service \
    ar-local-drive-backup.service ar-local-day-archive-drain.service \
    'shared-pi-task-*.service' 'ar-local-day-archive-run-*.service') || fail "cannot verify host activity"
  [ -z "$active" ] || fail "ingest, shared Pi task or archive worker active"
  local lockfile=/srv/ar-local/data/state/daily-ingest.lock
  if [ -e "$lockfile" ] || [ -L "$lockfile" ]; then
    fail "production daily-ingest.lock is present"
  fi
}
now=$((10#$(date +%H) * 60 + 10#$(date +%M)))
{ [ "$now" -ge 215 ] && [ "$now" -le 1095 ]; } || fail "outside 03:35-18:15 Hobart start window (6h run and cleanup reserve)"
check_activity

set -a; . "$ENVFILE"; set +a
[ -n "${AR_LOCAL_DAY_ARCHIVE_REMOTE:-}" ] && [ -n "${RCLONE_CONFIG:-}" ] || fail "Drive remote not configured"
# rclone rewrites its config when it refreshes the token. As root that turned the
# shared credential root-owned and broke the hourly day-archive drain (user pi) on
# 2026-11-15. Work from a private copy; the shared file is never opened for writing.
SHARED_RCLONE_CONFIG=$RCLONE_CONFIG
shared_owner=$(stat -c %u:%g:%a "$SHARED_RCLONE_CONFIG")
install -m 600 "$SHARED_RCLONE_CONFIG" "$WORK/.rclone-private.conf"
export RCLONE_CONFIG="$WORK/.rclone-private.conf"
REMOTE="${AR_LOCAL_DAY_ARCHIVE_REMOTE%/*}/monthly-os-recovery/$STAMP-$(hostname)"
if existing=$(rclone lsf "$REMOTE/_meta" --files-only --include /COMPLETE.json); then
  if [ -n "$existing" ]; then
    [ "$existing" = COMPLETE.json ] || fail "ambiguous remote completion markers"
    [ -f "$SET/.readback-ok" ] || fail "existing image requires separate verification"
    rclone cat "$REMOTE/_meta/COMPLETE.json" | cmp -s "$SET/_meta/COMPLETE.json" - \
      || fail "remote marker differs from local receipt or local receipt missing"
    cp "$SET/_meta/COMPLETE.json" "$WORK/.last-result.tmp"
    chmod 644 "$WORK/.last-result.tmp"
    mv -f "$WORK/.last-result.tmp" "$WORK/last-result.json"
    log "set $STAMP already recorded on Drive"
    exit 0
  fi
else
  [ "$?" = 3 ] || fail "cannot inspect Drive set"
fi

avail=$(df --output=avail -B1 "$WORK" | tail -1)
[ "$avail" -gt $((40 * 1024 * 1024 * 1024)) ] || fail "less than 40 GiB free for staging"
mkdir "$SET" || fail "existing staging directory requires inspection"
mkdir "$SET/os" "$SET/arlocal" "$SET/_meta"
STATE_WORK=$(mktemp -d "$WORK/state-$STAMP.XXXXXXXX")
log "BEGIN set=$STAMP remote=$REMOTE"

# ---- metadata needed to rebuild on a blank disk
M=$SET/_meta
sfdisk -d "$DISK" > "$SET/os/$(basename "$DISK").sfdisk"
blkid > "$M/blkid.txt"; lsblk -J -o NAME,SIZE,TYPE,FSTYPE,LABEL,UUID,PARTUUID,MOUNTPOINT > "$M/lsblk.json"
findmnt -A > "$M/findmnt.txt"; df -h > "$M/df.txt"; cp /etc/fstab "$M/fstab"
cp /boot/firmware/cmdline.txt /boot/firmware/config.txt "$M/"
tr -d '\0' < /proc/device-tree/model > "$M/model.txt" || true
rpi-eeprom-config > "$M/rpi-eeprom-config.txt" 2>/dev/null || true
dpkg --get-selections > "$M/dpkg-selections.txt"
pip3 freeze > "$M/pip3-freeze.txt" 2>/dev/null || true
systemctl list-unit-files --no-pager > "$M/systemd-unit-files.txt"
systemctl list-timers --all --no-pager > "$M/systemd-timers.txt"
{ uname -a; cat /etc/os-release; } > "$M/system.txt"
for repo in /srv/ar-local/AR-local /srv/ar-local/australianrates; do
  [ -d "$repo/.git" ] && echo "$repo $(git -C "$repo" rev-parse HEAD 2>/dev/null)" >> "$M/git-heads.txt"
done

# tar --compare does not see new entries that are absent from the archive.
# Compare both path sets and inode metadata including nanosecond change times.
state_inventory() {
  (cd /srv/ar-local/data && find state -printf '%y %D %i %T@ %C@ %p\0' | sort -z) > "$1" \
    || fail "cannot inventory application state"
}

pack() {  # pack <name> <output> <tar args...>
  local name=$1 out=$2; shift 2
  local start=$SECONDS level=$LEVEL attempt=1 limit=1 err candidate
  local -a st
  # Minimise the time spent reading mutable state. Keep any rejected attempt
  # private, outside the uploaded set, and never retry a compressor failure.
  if [ "$name" = ar-state ]; then
    level=1
    limit=2
  fi
  while true; do
    check_window
    check_activity
    err="$M/$name.tar.stderr"
    candidate="$out"
    if [ "$name" = ar-state ]; then
      candidate="$STATE_WORK/attempt-$attempt.tar.zst"
      err="$STATE_WORK/attempt-$attempt.stderr"
      state_inventory "$STATE_WORK/before-$attempt"
    fi
    log "BEGIN $name attempt=$attempt"
    set +e
    tar --create --file=- --xattrs --acls --numeric-owner --sort=name "$@" 2> "$err" \
      | zstd -q -$level --long=27 -T$THREADS -o "$candidate"
    st=("${PIPESTATUS[@]}")
    set -e
    [ "${st[1]}" = 0 ] || fail "$name zstd_rc=${st[1]}"
    if [ "${st[0]}" = 1 ] && [ "$attempt" -lt "$limit" ]; then
      log "RETRY $name changed during capture"
      attempt=$((attempt + 1))
      continue
    fi
    [ "${st[0]}" = 0 ] || fail "$name tar_rc=${st[0]}"
    # GNU tar can also warn and return zero (for example a skipped socket).
    # Only ephemeral sockets on the live OS filesystem are outside this set.
    if [ -s "$err" ]; then
      [ "$name" = os-rootfs ] || fail "$name tar warnings"
      if grep -vE '^tar: .+: socket ignored$' "$err" > /dev/null; then
        fail "$name unexpected tar warnings"
      else
        [ "$?" = 1 ] || fail "$name unreadable tar warning log"
      fi
    fi
    zstd -t -q --long=27 "$candidate" || fail "$name archive failed its integrity test"
    if [ "$name" = ar-state ]; then
      check_window
      check_activity
      set +e
      zstd -dcq --long=27 "$candidate" | tar --compare --file=- --xattrs --acls --numeric-owner \
        -C /srv/ar-local/data > "$STATE_WORK/compare-$attempt.log" 2>&1
      st=("${PIPESTATUS[@]}")
      set -e
      [ "${st[0]}" = 0 ] || fail "$name comparison decompression failed"
      state_inventory "$STATE_WORK/after-$attempt"
      local different=0
      cmp -s "$STATE_WORK/before-$attempt" "$STATE_WORK/after-$attempt" || different=$?
      [ "$different" -le 1 ] || fail "application state inventory comparison failed"
      if [ "${st[1]}" -le 1 ] && [ "$attempt" -lt "$limit" ] \
          && { [ "${st[1]}" = 1 ] || [ "$different" = 1 ]; }; then
        log "RETRY $name changed before comparison"
        attempt=$((attempt + 1))
        continue
      fi
      [ "${st[1]}" = 0 ] && [ "$different" = 0 ] && [ ! -s "$STATE_WORK/compare-$attempt.log" ] \
        || fail "$name no clean comparison with live state"
      mv "$candidate" "$out"
      cp "$err" "$M/$name.tar.stderr"
    fi
    log "built $name bytes=$(stat -c %s "$out") tar_rc=0 secs=$((SECONDS - start))"
    break
  done
}

# ---- boot: raw partition image, file copy, and the first 4 MiB of the disk
dd if="$BOOT_PART" bs=4M status=none | zstd -q -$LEVEL -T$THREADS -o "$SET/os/$(basename "$BOOT_PART")-boot-firmware.img.zst"
dd if="$DISK" bs=1M count=4 status=none | zstd -q -$LEVEL -o "$SET/os/$(basename "$DISK")-first-4MiB.bin.zst"
pack os-boot-tar "$SET/os/boot-firmware.tar.zst" -C /boot/firmware .

# ---- root filesystem (this filesystem only; bulky AR-local trees handled below)
excludes=(--exclude=./srv/ar-local --exclude=./var/lib/ar-local-drive-backup
  --exclude=./var/lib/ar-local-plain-backup-work --exclude='./var/lib/ar-local-os-backup-*'
  --exclude=./var/lib/pi-os-recovery-image --exclude=./var/cache --exclude='./var/tmp/*'
  --exclude='./tmp/*' --exclude='./home/*/.cache' --exclude=./var/log/journal
  --exclude=./var/swap --exclude=./swapfile --exclude=./lost+found)
for secret in "$SHARED_RCLONE_CONFIG" "${RESTIC_PASSWORD_FILE:-}"; do
  [ -n "$secret" ] && excludes+=("--exclude=.$secret")
done
restic_secret=$(sed -n 's/^RESTIC_PASSWORD_FILE=//p' /etc/ar-local/drive-backup.env 2>/dev/null | tr -d '"' | head -1)
[ -n "$restic_secret" ] && excludes+=("--exclude=.$restic_secret")
pack os-rootfs "$SET/os/rootfs-$(basename "$DISK")p2.tar.zst" --one-file-system "${excludes[@]}" -C / .

# ---- AR-local: code, runtime state, latest seven dated directories (no claim of finality)
code=(AR-local australianrates)
for dir in /srv/ar-local/quality-python-* /srv/ar-local/alert-component-*; do [ -d "$dir" ] && code+=("$(basename "$dir")"); done
pack ar-code "$SET/arlocal/srv-ar-local-code.tar.zst" -C /srv/ar-local "${code[@]}"
pack ar-state "$SET/arlocal/srv-ar-local-data-state.tar.zst" -C /srv/ar-local/data state
find /srv/ar-local/data/runs -mindepth 1 -maxdepth 1 -type d -printf '%f\n' \
  | grep -Ex '20[0-9]{2}-[0-9]{2}-[0-9]{2}' | sort | tail -7 > "$M/runs-included.txt" \
  || fail "cannot enumerate run directories"
mapfile -t runs < "$M/runs-included.txt"
[ "${#runs[@]}" = 7 ] || fail "incomplete run directory inventory"
pack ar-runs-last7 "$SET/arlocal/srv-ar-local-data-runs-last7.tar.zst" -C /srv/ar-local/data/runs "${runs[@]}"

cat > "$M/RESTORE.md" <<'RESTORE'
# Restore (Raspberry Pi 5, NVMe) - file-level rootfs + boot
1. Boot the new Pi from any Raspberry Pi OS medium with the target NVMe attached.
2. Partition the target from os/nvme0n1.sfdisk (p1 vfat 512 MiB, p2 ext4 rest; the
   label-id line restores the original PARTUUIDs): sfdisk /dev/nvme0n1 < nvme0n1.sfdisk
   If the new disk is smaller, edit the size of partition 2 first. mkfs.vfat -n BOOTFS p1; mkfs.ext4 -L rootfs p2.
3. Boot: zstd -dc os/boot-firmware.tar.zst | tar -x -C /mnt/boot
   (or write os/nvme0n1p1-boot-firmware.img.zst to p1 with dd).
4. Root: zstd -dc --long=27 os/rootfs-nvme0n1p2.tar.zst | tar -x --xattrs --acls --numeric-owner -C /mnt/root
   then mkdir -p /mnt/root/{proc,sys,dev,run,tmp,mnt,media,var/tmp,var/cache,srv/ar-local/data}.
5. Check PARTUUID in /mnt/root/etc/fstab and /mnt/boot/cmdline.txt against blkid of the new disk.
6. AR-local: arlocal/srv-ar-local-code -> /srv/ar-local ; srv-ar-local-data-state -> /srv/ar-local/data ;
   srv-ar-local-data-runs-last7 -> /srv/ar-local/data/runs. All with zstd -dc --long=27 | tar -x --numeric-owner.
7. Full CDR history is NOT in this set: restore it from Drive daily-cdr-raw-records / daily-cdr-day-archives.
8. Not on Drive by design: the rclone Drive credential and restic password. Re-enrol rclone after rebuild.
9. Verify every file first with: sha256sum -c _meta/SHA256SUMS
RESTORE

( cd "$SET" && find os arlocal -type f -print0 | sort -z | xargs -0 sha256sum > _meta/SHA256SUMS )
( cd "$SET" && find os arlocal -type f -printf '%p\t%s\n' | sort > _meta/manifest.tsv )

check_window
check_activity
log "uploading"
rclone copy "$SET" "$REMOTE" --immutable --transfers 2 --drive-chunk-size 64M --log-file "$WORK/rclone-$STAMP.log" --log-level NOTICE \
  || fail "upload failed"
check_window
check_activity
rclone check "$SET" "$REMOTE" --download --log-file "$WORK/rclone-check-$STAMP.log" --log-level NOTICE \
  || fail "Drive copy does not match local set"

check_window
check_activity
/usr/bin/python3 -I -S - "$SET" "$STAMP" "$(hostname)" "$REMOTE" "$(date -Is)" <<'PYTHON'
import hashlib
import json
from pathlib import Path
import sys

_, root, stamp, host, remote, completed = sys.argv
folder = Path(root)
sums = (folder / "_meta/SHA256SUMS").read_bytes()
if len(sums.splitlines()) != 8:
    raise SystemExit("unexpected archive inventory")
receipt = {
    "scope": "monthly-os-recovery-v2", "date": stamp, "host": host, "remote": remote,
    "compressed_bytes": sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()),
    "sha256sums_sha256": hashlib.sha256(sums).hexdigest(), "completed_at": completed,
    "state_compared": True, "tar_exit_zero": True,
    "verified": "rclone check --download", "credentials_on_drive": False,
}
with (folder / "_meta/COMPLETE.json").open("x", encoding="utf-8") as target:
    json.dump(receipt, target, sort_keys=True)
PYTHON
rclone copyto "$M/COMPLETE.json" "$REMOTE/_meta/COMPLETE.json" --immutable || fail "completion marker upload failed"
rclone cat "$REMOTE/_meta/COMPLETE.json" | cmp - "$M/COMPLETE.json" || fail "completion marker readback failed"
touch "$SET/.readback-ok"

# Retain private staging and failed captures pending operator inventory and approval.
install -m 644 "$M/COMPLETE.json" "$WORK/.last-result.tmp"
mv -f "$WORK/.last-result.tmp" "$WORK/last-result.json"
log "DONE remote=$REMOTE"
