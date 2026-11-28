"""Rabobank publishes this notice account in TERM_DEPOSITS; it has no maturity."""
import json
from pathlib import Path

from app_payload_common import section_filter
from cdr_clean_export import parse_banks_run
from cdr_product_classification import has_notice_saver_evidence, infer_cdr_dataset
from cdr_public_rates_collector import _section
from cdr_quality_accounting import payload_accounting

FIXTURES = Path(__file__).parent / "fixtures"
NOTICE = FIXTURES / "rabobank-notice-saver-real-20261128.json"
TERM = FIXTURES / "public_rates" / "anz-term-deposit-cdr-20261014.json"


def test_export_routes_notice_saver_and_retains_true_advance_notice_term_deposit(tmp_path):
    run = tmp_path / "2026-11-28"
    for fixture, provider, dataset in [(NOTICE, "Rabobank", "Savings"), (TERM, "ANZ", "TD")]:
        body = fixture.read_bytes()
        product = json.loads(body)["data"]
        assert has_notice_saver_evidence(product) == (dataset == "Savings")
        assert _section(product) == dataset
        assert infer_cdr_dataset(product) == {"Savings": "savings", "TD": "term_deposits"}[dataset]
        leaf = run / "banks" / "TD" / provider / product["productId"]
        leaf.mkdir(parents=True)
        (leaf / "product-detail.json").write_bytes(body)
    banks = parse_banks_run(run)
    rates = banks["rates"]
    savings = [row for row in rates if row["dataset"] == "Savings"]
    raw = json.loads(NOTICE.read_bytes())["data"]
    assert len(savings) == len(raw["depositRates"]) > 0
    for row, source in zip(savings, raw["depositRates"]):
        assert row["rate"] == source["rate"]
        assert row["provider"] == "Rabobank" and row["category"] == "TERM_DEPOSITS"
        assert row["taxonomy_path"].startswith("SAVINGS.")
        assert not row["term_months"] and section_filter("Savings", row)
    assert {row["provider"] for row in rates if row["dataset"] == "TD"} == {"ANZ"}
    assert payload_accounting(banks["products"], rates)["excluded_rates"] == 0
