"""Retained December CDR statements and dashboard parity on the same wire fields."""
import json
from pathlib import Path
import re
import subprocess

from cdr_ribbon_normalize import ribbon_columns_for_bank_rate_row
from cdr_term_deposit_normalize import normalize_interest_payment, parse_term_months


ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests/fixtures/td-application-20261216.json").read_bytes())


def check_both(pairs):
    rows, expected = zip(*pairs)
    actual = [normalize_interest_payment(row, parse_term_months(row.get("additionalValue"))) for row in rows]
    assert actual == list(expected)
    program = """
        require('./dashboard/cdr-td-payment.js');
        const api = globalThis.LocalCdrTdPayment;
        const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
        console.log(JSON.stringify(input.map(row =>
            api.normalizeInterestPayment(row, api.parseTermMonths(row.additionalValue)))));
    """
    result = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps(rows),
                            text=True, capture_output=True, check=True, timeout=25)
    assert json.loads(result.stdout) == actual


def test_published_statements_confirm_the_structured_payment_date():
    assert len({c["provider"] for c in CASES}) == 8
    for case in CASES:
        assert case["productId"] and case["rate_index"] > 0
        assert re.fullmatch("[0-9a-f]{64}", case["sourceSha256"])
        row = ribbon_columns_for_bank_rate_row("TD", "deposit", {}, case["fields"])
        assert row["interest_payment"] == case["expected"]
    check_both([(c["fields"], c["expected"]) for c in CASES])


def test_calculation_frequency_and_rate_basis_cannot_set_missing_payment_terms():
    pairs = []
    for case in CASES:
        rate = case["fields"]
        pairs.append(({k: v for k, v in rate.items() if k not in ("applicationFrequency", "applicationType")},
                      "unknown"))
        if rate["applicationType"] == "PERIODIC":
            pairs.append(({**rate, "applicationFrequency": None}, "unknown"))
        if case["provider"] == "Bank of Queensland Limited":
            pairs.append(({**rate, "calculationFrequency": "P1M"}, "unknown"))
        if case["provider"] == "Auswide Bank Ltd":
            pairs.append(({**rate, "applicationType": "PERIODIC", "applicationFrequency": "P6M"}, "unknown"))
    check_both(pairs)


def test_conflicting_tiers_and_term_changes_prevent_inferred_cadence():
    pairs = []
    for case in CASES:
        rate = case["fields"]
        opposite = "Interest paid monthly" if case["expected"] == "at_maturity" else "Interest paid at maturity"
        pairs.append(({**rate, "tiers": [{"additionalInfo": opposite}]}, "unknown"))
        if case["provider"] in {"Heartland", "NATIONAL AUSTRALIA BANK", "CommBank", "Defence Bank"}:
            pairs.append(({**rate, "additionalValue": "P18M"}, "unknown"))
        if case["provider"] == "Beyond Bank Australia" and case["expected"] == "at_maturity":
            pairs.append(({**rate, "additionalValue": "P365D"}, "unknown"))
    check_both(pairs)


def test_identical_wording_does_not_authorise_extra_conditions():
    check_both([({**c["fields"], "additionalInfo": c["fields"]["additionalInfo"] + " Unless otherwise agreed."},
                 "unknown") for c in CASES])


def test_malformed_structured_values_and_short_tier_disclosures_block_inference():
    offers = {c["expected"]: c["fields"] for c in CASES if c["provider"] == "Auswide Bank Ltd"}
    monthly, maturity = offers["monthly"], offers["at_maturity"]
    check_both([(row, "unknown") for row in (
        {**maturity, "applicationType": ["MATURITY"]},
        {**monthly, "applicationType": ["PERIODIC"]},
        {**monthly, "applicationFrequency": ["P1M"]},
        {**maturity, "additionalValue": "P\u0660\u0661D"},
        {**monthly, "tiers": [{"additionalInfo": "Paid on maturity"}]},
        {**monthly, "tiers": [{"additionalInfo": "Credited quarterly"}]},
        {**monthly, "tiers": [{"additionalInfo": "Paid every 3 months"}]},
        {**monthly, "tiers": [{"additionalInfo": "Payable every 6 months"}]},
        {**monthly, "tiers": [{"additionalInfo": "Paid 6 monthly"}]},
        {**maturity, "tiers": [{"additionalInfo": "Credited monthly"}]},
    )])


def test_cadence_prose_uses_the_same_numeric_alphabet_as_iso_fields():
    day_rate = next(c["fields"] for c in CASES if c["provider"] == "Heartland" and c["fields"]["additionalValue"] == "P31D")
    statement = day_rate["additionalInfo"].replace("31 day", "3\u0661 day")
    assert statement != day_rate["additionalInfo"]
    check_both([({**day_rate, "additionalInfo": statement}, "unknown")])


def test_periodic_frequency_must_fit_the_observed_term():
    monthly = next(c["fields"] for c in CASES if c["provider"] == "Auswide Bank Ltd" and c["expected"] == "monthly")
    six = next(c["fields"] for c in CASES if c["provider"] == "Beyond Bank Australia" and c["expected"] == "semi_annually")
    check_both([
        ({**six, "additionalValue": "P3M"}, "unknown"),
        ({**six, "additionalValue": "P6M"}, "semi_annually"),
        ({**monthly, "additionalValue": "P7D"}, "unknown"),
        ({**monthly, "additionalValue": "P31D"}, "monthly"),
    ])


def test_payment_prefix_and_unrelated_words():
    monthly = next(c["fields"] for c in CASES if c["provider"] == "Auswide Bank Ltd" and c["expected"] == "monthly")
    term = {**monthly, "additionalValue": "P1Y"}
    check_both([
        ({**term, "additionalInfo": "6 months, interest paid monthly"}, "unknown"),
        ({**term, "additionalInfo": "6 month TD interest paid monthly"}, "unknown"),
        ({**term, "additionalInfo": "If approved, interest paid monthly"}, "unknown"),
        ({**term, "additionalInfo": "12 months, interest paid monthly"}, "monthly"),
        ({**term, "additionalInfo": "12 month TD interest paid monthly"}, "monthly"),
        ({**term, "additionalInfo": "012 month TD interest paid monthly"}, "monthly"),
        ({**term, "additionalInfo": "Rate for a 12 month term, interest paid monthly"}, "monthly"),
        ({**term, "additionalInfo": "Rate for a 13 - 24 month term, interest paid monthly."}, "unknown"),
        ({**term, "additionalInfo": "Rate for a 6 - 12 month term, interest paid monthly."}, "monthly"),
        ({**term, "tiers": [{"additionalInfo": "No fees payable on withdrawal"}]}, "monthly"),
        ({**term, "tiers": [{"additionalInfo": "The amount will be credited to the account."}]}, "monthly"),
        ({**term, "tiers": [{"additionalInfo": "A credit is paid in full."}]}, "monthly"),
        ({**term, "tiers": [{"additionalInfo": "No fees payable. Interest credited quarterly."}]}, "unknown"),
    ])
