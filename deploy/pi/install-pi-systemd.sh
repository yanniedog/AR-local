#!/usr/bin/env sh
set -eu

# Use this installer's reviewed guard before package, checkout or unit mutation.
# A running observer may still use an older command/deadline: defer, never stop it.
observer_guard="$(CDPATH= cd "$(dirname "$0")/../.." && pwd -P)/pi_observer_unit_verify.py"
sudo /usr/bin/python3 -B "$observer_guard" --idle-only
portable_root="${1:-/srv/ar-local}"
repo_dir="${2:-$portable_root/AR-local}"
site_dir="${3:-$portable_root/australianrates}"
data_dir="${4:-$portable_root/data}"
run_user="${AR_LOCAL_USER:-${SUDO_USER:-$(id -un)}}"
case "$run_user" in
  ''|[!A-Za-z_]*|*[!A-Za-z0-9_-]*)
    echo "The service user must be a simple existing Unix account name" >&2
    exit 1
    ;;
esac
run_uid="$(id -u "$run_user")"
if [ "$run_uid" -eq 0 ]; then
  echo "The shared network watchdog requires a non-root service user" >&2
  exit 1
fi
run_group="${AR_LOCAL_GROUP:-$(id -gn "$run_user")}"
run_home="$(getent passwd "$run_user" | cut -d: -f6)"
case "$run_home" in
  /*) ;;
  *)
    echo "Unable to resolve an absolute home directory for service user $run_user" >&2
    exit 1
    ;;
esac

sudo apt-get update
sudo apt-get install -y git python3 python3-jsonschema python3-pil librsvg2-bin gh rsync avahi-daemon nginx curl
/usr/bin/python3 -c 'from jsonschema import Draft202012Validator, FormatChecker'

# Node.js 24 via NodeSource (distro nodejs is too old; NodeSource bundles npm)
node_version=$(node -v 2>/dev/null | cut -d. -f1 | tr -dc '0-9')
if [ -z "$node_version" ] || [ "$node_version" -lt 24 ]; then
  curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash -
  sudo apt-get install -y nodejs
fi

sudo mkdir -p "$portable_root"
sudo chown "$run_user:$run_group" "$portable_root"
sudo mkdir -p "$(dirname "$repo_dir")" "$(dirname "$site_dir")"
sudo chown "$run_user:$run_group" "$(dirname "$repo_dir")" "$(dirname "$site_dir")"

if [ ! -d "$repo_dir/.git" ]; then
  git clone https://github.com/yanniedog/AR-local.git "$repo_dir"
fi
if [ ! -d "$site_dir/.git" ]; then
  git clone https://github.com/yanniedog/australianrates.git "$site_dir"
fi

git -C "$repo_dir" checkout main
git -C "$repo_dir" pull --ff-only origin main
git -C "$site_dir" checkout main
git -C "$site_dir" pull --ff-only origin main

repo_dir="$(CDPATH= cd "$repo_dir" && pwd -P)"
site_dir="$(cd "$site_dir" && pwd)"
site_root="$site_dir/site"
sudo mkdir -p "$data_dir/runs" "$data_dir/state"
sudo chown -R "$run_user:$run_group" "$data_dir"
portable_root="$(cd "$portable_root" && pwd)"
data_dir="$(cd "$data_dir" && pwd)"
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT

alert_spool="${AR_LOCAL_ALERT_SPOOL:-/var/lib/ar-local-alerts}"

render_unit() {
  src="$1"
  dst="$2"
  sed \
    -e "s|{{AR_LOCAL_USER}}|$run_user|g" \
    -e "s|{{AR_LOCAL_GROUP}}|$run_group|g" \
    -e "s|{{AR_LOCAL_HOME}}|$run_home|g" \
    -e "s|{{AR_LOCAL_PORTABLE_ROOT}}|$portable_root|g" \
    -e "s|{{AR_LOCAL_REPO}}|$repo_dir|g" \
    -e "s|{{AR_LOCAL_DATA_ROOT}}|$data_dir|g" \
    -e "s|{{AR_SITE_ROOT}}|$site_root|g" \
    -e "s|{{AR_LOCAL_ALERT_SPOOL}}|$alert_spool|g" \
    "$src" > "$dst"
}

render_unit "$repo_dir/deploy/pi/ar-local-dashboard.service" "$tmp_dir/ar-local-dashboard.service"
render_unit "$repo_dir/deploy/pi/ar-local-daily.service" "$tmp_dir/ar-local-daily.service"
render_unit "$repo_dir/deploy/pi/ar-local-daily-watchdog.service" "$tmp_dir/ar-local-daily-watchdog.service"
render_unit "$repo_dir/deploy/pi/ar-local-ingest-alert.service" "$tmp_dir/ar-local-ingest-alert.service"
render_unit "$repo_dir/deploy/pi/ar-local-runtime-health.service" "$tmp_dir/ar-local-runtime-health.service"
render_unit "$repo_dir/deploy/pi/ar-local-capacity-monitor.service" "$tmp_dir/ar-local-capacity-monitor.service"
render_unit "$repo_dir/deploy/pi/ar-local-boot-recovery.service" "$tmp_dir/ar-local-boot-recovery.service"
render_unit "$repo_dir/deploy/pi/ar-local-ingest-now.service" "$tmp_dir/ar-local-ingest-now.service"
# Root bootstrap is a separate reviewed operation. Never sudo a checkout script.
restore_commit="$(git -C "$repo_dir" rev-parse HEAD)"
case "$restore_commit" in ''|*[!0-9a-f]*) exit 1;; esac
[ "${#restore_commit}" -eq 40 ] || exit 1
restore_stage="/var/lib/ar-local-manual-ingest/approved-$restore_commit"
for trusted in /var /var/lib /var/lib/ar-local-manual-ingest "$restore_stage"; do
  [ -d "$trusted" ] && [ ! -L "$trusted" ] || { echo 'Provision the approved root-owned manual restore stage first' >&2; exit 1; }
  [ "$(stat -c %u "$trusted")" = 0 ] || exit 1
  [ -z "$(find "$trusted" -maxdepth 0 -perm /022 -print)" ] || exit 1
done
for trusted in "$restore_stage/install-manual-ingest-restore.sh" "$restore_stage/pi_manual_ingest_restore.py" "$restore_stage/helper.sha256"; do
  [ -f "$trusted" ] && [ ! -L "$trusted" ] || exit 1
  [ "$(stat -c %u "$trusted")" = 0 ] || exit 1
  [ -z "$(find "$trusted" -maxdepth 0 -perm /222 -print)" ] || exit 1
done
restore_sha="$(cat "$restore_stage/helper.sha256")"
[ "$(sha256sum "$repo_dir/pi_manual_ingest_restore.py" | cut -d ' ' -f1)" = "$restore_sha" ] || exit 1
sudo sh "$restore_stage/install-manual-ingest-restore.sh" "$restore_stage" "$restore_sha"
sudo sh "$repo_dir/deploy/pi/install-shared-network-watchdog.sh" "$repo_dir" "$data_dir" "$run_user" "$run_group"

sudo install -m 0644 "$tmp_dir/ar-local-dashboard.service" /etc/systemd/system/ar-local-dashboard.service
sudo install -m 0644 "$tmp_dir/ar-local-daily.service" /etc/systemd/system/ar-local-daily.service
sudo install -m 0644 "$tmp_dir/ar-local-daily-watchdog.service" /etc/systemd/system/ar-local-daily-watchdog.service
sudo install -m 0644 "$tmp_dir/ar-local-ingest-alert.service" /etc/systemd/system/ar-local-ingest-alert.service
sudo install -m 0644 "$tmp_dir/ar-local-runtime-health.service" /etc/systemd/system/ar-local-runtime-health.service
sudo install -m 0644 "$tmp_dir/ar-local-capacity-monitor.service" /etc/systemd/system/ar-local-capacity-monitor.service
sudo install -m 0644 "$tmp_dir/ar-local-boot-recovery.service" /etc/systemd/system/ar-local-boot-recovery.service
sudo install -m 0644 "$tmp_dir/ar-local-ingest-now.service" /etc/systemd/system/ar-local-ingest-now.service
sudo install -m 0755 "$repo_dir/deploy/pi/cdr-ingest" /usr/local/bin/cdr-ingest
sudo install -m 0644 "$repo_dir/deploy/pi/ar-local-daily.timer" /etc/systemd/system/ar-local-daily.timer
sudo install -m 0644 "$repo_dir/deploy/pi/ar-local-daily-watchdog.timer" /etc/systemd/system/ar-local-daily-watchdog.timer
sudo install -m 0644 "$repo_dir/deploy/pi/ar-local-runtime-health.timer" /etc/systemd/system/ar-local-runtime-health.timer
sudo install -m 0644 "$repo_dir/deploy/pi/ar-local-capacity-monitor.timer" /etc/systemd/system/ar-local-capacity-monitor.timer
chmod +x "$repo_dir/deploy/pi/ar-local-deploy-watchdog.sh"
chmod +x "$repo_dir/deploy/pi/ar-local-boot-recovery.sh" "$repo_dir/deploy/pi/install-power-resilience.sh"
render_unit "$repo_dir/deploy/pi/ar-local-deploy-watchdog.service" "$tmp_dir/ar-local-deploy-watchdog.service"
sudo install -m 0644 "$tmp_dir/ar-local-deploy-watchdog.service" /etc/systemd/system/ar-local-deploy-watchdog.service
sudo install -m 0644 "$repo_dir/deploy/pi/ar-local-deploy-watchdog.timer" /etc/systemd/system/ar-local-deploy-watchdog.timer
# Install observation entry points; verify effective commands after all drop-ins.
render_unit "$repo_dir/deploy/pi/ar-local-queue-task-daily-repair.service" "$tmp_dir/ar-local-queue-task-daily-repair.service"
sudo install -m 0644 "$tmp_dir/ar-local-queue-task-daily-repair.service" /etc/systemd/system/ar-local-queue-task-daily-repair.service
for pair in "ar-local-daily-watchdog:ar-local-daily-watchdog-observe.conf" "ar-local-boot-recovery:ar-local-boot-observe.conf"; do
  unit="${pair%%:*}"
  source="${pair#*:}"
  render_unit "$repo_dir/deploy/pi/$source" "$tmp_dir/$source"
  sudo install -d -m 0755 "/etc/systemd/system/$unit.service.d"
  sudo install -m 0644 "$tmp_dir/$source" "/etc/systemd/system/$unit.service.d/zz-daily-observe-20261012.conf"
done
# The repair unit is manual-only: never enable it or create a timer.
sudo /usr/bin/python3 -B "$repo_dir/pi_observer_unit_verify.py" --idle-only
sudo systemctl daemon-reload
sudo /usr/bin/python3 -B "$repo_dir/pi_observer_unit_verify.py" "$repo_dir" --user "$run_user"
sudo systemctl enable ar-local-dashboard.service
sudo systemctl enable ar-local-boot-recovery.service
sudo systemctl enable --now ar-local-daily.timer
sudo systemctl enable --now ar-local-daily-watchdog.timer
sudo systemctl enable --now ar-local-deploy-watchdog.timer
sudo systemctl enable --now ar-local-runtime-health.timer
sudo systemctl enable --now ar-local-capacity-monitor.timer

# Power-loss hardening: fsck auto-repair, a dormant BCM watchdog device,
# tailscaled auto-start, and bounded persistent journald. Boot firmware edits
# apply on the next reboot; systemd's runtime watchdog stays deliberately off.
sudo env AR_LOCAL_USER="$run_user" AR_LOCAL_GROUP="$run_group" sh "$repo_dir/deploy/pi/install-power-resilience.sh" "$repo_dir" "$data_dir" || echo "WARN: power-resilience hardening reported an error; review output above."
if [ -f "$repo_dir/deploy/pi/install-ingest-notify.sh" ]; then
  sh "$repo_dir/deploy/pi/install-ingest-notify.sh" "$repo_dir" "$run_group"
fi
if [ -f /etc/avahi/avahi-daemon.conf ]; then
  if sudo grep -q '^host-name=' /etc/avahi/avahi-daemon.conf; then
    sudo sed -i 's/^host-name=.*/host-name=ar/' /etc/avahi/avahi-daemon.conf
  else
    sudo sed -i '/^\[server\]/a host-name=ar' /etc/avahi/avahi-daemon.conf
  fi
  sudo systemctl enable --now avahi-daemon.service
  sudo systemctl restart avahi-daemon.service
fi

echo "Installed AR-local Pi services for $run_user using portable root $portable_root."
echo "Repo: $repo_dir"
echo "Site assets: $site_root"
echo "Data root: $data_dir"
echo "LAN dashboard (no port in URL): http://<pi-ip>/ or http://ar.local/ when mDNS is available."
echo "Direct backend (optional): http://<pi-ip>:8808/"
echo "Run a real ingest before starting ar-local-dashboard.service."
sudo bash "$repo_dir/deploy/pi/install-pi-dashboard-proxy.sh" "$repo_dir"
