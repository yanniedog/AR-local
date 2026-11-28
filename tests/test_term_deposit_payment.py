"""Check published NAB and ANZ disclosures retained in the repository."""
import gzip
import json
import sqlite3
import subprocess
from pathlib import Path

from cdr_historical_taxonomy_rules import _td as historical_td
from cdr_public_api_shims import latest_term_deposit_rows
from cdr_ribbon_normalize import normalize_interest_payment, ribbon_columns_for_bank_rate_row

FIXTURES = Path(__file__).parent / "fixtures" / "public_rates"


def test_provider_payment_schedules():
    expected = {"interest paid at maturity": "at_maturity", "interest paid monthly": "monthly",
                "interest paid quarterly": "quarterly", "interest paid half yearly": "semi_annually",
                "interest paid annually": "annually"}
    product = json.loads((FIXTURES / "nab-term-deposit-cdr-20261014.json").read_bytes())["data"]
    seen = set()
    for rate in product["depositRates"]:
        wording = rate["additionalInfo"].split(", ")[-1].lower()
        if wording in expected:
            flat = {"term": rate["additionalValue"], "product_name": product["name"],
                    "product_category": product["productCategory"]}
            row = ribbon_columns_for_bank_rate_row("TD", "deposit", flat, rate)
            assert row["interest_payment"] == expected[wording]
            assert expected[wording].upper() in row["taxonomy_path"].split(".")
            seen.add(wording)
    assert seen == set(expected)


def test_submonth_term_is_never_defaulted_to_a_year():
    product = json.loads((FIXTURES / "anz-term-deposit-cdr-20261014.json").read_bytes())["data"]
    rate = next(r for r in product["depositRates"] if r["additionalValue"] == "P7D")
    row = ribbon_columns_for_bank_rate_row("TD", "deposit", {"product_name": product["name"]}, rate)
    assert row["term_months"] == ""
    assert ".OTHER_TERM." in row["taxonomy_path"]
    assert ".12M." not in row["taxonomy_path"]


def test_submonth_term_survives_public_api_with_exact_duration(tmp_path):
    product = json.loads((FIXTURES / "anz-term-deposit-cdr-20261014.json").read_bytes())["data"]
    rate = next(r for r in product["depositRates"] if r["additionalValue"] == "P7D")
    normalized = ribbon_columns_for_bank_rate_row("TD", "deposit", {"product_name": product["name"]}, rate)
    db_path = tmp_path / "local-cdr.sqlite"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "CREATE TABLE bank_rates (run_date, dataset, rate_family, provider, product_id, "
            "product_name, rate, term, term_months, interest_payment)"
        )
        connection.execute(
            "INSERT INTO bank_rates VALUES (?, 'TD', 'deposit', ?, ?, ?, ?, ?, ?, ?)",
            ("2026-10-14", product["brand"], product["productId"], product["name"], rate["rate"],
             rate["additionalValue"], normalized["term_months"], normalized["interest_payment"]),
        )
        connection.execute(
            "INSERT INTO bank_rates VALUES (?, 'TD', 'deposit', ?, ?, ?, ?, ?, ?, ?)",
            ("2026-10-14", "Invalid Bank", "bad-term", "Invalid Term", "4.50",
             "", "not-a-duration", "monthly"),
        )
    payload = json.loads(latest_term_deposit_rows(db_path, "2026-10-14", {}))
    assert len(payload["rows"]) == 1
    published = payload["rows"][0]
    assert published["term"] == "P7D"
    assert round(published["term_months"], 8) == round(7 / 30.4375, 8)
    assert published["interest_rate"] == float(rate["rate"]) * 100


def test_malformed_tiers_and_legacy_payment_helper_fail_closed():
    malformed = {
        "additionalValue": "P6M",
        "applicationType": "PERIODIC",
        "applicationFrequency": "P1M",
        "tiers": {"additionalInfo": "Paid annually"},
    }
    row = ribbon_columns_for_bank_rate_row("TD", "deposit", {"term": "P6M"}, malformed)
    assert row["interest_payment"] == "monthly"
    assert normalize_interest_payment("Interest paid monthly", "PERIODIC", "P1M", 6) == "monthly"


def test_unreviewed_paid_prose_conflicts_in_python_and_browser():
    rate = {
        "additionalValue": "P6M",
        "applicationType": "PERIODIC",
        "applicationFrequency": "P3M",
        "additionalInfo": "Paid monthly",
    }
    row = ribbon_columns_for_bank_rate_row("TD", "deposit", {"term": "P6M"}, rate)
    assert row["interest_payment"] == "unknown"
    program = """
        global.window = {};
        require('./dashboard/cdr-ribbon-map.js');
        const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const [{row}] = window.LocalCdrRibbonMap.toRibbonProducts([input], 'TD');
        process.stdout.write(JSON.stringify(row.interest_payment));
    """
    result = subprocess.run(["node", "-e", program], input=json.dumps({
        "rate_family": "deposit",
        "term": "P6M",
        "details_json": json.dumps(rate),
    }), text=True, capture_output=True, check=True, cwd=FIXTURES.parents[2])
    assert json.loads(result.stdout) == "unknown"


def test_alex_compound_term_and_monthly_disclosure():
    product = json.loads((FIXTURES.parent / "alex-direct-td-real-20261128.json").read_bytes())["data"]
    seen = set()
    for index, rate in enumerate(product["depositRates"]):
        flat = {"term": rate["additionalValue"], "product_name": product["name"],
                "category": product["productCategory"]}
        row = ribbon_columns_for_bank_rate_row("TD", "deposit", flat, rate)
        if rate["additionalValue"] == "P1Y6M":
            assert row["term_months"] == "18" and ".18M." in row["taxonomy_path"]
            _path, historical_evidence, _reasons = historical_td(
                product, rate, f"/depositRates/{index}",
            )
            term = next(item for item in historical_evidence if item["dimension"] == "term_months")
            assert term["value"] == 18
            assert term["evidence"][0]["pointer"] == f"/depositRates/{index}/additionalValue"
            seen.add("term")
        if rate["applicationType"] == "MATURITY" and rate.get("additionalInfo", "").lower() == "interest paid monthly":
            assert rate["applicationFrequency"] == "P1M" and row["interest_payment"] == "monthly"
            seen.add("cadence")
    assert seen == {"term", "cadence"}


def test_real_four_week_term_is_shorter_than_one_month():
    body = gzip.decompress((FIXTURES.parent / "boq-farm-deposit-real-20261128.json.gz").read_bytes())
    product = json.loads(body)["data"]
    rate = next(r for r in product["depositRates"] if r.get("additionalValue") == "P28D")
    row = ribbon_columns_for_bank_rate_row("TD", "deposit", {"term": rate["additionalValue"]}, rate)
    assert row["term_months"] == ""
    assert ".1M." not in row["taxonomy_path"]
    # The dashboard consumes this already-normalised record on its usual path.
    program = """
        global.window = {};
        require('./dashboard/cdr-ribbon-map.js');
        const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const [{row}] = window.LocalCdrRibbonMap.toRibbonProducts([input], 'TD');
        process.stdout.write(JSON.stringify(row.term_months));
    """
    result = subprocess.run(["node", "-e", program], input=json.dumps(row), text=True,
                            capture_output=True, check=True, cwd=FIXTURES.parents[2])
    assert json.loads(result.stdout) is None


def test_published_fortnightly_and_four_weekly_offers():
    body = gzip.decompress((FIXTURES.parent / "deposit-payment-intervals-real-20261128.json.gz").read_bytes())
    sources = json.loads(body)
    examples = {"IMB Bank": ("P14D", "fortnightly"), "BCU Bank": ("P2W", "fortnightly"),
                "Hume Bank": ("P28D", "four_weekly"), "CommBank": ("P4W", "four_weekly"),
                "Bank First": ("P14D", "fortnightly_or_monthly")}
    for bank, (frequency, expected) in examples.items():
        product = sources[bank]["response"]["data"]
        rate = next(r for r in product["depositRates"] if r.get("applicationFrequency") == frequency
                    and (bank == "BCU Bank" or r.get("applicationType") == "PERIODIC"))
        flat = {"term": rate.get("additionalValue"), "product_name": product["name"],
                "category": product["productCategory"]}
        result = ribbon_columns_for_bank_rate_row("TD", "deposit", flat, rate)
        assert result["interest_payment"] == expected
        assert expected.upper() in result["taxonomy_path"].split(".")


def test_bcu_six_monthly_text_and_frequency_identify_income_option():
    body = gzip.decompress((FIXTURES.parent / "bcu-six-monthly-real-20261128.json.gz").read_bytes())
    terms = set()
    for response in json.loads(body).values():
        product = response["data"]
        for index, rate in enumerate(product["depositRates"]):
            assert rate["additionalInfo"] == "Interest paid 6 monthly"
            assert rate["applicationType"] == "MATURITY" and rate["applicationFrequency"] == "P6M"
            flat = {"term": rate["additionalValue"], "product_name": product["name"],
                    "category": product["productCategory"]}
            row = ribbon_columns_for_bank_rate_row("TD", "deposit", flat, rate)
            assert row["interest_payment"] == "semi_annually"
            assert ".SEMI_ANNUALLY." in row["taxonomy_path"]
            _path, historical_evidence, historical_reasons = historical_td(
                product, rate, f"/depositRates/{index}",
            )
            payment = next(item for item in historical_evidence if item["dimension"] == "interest_payment")
            assert payment["value"] == "SEMI_ANNUALLY"
            assert {item["pointer"] for item in payment["evidence"]} >= {
                f"/depositRates/{index}/applicationFrequency",
                f"/depositRates/{index}/additionalInfo",
            }
            assert "deposit_additional_info_requires_review" not in historical_reasons
            terms.add(rate["additionalValue"])
    assert terms == {"P12M", "P24M", "P36M"}
