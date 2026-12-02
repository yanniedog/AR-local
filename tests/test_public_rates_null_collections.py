"""Public catalogue ingestion of two retained Border Bank product responses."""
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from cdr_domain.public_pricing import condition_state
from cdr_public_rates_cdr import capture_pricing_source, compile_export_products

FIXTURES = Path(__file__).parent / "fixtures"
TERM = gzip.decompress((FIXTURES / "public_rates/border-term-deposit-20261202.json.gz").read_bytes())
SAVINGS = (FIXTURES / "cdr-canary-2026-09-07/Border Bank-null-detail.json").read_bytes()
ENDPOINT = "https://public.cdr.prd.borderbank.com.au/cds-au/v1/banking/products/"


def export_row(source, section):
    product = json.loads(source)["data"]
    capture = capture_pricing_source(source, source_url=ENDPOINT + product["productId"])
    return {"dataset": section, "provider": product["brand"], "product_key": product["productId"],
            "public_pricing_source_json": capture}


def test_null_collections_compile_in_one_catalogue():
    assert hashlib.sha256(TERM).hexdigest() == "8657ba0a15f1b008af0336c88eac642d7e8b0479ec99ae40f229b81d12b1a2e6"
    assert hashlib.sha256(SAVINGS).hexdigest() == "51541a11b369ba4444993488cbc4bffeec9d7f7944588c931477379d8d8117b5"
    rates = json.loads(TERM)["data"]["depositRates"]
    assert json.loads(TERM)["data"]["constraints"] is None
    assert json.loads(SAVINGS)["data"]["depositRates"][0]["tiers"] is None
    catalogue = compile_export_products([export_row(TERM, "TD"), export_row(SAVINGS, "Savings")])
    assert {p["section"]: len(p["programmeIds"]) for p in catalogue["products"]} == {"TD": 23, "Savings": 1}
    deposits = [p for p in catalogue["programmes"] if p["section"] == "TD"]
    assert sorted(binding["rateIndex"] for p in deposits for binding in p["sourceBindings"]) == list(range(1, 24))
    first = next(p for p in deposits if p["sourceBindings"][0]["rateIndex"] == 1)
    assert first["sourceBindings"][0]["pointer"] == "/data/depositRates/0"
    assert first["components"][0]["value"] == rates[0]["rate"]
    tier, = first["formula"]["tiers"]
    assert (tier["minimum"], tier["maximum"], first["metadata"]["tierApplication"]) == ("10000", "500000", "whole_balance")
    savings, = [p for p in catalogue["programmes"] if p["section"] == "Savings"]
    assert savings["components"][0]["value"] == "0"
    assert savings["formula"]["op"] == "component"
    assert "tierApplication" not in savings["metadata"]


@pytest.mark.parametrize("field", ["constraints", "tiers"])
def test_wrong_collection_type_remains_isolated_to_its_product(field):
    envelope = json.loads(TERM)
    container = envelope["data"] if field == "constraints" else envelope["data"]["depositRates"][0]
    container[field] = {}
    catalogue = compile_export_products([export_row(json.dumps(envelope).encode(), "TD"), export_row(SAVINGS, "Savings")])
    term, savings = catalogue["products"]
    assert term["reasonCodes"] == ["public_pricing_record_structure_unsupported"]
    assert term["programmeIds"] == []
    assert len(savings["programmeIds"]) == 1


def test_malformed_collection_members_cannot_imply_unrestricted_pricing():
    envelope = json.loads(TERM)
    product = envelope["data"]
    product["depositRates"] = product["depositRates"][:1]
    product["constraints"] = [None]
    product["depositRates"][0]["tiers"][0]["rateApplicationMethod"] = {}
    catalogue = compile_export_products([export_row(json.dumps(envelope).encode(), "TD")])
    programme, = catalogue["programmes"]
    assert any(c["field"] == "qualification" and c["operator"] == "known" for c in programme["conditions"])
    assert "tierApplication" not in programme["metadata"]
    assert "unsupported_cdr_tiers" in programme["reasonCodes"]
    assert "formula" not in programme


def test_malformed_and_uninterpreted_product_constraints_stay_unknown():
    envelope = json.loads(TERM)
    product = envelope["data"]
    product["depositRates"] = product["depositRates"][:1]
    product["constraints"] = [
        {"constraintType": "MIN_BALANCE", "additionalValue": "10000"},
        {},
        {"constraintType": "OPENING_BALANCE", "additionalValue": "10000"},
        {"constraintType": "OTHER", "additionalValue": "10000"},
    ]
    catalogue = compile_export_products([export_row(json.dumps(envelope).encode(), "TD")])
    programme, = catalogue["programmes"]
    scenario = {"balance": "10000", "termMonths": "9"}
    unresolved = [c for c in programme["conditions"] if c["field"] == "qualification"]
    assert len({c["value"] for c in unresolved}) == 3
    assert all(condition_state(c, scenario) == "unknown" for c in unresolved)
    bounds, = [c for c in programme["conditions"] if c["field"] == "balance"]
    assert (bounds["minimum"], condition_state(bounds, scenario)) == ("10000", "met")
    evidence, = [e for e in catalogue["evidence"] if e["locator"] == "/data/constraints"]
    assert all(c["evidenceIds"] == [evidence["evidenceId"]] for c in unresolved)
