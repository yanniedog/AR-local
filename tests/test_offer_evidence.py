"""Use retained public bytes to exercise the additive source references."""
import hashlib
import json
from pathlib import Path

import pytest

from app_payload_details import build_details
from app_payload_offer_evidence import offer_evidence
from cdr_public_rates_cdr import capture_pricing_source

FIXTURE = Path(__file__).parent / "fixtures/public_rates/anz-term-deposit-cdr-20261014.json"


def product():
    capture = capture_pricing_source(FIXTURE.read_bytes())
    return dict(dataset="TD", product_key="retained", public_pricing_source_json=capture,
                product_id=json.loads(capture)["record"]["productId"])


def test_offer_original_indices_and_all_scopes_have_one_source():
    item = product()
    value = build_details([item])["retained"]["offerEvidence"]
    assert value["sourceSha256"] == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    record = json.loads(item["public_pricing_source_json"])["record"]
    assert len(value["entries"]) == len(record["depositRates"]) > 0
    for i, (row, entry) in enumerate(zip(record["depositRates"], value["entries"])):
        assert entry["rateSourcePointer"].endswith(f"/depositRates/{i}")
        assert entry["rateIndex"] == i + 1
        assert entry["rate"] == row["rate"]
        assert entry.get("applicationFrequency") == row.get("applicationFrequency")
        assert entry.get("calculationFrequency") == row.get("calculationFrequency")
        assert len(entry["tiers"]) == len(row.get("tiers", []))
        for tier_index, band in enumerate(entry["tiers"]):
            assert band["tierSourcePointer"] == entry["rateSourcePointer"] + f"/tiers/{tier_index}"
            assert band.get("minimumValue") == row["tiers"][tier_index].get("minimumValue")
            assert band.get("maximumValue") == row["tiers"][tier_index].get("maximumValue")


def test_no_legacy_backfill_or_cross_product_substitution():
    item = product()
    assert offer_evidence({}, None) is None
    with pytest.raises(ValueError, match="source"):
        offer_evidence(dict(item, product_id="different"), None)
    with pytest.raises(ValueError, match="source"):
        offer_evidence(item, {"sourceSha256": "0" * 64})


def test_malformed_entries_do_not_shift_ordinals_or_invent_bounds():
    raw = json.loads(FIXTURE.read_bytes())
    rates = raw.get("data", raw)["depositRates"]
    rates.insert(0, None)
    rates[1]["tiers"] = [None, {"minimumValue": "", "maximumValue": "0", "currency": "GBP"}]
    rates[1]["currency"] = "GBP"
    item = dict(product(), public_pricing_source_json=capture_pricing_source(json.dumps(raw).encode()))
    quote = offer_evidence(item, None)["entries"][0]
    assert quote["rateIndex"] == 1 and quote["rateSourcePointer"].endswith("/depositRates/1")
    assert quote["currency"] == "GBP"
    invalid, band = quote["tiers"]
    assert invalid["invalid"] and band["minimumValue"] == "" and band["maximumValue"] == "0"
    assert band["tierSourcePointer"].endswith("/tiers/1")


def test_numeric_cdr_bounds_are_decimal_text_and_boolean_is_not_a_price():
    raw = json.loads(FIXTURE.read_bytes())
    first = raw.get("data", raw)["depositRates"][0]
    first["tiers"] = [{"minimumValue": 0, "maximumValue": 3.5}, {"minimumValue": False}]
    item = dict(product(), public_pricing_source_json=capture_pricing_source(json.dumps(raw).encode()))
    numeric, invalid = offer_evidence(item, None)["entries"][0]["tiers"]
    assert (numeric["minimumValue"], numeric["maximumValue"]) == ("0", "3.5")
    assert "minimumValue" not in invalid and invalid["invalidFields"] == ["minimumValue"]


def test_excessive_evidence_never_silently_truncates(monkeypatch):
    monkeypatch.setattr("app_payload_offer_evidence.MAX_EVIDENCE_BYTES", 300)
    with pytest.raises(ValueError, match="budget"):
        offer_evidence(product(), None)
