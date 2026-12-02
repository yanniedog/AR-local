"""Replay captured bank responses and verify the published and browser payment facets."""
import gzip
import hashlib
import json
import subprocess
from pathlib import Path

from cdr_ribbon_normalize import ribbon_columns_for_bank_rate_row


ROOT = Path(__file__).resolve().parents[1]
# One-based CDR rate positions in the retained responses from the 2 December ingest.
CASES = {
    "border": ("8657ba0a15f1b008af0336c88eac642d7e8b0479ec99ae40f229b81d12b1a2e6", {
        "monthly": [1, 5, 6, 7, 8, 12, 14, 16, 18, 22],
        "at_maturity": [2, 3, 4, 11, 17, 19, 20, 21, 23], "semi_annually": [9, 10, 13, 15],
    }),
    "imb": ("a342308171d465b816b50be62a52f2c730a720d19e7d2ce753c92bdd63887e49", {
        "at_maturity": list(range(1, 9)), "annually": list(range(9, 13)),
        "semi_annually": list(range(13, 20)), "fortnightly": [28],
        # The bank calls a 28-day cycle monthly and supplies P1M. Those intervals differ.
        "unknown": [20, 21, 22, 23, 24, 25, 26, 27, 29, 30],
    }),
    "qudos": ("24908cf366c3d8fab37fdbf287994defcaa7858f1d4e1afa062a44f54e79510e", {
        "at_maturity": [1, 2, 4, 5], "monthly": [3, 6, 7, 9], "annually": [8, 10],
    }),
}


def test_confirmed_disclosures_and_conflicting_conditions():
    browser_rows = []
    expected_rows = []

    def check(rate, name, expected):
        flat = {"product_name": name, "rate_family": "deposit", "term": rate["additionalValue"]}
        row = ribbon_columns_for_bank_rate_row("TD", "deposit", flat, rate)
        assert row["interest_payment"] == expected, rate["additionalInfo"]
        browser_rows.append({**flat, "details_json": json.dumps(rate)})
        expected_rows.append(expected)

    for bank, (digest, schedules) in CASES.items():
        raw = gzip.decompress((ROOT / "tests/fixtures/public_rates" / f"{bank}-term-deposit-20261202.json.gz").read_bytes())
        assert hashlib.sha256(raw).hexdigest() == digest
        product = json.loads(raw)["data"]
        expected = {index: label for label, indices in schedules.items() for index in indices}
        assert len(expected) == len(product["depositRates"])
        for index, rate in enumerate(product["depositRates"], start=1):
            check(rate, product["name"], expected[index])
        index = {"border": 9, "imb": 14, "qudos": 3}[bank]
        periodic = product["depositRates"][index - 1]
        check({**periodic, "applicationFrequency": "P3M"}, product["name"], "unknown")
        check({**periodic, "additionalInfo": periodic["additionalInfo"] + " except for selected customers"},
              product["name"], "unknown")
        if bank in ("imb", "qudos"):
            check({**periodic, "additionalValue": "P10Y"}, product["name"], "unknown")

        if bank == "qudos":
            maturity = product["depositRates"][4]  # 12 Months Interest Paid At Maturity
            check({**maturity, "additionalValue": "P1Y", "applicationFrequency": "P12M"},
                  product["name"], "at_maturity")
            check({**maturity, "additionalValue": "P12M", "applicationFrequency": "P1Y",
                   "applicationType": "AT_MATURITY"}, product["name"], "at_maturity")
            for interval in ("P365D", "P6M"):
                check({**maturity, "applicationFrequency": interval}, product["name"], "unknown")

    script = """
      global.window = {};
      require('./dashboard/cdr-ribbon-map.js');
      const rows = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
      const products = window.LocalCdrRibbonMap.toRibbonProducts(rows, 'TD');
      process.stdout.write(JSON.stringify(products.map(({row}) => row.interest_payment)));
    """
    result = subprocess.run(["node", "-e", script], cwd=ROOT, input=json.dumps(browser_rows),
                            text=True, capture_output=True, check=True)
    assert json.loads(result.stdout) == expected_rows
