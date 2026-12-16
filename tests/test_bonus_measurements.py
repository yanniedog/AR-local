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
    assert measured == 188
    parents = [b for _, b in observations if "rateOnly" in b]
    assert len(parents) == 22
    for b in parents:
        assert b["state"] == "unscoped" and not b["measurements"] and b["rateOnly"]["measurements"]
        for m in b["rateOnly"]["measurements"]:
            assert set(m["sources"]) <= set(b["sources"])
    assert sum(any(m["kind"] == "loseBoth" for m in b["rateOnly"]["measurements"]) for b in parents) == 2
    coverage = disclosure_counts(inventory.values())
    counts = coverage["rowsByMeasurement"]
    assert counts["singleCents"] == 7 and counts["interestNotDeposit"] == 21 and counts["bonusCapCents"] == 7
    assert counts["closureForfeit"] == 9 and counts["noTransfers"] == 1
    assert counts["positiveBalance"] == 18 and counts["creditThroughout"] == 23
    assert counts["excludeOffsets"] == counts["combinedGrowth"] == 4
    assert counts["interestExcluded"] == 42
    summary, report = reconcile_guides("2026-12-16", products, inventory, sections)
    assert summary["productRules"] == 23
    assert summary["missingBonusRowsWithProductRule"] == 30
    assert summary["tierEvidenceGroups"] == 22
    assert summary["measurementDisagreements"] == 1
    assert summary["unparsedScopes"] == coverage["unparsedReviewRows"] == 78
    assert summary["unparsedSourceReasons"] == {
        "label": 39, "periodCode": 29, "unspecified": 6, "website": 1, "durationWithoutSubject": 3,
    }
    assert sum(len(scope["sources"]) for scope in report["unparsedScopes"]) == 78
    assert summary["unresolvedParentRates"] == 22
    assert_partial_sources(report, inventory, products)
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


def assert_partial_sources(report, inventory, products):
    gaps = {}
    for scope in report["unparsedScopes"]:
        key, index = scope["product"], scope["rateIndex"]
        row, = [b for b in inventory[key]["bonus"] if b["rateIndex"] == index]
        assert scope["sources"] == row["unparsedSources"]
        assert set(scope["sources"]) < set(row["sources"])
        assert not any(set(scope["sources"]) & set(m["sources"]) for m in row["measurements"])
        gaps[key, index] = scope["sources"]
    # The cap and account availability each keep independent source references.
    boss, = [k for k in products if k.endswith("|Boss Saver")]
    assert (boss, 1) not in gaps
    row, = inventory[boss]["bonus"]
    by_kind = {m["kind"]: m for m in row["measurements"]}
    assert by_kind["bonusCapCents"]["value"] == 10_000_000
    assert 5 in by_kind["bonusCapCents"]["sources"]
    assert by_kind["existingCustomers"]["sources"] == [0]
    assert products[boss]["rateConditions"]["entries"][0]["text"] == "Rate available to existing customers."
    mystate, = [k for k in products if k.startswith("MyState Bank|") and k.endswith("|Bonus Saver")]
    assert (mystate, 2) not in gaps
    assert gaps[mystate, 1] == [0]
    assert inventory[mystate]["bonus"][0]["unparsedReasons"] == ["website"]
    assert any(m == {"kind": "glideOrBasic", "value": 1, "sources": ["term"]}
               for m in inventory[mystate]["bonus"][1]["measurements"])


def test_monthly_credit_target_is_distinct_from_balance_and_rate():
    text = "Minimum $200 in deposits (credits) to the account during the calendar month."
    assert disclosure_hints([_text(text)])[0] == [20000]
    for wrong in ("Deposit fee", "No minimum", "Balance of"):
        assert disclosure_hints([_text(text.replace("Minimum", wrong))])[0] == []
    assert fields("Bonus rate applies if Bonus Criteria is met. Otherwise only base rate (0.05%) will apply") == [
        ("baseMilliPercent", 50)]
    assert fields("Bonus rate applies if Bonus Criteria is met. Otherwise only base rate (0.0555%) will apply") == []
    assert not fields("Bonus interest is paid on balances up to $500 with balances in excess of $700 "
                      "receiving the standard rate.")


def test_opening_restriction_does_not_replace_the_reward_period():
    wording = ("Introductory bonus margin is only available for a period of 4 months to customers who "
               "have not held a NAB iSaver in the last 12 months (on balances up to $20 million).")
    assert fields(wording) == [
        ("bonusCapCents", 2_000_000_000), ("introMonths", 4), ("priorHoldingMonths", 12)]
    assert not fields(wording.replace("$20 million", "$20 thousand"))
    assert not fields(wording.replace("have not", "have"))


def test_unknown_phrase_stays_in_review_and_duplicated_rate_indices_have_no_parent_facts():
    from app_payload_decision_facts import _bonus, scoped_measurements
    observed = scoped_measurements([("term", "bonus"), (2, "p1m"), (4, "a new bank qualifier")])
    assert observed == {"measurements": [], "unparsedSources": ["term", 2, 4],
                        "unparsedReasons": ["label", "periodCode", "review"]}
    assert "rateOnly" not in _bonus({"rate_index": 1, "term": "calculated daily and paid monthly."}, {}, True)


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


@pytest.mark.parametrize("phrase", [
    "A single deposit is not required.", "At least one deposit isn't necessary.",
    "A single deposit of $50 is not required.", "You do not need to make at least one deposit.",
    "No withdrawals are required.", "No withdrawal is needed.", "You are not required to deposit $500.",
])
def test_waived_conditions_do_not_become_requirements(phrase):
    assert fields(phrase) == []
    assert disclosure_hints([_text(phrase)])[0] == []


def test_each_measurement_stays_with_its_qualifier():
    assert fields("Customers under 21 must grow their balance by $5. "
                  "For customers 21 or over, grow your balance by $50.") == [
        ("growthFrom21Cents", 5000), ("growthUnder21Cents", 500)]
    assert fields("Grow your balance by $5 per month for customers under 21.") == [("growthUnder21Cents", 500)]
    assert fields("Grow your balance by $5 per month for customers 21 or over.") == [("growthFrom21Cents", 500)]
    assert fields("Grow your balance by $5. Interest payments don't count as deposits.") == [
        ("growthCents", 500), ("interestNotDeposit", 1)]
    assert fields("Deposits (excluding interest) must exceed withdrawals.") == [("interestNotDeposit", 1)]
    assert fields("Grow your balance by $5. Deposits must exclude interest.") == [
        ("growthCents", 500), ("interestNotDeposit", 1)]
    assert fields("Interest payments do not count as deposits, and grow your balance by any amount.") == [
        ("growth", 1), ("interestNotDeposit", 1)]
    assert fields("The fee increases by $10 by the end of each calendar month.") == []
    assert fields("You are not required to grow your balance by $100.") == []
    assert fields("A single deposit is not required. No withdrawals are allowed.") == [("withdrawals", 0)]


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
