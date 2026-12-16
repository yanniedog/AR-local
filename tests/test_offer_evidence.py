"""Use retained public bytes to exercise the additive source references."""
import hashlib
import json
from pathlib import Path

import pytest

from app_payload_details import build_details
from app_payload_offer_evidence import offer_evidence, original_offer_evidence, packed_offer_evidence
from cdr_public_rates_cdr import capture_pricing_source
from cdr_rate_conditions import extract_rate_conditions, occurrence_id, validate_rate_conditions

FIXTURE = Path(__file__).parent / "fixtures/public_rates/anz-term-deposit-cdr-20261014.json"


def product():
    capture = capture_pricing_source(FIXTURE.read_bytes())
    return dict(dataset="TD", product_key="retained", public_pricing_source_json=capture,
                product_id=json.loads(capture)["record"]["productId"])


def test_offer_original_indices_and_all_scopes_have_one_source():
    item = product()
    value = original_offer_evidence(item, None)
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


def test_conflicting_product_keys_cannot_displace_captured_offer_references():
    item = product()
    legacy = dict(item, public_pricing_source_json=None)
    changed = json.loads(FIXTURE.read_bytes())
    changed["data"]["depositRates"].reverse()
    revised = dict(item, public_pricing_source_json=capture_pricing_source(json.dumps(changed).encode()))
    for rows in ([item, revised], [legacy, item], [item, legacy]):
        with pytest.raises(ValueError, match="duplicate product"):
            build_details(rows)


@pytest.mark.parametrize("mutation", ["index", "text", "tier"])
def test_same_digest_cannot_bind_disclosures_to_a_different_offer(mutation):
    item = product()
    conditions = extract_rate_conditions(FIXTURE.read_bytes(), "TD")
    # A subset passes the independent condition schema and occurrence checks.
    entry = next(e for e in conditions["entries"] if "tierSourcePointer" in e)
    conditions["entries"] = [entry]
    item["rate_conditions_json"] = json.dumps(conditions)
    assert build_details([item])["retained"]["offerEvidence"]["sourceSha256"] == conditions["sourceSha256"]
    if mutation == "index":
        entry["rateIndex"] += 1
    elif mutation == "text":
        entry["text"] = entry["text"] + " "
    else:
        entry["tierSourcePointer"] = entry["tierSourcePointer"].replace("/tiers/0", "/tiers/999")
        entry["sourcePointer"] = entry["sourcePointer"].replace("/tiers/0", "/tiers/999")
        entry["id"] = occurrence_id(conditions["sourceSha256"], entry["sourcePointer"])
    validate_rate_conditions(conditions)
    item["rate_conditions_json"] = json.dumps(conditions)
    with pytest.raises(ValueError, match="offer condition"):
        build_details([item])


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


@pytest.mark.parametrize("bad, expected", [(None, "null"), ("", "malformed"), ({}, "malformed")])
def test_invalid_rate_collection_preserves_failure(bad, expected):
    raw = json.loads(FIXTURE.read_bytes())
    record = raw.get("data", raw)
    record["depositRates"] = bad
    item = dict(product(), public_pricing_source_json=capture_pricing_source(json.dumps(raw).encode()))
    value = offer_evidence(item, None)
    assert value["entries"] == [] and value["collectionState"] == expected
    assert value["invalidCollection"].endswith("/depositRates")
    del record["depositRates"]
    item["public_pricing_source_json"] = capture_pricing_source(json.dumps(raw).encode())
    assert offer_evidence(item, None) is None


def test_malformed_collection_of_tiers_differs_from_null_and_absent():
    raw = json.loads(FIXTURE.read_bytes())
    rates = raw.get("data", raw)["depositRates"]
    rates[0]["tiers"] = {}
    rates[1]["tiers"] = None
    rates[2].pop("tiers", None)
    rates.insert(0, None)
    item = dict(product(), public_pricing_source_json=capture_pricing_source(json.dumps(raw).encode()))
    value = offer_evidence(item, None)
    assert value["invalidRatePointers"][0].endswith("/depositRates/0")
    bad, blank, missing = value["entries"][:3]
    assert bad["tiers"] is None and "tiers" in bad["invalidFields"]
    assert blank["tiers"] is None and "invalidFields" not in blank
    assert missing["tiers"] == [] and "invalidFields" not in missing


def test_long_disclosure_has_an_independent_bound():
    raw = json.loads(FIXTURE.read_bytes())
    first = raw.get("data", raw)["depositRates"][0]
    first.update(additionalValue="x" * 16_384, currency="x" * 257)
    item = dict(product(), public_pricing_source_json=capture_pricing_source(json.dumps(raw).encode()))
    value = offer_evidence(item, None)["entries"][0]
    assert value["additionalValue"] == first["additionalValue"]
    assert value["invalidFields"] == ["currency"]
    first["additionalValue"] += "x"
    item["public_pricing_source_json"] = capture_pricing_source(json.dumps(raw).encode())
    assert "additionalValue" in offer_evidence(item, None)["entries"][0]["invalidFields"]


def test_excessive_evidence_never_silently_truncates(monkeypatch):
    monkeypatch.setattr("app_payload_offer_evidence.MAX_EVIDENCE_BYTES", 300)
    with pytest.raises(ValueError, match="budget"):
        offer_evidence(product(), None)


def test_wire_record_preserves_all_occurrences_at_their_original_coordinates():
    rate_fields = ("rate", "comparisonRate", "currency", "applicationType", "applicationFrequency",
                   "calculationFrequency", "additionalValue", "depositRateType", "lendingRateType")
    tier_fields = ("minimumValue", "maximumValue", "currency", "unitOfMeasure", "rateApplicationMethod")

    def decode(values, fields):
        mask, *rest = values
        names = [key for index, key in enumerate(fields) if mask & (1 << index)]
        assert len(names) == len(rest)
        return dict(zip(names, rest))

    item = product()
    expected = original_offer_evidence(item, None)
    wire = build_details([item])["retained"]["offerEvidence"]
    assert wire["schemaVersion"] == 2 and wire["sourceSha256"] == expected["sourceSha256"]
    assert wire["count"] == len(wire["entries"]) == len(expected["entries"])
    for i, ((index, rate, count, bands), original) in enumerate(zip(wire["entries"], expected["entries"])):
        assert index == i and count == len(bands)
        assert [band[0] for band in bands] == list(range(count))
        pointer = f"{wire['path']}/{i}"
        tiers = [dict(tierSourcePointer=f"{pointer}/tiers/{j}", **decode(band[1:], tier_fields))
                 for j, band in enumerate(bands)]
        assert original == dict(rateSourcePointer=pointer, rateIndex=i + 1, rateFamily="deposit",
                                tiers=tiers, **decode(rate, rate_fields))


def test_presence_bits_distinguish_absent_null_blank_and_zero():
    raw = json.loads(FIXTURE.read_bytes())
    rate = raw["data"]["depositRates"][0]
    rate["tiers"] = [{}, {"maximumValue": None}, {"minimumValue": ""},
                     {"minimumValue": 0, "maximumValue": "", "currency": "USD"}]
    item = dict(product(), public_pricing_source_json=capture_pricing_source(json.dumps(raw).encode()))
    value = offer_evidence(item, None)
    assert value["schemaVersion"] == 2
    assert value["entries"][0][3] == [[0, 0], [1, 2, None], [2, 1, ""], [3, 7, "0", "", "USD"]]


def test_never_elide_sparse_pointers_or_unrecognised_fields():
    for kind in ("tier", "ordinal", "sparse", "unknown", "extra", "family"):
        envelope = original_offer_evidence(product(), None)
        entry = next(row for row in envelope["entries"] if row["tiers"])
        if kind == "tier":
            entry["tiers"][0]["tierSourcePointer"] += "/0"
        elif kind == "ordinal":
            entry["rateIndex"] += 1
        elif kind == "sparse":
            envelope["invalidRatePointers"] = ["/data/depositRates/99"]
        elif kind == "unknown":
            entry["tiers"][0]["unreviewed"] = "USD"
        elif kind == "extra":
            entry["extra"] = None
        else:
            entry["rateFamily"] = "lending"
        assert packed_offer_evidence(envelope) is envelope
