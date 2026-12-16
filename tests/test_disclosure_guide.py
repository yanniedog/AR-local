"""A provider reference never changes a captured rate, tier or fee."""
import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

from app_payload_decision_facts import attach_decision_facts
from app_payload_decision_audit import audit
from app_payload_disclosure_guide import SOURCES, reconcile_guides
from disclosure_source_watch import check, fetch, watched


def test_daily_command_retains_bank_drift_alongside_the_verified_inventory(tmp_path, monkeypatch):
    import app_payload_decision_audit as audit
    import disclosure_source_watch as watch
    target = tmp_path / "daily.json"
    core = {"run_date": DAY, "sections": {k: {"rates": [{"product_key": "key"}]}
                                          for k in ("Savings", "Mortgage", "TD")}}
    monkeypatch.setattr(sys, "argv", ["audit", "--output", str(target)])
    monkeypatch.setattr(audit, "selected_edition", lambda: ("digest", core, {"products": {"key": {}}}))
    monkeypatch.setattr(watch, "reference_report", lambda: {"checks": {"bank": {"status": "review"}}})
    with pytest.raises(SystemExit, match="markers changed"):
        audit.main()
    value = json.loads(target.read_bytes())
    assert value["summary"]["products"] == 1 and value["manifestSha256"] == "digest"
    assert value["bankReferences"]["checks"]["bank"]["status"] == "review"

DAY = "2026-12-16"


def case(key, section="Savings", description=None):
    bank, product, category, name = key.split("|")
    identity = {"dataset": section, "productId": product, "name": name, "productCategory": category,
                "isTailored": False}
    detail = {"description": description,
              "standardized": {"schemaVersion": 2, "productKey": key, "identity": identity},
              "links": {"overview": SOURCES["rules"].get(key, {}).get("overview")}}
    rows = [{"product_key": key, "rate_type": "BONUS", "rate_index": 1}]
    return {key: detail}, {section: {"rates": rows}}


@pytest.mark.parametrize("key", SOURCES["rules"])
def test_exact_current_overview_and_identity_with_no_invented_tier(key):
    products, sections = case(key)
    source = copy.deepcopy(products[key])
    for day in ("2026-12-15", "2027-02-15", None, "invalid"):
        attach_decision_facts(products, sections, day)
        assert "decisionGuide" not in products[key]
    attach_decision_facts(products, sections, DAY)
    entry = products[key]
    assert entry["decisionGuide"]["productRule"] == SOURCES["rules"][key]
    assert entry["decisionFacts"]["bonus"][0]["state"] == "missing"
    stats, report = reconcile_guides(DAY, products, {key: entry["decisionFacts"]}, sections)
    assert not report["guideDrift"] and stats["missingBonusRowsWithProductRule"] == 1
    assert report["backlog"][0]["unresolvedBonusRows"] == [1]
    entry["decisionGuide"]["reviewed"] = "2026-12-01"
    assert reconcile_guides(DAY, products, {key: entry["decisionFacts"]}, sections)[1]["guideDrift"] == [key]
    del entry["decisionGuide"]
    assert reconcile_guides(DAY, products, {key: entry["decisionFacts"]}, sections)[1]["guideDrift"] == [key]
    for edit in ({"isTailored": True}, {"productId": "other"}, {"name": "other"}, {"dataset": "TD"}):
        products[key] = copy.deepcopy(source)
        products[key]["standardized"]["identity"].update(edit)
        attach_decision_facts(products, sections, DAY)
        assert "productRule" not in products[key].get("decisionGuide", {})
    products[key] = copy.deepcopy(source)
    products[key]["links"]["overview"] += "?moved"
    attach_decision_facts(products, sections, DAY)
    assert "productRule" not in products[key].get("decisionGuide", {})


def test_separate_library_cannot_resolve_an_absent_fee_or_terms():
    key = "Darling Downs Bank|a|RESIDENTIAL_MORTGAGES|Loan"
    products, sections = case(key, "Mortgage")
    attach_decision_facts(products, sections, DAY)
    detail = products[key]
    assert detail["decisionGuide"]["providerReference"] == SOURCES["libraries"]["Darling Downs Bank"]["Mortgage"]
    assert detail["decisionFacts"]["coverage"]["fees"] == detail["decisionFacts"]["coverage"]["terms"] == "missing"
    assert "fees" not in detail and not detail["decisionFacts"]["feeRefs"]


def test_published_guide_prevents_discarding_the_entire_inventory_as_legacy():
    key = next(iter(SOURCES["rules"]))
    products, sections = case(key)
    for section in ("Mortgage", "TD"):
        products[section] = {}
        sections[section] = {"rates": [{"product_key": section}]}
    core = {"run_date": DAY, "sections": sections}
    attach_decision_facts(products, sections, DAY)
    assert "decisionGuide" in products[key]
    assert audit(core, {"products": products})["inconsistent"] == []
    for product in products.values():
        del product["decisionFacts"]
    assert set(audit(core, {"products": products})["inconsistent"]) == set(products)
    del products[key]["decisionGuide"]
    assert audit(core, {"products": products})["inconsistent"] == []


def test_clashing_hint_is_retained_as_a_warning_and_not_promoted():
    key = next(k for k in SOURCES["rules"] if k.endswith("|Reward Saver"))
    products, sections = case(key, description="Deposit $50 this month. No withdrawals.")
    attach_decision_facts(products, sections, DAY)
    guide = products[key]["decisionGuide"]
    assert guide["conflict"] and guide["context"]["depositCents"] == [5000]
    assert guide["productRule"]["deposit"] == 1000
    assert products[key]["decisionFacts"]["bonus"][0]["depositCents"] == []


@pytest.mark.parametrize("root", ["", "/data"])
def test_sibling_tier_notes_stay_separate_with_source_indices(root):
    key = "Any|a|TRANS_AND_SAVINGS_ACCOUNTS|Product"
    products, sections = case(key)
    def entry(n):
        rate = root + "/depositRates/0"
        tier = f"{rate}/tiers/{n}"
        return {"rateFamily": "deposit", "rateIndex": 1, "rateSourcePointer": rate,
                "tierSourcePointer": tier, "sourcePointer": tier + "/additionalInfo",
                "text": f"Deposit $1{n}. No withdrawals."}
    products[key]["rateConditions"] = {"entries": [entry(0), entry(1), dict(entry(0), rateIndex=2),
                                                   dict(entry(0), tierSourcePointer="/wrong")]}
    attach_decision_facts(products, sections, DAY)
    detail = products[key]
    assert detail["decisionFacts"]["bonus"][0]["state"] == "unscoped"
    assert [(t["depositCents"], t["sources"]) for t in detail["decisionGuide"]["tiers"]] == [
        ([1000], [0]), ([1100], [1])]
    assert "productRule" not in detail["decisionGuide"]
    # Raw indices are ambiguous even when only one of the siblings offers a bonus.
    sections["Savings"]["rates"].append({"product_key": key, "rate_type": "VARIABLE", "rate_index": 1})
    attach_decision_facts(products, sections, DAY)
    assert "tiers" not in detail.get("decisionGuide", {})


def test_watcher_uses_only_pinned_references_and_never_accepts_bad_content():
    pins = json.loads(Path(__file__).resolve().parents[1].joinpath("disclosure_checks.json").read_bytes())
    assert set(pins) == set(watched())
    with pytest.raises(ValueError, match="unreviewed"):
        fetch("https://untrusted.invalid/")
    page = lambda _: b"<style>secret</style><b>NO</b> withdrawals" + b" word" * 100
    assert check("html", {"markers": ["no withdrawals"]}, page)["status"] == "markersPresent"
    assert check("html", {"markers": ["secret"]}, page)["status"] == "review"
    assert check("html", {"markers": ["bonus"]}, lambda _: b"blocked")["status"] == "unavailable"
    assert check("html", {"document": "/old.pdf"}, page)["status"] == "review"
    doc = b"%PDF-1.5 test %%EOF"
    digest = hashlib.sha256(doc).hexdigest()
    assert check("x.pdf", {"sha256": digest}, lambda _: doc)["status"] == "sameFile"
    assert check("x.pdf", {"sha256": digest}, lambda _: doc + b"x")["status"] == "review"
