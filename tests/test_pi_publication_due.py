"""Regression against the public manifest and index seen on 12 December 2026."""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

import publication_status as receipt
import scripts.pi_population_waiver_publish as runner
from ar_local_ingest_schedule import expected_run_date_for_due, latest_daily_due_utc
from scripts.pi_population_waiver_publish import calendar_day, due_date, main, rolling_behind, scan_window
from tests.test_publication_status import DAY, REPO, publication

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


@pytest.mark.parametrize("missing", ["core", "details"])
def test_older_uploaded_asset_cannot_satisfy_the_declared_name(missing):
    files = {key: {"name": key + "-selected", "bytes": 100} for key in ("core", "details")}
    assets = [{"name": entry["name"], "state": "uploaded", "size": 172} for entry in files.values()]
    assets.append({"name": "manifest.json", "state": "uploaded", "size": 1024})
    assert runner.uploaded_files(files, assets, 72)
    asset = next(a for a in assets if a["name"] == files[missing]["name"])
    asset["size"] = 171
    assert not runner.uploaded_files(files, assets, 72)
    asset.update(size=172, state="starter")
    assert not runner.uploaded_files(files, assets, 72)
    asset.update(name=missing + "-older", state="uploaded")
    assert not runner.uploaded_files(files, assets, 72)


@pytest.mark.parametrize("document", ["manifest", "index", "selected"])
def test_authenticated_control_check_requires_each_public_document(publication, monkeypatch, document):
    store, manifest = publication
    value = receipt.publish(store, manifest)
    monkeypatch.setattr("app_payload_common.DEFAULT_REPO", REPO)
    monkeypatch.setattr("app_payload_revisions_github.GitHubRevisionStore", lambda repo: store)
    monkeypatch.setattr(runner, "dated_release_complete", lambda day, **kw: day == DAY and kw["readback"])
    runner.verify_current(DAY, DAY)
    url = receipt.urls(store, value)[document]
    store.objects[url] = store.objects[url][:-1] + bytes([store.objects[url][-1] ^ 1])
    with pytest.raises(ValueError, match="differs from receipt"):
        runner.verify_current(DAY, DAY)
    assert store.writes == [receipt.NAME]


def test_due_without_pointer_still_requires_both_encrypted_asset_readbacks(monkeypatch):
    resolved = []
    monkeypatch.setattr(runner, "dated_release_complete",
                        lambda day, *, readback: resolved.append((day, readback)))
    assert runner.due_needs_recovery(DAY, {"manifest_run_date": DAY,
                                         "dates_index_latest_date": DAY, "missing_dates": []})
    assert resolved == [(DAY, True)]


def test_backfill_keeps_full_child_and_cleanup_inside_queue():
    workflow = Path(__file__).resolve().parents[1] / ".github/workflows/pi-payload-backfill.yml"
    text = workflow.read_text(encoding="utf-8")
    assert 'startswith("details-"+env.D+"-")' in text
    assert 'unit 3000 --publish' in text
    assert 'SECONDS + $1 + 90 > BUDGET' in text
    assert 'unit 180 --verify-current --pending-since "$FROM"' in text
    assert 'scripts/pi_ingest_manifest_check.py --public-receipt' in text
