"""Compact extracts from 15 and 16 December CDR detail captures."""
import copy
import json
from pathlib import Path

import pytest

from cdr_quality_accounting import audit_rows


def _products():
    path = Path(__file__).parent / "fixtures" / "mortgage-title-20261216.json"
    products = {}
    for item in json.loads(path.read_bytes()):
        record = item["record"]
        source = dict(schemaVersion=1, providerId=item["holder"], sourceUrl=item["url"],
                      sourceSha256=item["sha"], record=record)
        products[record["productId"]] = dict(
            provider=item["provider"], product_id=record["productId"], category=record["productCategory"],
            dataset=item["dataset"], product_key=item["url"], public_pricing_source_json=json.dumps(source),
        )
    return products


def test_original_titles_are_bound_to_their_own_structured_terms_without_changing_membership():
    rows = list(_products().values())
    original = copy.deepcopy(rows)
    result = audit_rows(rows, [])
    assert rows == original
    assert len(result["products"]) == 5
    findings = {f["product_id"]: f for f in result["mortgage_title_conflicts"]}
    # L51 was a different ID on 15 December. L46 includes both repayment types.
    assert set(findings) == {"L47-SS1YRF-INVIO", "LP-OOPI-1YRF-LVR95", "CR-INVIO-1YRF-LVR80"}
    finding = findings["L47-SS1YRF-INVIO"]
    assert finding["provider"] == "Easy Street"
    assert finding["capture"]["sha256"] == "48b2a6b928c9525afdc6c54c227a5f3cadd9355567ebb169c4ef39980d3dcff7"
    assert finding["title_pointer"] == "/data/name"
    assert finding["conflicts"] == [
        {"field": "lendingRateType", "title_suggests": "FIXED", "structured": "VARIABLE",
         "pointers": ["/data/lendingRates/0/lendingRateType"]},
        {"field": "repaymentType", "title_suggests": "INTEREST_ONLY", "structured": "PRINCIPAL_AND_INTEREST",
         "pointers": ["/data/lendingRates/0/repaymentType"]},
    ]


@pytest.mark.parametrize("fault", ["different_source", "missing_rate", "bad_type", "missing_name", "bad_json"])
def test_a_foreign_or_incomplete_disclosure_cannot_establish_a_contradiction(fault):
    products = _products()
    row = products["L47-SS1YRF-INVIO"]
    source = json.loads(row["public_pricing_source_json"])
    record = source["record"]
    if fault == "different_source":
        source["sourceUrl"] = products["L51-ES1YRF-INVIO"]["product_key"]
    if fault == "missing_rate":
        record["lendingRates"].clear()
    if fault == "bad_type":
        record["lendingRates"].append(None)
    if fault == "missing_name":
        del record["name"]
    row["public_pricing_source_json"] = "{" if fault == "bad_json" else json.dumps(source)
    assert not audit_rows([row], [])["mortgage_title_conflicts"]
