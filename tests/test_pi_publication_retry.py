"""Use actual public controls and the 12 December receipt. No live Pi required."""
from datetime import datetime
import json
from pathlib import Path
import shlex
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import pi_publication_retry as retry
from pi_payload_archive_units import main as render_units
from pi_shared_queue_store import UNIT

# check_publication against the published 11 December manifest and index
# for their own day and the next due day, plus the public ciphertext check.
CHECKS = json.loads((Path(__file__).parent / 'evidence/retry-public-controls-2026-12-12.json').read_bytes())


def test_capture_date_has_priority_and_pre_authorisation_gaps_are_left_alone():
    assert retry.missing_day(CHECKS['2026-12-12'], '2026-12-12') == '2026-12-12'
    assert retry.missing_day(CHECKS['2026-12-11'], '2026-12-11') is None


def test_operational_receipt_alone_cannot_trigger_publication():
    with pytest.raises(ValueError, match='unverified'):
        retry.missing_day(CHECKS['receipt'], '2026-12-12')


def test_unknown_future_or_incomplete_controls_never_authorise_retry():
    with pytest.raises(ValueError):
        retry.missing_day(CHECKS['2026-12-11'], '2026-12-10')
    for key in ('missing_dates', 'publication_current', 'manifest_run_date', 'dates_index_latest_date'):
        partial = CHECKS['2026-12-12'].copy()
        del partial[key]
        with pytest.raises(ValueError):
            retry.missing_day(partial, '2026-12-12')


def test_retry_requires_production_queue_and_fits_before_quiet_period():
    with pytest.raises((ValueError, RuntimeError, OSError)):
        retry.require_queue()
    observed = datetime.fromisoformat(CHECKS['receipt']['now_utc'])
    assert retry.available(observed, retry.RUNTIME)
    assert not retry.available(datetime.fromisoformat(CHECKS['receipt']['due_utc']), retry.RUNTIME)
    assert not retry.available(observed.replace(hour=12, minute=55), retry.RUNTIME)


def test_rendering_is_review_only_and_separate_from_ingest_and_archive(tmp_path):
    root = Path(__file__).resolve().parents[1]
    assert render_units(['--publication-retry', '--output', str(tmp_path),
                         '--repo', '/srv/ar-local/AR-local', '--portable', '/srv/ar-local',
                         '--data', '/srv/ar-local/data', '--home', '/home/pi',
                         '--user', 'pi', '--group', 'pi']) == 0
    assert UNIT.fullmatch(retry.UNIT)
    service = (tmp_path / retry.UNIT).read_text()
    timer_path = root / 'deploy/pi/ar-local-payload-retry.timer'
    assert (tmp_path / timer_path.name).read_bytes() == timer_path.read_text().encode()
    assert '23:50:00' not in timer_path.read_text()
    assert len(list(tmp_path.iterdir())) == 2
    assert 'KillMode=control-group' in service and 'Restart=no' in service
    assert '--resource ar-local --mode exclusive --cpu-slots 2' in service
    assert f'--max-runtime {retry.RUNTIME} ' in service
    assert f'RuntimeMaxSec={retry.RUNTIME}s' in service
    starts = [line.removeprefix('ExecStart=') for line in service.splitlines() if line.startswith('ExecStart=')]
    assert len(starts) == 1
    assert shlex.split(starts[0]) == [
        '/usr/bin/python3', '-B', '/usr/local/lib/shared-pi-queue/pi_shared_queue.py', 'run',
        '--project', 'ar-local', '--resource', 'ar-local', '--mode', 'exclusive',
        '--cpu-slots', '2', '--wait-timeout', '1', '--max-runtime', str(retry.RUNTIME),
        '--', '/usr/bin/python3', '-B', '/srv/ar-local/AR-local/pi_publication_retry.py',
    ]
    assert 'pi_daily_sync.py' not in service


def test_archive_rendering_still_works_without_publication_flag(tmp_path):
    assert render_units(['--since', '2026-10-29', '--output', str(tmp_path),
                         '--repo', '/srv/ar-local/AR-local', '--portable', '/srv/ar-local',
                         '--data', '/srv/ar-local/data', '--home', '/home/pi',
                         '--user', 'pi', '--group', 'pi']) == 0
    assert {p.name for p in tmp_path.iterdir()} == {
        'ar-local-payload-daily-archive.service', 'ar-local-payload-daily-archive.timer'}


def test_root_is_refused_before_queue_lookup(monkeypatch):
    monkeypatch.setattr(retry, 'os', SimpleNamespace(name='posix', geteuid=lambda: 0))
    monkeypatch.setattr(retry, '_queue_job_for_unit', lambda _: pytest.fail('root reached queue'))
    with pytest.raises(RuntimeError, match='unprivileged'):
        retry.require_queue()


@pytest.mark.parametrize('field,altered', [
    ('pid', 9), ('start_ticks', 901), ('invocation_id', 'b' * 32),
    ('mode', 'shared'), ('max_duration_seconds', 2100), ('state', 'waiting'),
])
def test_queue_claim_must_still_belong_to_same_service(monkeypatch, field, altered):
    group = '/system.slice/' + retry.UNIT
    boot = '12345678-1234-1234-1234-123456789012'
    job = dict(id='pub', project='ar-local', resources=['ar-local'], mode='exclusive',
               cpu_slots=2, max_duration_seconds=retry.RUNTIME, sequence=1, queued_monotonic=1,
               state='running', pid=8, start_ticks=900, boot_id=boot, unit=retry.UNIT,
               invocation_id='a' * 32, cgroup=group)
    owner = SimpleNamespace(boot_id=lambda: boot, ticks=lambda _: 900, cgroup=lambda _: group)
    monkeypatch.setattr(retry, 'os', SimpleNamespace(
        name='posix', geteuid=lambda: 1000, getppid=lambda: 8, getpid=lambda: 10,
        environ={'INVOCATION_ID': 'a' * 32}))
    monkeypatch.setattr(retry, 'Supervisor', lambda: owner)
    monkeypatch.setattr(retry, '_queue_job_for_unit', lambda _: job)
    retry.require_queue()
    job[field] = altered
    with pytest.raises(RuntimeError, match='ownership'):
        retry.require_queue()


@pytest.mark.parametrize('busy,elapsed,outcome', [
    (True, 10, 'deferred_after_selection'),
    (False, retry.RUNTIME - retry.RESERVE + 1, 'deferred_after_selection'),
    (False, 10, 'verified_repair'),
])
def test_recheck_admission_before_spending_reservation(monkeypatch, busy, elapsed, outcome):
    today = '2026-12-11'
    now = datetime.fromisoformat(today + 'T10:00:00+11:00')
    monkeypatch.setattr(retry, 'datetime', SimpleNamespace(now=lambda tz: now.astimezone(tz)))
    monkeypatch.setattr(retry, 'time', SimpleNamespace(monotonic=Mock(side_effect=[0, elapsed])))
    monkeypatch.setattr(retry, 'require_queue', Mock())
    monkeypatch.setattr(retry, '_app_payload_enabled', lambda: True)
    monkeypatch.setattr(retry, 'production_busy', Mock(side_effect=[False, busy]))
    monkeypatch.setattr(retry, 'bounded_publication_check', lambda day: CHECKS[day])
    monkeypatch.setattr(retry, 'select_day', lambda *_: (today, 'key'))
    monkeypatch.setattr(retry, 'prepare', lambda *_: 'key')
    monkeypatch.setattr(retry, 'run_payload_retry', Mock(return_value={'status': 'published'}))
    assert retry.run() == outcome
    assert retry.require_queue.call_count == 2
    if outcome == 'verified_repair':
        retry.run_payload_retry.assert_called_once_with(False, source_key='key')
    else:
        retry.run_payload_retry.assert_not_called()


def backup_rows():
    return [{'Id': unit, 'LoadState': 'loaded' if i else 'not-found', 'ActiveState': 'inactive',
             'MainPID': '0', 'ControlPID': '0', 'ControlGroup': ''}
            for i, unit in enumerate(retry.BACKUPS)]


def show_units(monkeypatch, rows):
    output = '\n\n'.join('\n'.join(f'{k}={v}' for k, v in row.items()) for row in rows)
    def show(cmd, **kwargs):
        assert tuple(cmd[2:-1]) == retry.BACKUPS and kwargs['check'] and kwargs['timeout'] == 5
        return SimpleNamespace(stdout=output)
    monkeypatch.setattr(retry.subprocess, 'run', show)


@pytest.mark.parametrize('i', range(3))
@pytest.mark.parametrize('field,value', [('ActiveState', 'activating'), ('ControlPID', '1'),
                                         ('MainPID', '1'), ('LoadState', 'error')])
def test_backup_activity_refuses_selection(monkeypatch, tmp_path, i, field, value):
    rows = backup_rows()
    rows[i][field] = value
    show_units(monkeypatch, rows)
    assert not retry.backups_idle(tmp_path)


def test_all_backup_units_and_empty_cgroups_required(monkeypatch, tmp_path):
    rows = backup_rows()
    show_units(monkeypatch, rows[:-1])
    assert not retry.backups_idle(tmp_path)
    show_units(monkeypatch, rows)
    assert retry.backups_idle(tmp_path)
    group = tmp_path / 'system.slice' / retry.BACKUPS[1] / 'child'
    group.mkdir(parents=True)
    (group / 'cgroup.procs').write_text('123\n')
    assert not retry.backups_idle(tmp_path)


def test_timer_covers_all_steps_and_cleanup():
    assert retry.RUNTIME >= retry.RESERVE + retry.CHECK_SECONDS
    assert retry.available(datetime.fromisoformat('2026-12-15T23:20:00+11:00'), retry.RUNTIME)
    assert not retry.available(datetime.fromisoformat('2026-12-15T23:50:00+11:00'), retry.RUNTIME)
    assert not retry.available(datetime.fromisoformat('2026-12-16T01:00:00+11:00'), retry.RUNTIME)


def test_indexed_pending_alias_or_outlook_still_gets_a_turn(monkeypatch):
    today = '2026-12-12'
    prior = {'observation_date': '2026-12-11', 'generation_id': 'earlier'}
    current = {'observation_date': today, 'generation_id': 'current'}
    now = datetime.fromisoformat('2026-12-12T11:00:00+11:00')
    monkeypatch.setattr(retry, 'pending_pointers', lambda _: [prior, current])
    monkeypatch.setattr(retry, 'retry_admission', lambda *a, **k: {'status': 'ready'})
    day, key = retry.select_day(CHECKS[today], today, now)
    assert day == today and key == retry.publication_source_key({'pointer': current})
    monkeypatch.setattr(retry, 'retry_admission', lambda _, item, **kw:
                        {'status': 'deferred', 'reason': 'publication_retry_cooldown'}
                        if item['pointer'] == current else {'status': 'ready'})
    assert retry.select_day(CHECKS[today], today, now)[0] == '2026-12-11'
    monkeypatch.setattr(retry, 'pending_pointers', lambda _: [prior])
    assert retry.select_day(CHECKS['2026-12-11'], '2026-12-11', now)[0] == '2026-12-11'


def test_never_duplicate_or_replace_an_existing_enriched_source(monkeypatch, tmp_path):
    day = '2026-12-11'
    base = {'observation_date': day, 'generation_id': 'original'}
    pinned = {**base, 'optional_product_evidence_intent': {'source': 'retained'}}
    monkeypatch.setattr(retry, 'data_state_root', lambda _: tmp_path)
    monkeypatch.setattr(retry, 'production_busy', lambda **kw: False)
    monkeypatch.setattr(retry, 'retained_pointer', lambda *a: (base, 'allowed'))
    monkeypatch.setattr(retry, 'pending_pointers', lambda _: [pinned])
    monkeypatch.setattr(retry, 'mark_payload_publication_pending', Mock())
    key = retry.publication_source_key({'pointer': pinned})
    assert retry.prepare(day, '2026-12-12', key) == key
    with pytest.raises(ValueError, match='changed'):
        retry.prepare(day, '2026-12-12', 'a' * 64)
    retry.mark_payload_publication_pending.assert_not_called()
