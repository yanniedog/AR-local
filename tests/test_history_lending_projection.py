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
    def sha256(value):
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        return hashlib.sha256(encoded).hexdigest()

    detail = json.loads(original["products"][0]["details_json"])
    assert change["row_sha256"] == sha256(original["rates"][1])
    assert change["details_sha256"] == sha256(detail)
    assert change["source_rates"] == [{"index": 2, "sha256": sha256(detail["lendingRates"][1])}]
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


@pytest.mark.parametrize("modern", [True, False])
def test_rebuilt_core_and_streamed_v1_catalogue_agree_with_source_audit(tmp_path, retained, modern):
    from app_payload_build import _compute_payload
    from app_payload_bank_rates import bank_rate_history_rows
    from cdr_quality_accounting import audit_rows, reconcile_public_core

    original = copy.deepcopy(retained)
    day = "2026-12-16"
    exports = tmp_path / "_exports"
    path = exports / "dashboard-cache" / day / "banks.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(retained))
    (path.parent.parent / "latest.json").write_text(json.dumps({"run_date": day}))
    core = _compute_payload(exports, archive_snapshot=True, public_rates_enabled=modern)["core"]
    offer, = core["sections"]["Mortgage"]["rates"]
    assert offer["rate"] == "0.0749" and offer["rate_index"] == 1
    audit = audit_rows(retained["products"], retained["rates"])
    assert audit["accounting"] == core["coverage"]["payload_accounting"]
    assert not reconcile_public_core(core, audit["accounting"])
    assert audit["accounting"]["source_rates"] == 2
    assert audit["accounting"]["exclusions"] == {"lending_adjustment": 1}
    assert audit["excluded_rate_evidence"][0]["rate_index"] == 2
    (observed, rows), = bank_rate_history_rows(core, exports)
    assert observed == day and rows[0] == retained["rates"][0] and rows[1]["rate"] == ""
    assert core["bank_rate_history"]["sections"]["Mortgage"] == [[[0, 1, [7.49]]]]
    tier, = core["bank_rate_history_catalogue"]["sections"]["Mortgage"]
    span, = tier["spans"]
    assert span[:3] == [0, 1, [7.49]]
    assert tier["row"]["repayment_type"] == offer["repayment_type"]
    assert retained == original == json.loads(path.read_bytes())


@pytest.mark.parametrize("fault", ["duplicate", "conflict", "key", "price", "zero", "ordinal"])
def test_ambiguous_charge_cannot_be_silently_deleted_or_published(retained, fault):
    from app_payload_history_projection import payable_rows

    product = retained["products"][0]
    row = retained["rates"][1]
    if fault == "duplicate":
        retained["rates"].append(dict(row))
    elif fault == "conflict":
        retained["products"].insert(0, dict(product, details_json="{}", public_pricing_source_json=""))
    elif fault == "key":
        row["product_key"] = "different"
    elif fault in ("price", "zero"):
        row["rate"] = "0" if fault == "zero" else "0.07"
    else:
        row["rate_index"] = 1
    with pytest.raises(ValueError, match="retained lending"):
        payable_rows(retained["products"], retained["rates"])


def test_all_cohort_projection_preserves_the_evidence_and_other_prices(retained):
    from app_payload_history_projection import payable_rows
    product, = retained["products"]
    base, charge = retained["rates"]
    for row in (base, charge):
        row["account_class"] = "restricted"
    projected = payable_rows([product], [base, charge])
    assert projected[0] == base and charge["rate"] == "0.04" and not projected[1]["rate"]
    product.pop("public_pricing_source_json")
    detail = json.loads(product["details_json"])
    detail["lendingRates"][1].pop("additionalInfo")
    product["details_json"] = json.dumps(detail)
    for price in ("0", "0.0040", "0.04"):
        charge["rate"] = price
        assert payable_rows([product], [base, charge])[1]["rate"] == price


@pytest.mark.parametrize("fault", ["missing", "missing_raw", "decoder_depth", "clean_depth"])
def test_unreadable_retained_copies_cannot_authorise_a_price(retained, fault):
    from app_payload_history_projection import payable_rows

    product, = retained["products"]
    detail = json.loads(product["details_json"])
    capture = json.loads(product["public_pricing_source_json"])
    if fault == "decoder_depth":
        product["details_json"] = '{"extra":' + "[" * 4000 + "0" + "]" * 4000 + "}"
    elif fault == "clean_depth":
        nested = 0
        for _ in range(128):
            nested = [nested]
        capture["record"]["lendingRates"][1]["extra"] = nested
        product["public_pricing_source_json"] = json.dumps(capture)
    elif fault == "missing_raw":
        del capture["record"]["lendingRates"]
        product["public_pricing_source_json"] = json.dumps(capture)
    else:
        del detail["lendingRates"]
        product["details_json"] = json.dumps(detail)
    _, audit = project_standard_history_rows(retained, "2026-12-16")
    assert audit["restricted_products"] and set(audit["unknown"]) == audit["restricted_products"]
    assert not audit["changes"]
    with pytest.raises(ValueError, match="retained lending"):
        payable_rows(retained["products"], retained["rates"])


@pytest.mark.parametrize("primary,alias", [("productId", "id"), ("productCategory", "category")])
def test_matching_source_aliases_and_conflicting_primary_identity(retained, primary, alias):
    from app_payload_history_projection import payable_rows

    product, = retained["products"]
    detail = json.loads(product["details_json"])
    capture = json.loads(product["public_pricing_source_json"])
    for record in (detail, capture["record"]):
        record[alias] = record.pop(primary)
    product.update(details_json=json.dumps(detail), public_pricing_source_json=json.dumps(capture))
    base, loading = payable_rows(retained["products"], retained["rates"])
    assert base == retained["rates"][0] and loading["rate"] == ""
    detail[primary] = "different"
    product["details_json"] = json.dumps(detail)
    with pytest.raises(ValueError, match="retained lending"):
        payable_rows(retained["products"], retained["rates"])


def test_adjustment_type_does_not_hide_a_proven_charge(retained):
    from cdr_quality_accounting import audit_rows

    product, = retained["products"]
    detail = json.loads(product["details_json"])
    capture = json.loads(product["public_pricing_source_json"])
    for record in (detail, capture["record"]):
        record["lendingRates"][1]["lendingRateType"] = "INTRODUCTORY"
    product.update(details_json=json.dumps(detail), public_pricing_source_json=json.dumps(capture))
    retained["rates"][1]["rate_type"] = "INTRODUCTORY"
    assert audit_rows(**retained)["accounting"]["exclusions"] == {"lending_adjustment": 1}
