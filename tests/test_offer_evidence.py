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


def published(item, tmp_path):
    path = tmp_path / "banks/TD/ANZ/savings/term/product-detail.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(item["source"])
    row = dict(item, source_file="/old/runs/day/banks/TD/ANZ/savings/term/product-detail.json", provider="ANZ")
    return build_details([row], exports=tmp_path / "_exports")


def product(source=None):
    source = source or FIXTURE.read_bytes()
    capture = capture_pricing_source(source)
    return dict(source=source, dataset="TD", product_key="retained", public_pricing_source_json=capture,
                product_id=json.loads(capture)["record"]["productId"])


def test_offer_original_indices_and_all_scopes_have_one_source():
    item = product()
    value = original_offer_evidence(item, None, source=item["source"])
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
    assert offer_evidence({}, None, source=FIXTURE.read_bytes()) is None
    with pytest.raises(ValueError, match="source"):
        offer_evidence(dict(item, product_id="different"), None, source=item["source"])
    with pytest.raises(ValueError, match="source"):
        offer_evidence(item, {"sourceSha256": "0" * 64}, source=item["source"])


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
def test_same_digest_cannot_bind_disclosures_to_a_different_offer(mutation, tmp_path):
    item = product()
    conditions = extract_rate_conditions(FIXTURE.read_bytes(), "TD")
    # A subset passes the independent condition schema and occurrence checks.
    entry = next(e for e in conditions["entries"] if "tierSourcePointer" in e)
    conditions["entries"] = [entry]
    item["rate_conditions_json"] = json.dumps(conditions)
    assert published(item, tmp_path)["retained"]["offerEvidence"]["sourceSha256"] == conditions["sourceSha256"]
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
        published(item, tmp_path)


def test_malformed_entries_do_not_shift_ordinals_or_invent_bounds():
    raw = json.loads(FIXTURE.read_bytes())
    rates = raw.get("data", raw)["depositRates"]
    rates.insert(0, None)
    rates[1]["tiers"] = [None, {"minimumValue": "", "maximumValue": "0", "currency": "GBP"}]
    rates[1]["currency"] = "GBP"
    item = product(json.dumps(raw).encode())
    quote = offer_evidence(item, None, source=item["source"])["entries"][0]
    assert quote["rateIndex"] == 1 and quote["rateSourcePointer"].endswith("/depositRates/1")
    assert quote["currency"] == "GBP"
    invalid, band = quote["tiers"]
    assert invalid["invalid"] and band["minimumValue"] == "" and band["maximumValue"] == "0"
    assert band["tierSourcePointer"].endswith("/tiers/1")


def test_numeric_cdr_bounds_are_decimal_text_and_boolean_is_not_a_price():
    raw = json.loads(FIXTURE.read_bytes())
    first = raw.get("data", raw)["depositRates"][0]
    first["tiers"] = [{"minimumValue": 0, "maximumValue": 3.5}, {"minimumValue": False}]
    item = product(json.dumps(raw).encode())
    numeric, invalid = offer_evidence(item, None, source=item["source"])["entries"][0]["tiers"]
    assert (numeric["minimumValue"], numeric["maximumValue"]) == ("0", "3.5")
    assert "minimumValue" not in invalid and invalid["invalidFields"] == ["minimumValue"]


@pytest.mark.parametrize("bad, expected", [(None, "null"), ("", "malformed"), ({}, "malformed")])
def test_invalid_rate_collection_preserves_failure(bad, expected):
    raw = json.loads(FIXTURE.read_bytes())
    record = raw.get("data", raw)
    record["depositRates"] = bad
    item = product(json.dumps(raw).encode())
    value = offer_evidence(item, None, source=item["source"])
    assert value["entries"] == [] and value["collectionState"] == expected
    assert value["invalidCollection"].endswith("/depositRates")
    del record["depositRates"]
    item = product(json.dumps(raw).encode())
    assert offer_evidence(item, None, source=item["source"]) is None


def test_malformed_collection_of_tiers_differs_from_null_and_absent():
    raw = json.loads(FIXTURE.read_bytes())
    rates = raw.get("data", raw)["depositRates"]
    rates[0]["tiers"] = {}
    rates[1]["tiers"] = None
    rates[2].pop("tiers", None)
    rates.insert(0, None)
    item = product(json.dumps(raw).encode())
    value = offer_evidence(item, None, source=item["source"])
    assert value["invalidRatePointers"][0].endswith("/depositRates/0")
    bad, blank, missing = value["entries"][:3]
    assert bad["tiers"] is None and "tiers" in bad["invalidFields"]
    assert blank["tiers"] is None and "invalidFields" not in blank
    assert missing["tiers"] == [] and "invalidFields" not in missing


def test_long_disclosure_has_an_independent_bound():
    raw = json.loads(FIXTURE.read_bytes())
    first = raw.get("data", raw)["depositRates"][0]
    first.update(additionalValue="x" * 16_384, currency="x" * 257)
    item = product(json.dumps(raw).encode())
    value = offer_evidence(item, None, source=item["source"])["entries"][0]
    assert value["additionalValue"] == first["additionalValue"]
    assert value["invalidFields"] == ["currency"]
    first["additionalValue"] += "x"
    item = product(json.dumps(raw).encode())
    assert "additionalValue" in offer_evidence(item, None, source=item["source"])["entries"][0]["invalidFields"]


def test_excessive_evidence_never_silently_truncates(monkeypatch):
    monkeypatch.setattr("app_payload_offer_evidence.MAX_EVIDENCE_BYTES", 300)
    with pytest.raises(ValueError, match="budget"):
        offer_evidence(product(), None, source=FIXTURE.read_bytes())


def test_wire_record_preserves_all_occurrences_at_their_original_coordinates(tmp_path):
    rate_fields = ("rate", "comparisonRate", "currency", "applicationType", "applicationFrequency",
                   "calculationFrequency", "additionalValue", "depositRateType", "lendingRateType")
    tier_fields = ("minimumValue", "maximumValue", "currency", "unitOfMeasure", "rateApplicationMethod")

    def decode(values, fields):
        mask, *rest = values
        names = [key for index, key in enumerate(fields) if mask & (1 << index)]
        assert len(names) == len(rest)
        return dict(zip(names, rest))

    item = product()
    expected = original_offer_evidence(item, None, source=item["source"])
    wire = published(item, tmp_path)["retained"]["offerEvidence"]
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
    item = product(json.dumps(raw).encode())
    value = offer_evidence(item, None, source=item["source"])
    assert value["schemaVersion"] == 2
    assert value["entries"][0][3] == [[0, 0], [1, 2, None], [2, 1, ""], [3, 7, "0", "", "USD"]]


def test_never_elide_sparse_pointers_or_unrecognised_fields():
    for kind in ("tier", "ordinal", "sparse", "unknown", "extra", "family"):
        envelope = original_offer_evidence(product(), None, source=FIXTURE.read_bytes())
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


def test_capture_cannot_supply_a_price_under_an_unchanged_digest(tmp_path):
    item = product()
    capture = json.loads(item["public_pricing_source_json"])
    capture["record"]["depositRates"][0]["rate"] = "0"
    item["public_pricing_source_json"] = json.dumps(capture)
    with pytest.raises(ValueError, match="source record"):
        published(item, tmp_path)
    with pytest.raises(ValueError, match="source hash"):
        published(dict(product(), source=FIXTURE.read_bytes() + b"\n"), tmp_path)


def test_id_fallback_uses_raw_record_and_export_normalization(tmp_path):
    data = json.loads(FIXTURE.read_bytes())
    record = data["data"]
    original = record.pop("productId")
    record["id"] = "  " + original + "   "
    source = json.dumps(data).encode()
    item = dict(product(), source=source, public_pricing_source_json=capture_pricing_source(source))
    assert published(item, tmp_path)["retained"]["offerEvidence"]["sourceSha256"] == hashlib.sha256(source).hexdigest()
    with pytest.raises(ValueError, match="source identity"):
        published(dict(item, product_id="unrelated"), tmp_path)


def test_numeric_tokens_are_read_from_original_bytes_not_the_rounded_capture(tmp_path):
    raw = json.loads(FIXTURE.read_bytes())
    first = raw["data"]["depositRates"][0]
    first.update(rate="Q_RATE", comparisonRate="Q_CMP", tiers=[{"minimumValue": "Q_MIN", "maximumValue": "Q_MAX"}])
    raw["data"]["depositRates"].insert(0, None)
    source = json.dumps(raw)
    values = ("0.1234567890123456789", "0.0155555555555555555", "1.234567890123456789", "999999999999999.99")
    for key, token in zip(("RATE", "CMP", "MIN", "MAX"), values):
        source = source.replace('"Q_' + key + '"', token)
    offer = published(product(source.encode()), tmp_path)["retained"]["offerEvidence"]["entries"][0]
    band = offer["tiers"][0]
    assert (offer["rate"], offer["comparisonRate"], band["minimumValue"], band["maximumValue"]) == values


def test_export_only_and_path_escape_cannot_fabricate_provenance(tmp_path):
    assert build_details([product()])["retained"]["offerEvidenceStatus"] == "retained_source_unavailable"
    item = dict(product(), provider="ANZ", source_file="/old/banks/TD/ANZ/missing/term/product-detail.json")
    detail = build_details([item], exports=tmp_path / "_exports")["retained"]
    assert "offerEvidence" not in detail and "offerTerms" not in detail
    assert detail["offerEvidenceStatus"] == "retained_source_unavailable"
    for path in ("banks/TD/ANZ/../term/product-detail.json", "banks/TD/another/ANZ/term/product-detail.json",
                 "/outside/TD/ANZ/foo/term/product-detail.json"):
        with pytest.raises(ValueError, match="source path"):
            build_details([dict(item, source_file=path)], exports=tmp_path / "_exports")


@pytest.mark.parametrize("sparse", [False, True])
def test_structured_terms_share_the_same_ordinal_and_tier_scope(tmp_path, sparse):
    from app_payload_core_budget import gzip_core
    import gzip

    raw = json.loads(FIXTURE.read_bytes())
    rates = raw["data"]["depositRates"]
    first = rates[0]
    term = {"rateApplicabilityType": "OTHER", "additionalValue": "0.50"}
    first.update(loanPurpose="INVESTMENT", repaymentType="INTEREST_ONLY", interestPaymentDue="IN_ADVANCE",
                 paymentTiming="UPFRONT", paymentFrequency="P1M", applicabilityConditions=[term],
                 tiers=[{"applicabilityConditions": None}, {"applicabilityConditions": []}, {"applicabilityConditions": term}])
    rates.insert(1, first.copy())
    if sparse:
        rates.insert(0, None)
    details = published(product(json.dumps(raw).encode()), tmp_path)
    evidence, terms = (details["retained"][key] for key in ("offerEvidence", "offerTerms"))
    assert evidence["schemaVersion"] == (1 if sparse else 2)
    assert terms["sourceSha256"] == evidence["sourceSha256"]
    assert len(terms["slots"]) == len(evidence["entries"])
    assert terms["slots"][0:2] == [0, 0]
    if sparse:
        assert evidence["entries"][0]["rateSourcePointer"].endswith("/1")
    rate, bands = terms["values"][0]
    assert rate == {key: first[key] for key in ("loanPurpose", "repaymentType", "interestPaymentDue",
                                                "paymentTiming", "paymentFrequency", "applicabilityConditions")}
    assert bands == first["tiers"]
    wire = gzip_core(details, offer_details=True)
    assert json.loads(gzip.decompress(wire)) == details and wire == gzip_core(details, offer_details=True)
    with pytest.raises(ValueError, match="Decoded mobile"):
        gzip_core(details, offer_details=True, max_decoded=1)


def test_referenced_terms_cannot_expand_beyond_the_product_limit(tmp_path):
    raw = json.loads(FIXTURE.read_bytes())
    first = raw["data"]["depositRates"][0]
    first["applicabilityConditions"] = [{"additionalInfo": "a" * 16000}]
    raw["data"]["depositRates"] = [first] * 70
    with pytest.raises(ValueError, match="terms exceed"):
        published(product(json.dumps(raw).encode()), tmp_path)
