from datetime import datetime, timedelta, timezone

from cdr_recovery_policy import failure_class, provider_delay
from pi_cdr_recovery import _due_requests, _schedule_health


def test_persistent_endpoints_do_not_consume_gateway_retry_slots():
    now = datetime(2026, 12, 16, 3, tzinfo=timezone.utc)
    rows = [dict(provider_dir=provider, request_key=provider, status=status, phase="products_index")
            for provider, status in (("Central West CUL", 502), ("QBANK", 502), ("Central Murray Bank", 404),
                                     ("ORANGE CREDIT UNION LTD", 404))]
    history = [dict(kind="probe", provider_dir=r["provider_dir"], request_key=r["request_key"],
                    reserved_at=(now - timedelta(minutes=n)).isoformat()) for n in (50, 31) for r in rows]
    due = _due_requests(rows, history, now)
    assert {r["provider_dir"] for r in due} == {"Central West CUL", "QBANK"}
    details = _schedule_health(rows, history, now)["provider_recovery"]
    assert details["QBANK"]["failures"] == {"gateway": 1}
    assert details["Central Murray Bank"]["next_probe_at_utc"] == (now + timedelta(minutes=89)).isoformat()
    assert len(_due_requests(rows, history, now + timedelta(minutes=89), probe_limit=4)) == 4
    assert len(_due_requests(rows, history, now, probe_limit=1)) == 1


def test_failure_class_does_not_turn_unavailable_or_ambiguous_sources_into_withdrawals():
    assert failure_class({"status": "conflicting_product_identity"}) == "identity"
    assert failure_class({"status": 422, "failure_category": "upstream_schema_invalid"}) == "schema"
    assert failure_class({"status": 599}) == "transport"
    boq = {"status": 500, "failure_category": "upstream_schema_invalid"}
    assert failure_class(boq) == "schema"
    assert provider_delay([boq], 2) == timedelta(hours=2)
    assert failure_class({"status": 429, "failure_category": "transient_upstream"}) == "throttled"
    assert failure_class({"status": 500, "failure_category": "access_denied"}) == "other"
    assert provider_delay([{"status": 404}, {"status": 502}], 2) == timedelta(minutes=30)
    assert provider_delay([{"status": 404}], 1) == timedelta(minutes=15)
    assert provider_delay([{"status": 429}], 8) == timedelta(hours=2)
