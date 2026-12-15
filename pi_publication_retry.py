"""One publication-only retry inside the shared Pi queue.

Never acquire bank data, change a selection, waive a policy or publish an
unverified date. Use the same durable intent, lock and retry clock as daily sync.
"""
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from app_payload_retained_policy import AUTHORISED_FROM
from ar_local_ingest_schedule import DAILY_INGEST_TZ, maintenance_closes_at, maintenance_window_open
from ar_local_operation_lock import production_lock
from ar_local_pi_runtime import data_state_root
from pi_cdr_recovery import recovery_block_reason
from pi_daily_sync import (_app_payload_enabled, current_publication_pointer,
                           mark_payload_publication_pending, read_payload_publication_pending)
from pi_daily_watchdog import run_payload_retry
from pi_deploy_queue_claim import _queue_job_for_unit
from pi_payload_continuity import retained_pointer
from pi_payload_retry_policy import (CLEANUP_SECONDS, PAYLOAD_TIMEOUT_SECONDS,
                                     publication_source_key)
from pi_publication_observe import CHECK_SECONDS, bounded_publication_check
from pi_shared_queue_store import Supervisor, validate_job

ROOT = Path(__file__).resolve().parent
UNIT = 'ar-local-payload-retry.service'
RUNTIME = 2100
RESERVE = PAYLOAD_TIMEOUT_SECONDS + CLEANUP_SECONDS + CHECK_SECONDS + 30


def require_queue():
    parent = os.getppid()
    owner = Supervisor()
    job = _queue_job_for_unit(UNIT)
    validate_job(job)
    if (os.geteuid() == 0 or job['state'] != 'running' or job['project'] != 'ar-local'
            or job['cpu_slots'] != 2 or job['mode'] != 'exclusive' or job['resources'] != ['ar-local']
            or job['pid'] != parent or job['start_ticks'] != owner.ticks(parent)
            or job['boot_id'] != owner.boot_id() or job['cgroup'] != owner.cgroup(os.getpid())
            or job['cgroup'] != owner.cgroup(parent) or job['max_duration_seconds'] != RUNTIME
            or job['invocation_id'] != os.environ.get('INVOCATION_ID')):
        raise RuntimeError('exclusive publication queue ownership not verified')


def available(now, seconds):
    local = now.astimezone(DAILY_INGEST_TZ)
    return (maintenance_window_open(local)
            and (maintenance_closes_at(local) - local).total_seconds() >= seconds + CLEANUP_SECONDS)


def missing_day(check, today, *, slot=0):
    """Unknown, malformed or future controls never authorise a write."""
    for key in ('manifest_run_date', 'dates_index_latest_date'):
        day = check.get(key)
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day or day > today:
            raise ValueError('invalid or future public date')
    if (check.get('status') == 'UNKNOWN' or check.get('manifest_error') or check.get('dates_index_error')
            or type(check.get('publication_current')) is not bool or not isinstance(check.get('missing_dates'), list)):
        raise ValueError('unverified publication')
    gaps = check['missing_dates']
    if any(not isinstance(d, str) or date.fromisoformat(d).isoformat() != d or d > today for d in gaps):
        raise ValueError('invalid gap date')
    if min(check['manifest_run_date'], check['dates_index_latest_date']) < today:
        if check['publication_current']:
            raise ValueError('contradictory publication')
        return today
    if not check['publication_current']:
        raise ValueError('unverified current release')
    if today in gaps:
        raise ValueError('inconsistent current date')
    # Rotate through gaps so a permanently unavailable source cannot starve
    # all other historical dates. Today always has unconditional priority.
    eligible = sorted({day for day in gaps if day >= AUTHORISED_FROM}, reverse=True)
    return eligible[slot % len(eligible)] if eligible else None


def prepare(day, today):
    state = data_state_root(ROOT)
    with production_lock(state / 'daily-ingest.lock', 'payload-continuity'):
        if recovery_block_reason(ROOT, include_ingest_lock=False):
            raise RuntimeError('ingest or backup busy')
        pointer, _ = retained_pointer(ROOT, day)
        if not pointer or pointer.get('observation_date') != day:
            raise ValueError('no verified retained source')
        if day == today:
            current = current_publication_pointer(ROOT)
            if any(current.get(k) != pointer.get(k) for k in (
                    'generation_id', 'observation_date', 'observation_state', 'marker_path',
                    'ledger_event_digest', 'export_path')):
                raise ValueError('selected observation changed')
            pointer = current
        pending = read_payload_publication_pending(ROOT)
        if pending:
            queue = pending.get('queued_pointers', [])
            if ('selection_retry' in pending or not isinstance(queue, list)
                    or not all(isinstance(p, dict) and p for p in [pending.get('pointer'), *queue])):
                raise ValueError('ambiguous pending selection')
        # Keep the same pointer intact on cooldown, including optional evidence.
        if pointer not in [pending.get('pointer'), *pending.get('queued_pointers', [])]:
            mark_payload_publication_pending(ROOT, 'missing_public_date', pointer)
        return publication_source_key({'pointer': pointer})


def run():
    start = time.monotonic()
    require_queue()
    now = datetime.now(timezone.utc)
    today = now.astimezone(DAILY_INGEST_TZ).date().isoformat()
    if not available(now, RUNTIME) or not _app_payload_enabled():
        return 'outside_window_or_disabled'
    if recovery_block_reason(ROOT):
        return 'ingest_or_backup_busy'
    day = missing_day(bounded_publication_check(today), today, slot=int(now.timestamp() // 1800))
    if not day:
        return 'current'
    key = prepare(day, today)
    require_queue()
    if (time.monotonic() - start > RUNTIME - RESERVE
            or not available(datetime.now(timezone.utc), RESERVE) or recovery_block_reason(ROOT)):
        return 'deferred_after_selection'
    retry = run_payload_retry(False, source_key=key)
    if retry['status'] != 'published':
        return retry.get('reason') or retry['status']
    check = bounded_publication_check(today)
    outstanding = missing_day(check, today)
    if outstanding == today or day in check['missing_dates']:
        return 'unconfirmed'
    return 'verified_repair'


if __name__ == '__main__':
    try:
        status = run()
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        status = 'blocked_' + type(error).__name__
    print(json.dumps({'publication_retry': status}, sort_keys=True))
    sys.exit(0 if status in ('current', 'verified_repair') else 1)
