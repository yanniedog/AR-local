"""Bank of Sydney publishes two dollar bands on one CDR term-deposit rate."""
from cdr_clean_export import append_bank_details
from cdr_deposit_band_expand import expandable_band_variants, published_rate_slots, source_rate_position
from cdr_ribbon_normalize import ribbon_columns_for_bank_rate_row


USD_DUAL_BAND = {
    "depositRateType": "FIXED",
    "rate": "0.0002",
    "applicationType": "MATURITY",
    "applicationFrequency": "P2M",
    "additionalValue": "P2M",
    "tiers": [
        {"name": "50000 to 99999", "unitOfMeasure": "DOLLAR", "minimumValue": "50000",
         "maximumValue": "99999", "rateApplicationMethod": "WHOLE_BALANCE"},
        {"name": "5000 to 49999", "unitOfMeasure": "DOLLAR", "minimumValue": "5000",
         "maximumValue": "49999", "rateApplicationMethod": "WHOLE_BALANCE"},
    ],
}


def test_dual_dollar_bands_expand_without_inventing_a_rate():
    variants = expandable_band_variants(USD_DUAL_BAND)
    assert [variant["tiers"][0]["minimumValue"] for variant in variants] == ["50000", "5000"]
    assert all(variant["rate"] == "0.0002" for variant in variants)
    rows = []
    for variant in variants:
        row = ribbon_columns_for_bank_rate_row("TD", "deposit", {"term": "P2M"}, variant)
        rows.append((row["balance_min"], row["balance_max"]))
    assert rows == [("50000", "99999"), ("5000", "49999")]


def test_overlapping_or_inverted_bands_are_not_expanded():
    overlapping = {**USD_DUAL_BAND, "tiers": [
        {**USD_DUAL_BAND["tiers"][0], "minimumValue": "5000", "maximumValue": "60000"},
        USD_DUAL_BAND["tiers"][1],
    ]}
    inverted = {**USD_DUAL_BAND, "tiers": [
        USD_DUAL_BAND["tiers"][0],
        {**USD_DUAL_BAND["tiers"][1], "maximumValue": "0"},
    ]}
    assert expandable_band_variants(overlapping) is None
    assert expandable_band_variants(inverted) is None


def test_published_slots_keep_the_first_band_on_the_cdr_index():
    items = [
        {"depositRateType": "FIXED", "rate": "0.001", "additionalValue": "P3M",
         "tiers": [{"unitOfMeasure": "DOLLAR", "minimumValue": "100000", "maximumValue": "249999",
                    "rateApplicationMethod": "WHOLE_BALANCE"}]},
        USD_DUAL_BAND,
    ]
    slots = published_rate_slots(items, "deposit", lambda item: item)
    assert [(rate_index, source_index) for rate_index, source_index, _, _ in slots] == [
        (1, 1), (2, 2), (3, 2)]
    assert source_rate_position({"rate_index": 3, "source_rate_index": 2}) == 2


def test_export_publishes_both_bank_of_sydney_bands():
    dataset = {"rates": [], "fees": [], "features": [], "eligibility": [], "constraints": []}
    rec = {"productId": "usd_term_deposit", "productCategory": "TERM_DEPOSITS",
           "name": "USD Term Deposit", "depositRates": [USD_DUAL_BAND]}
    append_bank_details(dataset, {"dataset": "TD", "provider": "Bank of Sydney",
                                  "product_id": "usd_term_deposit",
                                  "product_key": "Bank of Sydney|usd_term_deposit|TERM_DEPOSITS|USD Term Deposit",
                                  "product_name": "USD Term Deposit"}, rec)
    published = [(row["rate_index"], row["source_rate_index"], row["balance_min"], row["balance_max"], row["rate"])
                 for row in dataset["rates"]]
    assert published == [(1, 1, "50000", "99999", "0.0002"), (2, 1, "5000", "49999", "0.0002")]
