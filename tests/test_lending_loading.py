"""Captured 16 December interest-only loading, with the accompanying payable offer."""
import hashlib
import json
from pathlib import Path

import pytest

from app_payload_build import _compute_payload
from app_payload_criteria import criteria_facts
from cdr_clean_export import parse_banks_run
from cdr_lending_disclosures import is_lending_loading
from cdr_outputs import write_dashboard_cache, write_json
from cdr_public_rates_cdr import compile_record
from cdr_rate_normalize import normalized_rate_value, rate_divisor

RAW = (Path(__file__).parent / "fixtures/public_rates/latrobe-residential-lite-doc-20261216.json").read_bytes()
SHA = "7f203a7e5b02ef36eec1185da061dbef5d9f549f4befc7f895744bf594e455f6"
URL = "https://cdr-api.latrobefinancial.com.au/cds-au/v1/banking/products/Residential%20Lite%20Doc"


def test_loading_stays_in_evidence_but_out_of_prices(tmp_path):
    assert hashlib.sha256(RAW).hexdigest() == SHA
    record = json.loads(RAW)["data"]
    path = tmp_path / "banks/Mortgage/La Trobe Financial/Residential Lite Doc/product-detail.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(RAW)
    dataset = parse_banks_run(tmp_path)
    product, = dataset["products"]
    base, adjustment = dataset["rates"]
    assert (base["rate_index"], base["rate"]) == (1, "0.0749")
    assert (adjustment["rate_index"], adjustment["rate"], adjustment["comparison_rate"]) == (2, "", "")
    assert adjustment["public_rate_disposition"] == "adjustment"
    from cdr_observation import _rate_projections
    uid, evidence = "1" * 64, "2" * 64
    row = dict(adjustment, product_uid=uid, evidence_id=evidence)
    assert _rate_projections([row], {uid}, {uid: evidence}, "2026-12-16") == []
    with pytest.raises(ValueError):
        _rate_projections([dict(row, public_rate_disposition="")], {uid}, {uid: evidence}, "2026-12-16")
    observed = json.loads(product["public_pricing_source_json"])
    assert observed["sourceSha256"] == SHA
    assert observed["record"]["lendingRates"] == record["lendingRates"]
    facts = {item["source_path"]: item for item in dataset["product_facts"]}
    raw = facts["lendingRates[1].rate"]
    assert json.loads(raw["source_value_json"]) == "0.0040"
    assert raw["kind"] == "condition"
    exports = tmp_path / "_exports"
    write_dashboard_cache(exports, "2026-12-16", dataset)
    write_json(exports / "banks-2026-12-16.json", dataset)
    for modern in (False, True):
        core = _compute_payload(exports, archive_snapshot=True, public_rates_enabled=modern)["core"]
        offer, = core["sections"]["Mortgage"]["rates"]
        assert float(offer["rate"]) == .0749
        assert offer["rate_index"] == 1
    compiled = compile_record(record, provider_name="La Trobe Financial", section="Mortgage",
                              source_url=URL, source_sha256=SHA, checked_at="2026-12-15T14:01:00Z")
    assert len(compiled["programmes"]) == 1
    assert "/lendingRates/1" not in json.dumps(compiled["programmes"])
    assert "/lendingRates/1" not in json.dumps(criteria_facts(record, product["product_key"]))


@pytest.mark.parametrize("amount", ["0", "0.0001", "0.0040", "0.01999", "0.02"])
def test_small_amounts_are_not_assumed_to_be_scale_errors(amount):
    assert normalized_rate_value(amount, 1, "lending") == float(amount)
    assert normalized_rate_value(float(amount) * 100, 100, "lending") == pytest.approx(float(amount))


def test_loading_requires_corroboration():
    original = json.loads(RAW)["data"]["lendingRates"][1]
    assert is_lending_loading(original)
    assert is_lending_loading(dict(original, additionalInfo=original["additionalInfo"] + " x" * 50000))
    high = dict(original, rate="0.4", additionalInfo="Interest-only loading of 40% to be added to the interest rate")
    assert rate_divisor([high, {"rate": "0.0749"}], "lending") == 1
    assert rate_divisor([dict(high, additionalInfo=""), {"rate": "0.0749"}], "lending") == 10
    assert not is_lending_loading({**original, "rate": "0.0749"})
    assert not is_lending_loading({**original, "additionalInfo": "Interest only"})
    assert not is_lending_loading({**original, "repaymentType": "PRINCIPAL_AND_INTEREST"})
