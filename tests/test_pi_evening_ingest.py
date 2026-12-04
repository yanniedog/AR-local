from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import count
import hashlib
import json
from pathlib import Path

import pytest

import cdr_final_gap_ingest as gaps
import cdr_ingest_lib as ingest
import pi_evening_ingest as evening
import pi_cdr_recovery as recovery
from cdr_atomic import atomic_write_json, canonical_json_bytes
from cdr_attempt_evidence_promotion import promote_attempt_evidence
from cdr_clean_export import coverage_summary, parse_banks_run
from cdr_finalization import finalize_observation
from cdr_ingest_support import FetchResult, RegisterSnapshot, product_index_request_url, summarize_failures
from cdr_observation_selection import captured_identities, selected_observation
from cdr_recovery_queue import add_recovery_requests, request_key
from cdr_same_day_reuse import prepare_same_day_reuse, seed_same_day_reuse, attach_same_day_reuse_status
from tests import test_cdr_same_day_reuse as retained


class EveningDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 9, 7, 23, tzinfo=evening.HOBART).astimezone(tz)


@pytest.mark.parametrize("stamp,allowed", [
    ("2026-12-02T12:00:00+00:00", True), ("2027-06-02T13:00:00+00:00", True),
    ("2026-12-02T12:01:00+00:00", False), ("2026-12-02T13:00:00+00:00", False),
])
def test_permanent_hobart_claim(tmp_path, stamp, allowed):
    now = datetime.fromisoformat(stamp)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda n: evening.claim(tmp_path, now, str(n)), range(4)))
    assert sum(root is not None for root, _ in results) == int(allowed)
    assert evening.claim(tmp_path, now, "restart")[0] is None


def test_finish_after_midnight_restores_only_the_claiming_invocation(tmp_path, monkeypatch):
    from unittest.mock import Mock

    class AfterMidnight(EveningDatetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 8, 0, 1, tzinfo=evening.HOBART).astimezone(tz)

    root, _ = evening.claim(tmp_path, EveningDatetime.now(evening.HOBART), 'first')
    atomic_write_json(root / 'capture.json', {'generation': 'first-generation'})
    restore = Mock(return_value=0)
    original_read = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda p, *a, **k: ('0::/system.slice/' + evening.UNIT
                        if p.as_posix() == '/proc/self/cgroup' else original_read(p, *a, **k)))
    monkeypatch.setattr(evening, 'STATE', tmp_path)
    monkeypatch.setattr(evening, 'datetime', AfterMidnight)
    monkeypatch.setattr(evening, 'shared_queue', restore)
    monkeypatch.setenv('SERVICE_RESULT', 'timeout')
    monkeypatch.setenv('INVOCATION_ID', 'another')
    assert evening.main(['--finish']) == 0
    restore.assert_not_called()
    assert not (root / 'finished.json').exists()
    monkeypatch.setenv('INVOCATION_ID', 'first')
    assert evening.main(['--finish']) == 0
    restore.assert_called_once_with(evening.UNIT, ['--restore-dashboard'])
    assert json.loads((root / 'finished.json').read_bytes()) == {'systemd_result': 'timeout'}


def test_scopes_intersect_original_and_selected_provider_product_identities():
    def request(name, pid, uid="a"):
        return {"provider_dir": name, "provider_uid": uid, "product_id": pid,
                "phase": "product_detail" if pid else "products_index"}
    primary = [request("A", "1"), request("A", "2"), request("B", ""), request("C", "3")]
    current = [request("A", "2"), request("A", "new"), request("B", "4"),
               request("C", "3", uid="different"), request("New holder", "5")]
    assert gaps.gap_scope(primary, current) == {"A": ["2"], "B": ["4"]}


def test_legacy_initial_journal_can_only_supply_proven_terminal_rows(tmp_path):
    healthy, pending = retained._record(), retained._record('Defence Bank')
    before, remaining = [{'bank': row['provider'], 'phase': 'product_detail',
                          'product_id': row['pid'], 'status': 503} for row in (healthy, pending)]
    path = tmp_path / 'failures.jsonl'
    gaps._write_failures(path, [before, remaining])
    initial = path.read_bytes()
    gaps._write_failures(path, [remaining])
    status = {**summarize_failures(tmp_path), 'provider_states': [row['state'] for row in (healthy, pending)]}
    add_recovery_requests(status, tmp_path, [])
    del status['terminal_failure_journal']  # The preceding producer embedded only the digest.
    recovery = {'initial_failure_journal': initial.decode(), 'initial_failure_sha256': hashlib.sha256(initial).hexdigest()}
    status['recovery'] = recovery
    assert gaps.original_failures(status) == [remaining]

    # The same provider, product, status and total can hide changed terminal evidence.
    gaps._write_failures(path, [dict(remaining, failure_category='different evidence')])
    status['unresolved_requests_source_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='terminal'):
        gaps.original_failures(status)
    del status['unresolved_requests_source_sha256']
    with pytest.raises(ValueError, match='terminal'):
        gaps.original_failures(status)


@pytest.mark.parametrize('recovered,other_gaps', [(True, False), (False, False), (True, True)])
def test_targeted_capture_reuses_healthy_holder_and_selects_only_progress(tmp_path, monkeypatch, recovered, other_gaps):
    healthy, missing = retained._record(), retained._record("Defence Bank")
    date = retained.DATE
    original_status = retained._status
    pages = retained._pages()
    other_pid = next(product['productId'] for product in pages[0]['data']['products']
                     if product['productId'] != missing['pid'])

    def morning_status(run, journal, records):
        status = original_status(run, journal, records)
        banks = run / "banks"
        failure = {"bank": missing["provider"], "product_id": missing["pid"],
                   "phase": "product_detail", "status": 503}
        failures = [failure]
        if other_gaps:
            failures.extend([dict(failure, product_id=other_pid),
                             {'bank': healthy['provider'], 'phase': 'products_index', 'status': 503}])
        (banks / "failures.jsonl").write_bytes(b''.join(canonical_json_bytes(row) for row in failures))
        status.update(summarize_failures(banks), index_diagnostics={})
        for row in status['provider_states']:
            if failures_for_bank := status['by_provider'].get(row['brand_name']):
                row.update(state='partial', failure_records=failures_for_bank)
        add_recovery_requests(status, banks, [])
        atomic_write_json(banks / "ingest-status.json", status)
        return status

    monkeypatch.setattr(retained, "_status", morning_status)
    state, primary_export, primary = retained._observation(tmp_path, records=[healthy],
                                                           registered_records=[healthy, missing])
    before = retained._bytes(primary_export)
    run = tmp_path / "scratch" / "evening" / date
    seed_same_day_reuse(prepare_same_day_reuse(state, date), run)
    fixture = json.loads((retained.FIXTURES / "cdr-september7" / "defence.json").read_bytes())
    seen = []
    contacted = set()
    indexes = count()
    index_urls = [product_index_request_url(missing['brand']['endpoint_url']), *(page['links']['next'] for page in pages[:-1])]

    def fetch(url, *, attempt_context, attempt_journal, **_):
        phase = attempt_context["phase"]
        assert attempt_context["provider"] == missing["provider"]
        contacted.add(attempt_context["provider"])
        if phase != "products_index":
            assert attempt_context["product_id"] == missing["pid"]
            assert url == fixture['product_detail']['url']
        else:
            assert url == index_urls[attempt_context['page'] - 1]
        seen.append(phase)
        ok = recovered or phase == "products_index"
        response = pages[next(indexes)] if phase == "products_index" else fixture[phase]["body"]
        body = canonical_json_bytes(response) if ok else b""
        status = 200 if ok else 503
        attempt_journal.record(str(len(seen)), request_url=url, status=status, outcome="success" if ok else "http_error",
                               body=body, context=attempt_context, started_at=retained.CAPTURE, completed_at=retained.CAPTURE)
        return FetchResult(ok, status, url, body.decode(), version=4)

    monkeypatch.setattr(gaps, "datetime", EveningDatetime)
    monkeypatch.setattr(gaps, "collect_register_snapshot", lambda **_: RegisterSnapshot(
        True, True, [{"ok": True, "sha256": "a" * 64}], [healthy["brand"], missing["brand"]], 2))
    monkeypatch.setattr(ingest, "fetch_cdr_json", fetch)
    selected = selected_observation(state, date)
    request = next(row for row in gaps.requests_for(selected) if row['provider_dir'] == missing['provider'])
    reservation = recovery._reserve(state / 'cdr-recovery-v1' / date, date, primary['generation_id'],
        'capture', EveningDatetime.now(evening.HOBART), final_gap_event_digest=selected['event']['event_digest'],
        proofs=[{'ok': True, 'request_key': request_key(request)}])
    gaps.collect(run, state, date, primary['generation_id'], reservation['reservation_id'])
    assert seen == ["products_index"] * len(pages) + ["product_detail"]
    retained.reuse.reconcile_same_day_reuse(run)
    attach_same_day_reuse_status(run)
    status = json.loads((run / 'banks' / 'ingest-status.json').read_bytes())
    final_pass = status['same_day_reuse']['final_gap_pass']
    assert final_pass['providers_attempted'] == len(contacted) == 1
    assert final_pass['providers_contacted'] == sorted(contacted)
    banks = parse_banks_run(run)
    assert banks['holder_attempts'] == sorted(contacted)
    assert banks['same_day_attempts']['retained_holders'] == [healthy['provider']]
    assert coverage_summary(banks, date)['providers_attempted'] == status['providers_attempted'] == 2
    target = primary_export.parent / "_revisions" / "evening" / "_exports"
    result = retained._export(run, target)
    promote_attempt_evidence(run, target)
    final = finalize_observation(target, state, state / f"{date}.revision.evening.json",
                                 observation_date=date, result=result, parent_generation_id=primary["generation_id"])
    selected = selected_observation(state, date)
    assert selected["contract"]["generation_id"] == (final if recovered else primary)["generation_id"]
    assert selected["status"]["total"] == (0 if recovered else 1) + (2 if other_gaps else 0)
    if other_gaps:
        unresolved = selected['status']['unresolved_requests']
        assert {(row['provider_dir'], row['product_id']) for row in unresolved} == {
            (missing['provider'], other_pid), (healthy['provider'], '')}
    expected = [healthy, missing] if recovered else [healthy]
    assert captured_identities(selected) == {(row["provider"], row["pid"]) for row in expected}
    assert retained._bytes(primary_export) == before
    assert gaps.primary_observation(state, date, selected)["contract"]["generation_id"] == primary["generation_id"]


def test_empty_evening_contact_set_preserves_empty_holder_coverage(tmp_path):
    run = tmp_path / retained.DATE
    banks_root = run / 'banks'
    (banks_root / '_holders' / 'Empty Bank').mkdir(parents=True)
    status = {'provider_states': [{'provider_dir': 'Empty Bank', 'state': 'complete'}],
              'same_day_reuse': {'final_gap_pass': {'providers_contacted': [], 'providers_attempted': 0}}}
    atomic_write_json(banks_root / 'ingest-status.json', status)
    parsed = parse_banks_run(run)
    assert parsed['holder_attempts'] == []
    assert coverage_summary(parsed, retained.DATE)['providers_attempted'] == 1


def test_evening_capture_reservation_excludes_negative_and_cooling_requests(tmp_path, monkeypatch):
    from unittest.mock import Mock
    import pi_daily_watchdog as watchdog
    from tests.test_pi_same_day_recovery import DATE, NOW, PROVIDER, stage

    state, observation = stage(monkeypatch, tmp_path)
    observation['pointer'] = {'marker_path': DATE + '.done.json'}
    rows = observation['status']['unresolved_requests']
    rows[0]['provider_uid'] = PROVIDER['provider_uid']
    rows.append(dict(rows[0], product_id='p2', url=PROVIDER['endpoint_url'] + '/p2'))
    cooling = retained._record('Defence Bank')
    observation['status']['provider_states'].append(cooling['state'])
    rows.append(dict(rows[0], provider_uid=cooling['state']['provider_uid'], provider_dir=cooling['provider'],
                     product_id=cooling['pid'], url=cooling['url']))
    recovery._reserve(state / 'cdr-recovery-v1' / DATE, DATE, 'g1', 'probe', NOW - timedelta(minutes=2),
                      provider_dir=cooling['provider'], request_key=request_key(rows[-1]))
    monkeypatch.setattr(recovery, 'probe_request', lambda url, *, product_id, **kwargs:
        {'ok': product_id == 'p1', 'body_sha256': 'a' * 64})
    process = Mock()
    monkeypatch.setattr(watchdog, 'run_ingest_process_group', process)

    def launch(day, timeout, generation, reservation_id):
        scope, excluded = gaps.approved_targets(state, day, observation, observation, reservation_id)
        assert scope == {'Provider': ['p1']}
        assert excluded == {'Provider': {'p2'}, cooling['provider']: {cooling['pid']}}
        watchdog.run_daily_ingest(day, False, resume_same_day=True, timeout_seconds=timeout,
            expected_generation=generation, final_gaps=True, final_gap_reservation=reservation_id)
        command = process.call_args.args[0]
        assert command[command.index('--final-gap-reservation') + 1] == reservation_id
        assert command[command.index('--final-gap-generation') + 1] == generation
        changed = dict(observation, event={'event_digest': 'changed'})
        with pytest.raises(ValueError, match='selected source'):
            gaps.approved_targets(state, day, changed, observation, reservation_id)

    result = recovery.run_same_day_recovery(tmp_path, now_utc=NOW, dry_run=False, launch=launch,
                                            daily_pass=True, final_gaps=True)
    assert result['status'] == 'capture_finished'
    process.assert_called_once()
    command = process.call_args.args[0]
    reservation_id = command[command.index('--final-gap-reservation') + 1]
    with pytest.raises(ValueError, match='already finished'):
        gaps.approved_targets(state, DATE, observation, observation, reservation_id)


@pytest.mark.parametrize("has_primary", [True, False])
def test_empty_or_missing_source_never_launches_capture(tmp_path, monkeypatch, has_primary):
    from unittest.mock import Mock
    import pi_cdr_recovery as recovery
    from tests.test_pi_same_day_recovery import NOW, stage

    _, observation = stage(monkeypatch, tmp_path)
    observation["contract"]["observation_state"] = "complete"
    observation["status"].update(unresolved_requests=[], total=0, by_provider={})
    if not has_primary:
        monkeypatch.setattr(recovery, "selected_observation", lambda *args: None)
    monkeypatch.setattr(recovery, "probe_register", lambda **kwargs: pytest.fail("unexpected probe"))
    launch = Mock()
    report = recovery.run_same_day_recovery(tmp_path, now_utc=NOW, dry_run=False, launch=launch,
                                            daily_pass=True, final_gaps=True)
    assert report["status"] == ("complete" if has_primary else "no_verified_same_day_observation")
    launch.assert_not_called()


def test_evening_can_probe_another_gap_at_the_same_holder_within_budget():
    from pi_cdr_recovery import _due_requests
    from tests.test_pi_same_day_recovery import NOW
    requests = [{"provider_dir": bank, "request_key": key} for bank, key in
                [("A", "1"), ("A", "2"), ("A", "3"), ("B", "4")]]
    due = _due_requests(requests, [], NOW, probe_limit=3, multiple_per_provider=True)
    assert [row["request_key"] for row in due] == ["1", "4", "2"]


@pytest.mark.parametrize('status, queued', [('complete', True), ('capture_finished', True),
                                            ('upstream_gaps_remain', True), ('no_remaining_primary_gaps', False)])
def test_selected_evening_revision_is_queued_for_deferred_publication(tmp_path, monkeypatch, status, queued):
    import pi_cdr_recovery, pi_daily_sync, pi_daily_watchdog
    pointer = {'run_date': '2026-09-08', 'revision': 'evening'}
    calls = []
    monkeypatch.setattr(pi_cdr_recovery, 'run_same_day_recovery', lambda *a, **k: {'status': status})
    monkeypatch.setattr(pi_daily_sync, 'current_publication_pointer', lambda repo: pointer)
    monkeypatch.setattr(pi_daily_sync, 'mark_payload_publication_pending',
                        lambda repo, reason, ptr, **kw: calls.append((reason, ptr, kw)))
    root = tmp_path / 'root'
    root.mkdir()
    assert evening.worker(root, '2026-09-08', datetime(2026, 9, 8, 6, 0, tzinfo=timezone.utc)) == 0
    assert calls == ([('evening_revision', pointer, {'allow_policy_supersession': True})] if queued else [])

