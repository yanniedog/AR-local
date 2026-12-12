"""Regression against the public manifest and index seen on 12 December 2026."""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from ar_local_ingest_schedule import expected_run_date_for_due, latest_daily_due_utc
from scripts.pi_population_waiver_publish import calendar_day, due_date, main, rolling_behind, scan_window

EVIDENCE = Path(__file__).parent / "evidence" / "publication-check-2026-12-12.json"


def test_recover_due_day_with_no_pending_marker_before_history():
    # Recorded from check_publication using the AR-app delivery origin, latest
    # manifest (generated 2026-12-10T14:54:21Z) and dates-index.json.
    result = json.loads(EVIDENCE.read_bytes())
    due = due_date(datetime.fromisoformat("2026-12-12T09:55:20.053275+00:00"))
    assert due.isoformat() == result["missing_dates"][-1] == "2026-12-12"
    assert rolling_behind(due.isoformat(), result)
    assert not rolling_behind(result["manifest_run_date"], result)
    assert scan_window("2026-10-29", due, "current") == (due, due)
    assert scan_window("2026-10-29", due, "history") == (date(2026, 10, 29), date(2026, 12, 11))
    assert scan_window("2026-10-29", due, None)[1] == due


def test_future_or_missing_evidence_cannot_trigger_rolling_repair():
    result = json.loads(EVIDENCE.read_bytes())
    with pytest.raises(ValueError):
        rolling_behind("2026-12-10", result)
    del result["dates_index_latest_date"]
    with pytest.raises(ValueError):
        rolling_behind("2026-12-12", result)


def test_same_deadline_as_ingest_watchdog_through_hobart_clock_changes():
    # Cover both sides of the grace period and both changes of UTC offset.
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for offset in range(365):
        due = latest_daily_due_utc(start + timedelta(days=offset))
        deadline = due + timedelta(minutes=90)
        day = date.fromisoformat(expected_run_date_for_due(due))
        assert due_date(deadline - timedelta(seconds=1)) == day - timedelta(days=1)
        assert due_date(deadline) == day

def test_impossible_pending_day_is_ignored_and_cli_refuses_it(tmp_path):
    assert calendar_day("2026-02-31") is None
    assert calendar_day({}) is None
    assert calendar_day("2026-12-12") == date(2026, 12, 12)
    for flag in ("--date", "--pending-since"):
        with pytest.raises(SystemExit) as rejected:
            main(["--repo", str(tmp_path), "--report", flag, "2026-02-31"])
        assert rejected.value.code == 2
