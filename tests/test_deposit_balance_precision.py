"""Real CDR excerpts bound to the archived 17 December responses."""
from collections import defaultdict
from decimal import Decimal
import json
from pathlib import Path

import pytest

from app_payload_tier_identity import project_core_rate, tier_signature
from cdr_clean_export import append_bank_details
from cdr_deposit_bounds import balance_text, decode_product_detail
from cdr_public_rates_cdr import capture_pricing_source

CASES = json.loads((Path(__file__).parent / "fixtures/deposit-balance-20261217.json").read_bytes())


@pytest.mark.parametrize("key", sorted(CASES))
def test_original_balance_reaches_export_and_core(key):
    item = CASES[key]
    section, source = item["section"], item["fields"]
    tier = source["tiers"][0]
    data = defaultdict(list)
    append_bank_details(data, dict(dataset=section, provider=item["provider"], product_id=item["productId"]),
                        {"depositRates": [source]})
    expected = source["tiers"] if key == "multiple" else [tier]
    assert len(data["rates"]) == len(expected)
    for row, band in zip(data["rates"], expected):
        core = project_core_rate(row, section)
        for wire, raw in [("balance_min", "minimumValue"), ("balance_max", "maximumValue")]:
            if raw in band:
                assert Decimal(str(band[raw])) == Decimal(row[wire]) == Decimal(core[wire])
            else:
                assert row[wire] == "" and wire not in core
        if band.get("maximumValue") == "999999999999.99":
            assert tier_signature(core) != tier_signature({**core, "balance_max": "1000000000000"})


def test_json_numeric_precision_does_not_depend_on_float_decoding():
    # Boundary perturbation of the original numeric Woolworths Team Bank rate.
    item = CASES["numeric"]
    original = json.dumps({"productId": item["productId"], "depositRates": [item["fields"]]})
    token = "1000000.00000000001"
    raw = original.replace('"maximumValue": 1000000.0', '"maximumValue": ' + token).encode()
    assert token.encode() in raw
    export = decode_product_detail(raw)
    captured = json.loads(capture_pricing_source(raw))["record"]
    for product in (export, captured):
        amount, term = product["depositRates"][0]["tiers"]
        assert amount["maximumValue"] == token
        assert term == item["fields"]["tiers"][1] and isinstance(term["minimumValue"], float)


@pytest.mark.parametrize("amount,expected", [
    (0, "0"), ("", ""), ("00100.00", "100"), ("1.00000000000000000001", "1.00000000000000000001"),
    (1e-10, "0.0000000001"), ("1e+12", "1000000000000"), (False, ""), ("NaN", ""),
    ("-Infinity", ""), ("1e999999999", ""), ("1e-999999999", ""), (" ", ""),
])
def test_exact_decimal_and_unknown_are_distinct(amount, expected):
    assert balance_text(amount) == expected
    assert balance_text(expected) == expected


def test_smallest_supported_unit_round_trips():
    text = balance_text("1e-128")
    assert text and Decimal(text) == Decimal("1e-128") and balance_text(text) == text


@pytest.mark.parametrize("token", ["1000000." + "0" * 129, "1e-129", "1e128", "1e-999999999"])
def test_extreme_numeric_amount_cannot_abort_other_products(token):
    item = CASES["numeric"]
    source = json.dumps({"data": {"depositRates": [item["fields"], CASES["td"]["fields"]]}})
    raw = source.replace('"maximumValue": 1000000.0', '"maximumValue": ' + token).encode()
    product = decode_product_detail(raw)["data"]
    assert product["depositRates"][1] == CASES["td"]["fields"]
    original = json.loads(capture_pricing_source(raw))["record"]
    for row in (product, original):
        high = row["depositRates"][0]["tiers"][0]["maximumValue"]
        assert Decimal(str(high)) == Decimal(token)
    if token == "1e-999999999":
        from cdr_public_rates_cdr import _tier_formula
        with pytest.raises(ValueError, match="unsupported_balance_precision"):
            _tier_formula(product["depositRates"][0], "TD", {"componentId": "test"}, "")
