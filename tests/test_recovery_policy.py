"""Replay the public fields of the restored 16 December banks/failures.jsonl."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from cdr_recovery_policy import failure_class, probe_outcome
from cdr_recovery_queue import request_key
from pi_cdr_recovery import _due_requests, _finish, _history, _reserve, _schedule_health

FIXTURE = Path(__file__).parent / "fixtures/recovery/failures-2026-12-16.json"
NOW = datetime(2026, 12, 16, 3, tzinfo=timezone.utc)
DAY = NOW.date().isoformat()
GENERATION = "de361fa844a02aeee31effd9db976965f82550321dc17bad51c0013e3c6c67d4"


def captured():
    fixture = json.loads(FIXTURE.read_bytes())
    assert (fixture["day"], fixture["sha256"]) == (DAY, GENERATION)
    rows = {}
    for record in fixture["failures"]:
        row = dict(record, provider_dir=record["bank"])
        rows[record["bank"]] = dict(row, request_key=request_key(row))
    return rows


def reserve_failure(root, row, minutes, *, response=None, interrupted=False):
    # Exercise real reservation/result files against the captured statuses.
    # A controlled clock and interruption are test inputs, not production receipts.
    reservation = _reserve(root, DAY, GENERATION, "probe", NOW - timedelta(minutes=minutes),
                           provider_dir=row["provider_dir"], request_key=row["request_key"])
    if interrupted:
        return
    if response is None:
        response = {"ok": False, "attempts": [dict(row, valid=False)]}
    _finish(root, reservation, dict(response, provider_dir=row["provider_dir"], request_key=row["request_key"]))


def schedule(rows, history, *, complete=True, generation=GENERATION):
    return _schedule_health(rows, history, NOW, complete=complete, generation=generation)["provider_recovery"]


def test_persistent_endpoints_do_not_consume_gateway_retry_slots(tmp_path):
    rows = list(captured().values())
    for row in rows:
        for minutes in (50, 31):
            reserve_failure(tmp_path, row, minutes)
    history = _history(tmp_path, DAY)
    details = schedule(rows, history)
    due = _due_requests(rows, history, NOW, schedule=details)
    assert {r["provider_dir"] for r in due} == {r["bank"] for r in rows if r["retryable"]}
    assert details["QBANK"]["failures"] == {"gateway": 1}
    assert details["Central Murray Bank"]["next_probe_at_utc"] == (NOW + timedelta(minutes=89)).isoformat()
    assert details["ORANGE CREDIT UNION LTD"]["probe_outcomes_today"] == {"endpoint": 2}
    assert details["MoveBank"]["failures"] == {"identity": 1}
    assert details["Bank of Sydney"]["failures"] == {"schema": 1}
    assert len(_due_requests(rows, history, NOW + timedelta(minutes=89), schedule=details, probe_limit=9)) == 9
    assert len(_due_requests(rows, history, NOW, schedule=details, probe_limit=1)) == 1
    # Neither a sample nor a newly selected generation may reuse these proofs.
    for fallback in (schedule(rows, history, complete=False), schedule(rows, history, generation="new")):
        assert fallback["Central Murray Bank"]["cooldown_seconds"] == 1800
        assert len(_due_requests(rows, history, NOW, schedule=fallback, probe_limit=9)) == 9


@pytest.mark.parametrize("cause", ["transport", "success", "interrupted", "mismatched", "corrupt"])
def test_latest_result_controls_extended_cooldown_and_survives_restart(tmp_path, cause):
    rows = captured()
    row = rows["Afterpay"]
    reserve_failure(tmp_path, row, 70)
    reserve_failure(tmp_path, row, 50)
    if cause == "transport":
        reserve_failure(tmp_path, row, 31, response={"ok": False, "attempts": [dict(rows["Thriday"], valid=False)]})
    elif cause == "success":
        reserve_failure(tmp_path, row, 31, response={"ok": True})
    elif cause == "interrupted":
        reserve_failure(tmp_path, row, 31, interrupted=True)
    else:
        reserve_failure(tmp_path, row, 31)
        reservation = max(_history(tmp_path, DAY), key=lambda r: r["reserved_at"])
        path = tmp_path / (reservation["reservation_id"] + ".result.json")
        path.write_text("{}" if cause == "corrupt" else json.dumps(dict(json.loads(path.read_bytes()), request_key="other")))
    history = _history(tmp_path, DAY)
    details = schedule([row], history)["Afterpay"]
    assert details["cooldown_seconds"] == 3600
    assert details["probe_attempts_today"] == 3
    outcome = {"success": "reachable", "transport": "transport"}.get(cause, "unconfirmed")
    assert details["probe_outcomes_today"] == {"endpoint": 2, outcome: 1}


def test_unfinished_reservations_consume_quota_without_extending_the_delay(tmp_path):
    row = captured()["Central Murray Bank"]
    for minutes, expected in ((50, 900), (31, 1800)):
        reserve_failure(tmp_path, row, minutes, interrupted=True)
        history = _history(tmp_path, DAY)
        assert schedule([row], history)[row["bank"]]["cooldown_seconds"] == expected
    assert len(history) == 2


def test_population_checks_do_not_count_as_http_failures(tmp_path):
    row = captured()["Central Murray Bank"]
    for minutes in (50, 31):
        reserve_failure(tmp_path, row, minutes)
    population = dict(row, failure_category="provider_population_unverified", request_key="population")
    history = _history(tmp_path, DAY)
    details = schedule([row, population], history)[row["bank"]]
    assert details["failures"] == {"endpoint": 1}
    assert details["population_checks"] == 1
    assert details["cooldown_seconds"] == 7200
    assert schedule([population], history)[row["bank"]]["failures"] == {}
    assert schedule([population], history)[row["bank"]]["cooldown_seconds"] == 1800
    sibling = dict(row, failure_category="transport", request_key="sibling")
    assert schedule([row, sibling], history)[row["bank"]]["cooldown_seconds"] == 1800


def test_classification_honours_captured_evidence_and_handles_legacy_rows():
    assert failure_class({"status": "resume_identity_conflict"}) == "identity"
    assert failure_class({"status": 410}) == "endpoint"
    assert failure_class({"status": "410", "failure_category": "unknown"}) == "endpoint"
    assert failure_class({"status": 410, "failure_category": "product_inactive"}) == "other"
    assert failure_class({"status": 500, "failure_category": "upstream_schema_invalid"}) == "schema"
    assert failure_class({"status": 599}) == "transport"
    assert failure_class({"status": 429, "failure_category": "transient_upstream"}) == "throttled"
    assert failure_class({"status": 500, "failure_category": "access_denied"}) == "other"
    assert probe_outcome({"ok": False, "attempts": [{"status": 599, "valid": False,
                                                       "failure_category": "dns_name_unavailable"}]}) == "dns"
