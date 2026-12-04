#!/usr/bin/env bash
# Run as the service account on the already activated, canary-approved checkout.
set -euo pipefail
expected=${1:?supply the exact deployed commit}
repo=$(cd "$(dirname "$0")/../.." && pwd -P)
cd "$repo"
[[ "$expected" =~ ^[a-f0-9]{40}$ && "$(git rev-parse HEAD)" == "$expected" ]]
[[ -z "$(git status --porcelain --untracked-files=normal)" && "$(id -u)" != 0 ]]
test -r /usr/local/lib/shared-pi-queue/pi_shared_queue.py
service=ar-local-queue-task-evening-ingest.service
timer=ar-local-evening-ingest.timer
# Use the same deployed checkout, user, group and data root as the natural ingest.
user=$(systemctl show ar-local-daily.service -p User --value)
group=$(systemctl show ar-local-daily.service -p Group --value)
[[ "$(id -un)" == "$user" && "$(id -gn)" == "$group" ]]
[[ "$(systemctl show ar-local-daily.service -p WorkingDirectory --value)" == "$repo" ]]
portable=${AR_LOCAL_PORTABLE_ROOT:-$(dirname "$repo")}
data=${AR_LOCAL_DATA_ROOT:-$portable/data}
home_dir=$(getent passwd "$user" | cut -d: -f6)
for path in "$repo" "$portable" "$data" "$home_dir"; do
    [[ "$path" =~ ^/[a-zA-Z0-9_./-]+$ && "$(realpath -e "$path")" == "$path" ]]
done
[[ "$user" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ && "$group" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ ]]
stage=$(mktemp -d)
trap 'rm -f -- "$stage/$service" "$stage/$timer"; rmdir -- "$stage"' EXIT
sed -e "s|{{AR_LOCAL_USER}}|$user|g" -e "s|{{AR_LOCAL_GROUP}}|$group|g" \
    -e "s|{{AR_LOCAL_REPO}}|$repo|g" -e "s|{{AR_LOCAL_HOME}}|$home_dir|g" \
    -e "s|{{AR_LOCAL_PORTABLE_ROOT}}|$portable|g" -e "s|{{AR_LOCAL_DATA_ROOT}}|$data|g" \
    "deploy/pi/$service" > "$stage/$service"
cp "deploy/pi/$timer" "$stage/$timer"
systemd-analyze verify "$stage/$service" "$stage/$timer"
for unit in "$service" "$timer"; do
    destination="/etc/systemd/system/$unit"
    [[ ! -L "$destination" ]]
    if [[ -e "$destination" ]]; then cmp "$stage/$unit" "$destination"; fi
    [[ -z "$(systemctl show "$unit" -p DropInPaths --value)" ]]
done
for unit in "$service" "$timer"; do
    sudo -n install -o root -g root -m 0644 "$stage/$unit" "/etc/systemd/system/$unit"
done
sudo -n systemctl daemon-reload
for unit in "$service" "$timer"; do
    [[ "$(systemctl show "$unit" -p FragmentPath --value)" == "/etc/systemd/system/$unit" ]]
    [[ -z "$(systemctl show "$unit" -p DropInPaths --value)" ]]
    cmp "$stage/$unit" "/etc/systemd/system/$unit"
done
sudo -n systemctl enable --now "$timer"
systemctl is-enabled "$timer"
systemctl is-active "$timer"
systemctl list-timers --all "$timer" --no-pager
