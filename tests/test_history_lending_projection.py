"""Retained 16 December disclosure, including the legacy 4% export defect."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from app_payload_history_projection import project_standard_history_rows
from app_payload_v2 import build_product_history
from cdr_clean_export import parse_banks_run

RAW = (Path(__file__).parent / "fixtures/public_rates/latrobe-residential-lite-doc-20261216.json").read_bytes()


@pytest.fixture
def retained(tmp_path):
    assert hashlib.sha256(RAW).hexdigest() == "7f203a7e5b02ef36eec1185da061dbef5d9f549f4befc7f895744bf594e455f6"
    path = tmp_path / "banks/Mortgage/La Trobe Financial/Residential Lite Doc/product-detail.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(RAW)
    result = parse_banks_run(tmp_path)
    result["rates"][1].update(rate="0.04", public_rate_disposition="unsupported")
    return {k: result[k] for k in ("rates", "products")}


def history(tmp_path, *days):
    saved = {}
    for day, banks in enumerate(days, 15):
        date = f"2026-12-{day}"
        exports = tmp_path / "runs" / date / "_exports"
        path = exports / "dashboard-cache" / date / "banks.json"
        path.parent.mkdir(parents=True)
        saved[path] = json.dumps(banks).encode()
        path.write_bytes(saved[path])
    result = build_product_history(exports, run_date=date)
    assert all(path.read_bytes() == data for path, data in saved.items())
    return result


@pytest.mark.parametrize("ordinal", [True, False])
def test_historical_loading_never_wins_or_moves(tmp_path, retained, ordinal):
    if not ordinal:
        for row in retained["rates"]:
            row.pop("rate_index")
            row.pop("calculation_frequency", None)
    original = copy.deepcopy(retained)
    fixed = copy.deepcopy(retained)
    fixed["rates"][1].update(rate="", public_rate_disposition="adjustment")
    payload = history(tmp_path, retained, fixed)
    key = retained["products"][0]["product_key"]
    assert payload["products"][key] == [0.0749, 0.0749]
    assert not payload["moves"].get(key)
    assert all(point["min"] == 0.0749 for point in payload["section_aggregates"]["Mortgage"]["points"])
    audit = payload["classification_projection"]
    assert audit["excluded_lending_loadings"] == 1
    change, = audit["records"]
    assert change["action"] == "exclude_lending_loading"
    assert change["source_rates"][0]["index"] == 2
    assert change["date"] == "2026-12-15"
    assert retained == original


@pytest.mark.parametrize("problem", ["missing", "ordinal", "terms", "identity", "duplicate", "ambiguous", "capture"])
def test_unproven_price_day_is_a_gap(tmp_path, retained, problem):
    lost = copy.deepcopy(retained)
    product = lost["products"][0]
    row = lost["rates"][1]
    if problem == "missing":
        lost["products"].clear()
    elif problem == "ordinal":
        row["rate_index"] = 1
    elif problem == "terms":
        row["term"] = "P4Y"
    elif problem == "identity":
        product["product_id"] = "other"
    elif problem == "duplicate":
        lost["rates"].append(dict(row))
    elif problem == "ambiguous":
        lost["products"].append(dict(product, product_name="other"))
    else:
        capture = json.loads(product["public_pricing_source_json"])
        capture["record"]["lendingRates"][1]["rate"] = "0.005"
        product["public_pricing_source_json"] = json.dumps(capture)
    payload = history(tmp_path, retained, lost, retained)
    key = product["product_key"]
    assert payload["products"][key] == [0.0749, None, 0.0749]
    assert not payload["moves"].get(key)
    assert payload["classification_projection"]["held_product_days"] == 1


def test_ambiguous_retained_copy_alone_cannot_publish_loading(tmp_path, retained):
    product = retained["products"][0]
    retained["products"].append(dict(product, details_json="{}"))
    payload = history(tmp_path, retained)
    assert not any(v for series in payload["products"].values() for v in series)
    assert "Mortgage" not in payload["section_aggregates"]


@pytest.mark.parametrize("fault", ["empty_id", "changed_id", "changed_payable"])
def test_conflicting_product_or_price_representations_alone_hold_the_day(tmp_path, retained, fault):
    p = retained["products"][0]
    if fault == "empty_id":
        for row in retained["rates"]:
            row["product_id"] = ""
    elif fault == "changed_id":
        p["product_id"] = "other"
    else:
        capture = json.loads(p["public_pricing_source_json"])
        capture["record"]["lendingRates"][0]["rate"] = "0.03"
        p["public_pricing_source_json"] = json.dumps(capture)
    payload = history(tmp_path, retained)
    assert not any(v for series in payload["products"].values() for v in series)
    assert payload["classification_projection"]["held_product_days"] == 1


def test_genuine_small_interest_only_and_zero_are_not_adjustments(retained):
    product = retained["products"][0]
    product.pop("public_pricing_source_json")
    details = json.loads(product["details_json"])
    details["lendingRates"][1].pop("additionalInfo")
    product["details_json"] = json.dumps(details)
    for price in ("0.0040", "0"):
        retained["rates"][1]["rate"] = price
        rows, audit = project_standard_history_rows(retained, "2026-12-16")
        assert rows[1]["rate"] == price and not audit["changes"] and not audit["restricted_products"]
