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


def test_journal_requires_the_bound_notice_detail_before_correcting_an_index(tmp_path):
    import gzip
    import hashlib
    from cdr_journal_evidence import _product_dataset_matches, journal_product_evidence
    from cdr_raw_attempt_journal import RawAttemptJournal

    detail = NOTICE.read_bytes()
    product = json.loads(detail)["data"]
    pid = product["productId"]
    base = "https://openbanking.api.rabobank.com.au/public/cds-au/v1/banking/products"
    raw_index = gzip.decompress((FIXTURES / "rabobank-notice-index-real-20261128.json.gz").read_bytes())
    index = next(row for row in json.loads(raw_index)["data"]["products"] if row["productId"] == pid)
    assert index["productCategory"] == "TERM_DEPOSITS" and index["name"] == product["name"]

    journal = RawAttemptJournal(tmp_path, "notice-saver")
    journal.record("product-index", request_url=base + "?page=1&page-size=1000", body=raw_index,
                          status=200, outcome="success", context={"provider": "Rabobank", "phase": "products_index"})
    journal.record("product-detail", request_url=base + "/" + pid, body=detail, status=200,
                          outcome="success", context={"provider": "Rabobank", "phase": "product_detail", "product_id": pid})
    rows = journal_product_evidence(journal)[("Rabobank", pid)]
    assert _product_dataset_matches({"dataset": "TD", "evidence_ids": [hashlib.sha256(raw_index).hexdigest()]}, rows)
    assert _product_dataset_matches({"dataset": "Savings", "evidence_ids": [hashlib.sha256(detail).hexdigest()]}, rows)
    assert not _product_dataset_matches({"dataset": "Savings", "evidence_ids": [hashlib.sha256(raw_index).hexdigest()]}, rows)
    assert not _product_dataset_matches({"dataset": "Mortgage", "evidence_ids": [hashlib.sha256(detail).hexdigest()]}, rows)
