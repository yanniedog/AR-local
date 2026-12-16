"""Source-linked condition measurements across every real December bonus row."""
from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest

from app_payload_bonus_measurements import measurements
from app_payload_decision_facts import attach_decision_facts, disclosure_counts, disclosure_hints, _text
from app_payload_disclosure_guide import reconcile_guides


def fields(text):
    return [(m["kind"], m["value"]) for m in measurements([("term", _text(text))])]


def test_replay_every_bonus_rate_and_preserve_scope():
    data = (Path(__file__).parent / "fixtures/saver-measurements-20261216.json.gz").read_bytes()
    assert hashlib.sha256(data).hexdigest() == "d0715558a38d33d47fd01a6675a279daebd848b1f03ab537d6d1b93b0647bcc1"
    fixture = json.loads(gzip.decompress(data))
    assert fixture["manifestSha256"] == "961e6c7992368a65bdfbabee29560f0a0f6ba24ec74fe671fa9bac0f19068010"
    products = fixture["products"]
    sections = {"Savings": {"rates": fixture["rows"]}}
    attach_decision_facts(products, sections, "2026-12-16")
    inventory = {key: d["decisionFacts"] for key, d in products.items()}
    observations = [(k, b) for k, f in inventory.items() for b in f["bonus"]]
    assert len(observations) == 244
    measured = 0
    for key, row in observations:
        if row["state"] != "review":
            assert not row.get("measurements")
            continue
        measured += bool(row["measurements"])
        assert row["measurements"] or row["depositCents"]
        for item in row["measurements"]:
            assert item["sources"] and set(item["sources"]).issubset(row["sources"])
            for ref in item["sources"]:
                if ref != "term":
                    entry = products[key]["rateConditions"]["entries"][ref]
                    assert entry["rateIndex"] == row["rateIndex"] and entry["rateFamily"] == "deposit"
                    assert not entry.get("tierSourcePointer")
    assert measured == 182
    counts = disclosure_counts(inventory.values())["rowsByMeasurement"]
    assert counts["singleCents"] == 7 and counts["interestNotDeposit"] == 3 and counts["bonusCapCents"] == 1
    summary, report = reconcile_guides("2026-12-16", products, inventory, sections)
    assert summary["productRules"] == 23
    assert summary["missingBonusRowsWithProductRule"] == 30
    assert summary["tierEvidenceGroups"] == 22
    assert summary["measurementDisagreements"] == 1 and summary["unparsedScopes"] == 0
    conflict, = report["measurementDisagreements"]
    assert conflict["product"].endswith("|NAB Reward Saver")
    assert conflict["kinds"] == ["penultimateBankingDay"] and conflict["rateIndex"] == 2
    assert summary["guideConflicts"] == 0 and report["guideDrift"] == []
    for key, guide in report["guides"].items():
        for tier in guide.get("tiers", []):
            assert tier["measurements"]
            for item in tier["measurements"]:
                for ref in item["sources"]:
                    entry = products[key]["rateConditions"]["entries"][ref]
                    assert entry["tierSourcePointer"] == tier["tierSourcePointer"]
                    assert entry["rateIndex"] == tier["rateIndex"]


def test_repeated_evidence_and_opposite_cutoffs_remain_auditable():
    items = measurements([("term", "deposit before the second last banking day"),
                          (1, "deposit on or before the second last banking day"),
                          (3, "deposit before the second last banking day")])
    assert items == [
        {"kind": "penultimateBankingDay", "value": 0, "sources": ["term", 3]},
        {"kind": "penultimateBankingDay", "value": 1, "sources": [1]},
    ]


def test_transaction_account_is_not_a_purchase_requirement():
    text = _text("$2,000 from an external account to your linked SpendME transaction account")
    assert disclosure_hints([text]) == ([], ["external", "linked"])
    assert fields(text) == [("spendMeCents", 200_000)]
    assert fields(text + " or your savings account") == []
    assert "purchases" in disclosure_hints(["make 5 transactions with the linked transaction account"])[1]


def test_unparsed_or_ambiguous_scopes_stay_in_the_backlog():
    data = {"k": {"coverage": {}, "bonus": [
        {"rateIndex": 1, "state": "review", "depositCents": [], "measurements": []},
        {"rateIndex": 2, "state": "review", "depositCents": [], "measurements": [
            {"kind": "withdrawals", "value": 0}, {"kind": "withdrawals", "value": 1}]},
    ]}}
    summary, report = reconcile_guides("2026-12-16", {"k": {}}, data, {})
    assert summary["measurementDisagreements"] == summary["unparsedScopes"] == 1
    assert report["unparsedScopes"] == [{"product": "k", "rateIndex": 1}]
    assert report["measurementDisagreements"] == [{"product": "k", "rateIndex": 2, "kinds": ["withdrawals"]}]


def test_balances_growth_ages_and_withdrawal_units_do_not_collapse():
    assert fields("Grow your account by at least $0.01 a month for customers under 21 and keep your balance above $0.") == [
        ("growthUnder21Cents", 1)]
    assert fields("Grow your account by at least $50 a month for customers 21 or over and keep your balance above $0.") == [
        ("growthFrom21Cents", 5000)]
    assert fields("Deposit $1,500 per month, withdraw up to $1,000 per month (maximum 4 withdrawals per month).") == [
        ("withdrawalCents", 100000), ("withdrawals", 4)]
    assert fields("Grow your balance by any amount (excluding interest).") == [("growth", 1), ("interestExcluded", 1)]
    assert fields("Make five eligible Visa Debit card purchases each month.") == [("activity", 5)]


@pytest.mark.parametrize("phrase", [
    "Grow your savings by $5.123", "Grow your balance by $5 million", "Grow $5%", "Grow your balance by 5%",
    "Open a single deposit account", "At least one eligible deposit account is required",
    "Make 5 transaction accounts", "No withdrawal fee", "No withdrawals fees", "without withdrawal penalties",
    "Withdrawals are allowed", "Deposit into your transaction account", "Increase your credit limit by $100",
    "Grow $5 rewards", "No account fees for the first 5 months.", "Excluding interest on loans.",
    "Up to $250,000", "Example 2: interest on your savings balance", "your withdrawal limit is $100",
])
def test_no_numbers_from_unrelated_fields(phrase):
    assert fields(phrase) == []


def test_age_qualifiers_survive_sentence_boundaries():
    for end in ["", ".", ", and earn bonus interest."]:
        assert fields("Grow your balance by $1 a month for customers under 21" + end) == [
            ("growthUnder21Cents", 100)]
        assert fields("Grow your balance by $5 a month for customers 21 or over" + end) == [
            ("growthFrom21Cents", 500)]


def test_minimum_single_deposit_is_not_a_balance_cap():
    assert fields("Make at least one deposit of at least $1.00 and no withdrawals each month.") == [
        ("deposit", 1), ("singleCents", 100), ("withdrawals", 0)]
    assert fields("Bonus interest paid on portion of account balance up to $250,000.") == [
        ("bonusCapCents", 25_000_000)]
    assert fields("Interest paid on portion of account balance up to $250,000.") == []


def test_interest_credit_deposit_exclusions_are_distinct_from_growth():
    assert fields("Interest credits do not constitute a deposit.") == [("interestNotDeposit", 1)]
    assert fields("Make at least one eligible deposit. Interest paid into the account doesn't count.") == [
        ("deposit", 1), ("interestNotDeposit", 1)]
    assert fields("Interest paid into the account doesn't count towards growth.") == []
    assert fields("Make at least one deposit. Interest paid into the account doesn't count towards growth.") == [
        ("deposit", 1)]
    assert fields("Interest credits do not constitute a deposit fee.") == []
