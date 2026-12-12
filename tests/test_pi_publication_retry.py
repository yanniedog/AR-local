"""Use actual public controls and the 12 December receipt. No live Pi required."""
from datetime import datetime
import json
from pathlib import Path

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
    assert (tmp_path / timer_path.name).read_bytes() == timer_path.read_bytes()
    assert len(list(tmp_path.iterdir())) == 2
    assert 'KillMode=control-group' in service and 'Restart=no' in service
    assert '--resource ar-local --mode exclusive --cpu-slots 2' in service
    assert f'--max-runtime {retry.RUNTIME} ' in service
    assert f'RuntimeMaxSec={retry.RUNTIME}s' in service
    assert service.rstrip().endswith('/pi_publication_retry.py')
    assert 'pi_daily_sync.py' not in service
