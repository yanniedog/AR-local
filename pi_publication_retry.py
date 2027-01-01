"""One publication-only retry inside the shared Pi queue.

Never acquire bank data, change a selection, waive a policy or publish an
unverified date. Use the same durable intent, lock and retry clock as daily sync.
"""
from datetime import date, datetime, timezone
from itertools import islice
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
                           mark_payload_publication_pending, payload_publication_pending_path,
                           read_payload_publication_pending)
from pi_daily_watchdog import run_payload_retry
from pi_deploy_queue_claim import _queue_job_for_unit
from pi_payload_continuity import retained_pointer
from pi_payload_daily_archive import ingest_clearance
from pi_payload_retry_policy import (CLEANUP_SECONDS, RETRY_BUDGET_SECONDS,
                                     publication_source_key, retry_admission)
from pi_publication_observe import CHECK_SECONDS, bounded_publication_check
from pi_shared_queue_store import Supervisor, validate_job

ROOT = Path(__file__).resolve().parent
UNIT = 'ar-local-payload-retry.service'
RUNTIME = 3000
RESERVE = RETRY_BUDGET_SECONDS + CHECK_SECONDS + 30
BACKUPS = ('ar-local-backup.service', 'ar-local-drive-backup.service', 'ar-local-day-archive.service')


def require_queue():
    if os.name != 'posix' or os.geteuid() == 0:
        raise RuntimeError('publication retry requires an unprivileged queue worker')
    parent = os.getppid()
    owner = Supervisor()
    job = _queue_job_for_unit(UNIT)
    validate_job(job)
    if (job['unit'] != UNIT or job['state'] != 'running' or job['project'] != 'ar-local'
            or job['cpu_slots'] != 2 or job['mode'] != 'exclusive' or job['resources'] != ['ar-local']
            or job['pid'] != parent or job['start_ticks'] != owner.ticks(parent)
            or job['boot_id'] != owner.boot_id() or job['cgroup'] != owner.cgroup(os.getpid())
            or job['cgroup'] != owner.cgroup(parent) or job['max_duration_seconds'] != RUNTIME
            or job['invocation_id'] != os.environ.get('INVOCATION_ID')):
        raise RuntimeError('exclusive publication queue ownership not verified')


def backups_idle(cgroup_root=Path('/sys/fs/cgroup')):
    """A missing legacy unit is normal. Unknown activity must block admission."""
    fields = 'Id,LoadState,ActiveState,MainPID,ControlPID,ControlGroup'
    result = subprocess.run(['systemctl', 'show', *BACKUPS, '--property=' + fields],
                            capture_output=True, text=True, timeout=5, check=True)
    found = set()
    for record in result.stdout.strip().split('\n\n'):
        lines = record.splitlines()
        row = dict(line.split('=', 1) for line in lines)
        unit = row.get('Id')
        if (len(lines) != len(row) or unit not in BACKUPS or unit in found
                or row.get('LoadState') not in {'loaded', 'not-found'}
                or row.get('ActiveState') not in {'inactive', 'failed'}
                or row.get('MainPID') != '0' or row.get('ControlPID') != '0'):
            return False
        found.add(unit)
        group = '/system.slice/' + unit
        if row.get('ControlGroup') not in ('', group):
            return False
        root = cgroup_root / group.lstrip('/')
        if root.exists():
            members = list(islice(root.rglob('cgroup.procs'), 257))
            if not members or len(members) > 256 or any(p.read_text().strip() for p in members):
                return False
    return found == set(BACKUPS)


def production_busy(*, include_lock=True):
    now = datetime.now(timezone.utc)
    return bool(recovery_block_reason(ROOT, include_ingest_lock=include_lock)
                or ingest_clearance(ROOT, now, include_lock=include_lock)
                or not backups_idle())


def available(now, seconds):
    local = now.astimezone(DAILY_INGEST_TZ)
    return (maintenance_window_open(local)
            and (maintenance_closes_at(local) - local).total_seconds() >= seconds + CLEANUP_SECONDS)


class PublicationCheckBlocked(ValueError):
    """A fail-closed public observation classification, never a raw error."""

    REASONS = frozenset({
        'invalid_result', 'observer_unknown', 'ciphertext_receipt',
        'manifest_and_index', 'manifest', 'index', 'incomplete',
        'invalid_public_date', 'invalid_gap_date',
    })

    def __init__(self, reason):
        if reason not in self.REASONS:
            raise ValueError('invalid publication block classification')
        self.status = 'blocked_publication_unverified_' + reason
        super().__init__('unverified publication: ' + reason)


def verified_public_day(day, today, reason):
    if not isinstance(day, str) or not day:
        raise PublicationCheckBlocked(reason)
    try:
        canonical = date.fromisoformat(day).isoformat()
    except ValueError:
        raise PublicationCheckBlocked(reason) from None
    if canonical != day or day > today:
        raise PublicationCheckBlocked(reason)


def missing_day(check, today, *, slot=0):
    """Unknown, malformed or future controls never authorise a write."""
    if not isinstance(check, dict):
        raise PublicationCheckBlocked('invalid_result')
    # Classify the observer's evidence before parsing nullable/blank dates.
    # TransportError is not necessarily connectivity; the read/decode may fail.
    # Fixed status codes do not expose any provider error text.
    if check.get('status') == 'UNKNOWN':
        raise PublicationCheckBlocked('observer_unknown')
    if check.get('verification_scope') == 'public_ciphertext_receipt':
        raise PublicationCheckBlocked('ciphertext_receipt')
    if check.get('manifest_error') and check.get('dates_index_error'):
        raise PublicationCheckBlocked('manifest_and_index')
    if check.get('manifest_error'):
        raise PublicationCheckBlocked('manifest')
    if check.get('dates_index_error'):
        raise PublicationCheckBlocked('index')
    if type(check.get('publication_current')) is not bool or not isinstance(check.get('missing_dates'), list):
        raise PublicationCheckBlocked('incomplete')
    for key in ('manifest_run_date', 'dates_index_latest_date'):
        verified_public_day(check.get(key), today, 'invalid_public_date')
    gaps = check['missing_dates']
    for day in gaps:
        verified_public_day(day, today, 'invalid_gap_date')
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


def pending_pointers(today):
    pending = read_payload_publication_pending(ROOT)
    if not pending and not os.path.lexists(payload_publication_pending_path(ROOT)):
        return []
    queue = pending.get('queued_pointers', [])
    if 'selection_retry' in pending or not isinstance(queue, list):
        raise ValueError('ambiguous pending selection')
    pointers = [pending.get('pointer'), *queue]
    for item in pointers:
        day = item.get('observation_date') if isinstance(item, dict) else None
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day or day > today:
            raise ValueError('invalid pending publication day')
    if pending.get('run_date') != pointers[0]['observation_date']:
        raise ValueError('pending date differs from head')
    return pointers


def select_day(check, today, now):
    """An indexed date may still owe alias verification or v2 completion."""
    gap = missing_day(check, today, slot=int(now.timestamp() // 1800))
    pointers = pending_pointers(today)
    days = {p['observation_date'] for p in pointers if p['observation_date'] >= AUTHORISED_FROM}
    # Preserve latest-first ordering, but a cooling source must not starve
    # independently eligible work. Do not reserve before source validation.
    priorities = [today, gap, *sorted(days, reverse=True)]
    waiting = False
    for day in dict.fromkeys(priorities):
        if not day or (day != gap and day not in days):
            continue
        same_day = [p for p in pointers if p['observation_date'] == day]
        if not same_day:
            return day, None
        if len(same_day) != 1:
            raise ValueError('multiple pending generations require selection review')
        candidate = {'pointer': same_day[0]}
        admission = retry_admission(ROOT, candidate, now_utc=now)
        if admission['status'] == 'ready':
            return day, publication_source_key(candidate)
        if admission.get('reason') != 'publication_retry_cooldown':
            raise ValueError('publication retry state unavailable')
        waiting = True
    return None, 'cooldown' if waiting else 'current'


def prepare(day, today, expected_key=None):
    state = data_state_root(ROOT)
    with production_lock(state / 'daily-ingest.lock', 'payload-continuity'):
        if production_busy(include_lock=False):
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
        existing = [p for p in pending_pointers(today) if p['observation_date'] == day]
        if expected_key is not None:
            if (len(existing) != 1 or publication_source_key({'pointer': existing[0]}) != expected_key
                    or any(existing[0].get(k) != v for k, v in pointer.items())):
                raise ValueError('pending source changed or no longer selected')
            return expected_key
        if existing:
            raise ValueError('new pending selection during admission')
        mark_payload_publication_pending(ROOT, 'missing_public_date', pointer)
        return publication_source_key({'pointer': pointer})


def run():
    start = time.monotonic()
    require_queue()
    from pi_code_first_publication_hold import publication_held
    if publication_held():
        return 'code_first_publication_held'
    now = datetime.now(timezone.utc)
    today = now.astimezone(DAILY_INGEST_TZ).date().isoformat()
    if not available(now, RUNTIME) or not _app_payload_enabled():
        return 'outside_window_or_disabled'
    if production_busy():
        return 'ingest_or_backup_busy'
    day, selected = select_day(bounded_publication_check(today), today, now)
    if not day:
        return selected
    key = prepare(day, today, selected)
    require_queue()
    if (production_busy() or time.monotonic() - start > RUNTIME - RESERVE
            or not available(datetime.now(timezone.utc), RESERVE)):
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
    except PublicationCheckBlocked as error:
        status = error.status
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        status = 'blocked_' + type(error).__name__
    print(json.dumps({'publication_retry': status}, sort_keys=True))
    sys.exit(0 if status in ('current', 'cooldown', 'verified_repair') else 1)
