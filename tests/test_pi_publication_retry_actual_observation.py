"""Replay exact real read-only laptop observer receipt, not a service-input claim."""
from datetime import datetime
from pathlib import Path
import json
import sys

import pytest

import pi_publication_retry as retry

EVIDENCE = Path(__file__).parent / 'evidence'
# Captured 2026-12-24 20:42:36Z, against deployed-equivalent source
# without the Pi service environment. Both public document reads produced
# TransportError, which can include decode/authentication/format failure.
OBSERVED = json.loads((EVIDENCE / 'retry-public-observation-2026-12-25.json').read_bytes())
CONTROLS = json.loads((EVIDENCE / 'retry-public-controls-2026-12-12.json').read_bytes())


def test_observed_transport_failures_classified_before_blank_dates():
    assert OBSERVED['manifest_run_date'] == OBSERVED['dates_index_latest_date'] == ''
    assert OBSERVED['manifest_error'] == OBSERVED['dates_index_error'] == 'TransportError'
    assert not OBSERVED['publication_current']
    with pytest.raises(retry.PublicationCheckBlocked, match='unverified publication') as blocked:
        retry.missing_day(OBSERVED, '2026-12-25')
    assert blocked.value.status == 'blocked_publication_unverified_manifest_and_index'
    # Observe the actual Python call boundary; abort before the queue reader
    # can execute if this captured negative observation reaches it.
    now = datetime.fromisoformat('2026-12-25T07:42:36+11:00')
    queue_calls = 0
    selection_calls = 0
    previous_profile = sys.getprofile()

    def profile(frame, event, arg):
        nonlocal queue_calls, selection_calls
        if event == 'call':
            if frame.f_code is retry.select_day.__code__:
                selection_calls += 1
            if frame.f_code is retry.pending_pointers.__code__:
                queue_calls += 1
                raise AssertionError('Unverified observation reached pending_pointers')

    try:
        sys.setprofile(profile)
        with pytest.raises(retry.PublicationCheckBlocked) as selected:
            retry.select_day(OBSERVED, '2026-12-25', now)
    finally:
        sys.setprofile(previous_profile)
    assert selection_calls == 1  # Confirm the real call was profiled.
    assert queue_calls == 0
    assert selected.value.status == blocked.value.status


def test_retained_verified_and_ciphertext_controls_preserve_gate():
    assert retry.missing_day(CONTROLS['2026-12-11'], '2026-12-11') is None
    assert retry.missing_day(CONTROLS['2026-12-12'], '2026-12-12') == '2026-12-12'
    with pytest.raises(retry.PublicationCheckBlocked) as receipt:
        retry.missing_day(CONTROLS['receipt'], '2026-12-12')
    assert receipt.value.status == 'blocked_publication_unverified_ciphertext_receipt'
    with pytest.raises(retry.PublicationCheckBlocked) as future:
        retry.missing_day(CONTROLS['2026-12-11'], '2026-12-10')
    assert future.value.status == 'blocked_publication_unverified_invalid_public_date'
