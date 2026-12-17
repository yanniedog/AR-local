"""Stored TD labels compared against the captured 17 December public disclosures."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from app_payload_history_projection import RetainedPrices, payable_rows
from cdr_quality_accounting import rate_rows_digest
from cdr_clean_export import parse_banks_run
from cdr_taxonomy import classify_bank_rate_row

FIXTURES = Path(__file__).parent / "fixtures/public_rates"
CASES = [
    ("defence", "Defence Bank", 1, "unknown", "at_maturity",
     "0aeb706acece8645b8c26cce7edbf9bbd5bc89a05f41f75e6db235836b8a3751"),
    ("boq", "Bank of Queensland Limited", 26, "monthly", "unknown",
     "9a22480c9675cc2947e6dc15045fa4f7fd9bec2e07719343f41ed8318598b195"),
]


def retained(tmp_path, example=CASES[0]):
    name, provider, ordinal, old, expected, sha = example
    raw = (FIXTURES / f"{name}-terms-20261217.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == sha
    path = tmp_path / "banks/TD" / provider / "terms/product-detail.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    result = parse_banks_run(tmp_path)
    row = result["rates"][ordinal - 1]
    assert row["rate_index"] == ordinal and row["interest_payment"] == expected
    current = row.copy()
    row["interest_payment"] = old
    row["taxonomy_path"] = classify_bank_rate_row("TD", row, row)
    return result["products"], [row], current


@pytest.mark.parametrize("example", CASES)
def test_rebuild_core_and_streaming_history_from_selected_capture_without_mutation(tmp_path, example):
    products, rates, current = retained(tmp_path, example)
    original = copy.deepcopy((products, rates))
    assert payable_rows(products, rates) == [current]
    assert payable_rows(products, [current]) == [current]
    stream, changes = RetainedPrices(), []
    stream.consume(products[0])
    history = stream.apply(rates, changes=changes, day="2026-12-17")
    assert history == [current] and len(changes) == 1
    change = changes[0]
    # A correct taxonomy alone cannot authenticate the payment field.
    wrong = {**current, "interest_payment": example[3]}
    assert rate_rows_digest(history) != rate_rows_digest([wrong])
    assert change["source_sha256"] == example[-1]
    assert change["source_pointer"] == f"/data/depositRates/{example[2] - 1}"
    assert (products, rates) == original


@pytest.mark.parametrize("field,bad", [
    ("product_id", "wrong"), ("rate", "0.088"), ("term", "P2Y"),
    ("balance_min", "1100000"), ("currency", "JPY"), ("rate_index", True),
    ("rate_index", "01"), ("rate_index", 0), ("application_type", "wrong"),
    ("run_date", "2026-12-16"), ("taxonomy_path", "not-the-original"),
])
def test_wrong_observation_never_inherits_a_payment(tmp_path, field, bad):
    products, rows, _ = retained(tmp_path)
    stream = RetainedPrices()
    stream.consume(products[0])
    wrong = {**rows[0], field: bad}
    with pytest.raises(ValueError, match="retained deposit"):
        stream.apply([wrong], day="2026-12-17")


def test_duplicate_mappings_do_not_supply_proof(tmp_path):
    products, rows, _ = retained(tmp_path)
    with pytest.raises(ValueError, match="Duplicate retained deposit product"):
        payable_rows(products * 2, rows)
    with pytest.raises(ValueError, match="Duplicate retained deposit position"):
        payable_rows(products, rows * 2)


def test_missing_positions_and_missing_source_do_not_borrow_labels(tmp_path):
    products, rows, _ = retained(tmp_path)
    legacy = [{k: v for k, v in rows[0].items() if k != "rate_index"}]
    assert payable_rows(products, legacy) == legacy
    for source in ("", "{}", "null"):
        assert payable_rows([{**products[0], "public_pricing_source_json": source}], rows) == rows


@pytest.mark.parametrize("mutation", ["sha", "missing_tier", "moved_index", "changed_term", "product", "conflict"])
def test_unproven_original_cannot_donate_cadence(tmp_path, mutation):
    products, rows, _ = retained(tmp_path, CASES[1] if mutation == "missing_tier" else CASES[0])
    product = products[0]
    capture = json.loads(product["public_pricing_source_json"])
    rates = capture["record"]["depositRates"]
    if mutation == "sha":
        capture["sourceSha256"] = "x"
    elif mutation == "missing_tier":
        rates[25]["tiers"].pop()
    elif mutation == "moved_index":
        rates.insert(0, {})
    elif mutation == "changed_term":
        rates[0]["additionalValue"] = "P13Y"
    elif mutation == "product":
        capture["record"]["productId"] = "different"
    else:
        product["description"] = "Contradictory disclosure"
    product["public_pricing_source_json"] = json.dumps(capture)
    assert payable_rows(products, rows) == rows
