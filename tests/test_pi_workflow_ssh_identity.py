"""Published workflow account bindings and OpenSSH configuration, without contacting a Pi."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
ROLES = [
    ("deploy-on-main", "pi-production", "PI_SSH_PRIVATE_KEY", "ar-local-ci"),
    ("deploy-watchdog", "pi-watchdog", "PI_WATCHDOG_SSH_PRIVATE_KEY", "ar-local-watchdog"),
    ("quality-canary", "pi-quality", "PI_QUALITY_SSH_PRIVATE_KEY", "ar-local-quality"),
    ("coverage-report", "pi-coverage", "PI_COVERAGE_SSH_PRIVATE_KEY", "ar-local-coverage"),
    ("day-archive-backfill", "pi-day-archive", "PI_DAY_ARCHIVE_SSH_PRIVATE_KEY", "ar-local-day-archive"),
    ("payload-backfill", "pi-payload-backfill", "PI_PAYLOAD_BACKFILL_SSH_PRIVATE_KEY", "ar-local-payload-backfill"),
]


@pytest.mark.parametrize("workflow,environment,key,user", ROLES)
def test_workflow_uses_only_its_reviewed_identity(workflow, environment, key, user):
    text = (ROOT / ".github/workflows" / f"pi-{workflow}.yml").read_text()
    job = text.split("jobs:", 1)[1].split("    steps:", 1)[0]
    assert f"environment: {environment}\n" in job
    assert "github.ref == 'refs/heads/main'" in job
    assert "secrets.PI_SSH_USER" not in text and ":-pi}" not in text
    assert f"configure_pi_workflow_ssh.sh {user}\n" in text
    assert f"secrets.{key} }}" in text
    assert "vars.PI_SSH_CLIENT_FINGERPRINT" in text
    if environment != "pi-production":
        assert "secrets.PI_SSH_PRIVATE_KEY" not in text
        assert "secrets.PI_VERIFIED_SSH_KNOWN_HOSTS" in text
        assert "secrets.PI_VERIFIED_SSH_HOST" in text


def test_effective_ssh_config_and_rejected_identities(tmp_path):
    bash = shutil.which("bash")
    if os.name == "nt":
        git = shutil.which("git")
        bash = Path(git).resolve().parents[1] / "bin/bash.exe" if git else None
    if not bash or not Path(bash).exists():
        pytest.skip("Bash unavailable")
    script = r"""
set -eu
repo_script=$PWD/scripts/configure_pi_workflow_ssh.sh
cd "$TEST_DIR"
export RUNNER_TEMP="$PWD" GITHUB_PATH="$PWD/jobpath" RUNNER_ENVIRONMENT=self-hosted
export PI_SSH_HOST=pi.invalid
ssh-keygen -q -t ed25519 -N '' -f client
ssh-keygen -q -t ed25519 -N '' -f host
export PI_SSH_PRIVATE_KEY="$(cat client)"
export PI_SSH_KNOWN_HOSTS="$PI_SSH_HOST $(cut -d' ' -f1,2 host.pub)"
export PI_SSH_CLIENT_FINGERPRINT="$(ssh-keygen -E sha256 -lf client.pub | awk '{print $2}')"
bash "$repo_script" ar-local-ci
ssh_bin="$(cat "$GITHUB_PATH")/ssh"
"$ssh_bin" -G ar-local-pi5 > config
for setting in 'user ar-local-ci' 'hostname pi.invalid' 'identitiesonly yes' 'identityagent none' \
    'preferredauthentications publickey' 'stricthostkeychecking true' 'hostkeyalgorithms ssh-ed25519' \
    'clearallforwardings yes' 'globalknownhostsfile /dev/null'; do
    grep -Fxqi "$setting" config
done
test "$(grep -c '^identityfile ' config)" = 1
known_hosts_file=$(awk 'BEGIN{IGNORECASE=1} /^userknownhostsfile /{print $2; exit}' config)
test -n "$known_hosts_file"
test "$known_hosts_file" != /dev/null
grep -Fx "$PI_SSH_KNOWN_HOSTS" "$known_hosts_file"
test "$(wc -l < "$GITHUB_PATH")" = 1
if bash "$repo_script" pi; then exit 1; fi
if PI_SSH_CLIENT_FINGERPRINT=incorrect bash "$repo_script" ar-local-ci; then exit 1; fi
if PI_SSH_PRIVATE_KEY= bash "$repo_script" ar-local-ci; then exit 1; fi
if PI_SSH_KNOWN_HOSTS="other.invalid $(cut -d' ' -f1,2 host.pub)" bash "$repo_script" ar-local-ci; then exit 1; fi
test "$(wc -l < "$GITHUB_PATH")" = 1
mkdir tools
cat > tools/tailscale <<'STUB'
#!/bin/sh
if [ "$#" -ne 2 ] || [ "$1" != status ] || [ "$2" != --json ]; then
  echo "unexpected tailscale args: $*" >&2
  exit 1
fi
cat <<'EOF'
{"Self":{"DNSName":"runner.example.ts.net.","HostName":"runner","TailscaleIPs":["100.64.0.1"]},
 "Peer":{"node":{"DNSName":"pi.invalid.example.ts.net.","HostName":"pi5","TailscaleIPs":["100.64.0.12","fd7a:115c::12"]}}}
EOF
STUB
chmod +x tools/tailscale
PATH="$PWD/tools:$PATH" RUNNER_ENVIRONMENT=github-hosted bash "$repo_script" ar-local-coverage
"$(tail -1 "$GITHUB_PATH")/ssh" -G ar-local-pi5 > hosted
grep -Fxi 'hostname 100.64.0.12' hosted
grep -Fxi 'hostkeyalias pi.invalid' hosted
grep -Fxi 'user ar-local-coverage' hosted
hosted_known=$(awk 'BEGIN{IGNORECASE=1} /^userknownhostsfile /{print $2; exit}' hosted)
test -n "$hosted_known"
grep -Fx "$PI_SSH_KNOWN_HOSTS" "$hosted_known"
if PI_SSH_HOST=other.invalid \
    PI_SSH_KNOWN_HOSTS="other.invalid $(cut -d' ' -f1,2 host.pub)" \
    PATH="$PWD/tools:$PATH" RUNNER_ENVIRONMENT=github-hosted \
    bash "$repo_script" ar-local-coverage; then exit 1; fi
"""
    subprocess.run([str(bash), "-c", script], cwd=ROOT, check=True,
                   env={**os.environ, "TEST_DIR": tmp_path.as_posix()})
