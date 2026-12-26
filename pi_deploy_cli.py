"""Verify or apply Raspberry Pi deploy for AR-local (sync + smoke /api/latest).

Non-interactive CLI for agents, orchestrator post-merge, and scheduled CI.

Exit codes:
  0  verify/deploy OK
  1  drift, dirty tree, service down, or HTTP smoke failed
  2  invalid flags or missing configuration
  3  SSH unreachable or remote command failed
  75 ingest/deploy lock is active; retry without changing the checkout

Environment (optional):
  AR_PI_SSH_HOST       SSH target (default: ar-local-pi5)
  AR_PI_BASE_URL       Dashboard smoke URL (default: http://ar-local-pi5/ via nginx :80)
  AR_PI_AR_LOCAL_REPO  Pi checkout (default: /srv/ar-local/AR-local)
  AR_PI_SITE_REPO      Pi shell checkout (default: /srv/ar-local/australianrates)
  AR_PI_GITHUB_REMOTE  Remote name on Pi (default: origin)
  AR_PI_EXPECTED_COMMIT Exact 40-character AR-local main commit approved by canary

Deploy mutations always acquire the shared Pi queue via ``pi-shared-task``
(``--project ar-local --resource ar-local``, plus ``--resource host`` for
shared nginx/package mutations) unless an inherited exclusive claim already
covers the required resources. Missing ``pi-shared-task`` or an insufficient
inherited claim fails closed.

Examples:
  python pi_deploy_verify.py --verify
  python pi_deploy_verify.py --verify --allow-unarmed-ingest-timers
  python pi_deploy_verify.py --deploy --expected-commit <40-char-sha>
  python pi_deploy_verify.py --deploy --expected-commit <40-char-sha> --dry-run
  python pi_deploy_verify.py --needs-pi --ref origin/main~1

Held-timer rollouts:
  ``--verify --allow-unarmed-ingest-timers`` skips the daily/watchdog/capacity
  timer arming check so soak/acceptance can proceed without enabling timers
  merely to satisfy verify. Forbidden with ``--deploy`` (activation still
  requires armed ingest timers). Day-archive timer state is out of scope for
  this check and remains a separately authorized slice.
"""

from __future__ import annotations

import argparse
import os
from typing import Sequence


PI_PATH_PREFIXES: tuple[str, ...] = (
    "app_payload",
    "dashboard/",
    "cdr_",
    "deploy/pi/",
    "pi_daily_sync.py",
    "pi_deploy_verify.py",
    "pi_deploy_cli.py",
    "pi_ci_",
    "pi_post_activation_check.py",
    "pi_deploy_http_smoke.py",
    "pi_deploy_ingest_timers.py",
    "pi_deploy_service_snapshot.py",
    "pi_deploy_checkout.py",
    "pi_deploy_documentation.py",
    "start_here.py",
    "ar_local_git.py",
    "ar_local_public_main.py",
    "ar_local_git_binding.py",
    "pi_observer_unit_contract.py",
    "pi_observer_unit_verify.py",
    "pi_runtime_health.py",
    "pi_capacity_monitor.py",
    "pi_cdr_quality_",
    "pi_live_financial_",
    "pi_daily_raw_restore",
    "pi_backup_foundation.py",
    "pi_drive_evidence_gate.py",
    "pi_ingest_terminal.py",
    "ar_local_backup_policy.py",
    "ar_local_backup_scope.py",
    "ar_local_boot_proof.py",
    "ar_local_checkout.py",
    "ar_local_deployment_chain.py",
    "ar_local_operation_lock.py",
    "ar_local_rollback_record.py",
    "ar_local_restore_verification.py",
    "ar_local_pi_service_heal.py",
    "ar_local_pi_runtime.py",
    "contracts/export-contract-v2.schema.json",
    "contracts/provider-participation/",
    "contracts/catalogue/",
    "contracts/pi-backup-boot-proof-v1.schema.json",
    "contracts/pi-deployment-acceptance-v1.schema.json",
    "contracts/pi-preservation-snapshot-v1.schema.json",
    "contracts/pi-restore-acceptance-v1.schema.json",
    "contracts/pi-rollback-acceptance-v1.schema.json",
    "verify_local",
    "cdr_dashboard_server.py",
    "package.json",
)


def paths_touch_pi_deploy(paths: Sequence[str]) -> bool:
    for raw in paths:
        p = raw.replace("\\", "/").lstrip("./")
        for prefix in PI_PATH_PREFIXES:
            if p.startswith(prefix) or p == prefix.rstrip("/"):
                return True
    return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify or apply Pi deploy (sync /srv/ar-local to origin/main, smoke dashboard).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print SSH actions without executing remote changes (deploy) or HTTP (verify).",
    )
    parser.add_argument(
        "--allow-empty-rates",
        action="store_true",
        help="Pass HTTP smoke when /api/latest has zero banks_counts.rates.",
    )
    parser.add_argument(
        "--allow-unarmed-ingest-timers",
        action="store_true",
        help=(
            "Verify-only: do not fail when daily/watchdog/capacity timers are "
            "unarmed. Does not enable timers. Forbidden with --deploy."
        ),
    )
    parser.add_argument(
        "--expected-commit",
        default=os.environ.get("AR_PI_EXPECTED_COMMIT", ""),
        help=(
            "Exact 40-character lowercase AR-local main commit approved by the "
            "canary gate; required for --deploy."
        ),
    )
    parser.add_argument('--restricted-ci', action='store_true',
                        help='Use only the dedicated account status/check/activate protocol.')
    parser.add_argument('--approved-plan', default=os.environ.get('AR_PI_APPROVED_PLAN', ''),
                        help='Root-approved immutable plan SHA-256; required for restricted activation.')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--verify",
        action="store_true",
        help="Check Pi SHAs vs origin/main, dashboard active, and GET /api/latest.",
    )
    mode.add_argument(
        "--deploy",
        action="store_true",
        help="Install the exact approved AR-local commit, restart runtime, then verify.",
    )
    mode.add_argument(
        "--needs-pi",
        action="store_true",
        help="Exit 0 if changed files since --ref touch Pi deploy paths (orchestrator gate).",
    )
    parser.add_argument(
        "--ref",
        default="origin/main~1",
        help="Git ref for --needs-pi diff base (default: origin/main~1).",
    )
    return parser
