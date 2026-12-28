#!/usr/bin/env bash
# Run exclusively on a fresh, standard public GitHub Actions ARM64 runner.
set -euo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test "${GITHUB_REPOSITORY:-}" = yanniedog/AR-local
test "${GITHUB_REF:-}" = refs/heads/rehearsal/pi-arm64-20261228
test "$(uname -m)" = aarch64
for commit in "$BASELINE_COMMIT" "$TARGET_COMMIT" "$QUEUE_COMMIT" "$SITE_PREVIOUS" "$SITE_TARGET" "$CONTROLLER_COMMIT" "$GITHUB_SHA"; do
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]]
done
repo=$(realpath "$REHEARSAL_SOURCE")
test "$repo" = "$(realpath "$RUNNER_TEMP/ar-rehearsal-source")"
test "$(git -C "$repo" rev-parse HEAD)" = "$GITHUB_SHA"
start=$(date +%s)
# Actions hard cap is 140 minutes; this host admits each whole remaining phase
# within 135 minutes, reserving real timeout grace, seal and terminal cleanup.
host_deadline=$((start+135*60))
capture_budget=3600
capture_grace=120
seal_reserve=60
transfer_budget=$((5*60+20+8*60+20))
guest_timeout=$((35*60))
guest_grace=15
close_reserve=60
latest_get_start=$((host_deadline-capture_budget-capture_grace-seal_reserve-transfer_budget-guest_timeout-guest_grace-close_reserve))
printf 'rehearsal independent budgets host_seconds=8100 capture_seconds=%s capture_grace=%s seal_reserve=%s transfer_seconds=%s guest_seconds=%s guest_grace=%s cleanup_reserve=%s\n' "$capture_budget" "$capture_grace" "$seal_reserve" "$transfer_budget" "$guest_timeout" "$guest_grace" "$close_reserve"
root=$(mktemp -d "$RUNNER_TEMP/ar-arm64-rehearsal.XXXXXXXX")
qpid=
cleanup() {
  local rc=$?
  if [[ -n "$qpid" ]]; then
    # This PID is the exact child we started, not an arbitrary system process.
    if kill -0 "$qpid" 2>/dev/null; then
      kill -TERM "$qpid" 2>/dev/null || true
      for _ in $(seq 1 10); do kill -0 "$qpid" 2>/dev/null || break; sleep 1; done
      if kill -0 "$qpid" 2>/dev/null; then kill -KILL "$qpid" 2>/dev/null || true; fi
    fi
    wait "$qpid" 2>/dev/null || true
  fi
  printf 'rehearsal host elapsed_seconds=%s exit=%s\n' "$(( $(date +%s)-start ))" "$rc"
  printf 'ARM64 rehearsal elapsed seconds: %s. Exit: %s.\n' "$(( $(date +%s)-start ))" "$rc" >> "$GITHUB_STEP_SUMMARY"
}
trap cleanup EXIT
sudo -n apt-get update
sudo -n apt-get install -y --no-install-recommends qemu-system-arm qemu-efi-aarch64 cloud-image-utils openssh-client ipxe-qemu
# The exact genuine Debian generic ARM64 image checksum observed in the official
# SHA512SUMS; drift is a HOLD, never a silent image change.
image_url=https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-arm64.qcow2
image_sha=659b0c994ed75fc74aeeb1b199b25c584caac2128726546343165e9b5bf5598f838cd6ed72c0a8114498722b796bb5cb3b39fce2a7c435f7f431b3ba03b10a9d
curl --fail --location --proto '=https' --max-time 240 --max-filesize 1500000000 "$image_url" -o "$root/base.qcow2"
printf '%s  %s\n' "$image_sha" "$root/base.qcow2" | sha512sum -c -
qemu-img info --output=json "$root/base.qcow2"
capture_limit=$((8*1024*1024*1024))
reserve=$((3*1024*1024*1024))
preboot_free=$(df -PB1 "$root" | awk 'NR==2 {print $4}')
printf 'rehearsal preboot host_free=%s logical_capture_limit=%s reserve=%s\n' "$preboot_free" "$capture_limit" "$reserve"
test "$preboot_free" -ge "$((2*capture_limit+reserve))"
qemu-img create -F qcow2 -b "$root/base.qcow2" -f qcow2 "$root/guest.qcow2" 24G
ssh-keygen -q -t ed25519 -N '' -f "$root/guest-key"
pub=$(cat "$root/guest-key.pub")
cat > "$root/user-data" <<CLOUD
#cloud-config
users:
  - name: rehearsal
    uid: 1000
    shell: /bin/bash
    lock_passwd: true
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
      - $pub
ssh_pwauth: false
disable_root: true
CLOUD
printf 'instance-id: ar-rehearsal-%s\nlocal-hostname: ar-rehearsal\n' "$GITHUB_RUN_ID" > "$root/meta-data"
cloud-localds "$root/seed.img" "$root/user-data" "$root/meta-data"
firmware=/usr/share/qemu-efi-aarch64/QEMU_EFI.fd
test -f "$firmware"
test -r /usr/lib/ipxe/qemu/efi-virtio.rom
if [[ -c /dev/kvm && -r /dev/kvm && -w /dev/kvm ]] && qemu-system-aarch64 -accel help | grep -qx kvm; then
  machine=virt,accel=kvm; cpu=host
else
  machine=virt,accel=tcg; cpu=max
fi
printf 'actual runner=%s qemu=%s machine=%s cpu=%s\n' "$(uname -m)" "$(qemu-system-aarch64 --version | head -1)" "$machine" "$cpu"
qemu-system-aarch64 -machine "$machine" -cpu "$cpu" -smp 3 -m 6144 -nographic   -bios "$firmware" -drive "file=$root/guest.qcow2,format=qcow2,if=virtio"   -drive "file=$root/seed.img,format=raw,if=virtio,readonly=on"   -netdev user,id=n0,hostfwd=tcp:127.0.0.1:22389-:22 -device virtio-net-pci,netdev=n0,romfile=/usr/lib/ipxe/qemu/efi-virtio.rom   < /dev/null > "$root/guest-serial.log" 2>&1 &
qpid=$!
ssh_args=(-p 22389 -i "$root/guest-key" -o BatchMode=yes -o ConnectTimeout=3 -o StrictHostKeyChecking=accept-new -o "UserKnownHostsFile=$root/known-hosts")
ready=false
for _ in $(seq 1 90); do
  kill -0 "$qpid" || { tail -80 "$root/guest-serial.log"; exit 2; }
  if ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'test "$(uname -m)" = aarch64 && test "$(cat /proc/1/comm)" = systemd' 2>/dev/null; then ready=true; break; fi
  sleep 3
done
test "$ready" = true
# Genuine production RWF_DONTCACHE requires a supported native kernel.
native_read() {
  ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'python3 -' <<'PYCODE'
import errno, os
path="/etc/debian_version"
fd=os.open(path,os.O_RDONLY)
try:
    size=os.fstat(fd).st_size
    try:
        b=bytearray(size)
        n=os.preadv(fd,[b],0,0x80)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL,errno.EOPNOTSUPP):raise
        print("RWF_UNAVAILABLE")
    else:
        if n!=size or bytes(b)!=open(path,"rb").read():raise RuntimeError("real native read mismatch")
        print("RWF_SUPPORTED")
finally:os.close(fd)
PYCODE
}
support=$(native_read)
if [[ "$support" = RWF_UNAVAILABLE ]]; then
  old_boot=$(ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'cat /proc/sys/kernel/random/boot_id')
  ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'sudo -n bash -se' <<'KERNEL'
set -e
test ! -e /srv/ar-local
printf '%s\n' 'Types: deb' 'URIs: https://deb.debian.org/debian' 'Suites: trixie-backports' 'Components: main' 'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' > /etc/apt/sources.list.d/rehearsal-backports.sources
apt-get update
apt-get install -y --no-install-recommends -t trixie-backports linux-image-arm64
KERNEL
  set +e
  ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'sudo -n systemctl reboot'
  reboot_status=$?
  set -e
  [[ "$reboot_status" = 0 || "$reboot_status" = 255 ]]
  rebooted=false
  for _ in $(seq 1 90); do
    kill -0 "$qpid" || { tail -80 "$root/guest-serial.log"; exit 2; }
    if new_boot=$(ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'cat /proc/sys/kernel/random/boot_id' 2>/dev/null) && [[ "$new_boot" != "$old_boot" && -n "$new_boot" ]]; then rebooted=true; break; fi
    sleep 3
  done
  test "$rebooted" = true
  support=$(native_read)
fi
test "$support" = RWF_SUPPORTED
ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'uname -r; systemctl --version | head -1'
# Source checkout includes the reviewed orchestrator plus exact producer commits.
git -C "$repo" fetch --no-tags origin "$BASELINE_COMMIT" "$TARGET_COMMIT" "$QUEUE_COMMIT" "$CONTROLLER_COMMIT"
git -C "$repo" update-ref refs/heads/rehearsal-previous "$BASELINE_COMMIT"
git -C "$repo" update-ref refs/heads/rehearsal-target "$TARGET_COMMIT"
git -C "$repo" update-ref refs/heads/rehearsal-queue "$QUEUE_COMMIT"
git -C "$repo" update-ref refs/heads/rehearsal-orchestrator "$CONTROLLER_COMMIT"
git -C "$repo" bundle create "$root/source.bundle" refs/heads/rehearsal-previous refs/heads/rehearsal-target refs/heads/rehearsal-queue refs/heads/rehearsal-orchestrator
git -C "$repo" bundle verify "$root/source.bundle"
sha256sum "$root/source.bundle"
# Measure BOTH actual volumes after genuine guest boot and before any bank GET.
bundle_bytes=$(stat -c %s "$root/source.bundle")
receipt_max=$((64*1024*1024))
host_free=$(df -PB1 "$root" | awk 'NR==2 {print $4}')
ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'sudo -n cloud-init status --wait; findmnt -n -o SOURCE,FSTYPE /; lsblk -b -o NAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS; df -PB1 / /home/rehearsal'
guest_free=$(ssh "${ssh_args[@]}" rehearsal@127.0.0.1 "df -PB1 /home/rehearsal | awk 'NR==2 {print \$4}'")
host_needed=$((2*capture_limit+bundle_bytes+receipt_max+reserve))
guest_needed=$((capture_limit+bundle_bytes+receipt_max+reserve))
printf 'capture admission host_free=%s host_required=%s guest_free=%s guest_required=%s logical_limit=%s reserve=%s\n' "$host_free" "$host_needed" "$guest_free" "$guest_needed" "$capture_limit" "$reserve"
test "$host_free" -ge "$host_needed" && test "$guest_free" -ge "$guest_needed"
# The guest boot/kernel preflight remains exact. Acquire once on native ARM now;
# the idle TCG guest does not perform the network/parse baseline acquisition.
now=$(date +%s)
printf 'native independent admission setup_elapsed_seconds=%s latest_get_start=%s setup_headroom_seconds=%s\n' "$((now-start))" "$latest_get_start" "$((latest_get_start-now))"
test "$now" -le "$latest_get_start" || { echo "HOLD: host setup left insufficient complete independent budgets before GET" >&2; exit 2; }
bash "$repo/tools/pi_upgrade/native-acquire.sh" "$repo" "$BASELINE_COMMIT" "$QUEUE_COMMIT" "$root" "$capture_budget" "$latest_get_start"
now=$(date +%s)
remaining=$((host_deadline-now))
required=$((transfer_budget+guest_timeout+guest_grace+close_reserve))
printf 'capture terminal budget elapsed_seconds=%s host_remaining_seconds=%s required_transfer_guest_cleanup_seconds=%s\n' "$((now-start))" "$remaining" "$required"
test "$remaining" -ge "$required" || { echo "HOLD: insufficient complete transfer and guest/rollback reserve after capture; do not transfer" >&2; exit 2; }
receipt="$root/native-capture-inventory.json"
capture_sha=$(sha256sum "$receipt" | cut -d' ' -f1)
capture_bytes=$(python3 -B - "$receipt" <<'PYBYTES'
import json,sys
v=json.load(open(sys.argv[1]));n=v['inventory']['bytes']
assert type(n) is int and 0<n<=8*1024**3
print(n)
PYBYTES
)
[[ "$capture_sha" =~ ^[0-9a-f]{64}$ ]]
[[ "$capture_bytes" =~ ^[0-9]+$ ]]
# During local stream the sparse guest image may grow by the full logical
# capture; reserve 3 GiB on BOTH volumes, no temporary archive.
bundle_bytes=$(stat -c %s "$root/source.bundle")
receipt_bytes=$(stat -c %s "$receipt")
needed=$((capture_bytes + bundle_bytes + receipt_bytes + 3221225472))
test "$(df -PB1 "$root" | awk 'NR==2 {print $4}')" -ge "$needed"
ssh "${ssh_args[@]}" rehearsal@127.0.0.1 "set -e; test \$(df -PB1 /home/rehearsal | awk 'NR==2 {print \$4}') -ge '$needed'; test ! -e /home/rehearsal/native-capture; test ! -L /home/rehearsal/native-capture; mkdir -m 0700 /home/rehearsal/native-capture"
timeout --signal=TERM --kill-after=20s 5m scp -P 22389 -i "$root/guest-key" -o BatchMode=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$root/known-hosts" \
  "$root/source.bundle" "$repo/tools/pi_upgrade/guest-rehearsal.sh" "$repo/tools/pi_upgrade/capture-inventory.py" "$receipt" rehearsal@127.0.0.1:/home/rehearsal/
# Source is a read-only mount, generated inside this same public workflow.
# No archive is published or sent outside the ephemeral runner/guest.
timeout --signal=TERM --kill-after=20s 8m tar --sparse -C /srv/ar-local/data -czf - . | timeout --signal=TERM --kill-after=20s 8m ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'umask 077; tar --extract --gzip --file=- --directory=/home/rehearsal/native-capture --no-same-owner --same-permissions'
post_host_free=$(df -PB1 "$root" | awk 'NR==2 {print $4}')
post_guest_free=$(ssh "${ssh_args[@]}" rehearsal@127.0.0.1 "df -PB1 /home/rehearsal | awk 'NR==2 {print \$4}'")
printf 'capture post-stream reserves host_free=%s guest_free=%s required_each=%s\n' "$post_host_free" "$post_guest_free" "$reserve"
test "$post_host_free" -ge "$reserve" && test "$post_guest_free" -ge "$reserve"
# The original native transaction keeps its 18m plan and 20m job.
# Never silently shorten the complete guest/rollback allowance.
now=$(date +%s)
remaining=$((host_deadline-now))
required=$((guest_timeout+guest_grace+close_reserve))
printf 'guest independent admission elapsed_seconds=%s host_remaining_seconds=%s required_guest_cleanup_seconds=%s\n' "$((now-start))" "$remaining" "$required"
test "$remaining" -ge "$required" || { echo "HOLD: insufficient complete guest and rollback reserve; do not launch transaction" >&2; exit 2; }
timeout --signal=TERM --kill-after=15s "$guest_timeout" ssh "${ssh_args[@]}" rehearsal@127.0.0.1 \
  "sudo -n bash /home/rehearsal/guest-rehearsal.sh '$BASELINE_COMMIT' '$TARGET_COMMIT' '$QUEUE_COMMIT' '$SITE_PREVIOUS' '$SITE_TARGET' '$CONTROLLER_COMMIT' '$capture_sha'"
