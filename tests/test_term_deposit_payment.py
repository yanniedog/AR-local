"""Check published NAB and ANZ disclosures retained in the repository."""
import gzip
import json
import sqlite3
import subprocess
from pathlib import Path

from cdr_historical_taxonomy_rules import _td as historical_td
from cdr_public_api_shims import latest_term_deposit_rows
from cdr_ribbon_normalize import normalize_interest_payment, ribbon_columns_for_bank_rate_row
from cdr_term_deposit_normalize import PAYMENT_FREQUENCY_CADENCES, parse_term_months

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
    assert round(published["term_months"], 8) == round(7 / 30, 8)
    assert published["interest_rate"] == float(rate["rate"]) * 100


def test_term_api_validates_compound_consistency_and_limit(tmp_path):
    db_path = tmp_path / "local-cdr.sqlite"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "CREATE TABLE bank_rates (run_date, dataset, rate_family, provider, product_id, "
            "product_name, rate, term, term_months, interest_payment)"
        )
        rows = [
            ("Invalid Bank", "invalid", "Invalid", "P1Y12M", "12"),
            ("Compound Bank", "compound", "Compound", "P1Y6M", ""),
            ("Short Bank", "short", "Short", "P7D", "12"),
        ]
        connection.executemany(
            "INSERT INTO bank_rates VALUES ('2026-11-28', 'TD', 'deposit', ?, ?, ?, "
            "'4.50', ?, ?, 'monthly')",
            rows,
        )
    payload = json.loads(latest_term_deposit_rows(
        db_path, "2026-11-28", {"limit": ["2"]},
    ))
    assert [(row["product_id"], row["term_months"]) for row in payload["rows"]] == [
        ("compound", 18),
        ("short", 7 / 30),
    ]


def test_duration_bounds_and_browser_parser_fail_closed():
    assert parse_term_months("P100Y0M") == 1200
    for value in ("P1Y12M", "P100Y1M", "P1201M", "P" + "9" * 5000 + "Y"):
        assert parse_term_months(value) is None
    program = r"""
        global.window = {};
        require('./dashboard/cdr-ribbon-map.js');
        const durations = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const values = durations.map((term) => {
          const [{row}] = window.LocalCdrRibbonMap.toRibbonProducts([{
            rate_family: 'deposit',
            term,
            details_json: JSON.stringify({
              depositRateType: 'FIXED',
              additionalValue: term,
              applicationType: 'MATURITY',
              applicationFrequency: term,
            }),
          }], 'TD');
          return row.term_months;
        });
        process.stdout.write(JSON.stringify(values));
    """
    result = subprocess.run(
        ["node", "-e", program],
        input=json.dumps(["P1Y12M", "P100Y1M", "P1201M", "P" + "9" * 5000 + "Y"]),
        text=True, capture_output=True, check=True, cwd=FIXTURES.parents[2],
    )
    assert json.loads(result.stdout) == [None, None, None, None]


def test_reviewed_twelve_month_monthly_override_matches_browser():
    rate = {
        "additionalValue": "P12M",
        "applicationType": "MATURITY",
        "applicationFrequency": "P6M",
        "additionalInfo": "Interest paid monthly",
    }
    row = ribbon_columns_for_bank_rate_row("TD", "deposit", {"term": "P12M"}, rate)
    assert row["interest_payment"] == "monthly"
    assert normalize_interest_payment("Paid monthly", "PERIODIC", "P6M", 6) == "unknown"
    program = """
        global.window = {};
        require('./dashboard/cdr-ribbon-map.js');
        const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const [{row}] = window.LocalCdrRibbonMap.toRibbonProducts([input], 'TD');
        process.stdout.write(JSON.stringify(row.interest_payment));
    """
    result = subprocess.run(["node", "-e", program], input=json.dumps({
        "rate_family": "deposit",
        "term": "P12M",
        "details_json": json.dumps(rate),
    }), text=True, capture_output=True, check=True, cwd=FIXTURES.parents[2])
    assert json.loads(result.stdout) == "monthly"


def test_frequency_map_is_pinned_to_browser_mirror():
    source = (FIXTURES.parents[2] / "dashboard" / "cdr-td-payment.js").read_text()
    for frequency, cadence in PAYMENT_FREQUENCY_CADENCES.items():
        assert f"{frequency}: '{cadence}'" in source


def test_submonth_td_projection_includes_maturity_endpoint():
    program = r"""
        const source = require('node:fs').readFileSync('dashboard/calculator.js', 'utf8').replace(/\r\n?/g, '\n');
        const start = source.indexOf('  function simulateTd(opts) {');
        const bodyStart = source.indexOf('{', start) + 1;
        const end = source.indexOf('\n  }\n\n  // ---------------------------------------------------------------------------\n  // Inputs', bodyStart);
        if (start < 0 || end < 0) throw new Error('simulateTd source not found');
        const simulateTd = new Function('opts', source.slice(bodyStart, end));
        process.stdout.write(JSON.stringify(simulateTd({
          principal: 1000, ratePct: 6, months: 7 / 30,
        })));
    """
    result = subprocess.run(
        ["node", "-e", program], text=True, capture_output=True, check=True,
        cwd=FIXTURES.parents[2],
    )
    projection = json.loads(result.stdout)
    assert len(projection["series"]) == 2
    assert projection["series"][-1]["m"] == 7 / 30
    assert projection["series"][-1]["bal"] == projection["final"] > 1000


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
        index, rate = next((index, rate) for index, rate in enumerate(product["depositRates"])
                           if rate.get("applicationFrequency") == frequency
                           and (bank == "BCU Bank" or rate.get("applicationType") == "PERIODIC"))
        flat = {"term": rate.get("additionalValue"), "product_name": product["name"],
                "category": product["productCategory"]}
        result = ribbon_columns_for_bank_rate_row("TD", "deposit", flat, rate)
        assert result["interest_payment"] == expected
        assert expected.upper() in result["taxonomy_path"].split(".")
        if bank == "Bank First":
            _path, evidence, reasons = historical_td(
                product, rate, f"/depositRates/{index}",
            )
            payment = next(item for item in evidence if item["dimension"] == "interest_payment")
            assert payment["value"] == "FORTNIGHTLY_OR_MONTHLY"
            assert "deposit_additional_info_requires_review" not in reasons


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


def test_income_plus_monthly_description_matches_payment_frequency():
    product = json.loads((FIXTURES / "amb-income-plus-cdr-20261129.json").read_bytes())["data"]
    flat = {"product_name": product["name"], "description": product["description"]}
    terms = {}
    for rate in product["depositRates"]:
        row = ribbon_columns_for_bank_rate_row("TD", "deposit", flat, rate)
        assert row["interest_payment"] == "monthly"
        assert "MONTHLY" in row["taxonomy_path"].split(".")
        if rate["applicationType"] == "MATURITY":
            terms[rate["additionalValue"]] = rate["rate"]
    assert terms == {"P6M": "0.056", "P9M": "0.0525"}

    assert dashboard_payments(flat, product["depositRates"]) == ["monthly"] * 10


def dashboard_payments(flat, rates):
    dashboard_rows = [dict(flat, details_json=json.dumps(rate)) for rate in rates]
    return dashboard_row_payments(dashboard_rows)


def dashboard_row_payments(dashboard_rows):
    program = """
        global.window = {};
        require('./dashboard/cdr-ribbon-map.js');
        const rows = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const offers = window.LocalCdrRibbonMap.toRibbonProducts(rows, 'TD');
        process.stdout.write(JSON.stringify(offers.map(offer => offer.row.interest_payment)));
    """
    result = subprocess.run(["node", "-e", program], input=json.dumps(dashboard_rows),
                            text=True, capture_output=True, check=True, cwd=FIXTURES.parents[2])
    return json.loads(result.stdout)


def test_investment_plus_payment_depends_on_term_and_annual_frequency():
    product = json.loads((FIXTURES / "amb-investment-plus-cdr-20261202.json").read_bytes())["data"]
    flat = {"product_name": product["name"], "description": product["description"]}
    rates = product["depositRates"]
    months = [int(rate["additionalValue"][1:-1]) for rate in rates]
    assert sorted(months) == list(range(3, 37))
    expected = ["annually" if term > 12 else "at_maturity" for term in months]
    # Keep a second rate for the same term distinct, and leave conflicting or
    # unreviewed payment prose unresolved.
    annual = rates[months.index(24)]
    cases = rates + [dict(annual, applicationFrequency="P24M"),
                     dict(annual, additionalInfo="Interest paid at maturity"),
                     dict(annual, additionalInfo="Interest paid annually or at maturity as nominated")]
    expected += ["at_maturity", "unknown", "unknown"]
    exported = [ribbon_columns_for_bank_rate_row("TD", "deposit", flat, rate) for rate in cases]
    assert [row["interest_payment"] for row in exported] == expected
    assert dashboard_payments(flat, cases) == expected


def test_dashboard_legacy_amb_rows_use_only_the_matching_dates_retained_disclosure():
    from cdr_clean_export import detail_json
    from cdr_dashboard_bank_sql import restore_legacy_td_payments

    with sqlite3.connect(":memory:") as con:
        con.execute("CREATE TABLE bank_products (run_date, dataset, product_key, details_json)")
        for day, filename in [("2026-11-29", "amb-income-plus-cdr-20261129.json"),
                              ("2026-12-02", "amb-investment-plus-cdr-20261202.json")]:
            product = json.loads((FIXTURES / filename).read_bytes())["data"]
            key = "|".join(["Australian Military Bank", product["productId"], product["productCategory"], product["name"]])
            con.execute("INSERT INTO bank_products VALUES (?, 'TD', ?, ?)", (day, key, detail_json(product)))
            rows = [{"provider": "Australian Military Bank", "product_id": product["productId"], "product_key": key,
                     "product_name": product["name"], "rate_type": rate["depositRateType"], "rate": rate["rate"],
                     "term": rate["additionalValue"], "application_frequency": rate["applicationFrequency"],
                     "application_type": rate["applicationType"]} for rate in product["depositRates"]]
            restore_legacy_td_payments(con, day, rows)
            expected = ["monthly" if product["name"] == "Income Plus" else
                        "annually" if parse_term_months(row["term"]) > 12 else "at_maturity" for row in rows]
            assert dashboard_row_payments(rows) == expected
            restore_legacy_td_payments(con, "unavailable", rows)
            assert set(dashboard_row_payments(rows)) == {"unknown"}

def test_december_8_published_tiers_and_dashboard_match():
    fixture = json.loads((FIXTURES.parent / "td-payment-20261208.json").read_bytes())
    expected = {"Australian Mutual Bank LTD": "at_maturity", "Arab Bank Australia Limited": "unknown",
                "Auswide Bank Ltd": "annually", "Unity Bank": "monthly"}
    rates = [fixture[bank]["rate"] for bank in expected]
    assert [ribbon_columns_for_bank_rate_row("TD", "deposit", {}, rate)["interest_payment"]
            for rate in rates] == list(expected.values())
    assert dashboard_payments({}, rates) == list(expected.values())

    # A display-month approximation cannot establish an exact payment date.
    rate = dict(rates[0], applicationFrequency="P118D")
    assert ribbon_columns_for_bank_rate_row("TD", "deposit", {}, rate)["interest_payment"] == "unknown"
    assert dashboard_payments({}, [rate]) == ["unknown"]


def test_compound_term_and_interval_compare_in_calendar_months():
    terms = [{"applicationType": kind, "applicationFrequency": interval, "additionalValue": term}
             for kind, interval, term in [
                 ("MATURITY", "P1Y", "P1Y6M"),
                 ("PERIODIC", "P1Y6M", "P18M"),
                 ("PERIODIC", "P18M", "P1Y6M"),
                 ("PERIODIC", "P1Y12M", "P24M")]]
    expected = ["unknown", "at_maturity", "at_maturity", "unknown"]
    assert [ribbon_columns_for_bank_rate_row("TD", "deposit", {}, rate)["interest_payment"]
            for rate in terms] == expected
    assert dashboard_payments({}, terms) == expected


def test_sourcery_cadence_edge_cases_match_dashboard():
    from cdr_term_deposit_normalize import normalize_interest_payment as normalize

    # Caller-resolved term used when additionalValue is absent.
    assert normalize({"applicationType": "MATURITY", "applicationFrequency": "P5M"}, 12) == "unknown"
    assert normalize({"applicationType": "PERIODIC", "applicationFrequency": "P18M"}, 18) == "at_maturity"
    # Valid but incomparable day/month interval on a maturity-typed rate.
    day_vs_month = {"applicationType": "MATURITY", "applicationFrequency": "P150D", "additionalValue": "P12M"}
    assert normalize(day_vs_month, 12) == "unknown"
    # Named at-maturity disclosure rejected when the interval is shorter.
    shorter = {
        "applicationType": "PERIODIC", "applicationFrequency": "P5M", "additionalValue": "P12M",
        "additionalInfo": "Interest paid at maturity",
    }
    assert normalize(shorter, 12) == "unknown"
    # Explicit annual / monthly disclosures tolerate irregular whitespace.
    annual = {
        "applicationType": "PERIODIC", "applicationFrequency": "P1Y",
        "additionalInfo": "A term deposit that\npays interest   annually",
    }
    monthly = {
        "applicationType": "PERIODIC", "applicationFrequency": "P1M",
        "additionalInfo": "These rates only apply to retail deposits and are offered if the member\nnominates for interest to be paid monthly.",
    }
    assert normalize(annual, None) == "annually"
    assert normalize(monthly, None) == "monthly"

    rows = [day_vs_month, shorter, annual, monthly]
    assert [ribbon_columns_for_bank_rate_row("TD", "deposit", {}, rate)["interest_payment"]
            for rate in rows] == ["unknown", "unknown", "annually", "monthly"]
    assert dashboard_payments({}, rows) == ["unknown", "unknown", "annually", "monthly"]
