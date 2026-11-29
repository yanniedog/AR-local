"""Replay Newcastle Permanent's 29 November 2026 product response in both consumers."""
import json
import subprocess
from collections import Counter
from pathlib import Path

from cdr_ribbon_normalize import ribbon_columns_for_bank_rate_row
from cdr_term_deposit_normalize import _payment_text


def test_newcastle_durations_and_payment_schedules():
    root = Path(__file__).resolve().parents[1]
    capture = root / "tests/fixtures/public_rates/newcastle-td-cdr-20261129.json"
    product = json.loads(capture.read_bytes())["data"]
    assert product["productId"] == "TD_termdeposit"
    rows = []
    schedules = []
    browser_inputs = []
    ranged = 0
    for rate in product["depositRates"]:
        flat = {"rate_family": "deposit", "term": rate["additionalValue"], "product_name": product["name"]}
        row = ribbon_columns_for_bank_rate_row("TD", "deposit", flat, rate)
        disclosure = rate["additionalInfo"].split("Interest paid ")[1]
        expected = {"monthly": "monthly", "quarterly": "quarterly", "half-yearly": "semi_annually",
                    "annually": "annually", "at maturity": "at_maturity"}[disclosure]
        assert _payment_text(rate["additionalInfo"], flat["term"]) == f"interest paid {disclosure}"
        assert row["interest_payment"] == expected
        assert expected.upper() in row["taxonomy_path"].split(".")
        if " - " in flat["term"]:
            ranged += 1
            assert row["term_months"] == "" and ".OTHER_TERM." in row["taxonomy_path"]
        rows.append([int(row["term_months"]) if row["term_months"] else None, expected])
        schedules.append(expected)
        browser_inputs.append({**flat, "details_json": json.dumps(rate)})
    assert ranged == 22
    assert Counter(schedules) == {"monthly": 14, "quarterly": 5, "semi_annually": 5,
                                  "annually": 4, "at_maturity": 12}
    script = """
        global.window = {};
        require('./dashboard/cdr-ribbon-map.js');
        const rows = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const mapped = window.LocalCdrRibbonMap.toRibbonProducts(rows, 'TD');
        process.stdout.write(JSON.stringify(mapped.map(({row}) => [row.term_months, row.interest_payment])));
    """
    result = subprocess.run(["node", "-e", script], cwd=root, input=json.dumps(browser_inputs),
                            text=True, capture_output=True, check=True)
    assert json.loads(result.stdout) == rows
