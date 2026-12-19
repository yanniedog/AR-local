"""Selected public rows from the 3 December export, before the TD normalization change."""
import copy
import hashlib
import json
import time
from pathlib import Path

import pytest

from app_payload_history_projection import RetainedPrices, payable_rows, project_standard_history_rows
from app_payload_retained_term import _old_months
from cdr_quality_accounting import audit_rows
from cdr_taxonomy import classify_bank_rate_row


def retained():
    fixture = Path(__file__).parent / "fixtures/public_rates/retained-terms-20261203.json"
    raw = fixture.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "337e2dc62e516bdfa803925f08bd391129b55d846e7fa82d752d7f70dbb5c0e8"
    cases = json.loads(raw)["items"]
    return [case["product"] for case in cases], [case["rate"] for case in cases]


def test_restore_compound_term_day_term_and_verified_penalty():
    products, rows = retained()
    before = copy.deepcopy((products, rows))
    changes = []
    projected = payable_rows(products, rows, changes=changes)
    alex, negotiated, penalty = projected
    assert (alex["term"], alex["term_months"], alex["interest_payment"]) == ("P1Y6M", "18", "annually")
    assert (negotiated["term"], negotiated["term_months"], negotiated["rate"]) == ("P1D", "", "0")
    assert penalty["public_rate_disposition"] == "withdrawal_penalty_disclosure"
    assert penalty["rate"] == penalty["taxonomy_path"] == penalty["interest_payment"] == ""
    assert all(r["taxonomy_path"] == classify_bank_rate_row("TD", r, r) for r in (alex, negotiated))
    assert (products, rows) == before
    assert payable_rows(products, projected) == projected
    assert len(changes) == 3
    assert (changes[0]["from_term_months"], changes[0]["to_term_months"]) == ("12", "18")
    assert changes[2]["source_pointer"] == "/data/depositRates/0"
    assert changes[2]["action"] == "exclude_withdrawal_penalty"
    receipt = audit_rows(products, rows)
    assert receipt["accounting"]["published_rates"] == 2
    assert receipt["accounting"]["exclusions"] == {"no_rate": 1}
    assert not receipt["missing_taxonomy_rows"]


def test_both_history_paths_use_only_the_same_observation():
    products, rows = retained()
    reference = payable_rows(products, rows)
    stream = RetainedPrices()
    for product in products:
        stream.consume(product)
    assert stream.apply(rows, day="2026-12-03") == reference
    history = project_standard_history_rows({"products": products, "rates": rows}, "2026-12-03")
    assert history[0][2] == reference[2]
    assert history[0][1]["rate"] == "0"
    assert [change["action"] for change in history[1]["changes"]] == ["exclude_withdrawal_penalty"]


@pytest.mark.parametrize("index,field,value", [
    (0, "term", "P1Y"), (0, "term_months", "11"), (0, "rate", "0.04"),
    (1, "term_months", "1"), (1, "rate", "0.01"), (2, "rate", "0.01"),
    (2, "public_rate_disposition", "range"), (2, "application_frequency", "P12M"),
    (2, "balance_min", "1000"), (2, "taxonomy_path", "OTHER"),
    (0, "account_class", "standard"),
])
def test_term_replay_never_accepts_an_unrelated_change(index, field, value):
    products, rows = retained()
    rows[index][field] = value
    if field == "term_months":
        rows[index]["taxonomy_path"] = classify_bank_rate_row("TD", rows[index], rows[index])
    with pytest.raises(ValueError, match="Unresolved retained deposit"):
        payable_rows(products, rows)


@pytest.mark.parametrize("index,field,value", [
    (0, "product_id", "wrong"),
    (0, "product_name", "Wrong Product"),
    (0, "rate", "0.09"),
    (0, "balance_min", "999999"),
    (0, "account_class", "standard"),
    (0, "taxonomy_path", "OTHER"),
    (1, "account_class", "non_standard"),
    (1, "account_class", ""),
    (2, "product_id", "wrong"),
    (2, "public_rate_disposition", "absolute"),
    (2, "account_class", "non_standard"),
    (2, "taxonomy_path", "OTHER"),
])
def test_unchanged_row_still_verifies_source_fields_and_eligibility(index, field, value):
    products, rows = retained()
    projected = payable_rows(products, rows)
    projected[index][field] = value
    with pytest.raises(ValueError, match="Unresolved retained deposit"):
        payable_rows(products, projected)


def test_legacy_months_match_handles_long_digit_strings_quickly():
    assert _old_months("18 MONTHS") == 18
    assert _old_months("365 DAYS") == 12
    assert _old_months("2 YEARS") == 24
    with pytest.raises(ValueError, match="Unresolved retained deposit term"):
        _old_months("123456789 MONTH")
    for text in ("1" * 100000, "1" * 50000 + " " * 50000):
        started = time.monotonic()
        assert _old_months(text) is None
        assert time.monotonic() - started < 1.0


def test_history_keeps_term_correction_evidence_for_zero_product_sibling():
    products, rows = retained()
    alex_product, alex_row = copy.deepcopy(products[0]), copy.deepcopy(rows[0])
    tcu_product, tcu_row = copy.deepcopy(products[2]), copy.deepcopy(rows[2])
    detail = json.loads(tcu_product["details_json"])
    capture = json.loads(tcu_product["public_pricing_source_json"])
    alex_source = json.loads(alex_product["public_pricing_source_json"])["record"]["depositRates"][7]
    detail["depositRates"].append(copy.deepcopy(alex_source))
    capture["record"]["depositRates"].append(copy.deepcopy(alex_source))
    tcu_product["details_json"] = json.dumps(detail)
    tcu_product["public_pricing_source_json"] = json.dumps(capture)
    sibling = {
        **alex_row,
        "provider": tcu_product["provider"],
        "product_id": tcu_product["product_id"],
        "product_name": tcu_product["product_name"],
        "product_key": tcu_product["product_key"],
        "category": tcu_product["category"],
        "account_class": tcu_row["account_class"],
        "rate_index": 2,
    }
    sibling["taxonomy_path"] = classify_bank_rate_row("TD", sibling, sibling)
    projected_rows, report = project_standard_history_rows(
        {"products": [tcu_product], "rates": [tcu_row, sibling]}, "2026-12-03"
    )
    assert projected_rows[0]["public_rate_disposition"] == "withdrawal_penalty_disclosure"
    assert (projected_rows[1]["term_months"], projected_rows[1]["interest_payment"]) == ("18", "annually")
    assert [change["action"] for change in report["changes"]] == [
        "exclude_withdrawal_penalty",
        "reconcile_deposit_term",
    ]
