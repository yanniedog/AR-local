"""Selected public rows from the 3 December export, before the TD normalization change."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from app_payload_history_projection import RetainedPrices, payable_rows, project_standard_history_rows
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
])
def test_term_replay_never_accepts_an_unrelated_change(index, field, value):
    products, rows = retained()
    rows[index][field] = value
    if field == "term_months":
        rows[index]["taxonomy_path"] = classify_bank_rate_row("TD", rows[index], rows[index])
    with pytest.raises(ValueError, match="Unresolved retained deposit"):
        payable_rows(products, rows)
