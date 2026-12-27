"""Actual retained September 7 recovery evidence: no transport or invented clock.

These tests exercise local scheduler mechanics independently of acquisition
authority. Historical source records must never authorize production retries.
"""
import hashlib
import json
import time
from pathlib import Path

from cdr_ingest_recovery import (
    _run_already_admitted_recovery_scheduler,
    recover_transient_providers,
)
from cdr_retry_cooldown import RetryCooldownTracker

SOURCE = Path(__file__).parent / "fixtures/cdr-september7/failures.json"
SOURCE_SHA = "0e2a1b14e0879091deacf43ceed0cbf9182a41ec112401252942294b12958a14"


def retained():
    raw = SOURCE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SOURCE_SHA
    return json.loads(raw)


def journal_and_work(root):
    # Real original rows, preserving every captured field; only add the
    # current journal's required bank identity as an exact provider projection.
    selected = [r for r in retained() if r["provider"] in {"DDH Graham", "Family First"}]
    assert len(selected) == 2
    assert all(r["phase"] == "products_index" and r["status"] in {500, 503} for r in selected)
    rows = [dict(r, bank=r["provider"]) for r in selected]
    path = root / "failures.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path, rows, [({"endpoint_url": r["url"]}, r["bank"]) for r in rows]


def replay_retained(item, *, recovery_deadline):
    # A genuine local evidence read, not a provider request, response mock,
    # or recovery claim. The original failure remains in the real journal.
    actual = next(r for r in retained() if r["provider"] == item[1])
    assert actual["url"] == item[0]["endpoint_url"] and actual["body"]
    assert time.monotonic() < recovery_deadline


def test_public_recovery_without_current_observation_never_dispatches(tmp_path):
    path, rows, work = journal_and_work(tmp_path)
    raw = path.read_bytes()

    def forbidden(*args, **kwargs):
        raise AssertionError("Historical rows cannot admit current transport")

    for tracker in (None, RetryCooldownTracker("actual-empty-current-session")):
        report = recover_transient_providers(
            tmp_path, work, forbidden, log=print, cooldown_tracker=tracker, budget_seconds=1.0
        )
        assert report["attempted"] == []
        assert report["allocations"] == []
        assert report["remaining_failures"] == len(rows)
        assert {r["reason"] for r in report["unattempted"]} == {"retry_cooldown_unknown"}
        assert path.read_bytes() == raw
        assert report["initial_failure_sha256"] == hashlib.sha256(raw).hexdigest()


def test_private_scheduler_real_local_replay_preserves_original_rows_and_fair_share(tmp_path):
    path, rows, work = journal_and_work(tmp_path)
    raw = path.read_bytes()
    report = _run_already_admitted_recovery_scheduler(
        tmp_path, work, replay_retained, log=print, budget_seconds=3.0
    )
    assert report["result"] == "completed"
    assert report["attempted"] == [i[1] for i in work]
    first, second = (r["seconds"] for r in report["allocations"])
    assert 0 < first < second <= 3.0
    assert report["remaining_failures"] == len(rows)
    assert json.loads("[" + ",".join(path.read_text(encoding="utf-8").splitlines()) + "]") == rows
    assert (tmp_path / "_recovery" / f'failures-{report["initial_failure_sha256"]}.jsonl').read_bytes() == raw


def test_private_scheduler_real_local_io_failure_stops_and_preserves_original_rows(tmp_path):
    path, rows, work = journal_and_work(tmp_path)
    raw = path.read_bytes()

    def unavailable_capture(item, *, recovery_deadline):
        replay_retained(item, recovery_deadline=recovery_deadline)
        # Actual OS FileNotFoundError; this source was never written here.
        (tmp_path / "missing-retained-capture" / SOURCE.name).read_bytes()

    report = _run_already_admitted_recovery_scheduler(
        tmp_path, work, unavailable_capture, log=print, budget_seconds=3.0
    )
    assert report["result"] == "recovery_error"
    assert report["error"] == "FileNotFoundError"
    assert report["attempted"] == [work[0][1]]
    assert report["unattempted"] == [{"provider": work[1][1], "reason": "recovery_error"}]
    assert report["remaining_failures"] == len(rows)
    assert path.read_bytes() == raw


def test_private_scheduler_actual_elapsed_global_deadline_stops_later_replay(tmp_path):
    path, rows, work = journal_and_work(tmp_path)
    raw = path.read_bytes()
    budget = 1.0
    started = time.monotonic()

    def elapsed_local_replay(item, *, recovery_deadline):
        replay_retained(item, recovery_deadline=recovery_deadline)
        # Real wall time elapses; no fake clock or claim of transport timing.
        time.sleep(max(0, recovery_deadline + budget - time.monotonic()))

    report = _run_already_admitted_recovery_scheduler(
        tmp_path, work, elapsed_local_replay, log=print, budget_seconds=budget
    )
    assert time.monotonic() - started >= budget
    assert report["result"] == "budget_exhausted"
    assert report["attempted"] == [work[0][1]]
    assert report["remaining_failures"] == len(rows)
    assert (tmp_path / "_recovery" / f'failures-{report["initial_failure_sha256"]}.jsonl').read_bytes() == raw
