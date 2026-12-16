"""A provider reference never changes a captured rate, tier or fee."""
import copy
import gzip
import hashlib
import json
import sys
from pathlib import Path

import pytest

from app_payload_decision_facts import attach_decision_facts
from app_payload_decision_audit import audit
from app_payload_disclosure_guide import SOURCES, reconcile_guides
from disclosure_source_watch import check, fetch, watched


DAY = "2026-12-16"
MANIFEST = "961e6c7992368a65bdfbabee29560f0a0f6ba24ec74fe671fa9bac0f19068010"


def edition():
    # Complete published records and every rate row for the 21 reviewed
    # accounts, a two-tier IMB account and two bank-reference cases.
    data = Path(__file__).with_name("fixtures").joinpath("disclosures-20261216-r2.json.gz").read_bytes()
    assert hashlib.sha256(data).hexdigest() == "caefb540830a23824ec4d2d41bad469d63272c8b04d070e77d81e8aaba4dedab"
    sample = json.loads(gzip.decompress(data))
    assert sample["manifestSha256"] == MANIFEST and sample["tag"] == "app-payload-2026-12-16-r000002"
    return sample["core"], sample["details"]


def case(key):
    if key == "QBANK|S70_Bonus|TRANS_AND_SAVINGS_ACCOUNTS|Bonus Saver":
        q = json.loads(Path(__file__).with_name("fixtures").joinpath("qbank-bonus-20261217.json").read_bytes())
        assert q["manifestSha256"] == "b9f45ac3ad8bfd6fb7bb107f817511853c708d9b13f4a317861e9d88f68571a1"
        assert all(row["product_key"] == key for row in q["rows"])
        return {key: q["detail"]}, {"Savings": {"rates": q["rows"]}}
    core, details = edition()
    if key not in details["products"]:
        path = Path(__file__).with_name("fixtures") / "saver-measurements-20261216.json.gz"
        sample = json.loads(gzip.decompress(path.read_bytes()))
        assert sample["manifestSha256"] == MANIFEST
        details = {"products": sample["products"]}
        core = {"sections": {"Savings": {"rates": sample["rows"]}}}
    section = details["products"][key]["standardized"]["identity"]["dataset"]
    rows = [r for r in core["sections"][section]["rates"] if r["product_key"] == key]
    assert rows
    return {key: details["products"][key]}, {section: {"rates": rows}}


@pytest.mark.parametrize("selection", ["selected", "changed", "unavailable"])
def test_daily_command_retains_bank_drift_and_rechecks_the_selected_edition(tmp_path, monkeypatch, selection):
    import app_payload_decision_audit as command
    import disclosure_source_watch as watch
    target = tmp_path / "daily.json"
    core, details = edition()
    monkeypatch.setattr(sys, "argv", ["audit", "--output", str(target)])
    monkeypatch.setattr(command, "selected_edition", lambda: (MANIFEST, core, details))
    monkeypatch.setattr(watch, "reference_report", lambda: {"checks": {"bank": {"status": "review"}}})

    def refresh(path, limit):
        assert path == "app-payload-latest/dates-index.json"
        assert json.loads(target.read_bytes())["manifestSha256"] == MANIFEST
        if selection == "unavailable":
            raise OSError("offline")
        selected = MANIFEST if selection == "selected" else "0" * 64
        return json.dumps({"latest_date": DAY, "revision_heads": {DAY: {"manifest_sha256": selected}}}).encode()

    monkeypatch.setattr(command, "_fetch", refresh)
    message = "markers changed" if selection == "selected" else "edition changed"
    with pytest.raises(SystemExit, match=message):
        command.main()
    value = json.loads(target.read_bytes())
    assert value["summary"]["products"] == 24 and value["manifestSha256"] == MANIFEST
    assert value["bankReferences"]["checks"]["bank"]["status"] == "review"
    assert value["selectionAfterReferences"] == selection


@pytest.mark.parametrize("key", SOURCES["rules"])
def test_exact_current_overview_and_identity_with_no_invented_tier(key):
    products, sections = case(key)
    source = copy.deepcopy(products[key])
    review = SOURCES["rules"][key].get("reviewed", DAY)
    if review > DAY:
        attach_decision_facts(products, sections, DAY)
        assert "productRule" not in products[key].get("decisionGuide", {})
    for day in ("2026-12-15", "2027-02-15", None, "invalid"):
        attach_decision_facts(products, sections, day)
        assert "productRule" not in products[key].get("decisionGuide", {})
    attach_decision_facts(products, sections, review)
    entry = products[key]
    assert entry["decisionGuide"]["productRule"] == SOURCES["rules"][key]
    facts = {key: entry["decisionFacts"]}
    _, report = reconcile_guides(review, products, facts, sections)
    assert not report["guideDrift"]
    entry["decisionGuide"]["reviewed"] = "2026-12-01"
    assert reconcile_guides(review, products, facts, sections)[1]["guideDrift"] == [key]
    del entry["decisionGuide"]
    assert reconcile_guides(review, products, facts, sections)[1]["guideDrift"] == [key]
    for edit in ({"isTailored": True}, {"productId": "other"}, {"name": "other"},
                 {"dataset": "TD"}, {"provider": "other"}, {"provider": None}):
        products[key] = copy.deepcopy(source)
        products[key]["standardized"]["identity"].update(edit)
        attach_decision_facts(products, sections, review)
        assert "productRule" not in products[key].get("decisionGuide", {})
    products[key] = copy.deepcopy(source)
    products[key]["displayIdentity"]["provider"] = "other"
    attach_decision_facts(products, sections, review)
    assert "productRule" not in products[key].get("decisionGuide", {})
    products[key] = copy.deepcopy(source)
    products[key]["links"]["overview"] += "?moved"
    attach_decision_facts(products, sections, review)
    assert "productRule" not in products[key].get("decisionGuide", {})


def test_separate_library_cannot_resolve_an_absent_fee_or_terms():
    core, _ = edition()
    key = core["sections"]["Mortgage"]["rates"][0]["product_key"]
    products, sections = case(key)
    detail = products[key]
    original = copy.deepcopy(detail.get("fees"))
    attach_decision_facts(products, sections, DAY)
    assert detail["decisionGuide"]["providerReference"] == SOURCES["libraries"]["Darling Downs Bank"]["Mortgage"]
    assert detail["decisionFacts"]["coverage"]["terms"] == detail["decisionFacts"]["coverage"]["pricing"] == "missing"
    assert detail.get("fees") == original
    detail["standardized"]["identity"]["provider"] = detail["displayIdentity"]["provider"] = "other"
    attach_decision_facts(products, sections, DAY)
    assert "providerReference" not in detail.get("decisionGuide", {})


@pytest.mark.parametrize("removed", ["inventory", "guides"])
def test_missing_extensions_cannot_discard_the_entire_inventory_as_legacy(removed):
    core, details = edition()
    products = details["products"]
    legacy = audit(core, details)
    assert not legacy["guideDrift"] and not legacy["inconsistent"]
    details["decision_measurement_version"] = 1
    attach_decision_facts(products, core["sections"], DAY)
    report = audit(core, details)
    assert not report["guideDrift"] and not report["inconsistent"]
    assert report["summary"]["productRules"] == 21
    assert report["summary"]["missingBonusRowsWithProductRule"] == 30
    assert report["summary"]["bonusStatus"]["missing"] == 30
    assert report["summary"]["tierEvidenceGroups"] == 2
    for product in products.values():
        if removed == "inventory":
            del product["decisionFacts"]
        else:
            del product["decisionGuide"]
            del product["decisionFacts"]["guideVersion"]
    report = audit(core, details)
    assert set(report["inconsistent"]) == set(products)
    if removed == "guides":
        assert set(report["guideDrift"]) == set(products)


@pytest.mark.parametrize("ending,description,flag", [
    ("|Reward Saver", "Deposit $50 this month. No withdrawals.", True),
    ("|Reward Saver", "Deposit $10 and make up to one withdrawal per month.", True),
    ("|Reward Saver", "No withdrawal fees.", False),
    ("|Reward Saver", "No withdrawals.", False),
    ("|Spring Load", "No withdrawals this month.", True),
    ("|Spring Load", "Up to five withdrawals.", False),
])
def test_conflicting_product_clues_cannot_change_rate_facts(ending, description, flag):
    key = next(k for k in SOURCES["rules"] if k.endswith(ending))
    products, sections = case(key)
    attach_decision_facts(products, sections, DAY)
    original = products[key]["decisionFacts"]["bonus"]
    products[key]["description"] = description
    attach_decision_facts(products, sections, DAY)
    guide = products[key]["decisionGuide"]
    assert bool(guide.get("conflict")) == flag
    if "fees" not in description:
        assert "withdrawals" in guide["context"]["signals"] and guide["context"]["withdrawalLimits"]
    assert products[key]["decisionFacts"]["bonus"] == original


@pytest.mark.parametrize("root", ["", "/data"])
def test_sibling_tier_notes_stay_separate_with_source_indices(root):
    _, details = edition()
    key = next(k for k in details["products"] if k.endswith("|Reward Saver Kick Start"))
    products, sections = case(key)
    for e in products[key]["rateConditions"]["entries"]:
        for field in ("rateSourcePointer", "sourcePointer", "tierSourcePointer"):
            e[field] = root + e[field].removeprefix("/data")
    attach_decision_facts(products, sections, DAY)
    detail = products[key]
    assert detail["decisionFacts"]["bonus"][0]["state"] == "unscoped"
    assert [(t["rateIndex"], t["depositCents"], t["sources"]) for t in detail["decisionGuide"]["tiers"]] == [
        (1, [2000], [0, 1]), (2, [2000], [2, 3])]
    assert "productRule" not in detail["decisionGuide"]
    # Mutate the captured non-bonus sibling's ordinal to create a duplicate.
    rows = sections["Savings"]["rates"]
    next(r for r in rows if r["rate_type"] == "VARIABLE")["rate_index"] = 1
    attach_decision_facts(products, sections, DAY)
    assert [t["rateIndex"] for t in detail["decisionGuide"]["tiers"]] == [2]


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
