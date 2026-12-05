"""Hosted restricted protocol client. Never sends remote shell programs."""
from __future__ import annotations
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from pi_ci_snapshot import MANAGER_WATCHDOGS_OFF, check_snapshot

# Align with pi_deploy_verify EXIT_*; keep local to avoid import cycles.
EXIT_VERIFY_FAIL = 1
EXIT_SSH = 3
SSH_TRANSPORT_EXIT = 255


def _error_cmd(error: BaseException) -> list[str]:
    cmd = getattr(error, "cmd", None)
    if isinstance(cmd, (list, tuple)):
        return [str(part) for part in cmd]
    if isinstance(cmd, str) and cmd.strip():
        return cmd.split()
    return []


def _is_ssh_cmd(cmd: list[str]) -> bool:
    return bool(cmd) and Path(cmd[0]).name == "ssh"


def _remote_request(cmd: list[str]) -> str:
    return cmd[-1] if len(cmd) >= 2 and _is_ssh_cmd(cmd) else ""


def transport_failure(error: BaseException) -> bool:
    """True when restricted SSH failed before a protocol JSON response."""
    cmd = _error_cmd(error)
    if not _is_ssh_cmd(cmd):
        return False
    if isinstance(error, subprocess.TimeoutExpired):
        return True
    return (
        isinstance(error, subprocess.CalledProcessError)
        and getattr(error, "returncode", None) == SSH_TRANSPORT_EXIT
    )


def map_hosted_error(error: BaseException) -> int:
    """Classify hosted --restricted-ci failures; SSH 255/timeout -> EXIT_SSH."""
    print("Restricted Pi verification failed: " + str(error), file=sys.stderr)
    if not transport_failure(error):
        return EXIT_VERIFY_FAIL
    request = _remote_request(_error_cmd(error))
    if request.startswith("activate "):
        # Activate may have claimed the plan before the transport died.
        print(
            "Ambiguous restricted activation outcome (EXIT_SSH=3): "
            "do not retry the same plan. Inspect Pi status/receipts "
            "to learn whether production switched.",
            file=sys.stderr,
        )
        return EXIT_SSH
    # #1226 (manager watchdogs) does not install ar-local-ci; see CI_PI_ACCESS.md.
    print(
        "Restricted SSH transport failed (map to EXIT_SSH=3). "
        "Workflow User=ar-local-ci; commission via "
        "docs/CI_PI_ACCESS.md / deploy/pi/install-ci-access.sh "
        "before treating this as deploy drift.",
        file=sys.stderr,
    )
    return EXIT_SSH


def call(command, *, host, timeout=120):
    if not re.fullmatch(r'[A-Za-z0-9_.@:-]+', host) or host.startswith('-'):
        raise ValueError('invalid restricted SSH destination')
    if command != 'status' and not re.fullmatch(r'(?:check|activate) [0-9a-f]{64}', command):
        raise ValueError('unsupported restricted SSH request')
    response = subprocess.run(['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
        '-o', 'ConnectTimeout=30', '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
        host, command], capture_output=True, text=True, timeout=timeout, shell=False, check=True)
    if len(response.stdout.encode()) > 1024 * 1024:
        raise ValueError('restricted response exceeds transport bound')
    value = json.loads(response.stdout)
    if not isinstance(value, dict) or value.get('result') == 'BLOCKED':
        raise ValueError('restricted helper refused request')
    return value


def execute(args, *, host, expected_commit, canary_sha256='', canary_tag=''):
    if not re.fullmatch('[0-9a-f]{40}', expected_commit):
        raise ValueError('restricted verification requires an exact expected commit')
    if args.allow_empty_rates:
        raise ValueError('restricted verification requires real bank rates')
    if args.dry_run:
        print(json.dumps(dict(result='DRY_RUN', target_commit=expected_commit, mutated=False,
                              action='check-plan-and-activate' if args.deploy else 'read-only-status')))
        return 0
    if args.deploy:
        if (not re.fullmatch('[0-9a-f]{64}', args.approved_plan)
                or not re.fullmatch('[0-9a-f]{64}', canary_sha256)
                or not re.fullmatch('[A-Za-z0-9._-]+', canary_tag)):
            raise ValueError('root plan and protected canary identity are required')
        approved = call('check ' + args.approved_plan, host=host)
        required = {'result': 'APPROVED_PLAN', 'plan': args.approved_plan, 'target_commit': expected_commit,
                    'manager_watchdogs': MANAGER_WATCHDOGS_OFF,
                    'canary_manifest_sha256': canary_sha256, 'canary_release_tag': canary_tag, 'mutated': False}
        if approved != required:
            raise ValueError('root-approved intent differs from protected hosted canary')
        result = call('activate ' + args.approved_plan, host=host, timeout=3900)
        if result.get('result') != 'WORKER_COMPLETED' or result.get('plan') != args.approved_plan:
            raise ValueError('activation completion is unavailable; never retry an ambiguous plan')
    snapshot = check_snapshot(call('status', host=host), expected_commit)
    if args.deploy and (snapshot.get('last_plan') != args.approved_plan
                        or snapshot.get('acceptance') != 'POST_SWITCH_D027_VERIFIED'):
        raise ValueError('post-switch accepted release receipt differs')
    return 0


def run_hosted(args, *, host, expected_commit, canary_sha256='', canary_tag='', smoke=None):
    """Execute restricted protocol then optional HTTP smoke; map transport errors."""
    try:
        result = execute(
            args,
            host=host,
            expected_commit=expected_commit,
            canary_sha256=canary_sha256,
            canary_tag=canary_tag,
        )
        if result or args.dry_run or smoke is None:
            return result
        return smoke()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        return map_hosted_error(error)
