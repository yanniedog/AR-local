"""Reduced public response extracts. The fixture records their original positions and body hashes."""
import copy
import json
from pathlib import Path

import pytest

from app_payload_build import _compute_payload
from app_payload_criteria import criteria_facts
from app_payload_history_projection import payable_rows, project_standard_history_rows
from cdr_clean_export import parse_banks_run
from cdr_outputs import write_dashboard_cache, write_json
from cdr_product_facts import compact_facts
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
