"""Reduced public response extracts. The fixture records their original positions and body hashes."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from app_payload_build import _compute_payload
from app_payload_criteria import criteria_facts
from app_payload_history_projection import payable_rows, project_standard_history_rows
from cdr_clean_export import parse_banks_run
from cdr_domain import normalize_product
from cdr_outputs import write_dashboard_cache, write_json
from cdr_product_facts import compact_facts
from cdr_public_rates_cdr import compile_record
from cdr_rate_normalize import unverified_lending_comparison


CASES = json.loads((Path(__file__).parent / "fixtures/public_rates/mixed-comparisons-20261218.json").read_bytes())


@pytest.fixture(params=CASES, ids=["firstmac", "zeus"])
def captured(request, tmp_path):
    case = request.param
    provider, _, _, name = case["product"].split("|")
    path = tmp_path / "banks" / "Mortgage" / provider / name / "product-detail.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"data": case["record"]}), encoding="utf8")
    return case["record"], parse_banks_run(tmp_path)


def test_only_disputed_comparison_is_withheld(captured, tmp_path):
    record, dataset = captured
    product, = dataset["products"]
    source = record["lendingRates"]
    disputed = source[0]["comparisonRate"]
    assert json.loads(product["public_pricing_source_json"])["record"]["lendingRates"] == source
    facts = {item["source_path"]: item for item in dataset["product_facts"]}
    raw = facts["lendingRates[0].comparisonRate"]
    assert json.loads(raw["source_value_json"]) == disputed
    assert raw["kind"] == "condition"
    assert (raw["value_type"], raw["value_number"], raw["value_text"], raw["unit"]) == ("text", None, disputed, "text")
    assert json.loads(raw["value_json"]) == disputed
    assert raw["mapping"] == "preserved"
    key = product["product_key"]
    compact = [x for x in compact_facts(record, key) if x["kind"] == "rate"]
    assert sum(bool(x.get("comparisonValue")) for x in compact) == len(source) - 1
    criteria = json.dumps(criteria_facts(record, key))
    assert criteria.count(".comparison\"") == len(source) - 1

    exports = tmp_path / "_exports"
    write_dashboard_cache(exports, "2026-12-18", dataset)
    write_json(exports / "banks-2026-12-18.json", dataset)
    for modern in (False, True):
        core = _compute_payload(exports, archive_snapshot=True, public_rates_enabled=modern)["core"]
        rows = {r["rate_index"]: r for r in core["sections"]["Mortgage"]["rates"]}
        assert len(rows) == len(source)
        assert rows[1]["rate"] == source[0]["rate"]
        assert not rows[1].get("comparison_rate")
        if len(source) > 1:
            assert rows[2]["comparison_rate"] == source[1]["comparisonRate"]


def test_retained_only_corrects_exact_legacy_mapping(captured):
    record, dataset = captured
    products, rates = dataset["products"], dataset["rates"]
    assert rates[0]["comparison_rate"] == ""
    legacy = copy.deepcopy(rates)
    legacy[0]["comparison_rate"] = {"7.34": "0.0734", "7.52": "0.0752"}[record["lendingRates"][0]["comparisonRate"]]
    saved = copy.deepcopy(legacy)
    assert payable_rows(products, legacy) == rates
    assert payable_rows(products, rates) == rates
    assert legacy == saved
    legacy[0]["account_class"] = "standard"
    projected, projection = project_standard_history_rows({"products": products, "rates": legacy}, "2026-12-18")
    assert projected[0]["comparison_rate"] == ""
    change, = projection["changes"]
    assert change["action"] == "withhold_unverified_comparison"
    assert change["source_rates"][0]["index"] == 1
    legacy[0]["comparison_rate"] = legacy[0]["rate"]
    with pytest.raises(ValueError, match="Unresolved retained lending"):
        payable_rows(products, legacy)


def test_keep_zero_low_fraction_and_legacy_product_convention():
    for value in ("0", "0.0001", "0.0752", "1", "", None):
        assert not unverified_lending_comparison(value, 1)
    assert not unverified_lending_comparison("7.52", 100)
    for value in ("7.52", "1.0000000000000000001", "NaN", "Infinity", "unknown"):
        assert unverified_lending_comparison(value, 1)


def test_canonical_normalization_omits_only_disputed_comparison(captured):
    record, dataset = captured
    product, = dataset["products"]
    source = record["lendingRates"]
    canonical = normalize_product(
        record,
        dataset="Mortgage",
        provider_display_name=product["provider"],
        register_holder_id=None,
        authority="legacy-export:test",
        observed_at="2026-12-18T00:00:00+11:00",
        source_path="tests/fixtures/public_rates/mixed-comparisons-20261218.json",
        source_locator=f"/{product['product_id']}",
        source_sha256=hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf8")).hexdigest(),
    )
    by_index = {rate.source_index: rate for rate in canonical.rates}
    assert len(by_index) == len(source)
    assert by_index[0].advertised.value == source[0]["rate"]
    assert by_index[0].comparison is None
    if len(source) > 1:
        assert by_index[1].advertised.value == source[1]["rate"]
        assert by_index[1].comparison is not None
        assert by_index[1].comparison.value == source[1]["comparisonRate"]


def test_public_rates_compiler_omits_only_disputed_comparison(captured):
    record, dataset = captured
    product, = dataset["products"]
    source = record["lendingRates"]
    compiled = compile_record(
        record,
        provider_name=product["provider"],
        section="Mortgage",
        source_url="https://example.com/public/products/" + product["product_id"],
        source_sha256=hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf8")).hexdigest(),
        checked_at="2026-12-18T00:00:00Z",
        product_key=product["product_key"],
    )
    by_index = {p["sourceBindings"][0]["rateIndex"]: p for p in compiled["programmes"]}
    assert len(by_index) == len(source)
    first_components = by_index[1]["components"]
    payable = [c for c in first_components if c["role"] == "payable"]
    assert len(payable) == 1 and payable[0]["value"] == source[0]["rate"]
    assert not any(c["role"] == "comparison" for c in first_components)
    assert by_index[1]["evidenceIds"]
    if len(source) > 1:
        second_comparisons = [c for c in by_index[2]["components"] if c["role"] == "comparison"]
        assert len(second_comparisons) == 1
        assert second_comparisons[0]["value"] == source[1]["comparisonRate"]
