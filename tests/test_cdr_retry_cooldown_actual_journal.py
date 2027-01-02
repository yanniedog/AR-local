"""Actual retained public attempt replay, not present-session transport authority."""
import hashlib
import json
from pathlib import Path

from cdr_ingest_lib import _fetch_failure_fields
from cdr_ingest_support import FetchResult
from cdr_raw_attempt_journal import RawAttemptJournal, new_session_id
from cdr_retry_cooldown import cooldown_observation, retry_after_for_redirect_chain

FIXTURE = Path(__file__).parent / "fixtures/cdr-bom-page100-2026-11-04"


def test_real_retained_attempt_cooldown_evidence_is_not_duplicated_in_failure_rows(tmp_path):
    event_raw = (FIXTURE / "bom-1000-v4-error-event.json").read_bytes()
    body = (FIXTURE / "bom-1000-v4-error.json").read_bytes()
    assert hashlib.sha256(event_raw).hexdigest() == "748bc2acda2be822aa1e57f644786179954eb12268bd928a97631b6c23c07394"
    assert hashlib.sha256(body).hexdigest() == "025e0a9863f0170c6279c5706f88ff2c975640a659ee4c904cafd2fdb278af62"
    event = json.loads(event_raw)
    req, res = event["request"], event["response"]
    assert not event["redirects"] and "retry-after" not in res["headers"]
    assert retry_after_for_redirect_chain(res["headers"], event["redirects"],
                                          response_received=True, completed_utc=res["completed_at"]) == (None, True)
    journal = RawAttemptJournal(tmp_path, new_session_id("archival-control"))
    # Historical monotonic observation is absent. No invented timestamp; the
    # explicit unknown receipt is archived but never authorizes live recovery.
    observation = cooldown_observation(journal.session_id, req["url"], retry_after=None,
                                       header_known=True, completed_monotonic=None)
    assert observation is not None and not observation.known
    original_arguments = dict(
        request_url=req["url"], request_headers=req["headers"],
        started_at=req["started_at"], completed_at=res["completed_at"], status=res["status"],
        outcome=res["outcome"], response_headers=res["headers"], body=body,
        wire_bytes=res["wire_bytes"], inflated_bytes=res["inflated_bytes"],
        wire_sha256=res["wire_sha256"], peer_ip=res["peer_ip"], redirects=event["redirects"],
        retry_after_seconds=res["retry_after_seconds"], error_code=res["error_code"],
        error_message=res["error_message"], context=event["context"],
    )
    legacy = journal.record(event["attempt_key_hash"], **original_arguments)
    assert legacy["attempt_identity_digest"] == event["attempt_identity_digest"]
    retained = journal.record(event["event_digest"], **original_arguments, retry_cooldown=observation)
    assert journal.summary()["head_digest"] == retained["event_digest"]
    event_path, = journal.events.glob("00000002-*.json")
    verified = json.loads(event_path.read_bytes())
    assert verified["event_digest"] == retained["event_digest"]
    assert verified["response"]["retry_cooldown"] == observation.receipt()
    assert verified["response"]["body_sha256"] == res["body_sha256"]
    assert journal.retry_cooldowns.snapshot(req["url"]) is None
    fields = _fetch_failure_fields(FetchResult(False, res["status"], req["url"],
                                                body.decode(), retry_cooldown=observation))
    assert fields["status"] == res["status"] and "retry_cooldown" not in fields
    assert len(json.dumps(fields)) < len(json.dumps({**fields, "retry_cooldown": observation.receipt()}))
