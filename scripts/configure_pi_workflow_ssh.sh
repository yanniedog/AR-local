#!/usr/bin/env bash
# Configure only subsequent SSH calls in this Actions job.
set -euo pipefail
umask 077

case "${1:-}" in
  ar-local-ci|ar-local-watchdog|ar-local-coverage|ar-local-quality|ar-local-day-archive|ar-local-payload-backfill) ;;
  *) echo "Unrecognized Pi automation account" >&2; exit 1 ;;
esac
account=$1
: "${PI_SSH_PRIVATE_KEY:?missing dedicated environment key}" "${PI_SSH_CLIENT_FINGERPRINT:?missing approved client fingerprint}"
: "${PI_SSH_HOST:?missing verified SSH host}" "${PI_SSH_KNOWN_HOSTS:?missing verified host key}"

client_key=$PI_SSH_PRIVATE_KEY
unset PI_SSH_PRIVATE_KEY

# Neither the alias nor the pinned record may add directives to OpenSSH's config.
[[ "$PI_SSH_HOST" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]]
pin=$PI_SSH_KNOWN_HOSTS
while [[ "$pin" == *$'\n' ]]; do pin=${pin%$'\n'}; done
[[ "$pin" != *$'\n'* && "$pin" != *$'\r'* ]]
read -r pin_host pin_type pin_blob extra <<< "$pin"
[[ "$pin_host" == "$PI_SSH_HOST" && "$pin_type" == ssh-ed25519 && -z "$extra" && -n "$pin_blob" ]]

peer=$PI_SSH_HOST
case "${RUNNER_ENVIRONMENT:?missing runner environment}" in
  github-hosted)
    # `tailscale ip` only reports this runner; resolve the Pi from the network map.
    peer=$(tailscale status --json | python3 -c '
import ipaddress, json, sys
want = sys.argv[1].lower().rstrip(".")
data = json.load(sys.stdin)
peers = list((data.get("Peer") or {}).values())
self = data.get("Self")
if self:
    peers = [self, *peers]
for node in peers:
    dns = (node.get("DNSName") or "").lower().rstrip(".")
    names = {
        (node.get("HostName") or "").lower(),
        dns,
        dns.split(".", 1)[0] if dns else "",
    }
    matched = want in names or any(
        name == want or name.startswith(want + ".") for name in names if name
    ) or dns == want or dns.startswith(want + ".")
    if not matched:
        continue
    for candidate in node.get("TailscaleIPs") or []:
        try:
            if isinstance(ipaddress.ip_address(candidate), ipaddress.IPv4Address):
                print(candidate)
                raise SystemExit(0)
        except ValueError:
            pass
raise SystemExit(f"no IPv4 Tailscale address for peer {want!r}")
' "$PI_SSH_HOST")
    python3 -c 'import ipaddress, sys; ipaddress.IPv4Address(sys.argv[1])' "$peer"
    ;;
  self-hosted) ;;
  *) echo "Unrecognized runner environment" >&2; exit 1 ;;
esac

dir=$(mktemp -d "${RUNNER_TEMP:?}/pi-ssh.XXXXXXXX")
printf '%s\n' "$client_key" > "$dir/key"
unset client_key
# Erase an unusable key if validation fails before exposing the wrapper.
trap 'rm -f "$dir/key"' EXIT
actual=$(ssh-keygen -y -P '' -f "$dir/key" | ssh-keygen -E sha256 -lf - | awk '{print $2}')
if [[ "$actual" != "$PI_SSH_CLIENT_FINGERPRINT" ]]; then
  echo "Pi client key differs from the approved environment fingerprint" >&2
  exit 1
fi
printf '%s %s %s\n' "$pin_host" "$pin_type" "$pin_blob" > "$dir/known_hosts"
ssh-keygen -lf "$dir/known_hosts" >/dev/null

cat > "$dir/config" <<EOF
Host ar-local-pi5
    HostName $peer
    HostKeyAlias $PI_SSH_HOST
    User $account
    IdentityFile "$dir/key"
    IdentityAgent none
    IdentitiesOnly yes
    PreferredAuthentications publickey
    BatchMode yes
    StrictHostKeyChecking yes
    HostKeyAlgorithms ssh-ed25519
    UserKnownHostsFile "$dir/known_hosts"
    GlobalKnownHostsFile /dev/null
    UpdateHostKeys no
    ForwardAgent no
    ClearAllForwardings yes
    ConnectTimeout 60
    ServerAliveInterval 30
EOF
mkdir "$dir/bin"
cat > "$dir/bin/ssh" <<'WRAPPER'
#!/usr/bin/env bash
exec /usr/bin/ssh -F "$(dirname "$0")/../config" "$@"
WRAPPER
chmod 700 "$dir/bin/ssh"
printf '%s\n' "$dir/bin" >> "${GITHUB_PATH:?}"
trap - EXIT
