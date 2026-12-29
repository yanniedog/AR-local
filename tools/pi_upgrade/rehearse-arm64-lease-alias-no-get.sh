#!/usr/bin/env bash
# Genuine disposable Debian lease alias topology only; no financial capture or upgrade.
set -euo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "${GITHUB_REPOSITORY:-}" = yanniedog/AR-local
test "${GITHUB_REF:-}" = refs/heads/rehearsal/pi-arm64-lease-alias-private-20261229
test "$(uname -m)" = aarch64
repo=$(realpath "$REHEARSAL_SOURCE")
test "$repo" = "$(realpath "$RUNNER_TEMP/ar-rehearsal-source")"
test "$(git -C "$repo" rev-parse HEAD)" = "$GITHUB_SHA"
test "$(git -C "$repo" rev-parse HEAD^)" = c743435642d400304068dfb71ed5185657010bb9
start=$(date +%s)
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
  printf 'topology-only host elapsed_seconds=%s exit=%s\n' "$(( $(date +%s)-start ))" "$rc"
  printf 'ARM64 topology-only elapsed seconds: %s. Exit: %s.\n' "$(( $(date +%s)-start ))" "$rc" >> "$GITHUB_STEP_SUMMARY"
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
  kill -0 "$qpid" || { echo "HOLD disposable guest boot failed" >&2; exit 2; }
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
    kill -0 "$qpid" || { echo "HOLD disposable guest reboot process ended" >&2; exit 2; }
    if new_boot=$(ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'cat /proc/sys/kernel/random/boot_id' 2>/dev/null) && [[ "$new_boot" != "$old_boot" && -n "$new_boot" ]]; then rebooted=true; break; fi
    sleep 3
  done
  test "$rebooted" = true
  support=$(native_read)
fi
test "$support" = RWF_SUPPORTED
ssh "${ssh_args[@]}" rehearsal@127.0.0.1 'uname -r; systemctl --version | head -1'
guest_script="$repo/tools/pi_upgrade/guest-native-lease-alias-no-get.sh"
guest_sha=$(sha256sum "$guest_script" | cut -d' ' -f1)
timeout --signal=TERM --kill-after=10s 120s scp -P 22389 -i "$root/guest-key" -o BatchMode=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$root/known-hosts" "$guest_script" rehearsal@127.0.0.1:/home/rehearsal/
timeout --signal=TERM --kill-after=15s 3m ssh "${ssh_args[@]}" rehearsal@127.0.0.1 "printf '%s  %s\\n' '$guest_sha' /home/rehearsal/guest-native-lease-alias-no-get.sh | sha256sum -c - && sudo -n bash /home/rehearsal/guest-native-lease-alias-no-get.sh"
echo 'ACTUAL LEASE ALIAS TOPOLOGY OBSERVED ONLY; NO BANK GET, CAPTURE, FINANCIAL OR TRANSACTION QUALIFICATION'
