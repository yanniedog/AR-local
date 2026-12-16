import copy
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from app_payload_decision_audit import audit, selected_edition
from app_payload_decision_facts import attach_decision_facts

KEY = "Great Southern Bank|2000-3100|TRANS_AND_SAVINGS_ACCOUNTS|Home Saver"
TERM = ("Receive bonus interest on balances up to $100,000 when you deposit $2,000 or more each month "
        "into your Everyday Edge Account from a non-Great Southern Bank account and make five or "
        "more Visa Debit Card purchases.")


def case(term=TERM, entries=(), duplicate=False):
    row = {"product_key": KEY, "rate_index": 1, "rate_type": "BONUS", "term": term}
    sections = {"Savings": {"rates": [row] * (2 if duplicate else 1)}}
    detail = {"rateConditions": {"entries": entries}}
    attach_decision_facts({KEY: detail}, sections)
    return detail["decisionFacts"]


def test_conditional_amount_not_cap_and_no_authorisation():
    info = case()
    row, = info["bonus"]
    assert row["depositCents"] == [200000]
    assert row["state"] == "review" and row["sources"] == ["term"]
    assert set(row["signals"]) >= {"external", "linked", "purchases"}
    assert info["coverage"]["conditions"] == "row"
    assert info["coverage"]["fees"] == info["coverage"]["terms"] == "missing"


def test_sibling_tiers_and_conflicts_cannot_silently_fill_a_gap():
    other = {"rateIndex": 2, "rateFamily": "deposit", "text": "Deposit $10.00"}
    assert case("", [other])["bonus"][0]["state"] == "missing"
    same = {**other, "rateIndex": 1}
    row, = case(entries=[other, same])["bonus"]
    assert row["state"] == "conflict" and row["depositCents"] == [1000, 200000]
    assert row["sources"] == ["term", 1]
    assert row["measurements"] == [{"kind": "activity", "value": 5, "sources": ["term"]}]
    tier = {**same, "tierSourcePointer": "/depositRates/0/tiers/0"}
    row, = case("", [tier])["bonus"]
    assert row["state"] == "unscoped" and not row["depositCents"]
    assert [b["state"] for b in case(duplicate=True)["bonus"]] == ["unscoped"] * 2


def test_amount_boundaries_and_exclusions():
    for text in ("deposit $50k", "deposit $1,00", "deposit $23.456", "balance $5,000", "deposit $1 million"):
        assert not case(text)["bonus"][0]["depositCents"]
    row, = case("Deposit at least $1,000.50. New funds, salary only, no withdrawals. Grow balance.")["bonus"]
    assert row["depositCents"] == [100050]
    assert set(row["signals"]) >= {"salary", "withdrawals", "growth", "newFunds"}


@pytest.mark.parametrize("text", [
    "deposit a miniumum of $100, make no withdrawals during the month",
    "Atleast $100 has to be deposited throughout the month, No Debits/Withdrawals",
])
def test_observed_deposit_wording_retains_withdrawal_restrictions(text):
    row, = case(text)["bonus"]
    assert row["depositCents"] == [10000]
    assert "withdrawals" in row["signals"] and row["state"] == "review"


def test_missing_inventory_among_published_products_is_drift_but_legacy_remains_readable():
    core = {"run_date": "2026-12-16", "coverage": {"provider_observations": [{"state": "complete"}]},
            "sections": {s: {"rates": [{"product_key": s}]} for s in ("Mortgage", "TD", "Savings")}}
    details = {"products": {s: {} for s in core["sections"]}}
    assert not audit(core, details)["inconsistent"]
    details["decision_measurement_version"] = 1
    attach_decision_facts(details["products"], core["sections"])
    assert not audit(core, details)["inconsistent"]
    del details["products"]["TD"]["decisionFacts"]
    report = audit(core, details)
    assert report["inconsistent"] == ["TD"]
    assert report["summary"]["publishedInventories"] == 2


def test_fee_coverage_reuses_existing_references_without_mutating_evidence():
    detail = {"fees": [{"name": "Account closing fee", "amountStatus": "variable"},
                       {"name": "Monthly service fee", "amountStatus": "fixed", "currency": "AUD"}],
              "standardized": {"documents": [{"relation": "terms", "url": "https://example.com/terms"}]}}
    old = copy.deepcopy(detail)
    attach_decision_facts({KEY: detail}, {})
    facts = detail.pop("decisionFacts")
    assert facts["feeRefs"] == {"close": [0], "review": [0], "keep": [1]}
    assert facts["coverage"]["terms"] == "document"
    assert detail == old


def test_savings_fee_names_exclude_unrelated_services_without_losing_original_references():
    names = [
        "Foreign Currency Conversion Fee", "Foreign cheque conversion", "INTERNATIONAL_CONVERSION_FEE",
        "Optional Overdraft Facility Application Fee", "Sweep Establishment Fee", "Mortgage Discharge Fee",
        "Auto transfer dishonour fee", "Manual Trace Fee", "Overseas Withdrawal", "Paper Statement Fee",
        "Conversion fee", "Periodic Pmt Establishment Fee", "Telegraphic transfer", "Visa card switch fee",
        "Account opening fee", "Domestic electronic transfer", "Switching_fee", "Account closure fee",
        "ACCOUNT_KEEPING_FEE",
        "Automatic Funds Transfer - for Each Subsidiary Account - Establishment Fee",
        "Overdrawn Account Management Fee", "TELEGPRAPHIC_TRANSFER_FEE", "TELE_TRANSFER",
    ]
    detail = {"fees": [{"name": name, "label": "TRANSACTION"} for name in names]}
    attach_decision_facts({KEY: detail}, {"Savings": {"rates": [{"product_key": KEY}]}})
    groups = detail["decisionFacts"]["feeRefs"]
    assert groups == {"open": [14], "move": [15], "switch": [16], "close": [17], "keep": [18],
                      "other": [*range(14), *range(19, len(names))], "review": list(range(len(names)))}
    assert names == [fee["name"] for fee in detail["fees"]]


def test_family_specific_fees_require_unambiguous_product_scope():
    sections = {"Mortgage": {"rates": [{"product_key": "loan"}, {"product_key": "ambiguous"}]},
                "TD": {"rates": [{"product_key": "td"}, {"product_key": "ambiguous"}]}}
    names = ["LOAN_ESTABLISHMENT_FEE", "Discharge fee", "Loan conversion", "Early withdrawal break costs"]
    details = {key: {"fees": [{"name": n} for n in names]} for key in ("loan", "td", "ambiguous", "no rate")}
    attach_decision_facts(details, sections)
    assert details["loan"]["decisionFacts"]["feeRefs"]["open"] == [0]
    assert details["loan"]["decisionFacts"]["feeRefs"]["close"] == [1, 3]
    assert details["loan"]["decisionFacts"]["feeRefs"]["switch"] == [2]
    assert details["td"]["decisionFacts"]["feeRefs"]["close"] == [3]
    for key in ("ambiguous", "no rate"):
        assert details[key]["decisionFacts"]["feeRefs"]["other"] == list(range(4))


def test_legacy_audit_reports_original_failure_groups_without_inventing_provider_counts():
    root = Path(__file__).resolve().parents[1] / "docs/evidence/backup-observation-20260911/publication"
    core, details = (json.loads(gzip.decompress((root / f"v1-{kind}.json.gz").read_bytes()))
                     for kind in ("core", "details"))
    report = audit(core, details)
    assert report["summary"]["products"] == len(details["products"])
    assert report["summary"]["providers"] is None
    assert report["unresolvedProviders"] is None
    assert report["providerFailures"] == core["coverage"]["provider_failures"]
    assert report["summary"]["providerFailureGroups"] == len(core["coverage"]["provider_failures"]) > 0


def test_daily_audit_checks_selected_head_content_and_coverage():
    day = "2026-12-16"
    tag = f"app-payload-{day}-r000002"
    manifest = {"tag": tag, "run_date": day, "files": {}}
    files = {}
    core = {"sections": {s: {"rates": [{"product_key": s}]} for s in ("Mortgage", "TD", "Savings")},
            "coverage": {"provider_observations": [{"state": "partial"}]}}
    for kind, data in (("core", core), ("details", {"products": {"Savings": {"decisionFacts": {}}}})):
        raw = gzip.compress(json.dumps({"run_date": day, **data}).encode())
        name = f"{kind}-{day}-123456789abc.json.gz"
        files[f"{tag}/{name}"] = raw
        manifest["files"][kind] = {"name": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    payload = json.dumps(manifest).encode()
    files[tag + "/manifest.json"] = payload
    head = {"revision": 2, "manifest_sha256": hashlib.sha256(payload).hexdigest()}
    files["app-payload-latest/dates-index.json"] = json.dumps({"revision_heads": {day: head}, "latest_date": day}).encode()
    def read(path, limit):
        return files[path][:limit + 1]
    _, core, details = selected_edition(read)
    report = audit(core, details)
    assert report["summary"]["missingDetailRows"] == 2
    assert report["inconsistent"] == ["Savings"]
    assert report["unresolvedProviders"] == [{"state": "partial"}]
    files[f"{tag}/{name}"] = b"?" * len(raw)
    with pytest.raises(ValueError, match="digest"):
        selected_edition(read)
