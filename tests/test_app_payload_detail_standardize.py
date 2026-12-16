"""Tests for standardized product detail payloads built from real CDR fixtures."""
from __future__ import annotations

import copy
import gzip
import json
import re
from pathlib import Path

import pytest

from app_payload_build import _compute_payload, _package
from app_payload_detail_access import is_lender_product_page_url
from app_payload_detail_conditions import parse_condition_text, parse_lvr_tier_bounds
from app_payload_detail_standardize import attach_standardized_details, normalize_cadence
from app_payload_details import build_details
from app_payload_mobile import build_search_index
from app_payload_network_budget import validate_payload_network_budget
from cdr_outputs import build_outputs
from cdr_rate_conditions import extract_rate_conditions

FIXTURES = Path(__file__).parent / "fixtures"
_CTRL_OR_URL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]|https?://|www\.|://", re.I)


def _load_fixture_product(rel_path: str, *, dataset: str, include_rate_conditions: bool = False) -> tuple[dict, dict]:
    raw_bytes = (FIXTURES / rel_path).read_bytes()
    raw = json.loads(raw_bytes)
    rec = raw.get("data") or raw.get("record") or raw
    brand = rec.get("brand") or "Unknown"
    pk = f"{brand}|{rec.get('productId')}|{rec.get('productCategory')}|{rec.get('name')}"
    row = {
        "product_key": pk,
        "dataset": dataset,
        "provider": brand,
        "product_id": rec.get("productId"),
        "product_name": rec.get("name"),
        "category": rec.get("productCategory"),
        "description": rec.get("description"),
        "details_json": json.dumps(rec),
    }
    if include_rate_conditions:
        rc = extract_rate_conditions(raw_bytes, dataset)
        if rc is not None:
            row["rate_conditions_json"] = json.dumps(rc)
    details = build_details([row])
    attach_standardized_details([row], details)
    return details[pk], details[pk]["standardized"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("month", "P1M"),
        ("Monthly", "P1M"),
        ("year", "P1Y"),
        ("annually", "P1Y"),
        ("fortnight", "P2W"),
        ("quarter", "P3M"),
        ("p31d", "P31D"),
        ("once", None),
    ],
)
def test_normalize_cadence_maps_non_iso_tokens_to_iso8601(raw, expected):
    assert normalize_cadence(raw) == expected


def test_parse_lvr_tier_bounds_matches_interval_semantics():
    assert parse_lvr_tier_bounds("lvr_unspecified") is None
    assert parse_lvr_tier_bounds("lvr_=60%") == {
        "lvr_min": 0,
        "lvr_min_inclusive": True,
        "lvr_max": 60.0,
        "lvr_max_inclusive": True,
    }
    assert parse_lvr_tier_bounds("lvr_60-70%") == {
        "lvr_min": 60.0,
        "lvr_min_inclusive": False,
        "lvr_max": 70.0,
        "lvr_max_inclusive": True,
    }
    assert parse_lvr_tier_bounds("lvr_>=80.01-95%") == {
        "lvr_min": 80.01,
        "lvr_min_inclusive": True,
        "lvr_max": 95.0,
        "lvr_max_inclusive": True,
    }
    assert parse_lvr_tier_bounds("lvr_>80%") == {
        "lvr_min": 80.0,
        "lvr_min_inclusive": False,
    }


def test_alex_direct_td_normalizes_cadence_other_titles_and_channel_access():
    _, std = _load_fixture_product("alex-direct-td-real-20261128.json", dataset="TD", include_rate_conditions=True)
    assert std["schemaVersion"] == 2
    assert std["access"]["status"] == "restricted"
    assert "channel" in std["access"]["categories"]
    assert std["access"]["broadlyAvailable"] is False
    assert std["identity"]["accountClass"] == "non_standard"

    fees = [f for f in std["facts"] if f["kind"] == "fee"]
    assert len(fees) == 1
    assert fees[0]["cadence"] == "P1M"
    assert fees[0]["valueType"] == "money"
    assert fees[0]["value"] == "0.00"
    assert fees[0]["fee"]["amountStatus"] == "fixed"

    feature_labels = {f["label"] for f in std["facts"] if f["kind"] == "feature"}
    assert {"Maturity Options", "Interest Payment Options", "Grace Period", "Early Withdrawal"} <= feature_labels
    for f in std["facts"]:
        if f["kind"] == "feature":
            assert f["labelStatus"] == "reviewed"

    residency = next(f for f in std["facts"] if f.get("sourceType") == "RESIDENCY_STATUS")
    assert residency["valueType"] == "enum"
    assert set(residency["enumValues"]) == {"AU_CITIZEN", "AU_PERMANENT_RESIDENT"}
    assert residency["enumCombinator"] == "any"


def test_rabobank_notice_saver_normalizes_duration_residency_and_notice_condition():
    _, std = _load_fixture_product("rabobank-notice-saver-real-20261128.json", dataset="Savings", include_rate_conditions=True)
    assert std["access"] == {
        "status": "open",
        "categories": [],
        "verify": False,
        "structuredConfirmed": False,
        "broadlyAvailable": True,
    }
    notice = next(f for f in std["facts"] if f.get("sourceType") == "FUNDS_AVAILABLE_AFTER")
    assert notice["valueType"] == "duration"
    assert notice["value"] == "P31D"
    assert notice["unit"] == "duration"

    residency = next(f for f in std["facts"] if f.get("sourceType") == "RESIDENCY_STATUS")
    assert "AU_TAX_RESIDENT" in residency["enumValues"]

    conds = [f for f in std["facts"] if f["kind"] == "condition"]
    assert len(conds) == 1
    assert conds[0]["conditionStatus"] == "parsed"
    assert conds[0]["parsedCondition"] == {
        "kind": "term",
        "subject": "term",
        "unit": "days",
        "lower": {"value": "31", "inclusive": True},
        "upper": {"value": "31", "inclusive": True},
    }


def test_amp_mortgage_normalizes_rate_based_variable_nulls_staff_and_scoped_conditions():
    _, std = _load_fixture_product("amp-rate-scope-real-20260519.json", dataset="Mortgage", include_rate_conditions=True)
    assert std["access"]["status"] == "restricted"
    assert set(std["access"]["categories"]) >= {"staff", "channel"}
    assert std["links"]["fees"].endswith(".pdf")
    assert is_lender_product_page_url(std["links"]["productPageUrl"])
    assert std["links"]["productPageUrl"] == std["links"]["overview"]
    assert "sourceSha256" in (std.get("sourceProvenance") or {})

    rate_fees = [f for f in std["facts"] if f["kind"] == "fee" and f["valueType"] == "rate"]
    assert any(f["value"] == "0.0015" and f["unit"] == "fraction" and f["fee"]["rateBasis"] == "TRANSACTION" for f in rate_fees)

    # Variable fee with "null" strings must stay unpublished/none rather than leaking "null" or "$0.00"
    var_fees = [f for f in std["facts"] if f["kind"] == "fee" and f["fee"]["amountStatus"] == "variable"]
    assert var_fees and all(f.get("value") is None for f in var_fees)

    conds = [f for f in std["facts"] if f["kind"] == "condition"]
    assert conds
    term_cond = next(c for c in conds if c.get("parsedCondition", {}).get("kind") == "term")
    assert term_cond["parsedCondition"] == {
        "kind": "term",
        "subject": "term",
        "unit": "months",
        "upper": {"value": "12", "inclusive": True},
    }
    assert term_cond["scope"] == {"rateFamily": "lending", "rateIndices": [23, 24]}


def test_greater_bank_variable_zero_fee_is_never_marked_fixed_or_zero():
    _, std = _load_fixture_product("greater_bank_fee_details_2026-05-19.json", dataset="Mortgage")
    var_fee = next(f for f in std["facts"] if f["kind"] == "fee" and f["sourceType"] == "VARIABLE")
    assert var_fee["fee"]["amountStatus"] == "variable"
    assert var_fee["valueType"] == "none"
    assert "value" not in var_fee


def test_macquarie_discounts_and_caps_are_standardized():
    _, std = _load_fixture_product("macquarie-income-real-20260519.json", dataset="Mortgage")
    fees = [f for f in std["facts"] if f["kind"] == "fee"]
    assert len(fees) == 4
    assert all(f["labelStatus"] == "reviewed" for f in fees)
    assert any(f["fee"].get("discounts") for f in fees)


def test_arab_bank_documents_are_deduplicated_and_linked_via_ids():
    raw_bytes = (FIXTURES / "arab-bank-constraint-doc-real-20260519.json").read_bytes()
    rec = json.loads(raw_bytes)["data"]
    # Simulate real described sourceDocument produced by cdr_terms/product_documents
    from cdr_terms.product_documents import describe_product_sources
    rec_with_docs = {**rec, "sourceDocuments": describe_product_sources(rec, "Arab Bank Australia|PIPINV01", "Arab Bank Australia")}
    pk = f"{rec['brand']}|{rec['productId']}|{rec['productCategory']}|{rec['name']}"
    row = {"product_key": pk, "dataset": "Mortgage", "provider": rec["brand"], "details_json": json.dumps(rec_with_docs)}
    details = build_details([row])
    attach_standardized_details([row], details)
    std = details[pk]["standardized"]
    doc_ids = {doc["id"] for doc in std["documents"]}
    assert doc_ids
    for fact in std["facts"]:
        for did in fact.get("documentIds") or ():
            assert did in doc_ids


def test_tcu_and_canary_products_separate_open_from_restricted_and_normalize_lvr_percent():
    _, tcu1 = _load_fixture_product("tcu-savings-2026-12-03/TCU001.json", dataset="Savings")
    _, tcu24 = _load_fixture_product("tcu-savings-2026-12-03/TCU0024.json", dataset="Savings")
    assert tcu1["access"]["status"] == "open" and tcu1["access"]["broadlyAvailable"] is True
    assert tcu24["access"]["status"] == "restricted" and "business" in tcu24["access"]["categories"]
    assert tcu24["access"]["broadlyAvailable"] is False
    assert all(f["labelStatus"] == "reviewed" for f in tcu1["facts"] if f["kind"] == "feature")
    assert all(f["labelStatus"] == "reviewed" for f in tcu24["facts"] if f["kind"] == "feature")

    _, police = _load_fixture_product("cdr-canary-2026-09-07/Police Bank-null-detail.json", dataset="Mortgage")
    _, border = _load_fixture_product("cdr-canary-2026-09-07/Border Bank-null-detail.json", dataset="Savings")
    _, bom = _load_fixture_product("cdr-canary-2026-09-07/Bank of Melbourne-null-detail.json", dataset="Mortgage")
    assert police["access"]["status"] == "restricted" and "occupation" in police["access"]["categories"]
    assert border["access"]["status"] == "open" and border["access"]["broadlyAvailable"] is True
    assert bom["access"]["status"] == "open" and bom["access"]["broadlyAvailable"] is True

    # LVR constraints MUST be percent [0, 100], never ratio (e.g. 0.95 -> 95)
    for std in (police, bom):
        lvr_facts = [f for f in std["facts"] if f.get("sourceType") in ("MIN_LVR", "MAX_LVR") and f["valueType"] == "decimal"]
        assert lvr_facts
        for f in lvr_facts:
            assert f["unit"] == "percent"
            assert 0.0 <= float(f["value"]) <= 100.0
        max_lvr = [f for f in lvr_facts if f.get("sourceType") == "MAX_LVR"]
        assert max_lvr and all(float(f["value"]) > 1.0 for f in max_lvr)


def test_savings_winner_disclosures_stay_in_conditions_not_features_and_applicant_roles_group():
    bw = json.loads((FIXTURES / "bankwest_easy_saver_real_2026-09-13.json").read_text())
    prod = copy.deepcopy(bw["products"][0])
    raw_rec = prod["details_json"]
    rec = json.loads(raw_rec) if isinstance(raw_rec, str) else copy.deepcopy(raw_rec)
    # Exercise real Bankwest record + co-listed applicant cohort from real fixture structure
    rec["eligibility"] = [
        {"eligibilityType": "NATURAL_PERSON"},
        {"eligibilityType": "BUSINESS"},
    ]
    prod["details_json"] = json.dumps(rec)
    details = build_details([prod])
    attach_standardized_details([prod], details)
    std = details[prod["product_key"]]["standardized"]

    feature_labels = [f["label"] for f in std["facts"] if f["kind"] == "feature"]
    assert not any("Deposit rate" in lbl for lbl in feature_labels)

    elig = [f for f in std["facts"] if f["kind"] == "eligibility" and f["sourceType"] in ("NATURAL_PERSON", "BUSINESS")]
    assert len(elig) == 2
    assert all(f["applicantRole"] == "alternative" and f["groupId"] == "applicant-cohort" for f in elig)


def test_identical_facts_collapse_with_occurrence_count_and_ui_safe_labels():
    captured = json.loads((FIXTURES / "product_facts_real_2026-05-19.json").read_text())["products"]
    for item in captured:
        rec = copy.deepcopy(item["record"])
        # Duplicate a real feature entry from the captured record to verify collapse
        if rec.get("features"):
            rec["features"] = [rec["features"][0], copy.deepcopy(rec["features"][0]), *rec["features"][1:]]
        pk = f"{item['provider']}|{rec['productId']}|{rec.get('productCategory', '')}|{rec['name']}"
        row = {"product_key": pk, "dataset": item["dataset"], "provider": item["provider"], "details_json": json.dumps(rec)}
        details = build_details([row])
        attach_standardized_details([row], details)
        std = details[pk]["standardized"]
        if rec.get("features"):
            assert any(f.get("occurrenceCount", 1) >= 2 for f in std["facts"])
        for f in std["facts"]:
            assert not _CTRL_OR_URL.search(f["label"])
            assert len(f["label"]) <= 120


def test_parse_condition_text_handles_lvr_balance_loan_and_winner_clauses():
    assert parse_condition_text("LVR between 60% and 80%") == {
        "kind": "lvr",
        "subject": "lvr",
        "unit": "percent",
        "lower": {"value": "60", "inclusive": True},
        "upper": {"value": "80", "inclusive": True},
    }
    assert parse_condition_text("Balance $0 to $50,000") == {
        "kind": "balance",
        "subject": "balance",
        "unit": "AUD",
        "lower": {"value": "0", "inclusive": True},
        "upper": {"value": "50000", "inclusive": True},
    }
    assert parse_condition_text("Minimum loan size $250k") == {
        "kind": "amount",
        "subject": "loan-amount",
        "unit": "AUD",
        "lower": {"value": "250000", "inclusive": True},
    }
    assert parse_condition_text("This promotional rate is available only to eligible winners.") == {
        "kind": "winner_rate",
        "subject": "rate-eligibility",
        "unit": "none",
    }


def test_end_to_end_compute_payload_and_budget_preserve_legacy_and_enrich_core_and_search(tmp_path):
    run = tmp_path / "runs" / "2026-09-07"
    for fname in (
        "Bank of Melbourne-null-detail.json",
        "Border Bank-null-detail.json",
        "Police Bank-null-detail.json",
    ):
        raw_bytes = (FIXTURES / "cdr-canary-2026-09-07" / fname).read_bytes()
        rec = json.loads(raw_bytes)["data"]
        ds = "Savings" if rec["productCategory"] == "TRANS_AND_SAVINGS_ACCOUNTS" else "Mortgage"
        dest = run / "banks" / ds / rec["brand"] / rec["name"] / rec["productId"] / "product-detail.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw_bytes)

    build_outputs(run)
    data = _compute_payload(run / "_exports", include_history=False)
    details = data["details"]
    assert details["schema_version"] == 1
    assert details["detail_schema_version"] == 2
    assert details["decision_measurement_version"] == 1
    assert details["products"]

    for pk, entry in details["products"].items():
        assert entry["decisionFacts"]["measurementVersion"] == 1
        assert "standardized" in entry
        assert entry["standardized"]["productKey"] == pk
        assert "fees" in entry and "links" in entry

    # Core RateRows carry pre-computed suitability, website flag, rate_structure, and LVR numeric bounds
    mortgage_rows = data["core"]["sections"]["Mortgage"]["rates"]
    assert mortgage_rows
    police_rows = [r for r in mortgage_rows if r["provider"] == "Police Bank"]
    assert police_rows and all(r["broadly_available"] is False and r["account_class"] == "non_standard" for r in police_rows)
    bom_rows = [r for r in mortgage_rows if r["provider"] == "Bank of Melbourne"]
    assert bom_rows and all(r["broadly_available"] is True and r["has_lender_website"] is True for r in bom_rows)
    assert any("lvr_max" in r for r in bom_rows)

    # search_index includes standardized labels / access categories without URLs
    flat_core_rows = [r for sec in data["core"]["sections"].values() for r in sec["rates"]]
    search_index = build_search_index(flat_core_rows, details["products"], run_date=data["run_date"])
    search_products = search_index["products"]
    police_pk = next(pk for pk in search_products if pk.startswith("Police Bank|"))
    assert "occupation" in search_products[police_pk]
    assert "http://" not in search_products[police_pk] and "https://" not in search_products[police_pk]

    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    asset_payloads = {
        "core": ("core.json.gz", data["core"]),
        "details": ("details.json.gz", details),
        "search_index": ("search_index.json.gz", search_index),
    }
    files_manifest = {}
    for key, (fname, obj) in asset_payloads.items():
        gz = gzip.compress(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        (out_dir / fname).write_bytes(gz)
        files_manifest[key] = {"name": fname, "bytes": len(gz)}
    manifest = {"schema_version": 1, "run_date": data["run_date"], "files": files_manifest}
    report = validate_payload_network_budget(
        manifest,
        manifest_bytes=len(json.dumps(manifest).encode("utf-8")),
        asset_root=out_dir,
    )
    assert report["asset_bytes"]["details"] > 0
    assert report["asset_bytes"]["core"] > 0
    assert report["asset_bytes"]["search_index"] > 0


ACCESS_VOCAB = {
    "staff", "student", "pension", "member", "channel", "business", "youth",
    "occupation", "relationship", "residency", "restricted_other",
}


def test_access_categories_always_use_canonical_vocabulary():
    for rel, ds in (
        ("alex-direct-td-real-20261128.json", "TD"),
        ("amp-rate-scope-real-20260519.json", "Mortgage"),
        ("tcu-savings-2026-12-03/TCU0024.json", "Savings"),
        ("cdr-canary-2026-09-07/Police Bank-null-detail.json", "Mortgage"),
    ):
        _, std = _load_fixture_product(rel, dataset=ds)
        assert set(std["access"]["categories"]) <= ACCESS_VOCAB


def test_residency_restricts_only_when_ordinary_residents_are_excluded():
    from app_payload_detail_access import classify_product_access

    def classify(value):
        rec = {"eligibility": [{"eligibilityType": "RESIDENCY_STATUS", "additionalValue": value}]}
        return classify_product_access(rec, dataset="Savings", product_name="Saver")[0]

    assert classify("AU_CITIZEN, AU_PERMANENT_RESIDENT")["categories"] == []
    narrow = classify("Australian citizens only")
    assert narrow["categories"] == ["residency"]
    assert narrow["status"] == "restricted" and narrow["broadlyAvailable"] is False


def test_fee_document_citations_are_not_conditional_evidence():
    _, std = _load_fixture_product("amp-rate-scope-real-20260519.json", dataset="Mortgage")
    for fact in std["facts"]:
        if fact["kind"] == "fee" and not fact.get("condition") and not fact["fee"].get("discounts"):
            assert fact["conditionStatus"] == "none"
            assert fact["evidenceState"] != "conditional"


def test_unspecified_lvr_does_not_reclassify_standard_mortgage():
    from app_payload_detail_standardize import apply_detail_standardization

    _, std = _load_fixture_product("macquarie-income-real-20260519.json", dataset="Mortgage")
    row = {"product_key": std["productKey"], "lvr_tier": "lvr_unspecified", "account_class": "standard"}
    details = {std["productKey"]: {"standardized": std}}
    apply_detail_standardization([], details, {"Mortgage": {"rates": [row]}})
    assert row["account_class"] == "standard"
    assert "lvr_max" not in row
