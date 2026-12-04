"""Independent checks on retained Bank of China public rate notices."""
import json

from cdr_domain.public_pricing_validation import validate_wire
from cdr_public_rates_cdr import inventory_from_compiled
from cdr_public_rates_reference import extract_reference
from cdr_public_rates_sources import source_inventory
from cdr_terms.acquisitions_queue import AcquisitionQueue
from cdr_terms.identity import digest
from cdr_terms.public_rates_store import PublicRateStore
from cdr_terms.store import EvidenceStore
from tests.test_public_rate_sources import capture

DAY = "2026-12-03"
NOW = "2026-12-03T00:15:00Z"
COUNTS = {"Mortgage": 64, "Savings": 13, "TD": 100}


def test_retained_explicit_values_and_scopes():
    mortgage = extract_reference(*capture("boc-owner-mortgage"))["referenceRates"]
    owner = next(rate for rate in mortgage if rate["name"] == "Standard Variable Rate Home Loan")
    conditions = {c["field"]: c for c in owner["conditions"]}
    assert owner["value"] == "8.89" and owner["role"] == "reference"
    assert conditions["purpose"]["value"] == "OWNER_OCCUPIED"
    assert conditions["lvr"]["maximum"] == "80"
    assert owner["effectiveFrom"] == "2026-11-16T00:00:00+11:00"

    savings = extract_reference(*capture("boc-savings"))["referenceRates"]
    promo, = [rate for rate in savings if "New Customers" in rate["name"]]
    balance = next(condition for condition in promo["conditions"] if condition["field"] == "balance")
    assert promo["value"] == "5.6" and balance["minimum"] == "3000" and balance["maximum"] == "499999.99"
    assert promo["effectiveTo"] == "2027-01-01T00:00:00+11:00"

    deposits = extract_reference(*capture("boc-term-deposits"))["referenceRates"]
    assert len({rate["referenceId"] for rate in deposits}) == COUNTS["TD"]
    assert all(rate.get("value") is not None for rate in deposits)
    seven_day = [rate for rate in deposits if any(c["field"] == "termDays" for c in rate["conditions"])]
    assert seven_day and all(any(c["field"] == "termDays" and c["value"] == "7"
                                 for c in rate["conditions"]) for rate in seven_day)
    for rate in [*mortgage, *savings, *deposits]:
        validate_wire(rate, "Reference")


def test_discount_offers_keep_footnote_eligibility_restrictions():
    result = extract_reference(*capture("boc-owner-mortgage"))
    mortgage = result["referenceRates"]
    discount = [rate for rate in mortgage if rate["name"].startswith("Discount")]
    assert discount
    for rate in discount:
        fields = {c["field"]: c.get("value") for c in rate["conditions"]}
        assert "New borrowers only" in fields["customerCategory"]
        assert "settled before 31 March 2027" in fields["qualification"]
        assert rate["effectiveTo"] == "2027-01-01T00:00:00+11:00"
    assert sum("offerNote" in item["locator"] for item in result["evidence"]) == len(discount)

    investment = extract_reference(*capture("boc-investment-mortgage"))
    promo = [rate for rate in investment["referenceRates"] if rate["name"].startswith("Discount")]
    assert promo and all(rate["effectiveTo"] == "2027-01-01T00:00:00+11:00" and any(
        c["field"] == "customerCategory" for c in rate["conditions"]) for rate in promo)
    for rate in investment["referenceRates"]:
        validate_wire(rate, "Reference")
    standard = next(rate for rate in mortgage if rate["name"] == "Standard Variable Rate Home Loan")
    assert "effectiveTo" not in standard


def test_replaced_latest_notice_invalidates_only_its_topic():
    old = b"t20261104_25702225.html"
    new = b"t20261104_25702226.html"
    for source, expected in (("boc-owner-mortgage-index", "validated"),
                             ("boc-savings-index", "unresolved"),
                             ("boc-term-deposits-index", "unresolved")):
        body, context = capture(source)
        assert old in body
        result = extract_reference(body.replace(old, new), context)
        assert result["status"] == expected


def _retain_capture(store, generation, checked_at):
    receipt = json.dumps({"generation_id": generation, "source_run_date": DAY}).encode()
    with store.db:
        store.db.execute("INSERT INTO ingest_captures VALUES (?,?,?,?)",
            (generation, store.put_blob(receipt), checked_at, 1))
        store.db.execute("INSERT INTO ingest_capture_attempts VALUES (?,?,?,?)",
            (generation, checked_at, checked_at, '{}'))


def _capture_notice_checks(store, public, inventory, register, generation, checked_at, *, change_index=False):
    _retain_capture(store, generation, checked_at)
    sources_by_url = {item["url"]: item["registeredSourceId"] for item in inventory["sources"]}
    requests = public.queue_sources(register, ingest_id=generation, now=checked_at)
    assert len(requests) == len(sources_by_url) == 4  # shared URLs checked only once
    queue = AcquisitionQueue(store)
    for _ in requests:
        request = queue.claim(now=checked_at)
        assert request and request["request_id"] in requests
        document = tuple(store.db.execute("SELECT * FROM documents WHERE document_id=?",
                         (request["document_id"],)).fetchone())
        url = document[1]
        body, _ = capture(sources_by_url[url])
        if change_index and url.endswith("/index.html"):
            body = body.replace(b"t20261104_25702225.html", b"t20261104_25702226.html")
        check_id = digest([generation, url])
        store.record_check(document_id=document[0], check_id=check_id, checked_at=checked_at,
            status="fetched", body=body, media_type="text/html", http_status=200,
            metadata={"final_url": url})
        queue.finish(request, check_id, now=checked_at)
        check = dict(store.db.execute("SELECT * FROM acquisition_checks WHERE check_id=?", (check_id,)).fetchone())
        public.record_check(request, check)


def test_total_cdr_index_failure_retains_independent_reference_scope(tmp_path):
    holders = inventory_from_compiled({"products": [], "programmes": []}, ["Bank of China"])
    inventory = source_inventory(holders)
    assert len(inventory["sources"]) == 8
    with EvidenceStore(tmp_path / "evidence") as store:
        public = PublicRateStore(store)
        register = public.register(inventory, observed_at=NOW)
        _capture_notice_checks(store, public, inventory, register, "retained-boc-rates", NOW)
        result = public.catalogue_inputs(register, ingest_id="retained-boc-rates", as_of=NOW)
        assert len(result["referenceRates"]) == sum(COUNTS.values())
        for row in result["coverage"]:
            assert row["structuredCDR"] == "unavailable" and row["products"] == 0
            assert row["referenceRatesObserved"] == row["referenceRatesCurrent"] == COUNTS[row["section"]]

        later = "2026-12-03T01:15:00Z"
        _capture_notice_checks(store, public, inventory, register, "review-needed-boc-rates", later, change_index=True)
        result = public.catalogue_inputs(register, ingest_id="review-needed-boc-rates", as_of=later)
        assert {r["section"]: r["referenceRatesCurrent"] for r in result["coverage"]} == {
            "Mortgage": 64, "Savings": 0, "TD": 0,
        }
        assert len(result["referenceRates"]) == sum(COUNTS.values())  # original observations survive
