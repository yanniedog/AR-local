"""Bank of Sydney publishes two dollar bands on one CDR term-deposit rate."""
import json
from pathlib import Path

from cdr_clean_export import append_bank_details
from cdr_deposit_band_expand import expandable_band_variants, published_rate_slots, source_rate_position
from cdr_ribbon_normalize import ribbon_columns_for_bank_rate_row

CASES = json.loads((Path(__file__).parent / "fixtures/deposit-balance-20261217.json").read_bytes())
EUR_DUAL_BAND = CASES["multiple"]["fields"]
TD_SINGLE_BAND = CASES["td"]["fields"]


def test_dual_dollar_bands_expand_without_inventing_a_rate():
    variants = expandable_band_variants(EUR_DUAL_BAND)
    assert [variant["tiers"][0]["minimumValue"] for variant in variants] == ["100000", "250000"]
    assert all(variant["rate"] == EUR_DUAL_BAND["rate"] for variant in variants)
    rows = []
    for variant in variants:
        row = ribbon_columns_for_bank_rate_row("TD", "deposit", {"term": EUR_DUAL_BAND["additionalValue"]}, variant)
        rows.append((row["balance_min"], row["balance_max"]))
    assert rows == [("100000", "249999"), ("250000", "")]


def test_overlapping_or_inverted_bands_are_not_expanded():
    overlapping = {**EUR_DUAL_BAND, "tiers": [
        {**EUR_DUAL_BAND["tiers"][0], "minimumValue": "100000", "maximumValue": "260000"},
        EUR_DUAL_BAND["tiers"][1],
    ]}
    inverted = {**EUR_DUAL_BAND, "tiers": [
        EUR_DUAL_BAND["tiers"][0],
        {**EUR_DUAL_BAND["tiers"][1], "maximumValue": "0"},
    ]}
    assert expandable_band_variants(overlapping) is None
    assert expandable_band_variants(inverted) is None


def test_malformed_maximum_is_not_treated_as_unbounded():
    malformed = {**EUR_DUAL_BAND, "tiers": [
        {**EUR_DUAL_BAND["tiers"][0], "maximumValue": "not-a-number"},
        EUR_DUAL_BAND["tiers"][1],
    ]}
    assert expandable_band_variants(malformed) is None


def test_published_slots_keep_the_first_band_on_the_cdr_index():
    items = [TD_SINGLE_BAND, EUR_DUAL_BAND]
    slots = published_rate_slots(items, "deposit", lambda item: item)
    assert [(rate_index, source_index) for rate_index, source_index, _, _ in slots] == [
        (1, 1), (2, 2), (3, 2)]
    assert source_rate_position({"rate_index": 3, "source_rate_index": 2}) == 2


def test_export_publishes_both_bank_of_sydney_bands():
    item = CASES["multiple"]
    dataset = {"rates": [], "fees": [], "features": [], "eligibility": [], "constraints": []}
    rec = {"productId": item["productId"], "productCategory": "TERM_DEPOSITS",
           "name": item["productId"], "depositRates": [item["fields"]]}
    append_bank_details(dataset, {"dataset": item["section"], "provider": item["provider"],
                                  "product_id": item["productId"],
                                  "product_key": f"{item['provider']}|{item['productId']}|TERM_DEPOSITS|{item['productId']}",
                                  "product_name": item["productId"]}, rec)
    published = [(row["rate_index"], row["source_rate_index"], row["balance_min"], row["balance_max"], row["rate"])
                 for row in dataset["rates"]]
    assert published == [(1, 1, "100000", "249999", "0.0001"), (2, 1, "250000", "", "0.0001")]
