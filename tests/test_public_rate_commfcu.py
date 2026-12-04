"""Official Community First mortgage quotes stay separate from CDR coverage."""
from __future__ import annotations

import json

import pytest

import cdr_public_rates_reference_commfcu as adapter
from cdr_domain.public_pricing_validation import validate_wire
from cdr_public_rates_cdr import inventory_from_compiled
from cdr_public_rates_reference import extract_reference
from cdr_public_rates_sources import source_inventory
from cdr_terms.acquisitions_queue import AcquisitionQueue
from cdr_terms.identity import digest
from cdr_terms.public_rates_store import PublicRateStore
from cdr_terms.store import EvidenceStore
from tests.test_public_rate_sources import capture

INDEX = "commfcu-mortgage-index"
SCHEDULE = "commfcu-investment-fixed"
WHEN = "2026-12-03T00:30:00Z"


def test_retained_public_investment_mortgage_offers_are_independently_scoped():
    result = extract_reference(*capture(SCHEDULE))
    assert result["status"] == "validated"
    values = []
    for rate, evidence in zip(result["referenceRates"], result["evidence"], strict=True):
        validate_wire(rate, "Reference")
        validate_wire(evidence, "Evidence")
        conditions = {condition["field"]: condition for condition in rate["conditions"]}
        assert rate["role"] == "reference" and "productKey" not in rate
        assert conditions["purpose"]["value"] == "INVESTMENT"
        assert conditions["repayment"]["value"] == "PRINCIPAL_AND_INTEREST"
        assert conditions["qualification"]["value"] == "NEW_LOANS_OR_SWITCHES"
        assert conditions["lvr"]["operator"] == "bounds" and conditions["lvr"]["maximumInclusive"]
        assert "minimum" not in conditions["lvr"]
        assert rate["effectiveFrom"] == "2026-12-01T00:00:00+11:00"
        locator = json.loads(evidence["locator"])
        assert locator["page"] == 2 and locator["ratesQuotedAsAt"] == "2026-11-12T00:00:00+11:00"
        assert locator["comparisonBasis"] == "150000 AUD over 25 years"
        values.append((conditions["termMonths"]["value"], conditions["lvr"]["maximum"],
                       rate["value"], locator["comparisonRatePercent"]))
    assert values == [("12", "80", "6.69", "7.10"), ("12", "95", "6.99", "7.40"), ("24", "90", "7.04", "7.33")]
    assert "LMI waiver for eligible applicants" in json.loads(result["evidence"][-1]["locator"])["heading"]


@pytest.mark.parametrize(
    ("original", "changed", "reason"),
    [
        ("Principal & Interest", "Interest Only", "commfcu_reference_repayment_scope_changed"),
        ("80% LVR", "85% LVR", "commfcu_reference_columns_changed"),
        ("new loans and switches only.", "all borrowers.", "commfcu_reference_conditions_unverified"),
    ],
)
def test_missing_scope_evidence_refuses_public_rates(monkeypatch, original, changed, reason):
    body, context = capture(SCHEDULE)
    pages = adapter.pdf_pages(body, expected_pages=3)
    assert original in pages[1]
    pages[1] = pages[1].replace(original, changed, 1)
    monkeypatch.setattr(adapter, "pdf_pages", lambda *_args, **_kwargs: pages)
    result = extract_reference(body, context)
    assert result["status"] == "unresolved" and result["reasonCode"] == reason
    assert result["referenceRates"] == []


def _record_schedule_checks(store, public, inventory, register, generation, when, *, superseded=False):
    receipt = json.dumps({"generation_id": generation, "source_run_date": "2026-12-03"}).encode()
    with store.db:
        store.db.execute("INSERT INTO ingest_captures VALUES (?,?,?,?)", (generation, store.put_blob(receipt), when, 1))
        store.db.execute("INSERT INTO ingest_capture_attempts VALUES (?,?,?,?)", (generation, when, when, "{}"))
    by_url = {item["url"]: item["registeredSourceId"] for item in inventory["sources"]}
    requests = public.queue_sources(register, ingest_id=generation, now=when)
    assert len(requests) == len(by_url) == 2
    queue = AcquisitionQueue(store)
    for _ in requests:
        request = queue.claim(now=when)
        assert request and request["request_id"] in requests
        url, = store.db.execute("SELECT source_url FROM documents WHERE document_id=?", (request["document_id"],)).fetchone()
        key = by_url[url]
        body, _ = capture(key)
        if superseded and key == INDEX:
            body = body.replace(b"Schedule_20261201.pdf", b"Schedule_20261207.pdf")
        check_id = digest([generation, url])
        store.record_check(document_id=request["document_id"], check_id=check_id, checked_at=when,
            status="fetched", body=body, media_type="text/html" if key == INDEX else "application/pdf",
            http_status=200, metadata={"final_url": url})
        queue.finish(request, check_id, now=when)
        check = dict(store.db.execute("SELECT * FROM acquisition_checks WHERE check_id=?", (check_id,)).fetchone())
        public.record_check(request, check)


def test_current_index_binding_is_required_and_does_not_fill_cdr_coverage(tmp_path):
    holders = inventory_from_compiled({"products": [], "programmes": []}, ["CommFCU"])
    inventory = source_inventory(holders)
    assert [source["sections"] for source in inventory["sources"]] == [["Mortgage"], ["Mortgage"]]
    with EvidenceStore(tmp_path / "evidence") as store:
        public = PublicRateStore(store)
        register = public.register(inventory, observed_at=WHEN)
        _record_schedule_checks(store, public, inventory, register, "commfcu-current", WHEN)
        result = public.catalogue_inputs(register, ingest_id="commfcu-current", as_of=WHEN)
        assert len(result["referenceRates"]) == 3
        assert {row["section"]: row["referenceRatesCurrent"] for row in result["coverage"]} == {
            "Mortgage": 3, "Savings": 0, "TD": 0,
        }
        assert all(row["structuredCDR"] == "unavailable" and row["products"] == 0 for row in result["coverage"])

        later = "2026-12-03T01:30:00Z"
        _record_schedule_checks(store, public, inventory, register, "commfcu-index-moved", later, superseded=True)
        result = public.catalogue_inputs(register, ingest_id="commfcu-index-moved", as_of=later)
        assert len(result["referenceRates"]) == 3
        assert not any(row["referenceRatesCurrent"] for row in result["coverage"])
