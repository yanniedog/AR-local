"""A retained TCU penalty notice and controls for genuine deposit offers."""
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from app_payload_build import _compute_payload
from app_payload_criteria import criteria_facts
from cdr_clean_export import parse_banks_run
from cdr_domain import PricingStatus, normalize_product
from cdr_outputs import rebuild_run_db, write_dashboard_cache, write_json
from cdr_product_facts import compact_facts
from cdr_public_api_shims import latest_term_deposit_rows
from cdr_public_rates_cdr import compile_record
from cdr_quality_accounting import payload_accounting

FIXTURES = Path(__file__).parent / "fixtures"
RAW = (FIXTURES / "public_rates/tcu0030-20261202.json").read_bytes()
HASH = "9d2135fc2e1f7dbc4d813d21ee70e93c01f2eb1dafe883c89bfdbce35f058e09"
CHECKED = "2026-12-01T14:09:34.318656Z"
URL = "https://prd.tcu.com.au/cds-au/v1/banking/products/TCU0030"


def exported(tmp_path, raw, section="TD", provider="TCU"):
    path = tmp_path / "banks" / section / provider / "product" / "product-detail.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    return parse_banks_run(tmp_path)


def canonical(record, sha):
    return normalize_product(record, dataset="TD", provider_display_name="TCU",
                             register_holder_id=None, authority="prd.tcu.com.au",
                             observed_at=CHECKED, source_path="product-detail.json",
                             source_locator="/data", source_sha256=sha)


def test_captured_penalty_is_evidence_only(tmp_path):
    assert hashlib.sha256(RAW).hexdigest() == HASH
    dataset = exported(tmp_path, RAW)
    product, = dataset["products"]
    row, = dataset["rates"]
    captured = json.loads(product["public_pricing_source_json"])
    record = json.loads(RAW)["data"]
    assert captured["sourceSha256"] == HASH
    assert captured["record"]["depositRates"] == record["depositRates"]
    raw_facts = {fact["source_path"]: json.loads(fact["source_value_json"]) for fact in dataset["product_facts"]}
    assert raw_facts["depositRates[0].rate"] == "0"
    assert raw_facts["depositRates[0].additionalInfo"] == record["depositRates"][0]["additionalInfo"]

    assert row["rate_index"] == 1
    assert row["public_rate_disposition"] == "withdrawal_penalty_disclosure"
    assert (row["rate"], row["term_months"], row["interest_payment"], row["taxonomy_path"]) == ("", "", "", "")
    exports = tmp_path / "_exports"
    write_dashboard_cache(exports, "2026-12-02", dataset)
    write_json(exports / "banks-2026-12-02.json", dataset)
    for public_pricing in (False, True):
        core = _compute_payload(exports, archive_snapshot=True, public_rates_enabled=public_pricing)["core"]
        assert core["sections"]["TD"]["rates"] == []
        accounting = payload_accounting([product], [row], public_rates_enabled=public_pricing)
        assert accounting["source_rates"] == accounting["products_without_published_rates"] == 1
        assert accounting["published_rates"] == 0
        assert accounting["exclusions"] == {"no_rate": 1}

    db = tmp_path / "local-cdr.sqlite"
    rebuild_run_db(db, "2026-12-02", dataset)
    assert json.loads(latest_term_deposit_rows(db, "2026-12-02", {}))["rows"] == []
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT count(*) FROM bank_product_facts WHERE canonical_key LIKE 'rate.%'").fetchone()[0] == 0
        assert con.execute(
            "SELECT kind, mapping, value_type, value_text, value_number, source_value_json "
            "FROM bank_product_facts WHERE source_path = 'depositRates[0].rate'"
        ).fetchone() == ("condition", "preserved", "text", "0", None, '"0"')


    compiled = compile_record(record, provider_name="TCU", section="TD",
                              source_url=URL, source_sha256=HASH, checked_at=CHECKED)
    assert compiled["programmes"] == []
    assert compiled["product"]["reasonCodes"] == ["no_public_rates_disclosed"]
    assert compiled["product"]["sourceEvidence"]["sha256"] == HASH
    clean = json.loads(product["details_json"])
    for projection in (criteria_facts, compact_facts):
        facts = projection(clean, product["product_key"])
        assert "rate" not in {fact["kind"] for fact in facts}
        assert any(fact["kind"] == "constraint" for fact in facts)
    result = canonical(record, HASH)
    assert result.rates == ()
    assert result.evidence.pricing_status == PricingStatus.UNKNOWN
    assert result.evidence_refs[0].source_sha256 == HASH


def test_disclosed_zero_interest_account_remains_published(tmp_path):
    border = (FIXTURES / "cdr-canary-2026-09-07/Border Bank-null-detail.json").read_bytes()
    dataset = exported(tmp_path, border, "Savings", "Border Bank")
    row, = dataset["rates"]
    assert row["rate"] == "0"
    assert row["public_rate_disposition"] == "absolute"
    assert payload_accounting(dataset["products"], [row], public_rates_enabled=True)["published_rates"] == 1


@pytest.mark.parametrize("updated_offer", [{"additionalValue": "P1Y"}, {"rate": "0.05"}])
def test_a_separate_offer_keeps_its_source_ordinal(tmp_path, updated_offer):
    # Protocol control: a later source adds an offer alongside the retained notice.
    envelope = json.loads(RAW)
    record = envelope["data"]
    record["depositRates"].append({**record["depositRates"][0], **updated_offer})
    source = json.dumps(envelope).encode()
    sha = hashlib.sha256(source).hexdigest()
    dataset = exported(tmp_path, source)
    excluded, offer = dataset["rates"]
    assert excluded["rate"] == ""
    assert offer["rate_index"] == 2
    assert offer["rate"] == record["depositRates"][1]["rate"]
    assert offer["public_rate_disposition"] == "absolute"
    advertised, = [fact for fact in dataset["product_facts"] if fact["canonical_key"] == "rate.advertised"]
    assert advertised["source_path"] == "depositRates[1].rate"
    assert advertised["value_number"] == float(offer["rate"])

    programme, = compile_record(record, provider_name="TCU", section="TD", source_url=URL,
                                source_sha256=sha, checked_at=CHECKED)["programmes"]
    assert programme["sourceBindings"] == [{"pointer": "/data/depositRates/1", "rateIndex": 2}]
    result = canonical(record, sha)
    assert [entry.source_index for entry in result.rates] == [1]
    assert result.evidence.pricing_status == PricingStatus.COMPLETE
