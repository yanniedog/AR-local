"""Bank of Sydney publishes two dollar bands on one CDR term-deposit rate."""
import json
from pathlib import Path

from app_payload_history_projection import digest, project_standard_history_rows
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


def test_multiband_savings_winner_condition_applies_only_to_restricted_band():
    details = {
        "productId": "multi-band-saver",
        "productCategory": "TRANS_AND_SAVINGS_ACCOUNTS",
        "name": "Multi Band Saver",
        "depositRates": [
            {
                "depositRateType": "VARIABLE",
                "rate": "0.05",
                "calculationFrequency": "P1D",
                "applicationFrequency": "P1M",
                "tiers": [
                    {
                        "name": "Winner tier",
                        "unitOfMeasure": "DOLLAR",
                        "minimumValue": 0,
                        "maximumValue": 10000,
                        "rateApplicationMethod": "WHOLE_BALANCE",
                        "additionalInfo": "This promotional rate is available only to winners.",
                        "applicabilityConditions": [
                            {
                                "rateApplicabilityType": "OTHER",
                                "additionalInfo": "Available only to eligible winners.",
                            }
                        ],
                    },
                    {
                        "name": "Ordinary tier",
                        "unitOfMeasure": "DOLLAR",
                        "minimumValue": 10001,
                        "rateApplicationMethod": "WHOLE_BALANCE",
                    },
                ],
            }
        ],
    }
    product = {
        "dataset": "Savings",
        "provider": "Example Bank",
        "product_id": details["productId"],
        "category": details["productCategory"],
        "product_key": f"Example Bank|{details['productId']}|TRANS_AND_SAVINGS_ACCOUNTS|{details['name']}",
        "product_name": details["name"],
    }
    dataset = {"rates": [], "fees": [], "features": [], "eligibility": [], "constraints": []}
    append_bank_details(dataset, product, details)
    assert [(row["rate_index"], row["source_rate_index"], row["account_class"]) for row in dataset["rates"]] == [
        (1, 1, "non_standard"),
        (2, 1, "standard"),
    ]

    tier1_stale = {**dataset["rates"][0], "account_class": "standard"}
    tier2_row = dict(dataset["rates"][1])
    banks = {
        "products": [{**product, "details_json": json.dumps(details)}],
        "rates": [tier1_stale, tier2_row],
    }
    projected, report = project_standard_history_rows(banks, "2026-12-19")
    assert [(row["rate_index"], row["account_class"]) for row in projected] == [
        (1, "non_standard"),
        (2, "standard"),
    ]
    assert report["unknown"] == {}
    assert len(report["changes"]) == 1
    change = report["changes"][0]
    assert change["action"] == "exclude_winner_rate"
    assert change["from_class"] == "standard"
    assert change["to_class"] == "non_standard"
    assert change["source_rates"] == [
        {"index": 1, "sha256": digest(details["depositRates"][0])}
    ]
