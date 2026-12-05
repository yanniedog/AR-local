"""Accounted terminal detail failures stay separate from public reference rates."""

from __future__ import annotations

import json
from pathlib import Path

import cdr_detail_failure_account as account
import cdr_ingest_lib as lib
from cdr_ingest_support import FetchResult
from cdr_public_rates_reference import extract_reference
from tests.test_public_rate_sources import capture


FIXTURES = Path(__file__).parent / "fixtures"
TERMINAL = json.loads((FIXTURES / "ingest-capture-20261015" / "terminal-errors.json").read_text(encoding="utf-8"))

PERSISTENT = (
    ("BP-INVPI-1YRF-LVR80", "product_inactive", 400),
    ("BP-INVPI-1YRF-LVR95", "product_inactive", 400),
    ("CA-INVPI-2YRF", "product_inactive", 400),
    ("usd_fccy_account", "upstream_schema_invalid", 422),
)


def _row(product_id: str):
    return next(
        item for item in TERMINAL
        if item["request"]["product_id"] == product_id and item["request"]["phase"] == "product_detail"
    )


def _leaf(root: Path, dataset: str, provider: str, product_id: str, body: str) -> Path:
    leaf = root / dataset / provider / "product" / product_id
    leaf.mkdir(parents=True)
    (leaf / "product-id.txt").write_text(product_id + "\n", encoding="utf-8")
    (leaf / "product-detail.error.txt").write_text(body, encoding="utf-8")
    return leaf


def test_retained_persistent_detail_errors_are_accounted_terminal(tmp_path):
    leaves = []
    for product_id, category, status in PERSISTENT:
        row = _row(product_id)
        assert row["current_category"] == category
        assert row["current_retryable"] is False
        provider = row["request"]["provider_dir"]
        dataset = "Mortgage" if provider == "CommFCU" else "Savings"
        leaf = _leaf(tmp_path, dataset, provider, product_id, row["body"])
        record = account.failure_record(
            product_id=product_id, status=status, text=row["body"],
            failure_category=category, retryable=False, version=row["version"],
        )
        account.write_detail_failure(leaf, body=row["body"], record=record)
        leaves.append(leaf)
        classified = account.classify_detail_error_leaf(leaf)
        assert classified["accountedTerminal"] is True
        assert classified["disposition"] == "accounted_terminal_upstream"
        assert classified["failureCategory"] == category
        assert classified["hasFailureSidecar"] is True

    summary = account.summarize_detail_errors(tmp_path)
    assert summary["totalDetailErrorLeaves"] == 4
    assert summary["accountedTerminal"] == 4
    assert summary["unexplained"] == 0
    assert summary["byFailureCategory"] == {"product_inactive": 3, "upstream_schema_invalid": 1}
    assert {row["productId"] for row in summary["accountedLeaves"]} == {pid for pid, _, _ in PERSISTENT}


def test_missing_sidecar_still_classifies_from_retained_error_body(tmp_path):
    row = _row("usd_fccy_account")
    leaf = _leaf(tmp_path, "Savings", "Bank of Sydney", "usd_fccy_account", row["body"])
    classified = account.classify_detail_error_leaf(leaf)
    assert classified["accountedTerminal"] is True
    assert classified["failureCategory"] == "upstream_schema_invalid"
    assert classified["hasFailureSidecar"] is False


def test_legacy_error_body_without_affirmative_evidence_stays_unexplained(tmp_path):
    empty = _leaf(tmp_path, "Savings", "Bank of Sydney", "empty-transport", "")
    opaque = _leaf(tmp_path, "Savings", "Bank of Sydney", "service-unavailable", "Service Unavailable")
    for leaf in (empty, opaque):
        classified = account.classify_detail_error_leaf(leaf)
        assert classified["accountedTerminal"] is False
        assert classified["disposition"] == "unexplained_detail_error"
        assert classified["failureCategory"] == "unknown_legacy_detail_error"
    summary = account.summarize_detail_errors(tmp_path)
    assert summary["accountedTerminal"] == 0
    assert summary["unexplained"] == 2


def test_fetch_bank_detail_writes_failure_sidecar_for_inactive_product(tmp_path, monkeypatch):
    row = _row("BP-INVPI-1YRF-LVR80")
    leaf = tmp_path / "Mortgage" / "CommFCU" / "Boost" / "BP-INVPI-1YRF-LVR80"
    leaf.mkdir(parents=True)
    (leaf / "product-id.txt").write_text("BP-INVPI-1YRF-LVR80\n", encoding="utf-8")
    banks = tmp_path / "banks"
    banks.mkdir()
    result = FetchResult(
        ok=False, status=400, url=row["request"]["url"], text=row["body"],
        version=7, failure_category="product_inactive", retryable=False,
    )
    monkeypatch.setattr(lib, "_fetch_detail", lambda *args, **kwargs: result)
    ok = lib._fetch_bank_detail(
        lib._BankWork(pid="BP-INVPI-1YRF-LVR80", leaf=leaf, prefetched=None),
        "https://netbank.communityfirst.com.au/cf-OpenBanking/cds-au/v1/banking/products",
        timeout=1, max_retries=0, sleep_ms=0, date_root=banks,
        bank_dir_name="CommFCU", failure_lock=None,
    )
    assert ok is False
    sidecar = json.loads((leaf / "product-detail.failure.json").read_text(encoding="utf-8"))
    assert sidecar["failureCategory"] == "product_inactive"
    assert sidecar["accountedTerminal"] is True
    assert sidecar["publicReferenceRates"] == "separate_stream_only"
    assert sidecar["sourceKind"] == "cdr_product_detail"
    written = (leaf / "product-detail.error.txt").read_text(encoding="utf-8")
    assert written.replace("\r\n", "\n") == row["body"].replace("\r\n", "\n")
    failures = (banks / "failures.jsonl").read_text(encoding="utf-8")
    assert '"failure_category": "product_inactive"' in failures


def test_successful_detail_clears_stale_failure_artifacts(tmp_path, monkeypatch):
    leaf = tmp_path / "Savings" / "Bank of Sydney" / "USD" / "usd_fccy_account"
    leaf.mkdir(parents=True)
    (leaf / "product-id.txt").write_text("usd_fccy_account\n", encoding="utf-8")
    (leaf / "product-detail.error.txt").write_text("stale", encoding="utf-8")
    (leaf / "product-detail.failure.json").write_text('{"failureCategory":"product_inactive"}', encoding="utf-8")
    body = json.dumps({"data": {"productId": "usd_fccy_account", "depositRates": []}})
    result = FetchResult(ok=True, status=200, url="https://example/usd", text=body, version=7)
    monkeypatch.setattr(lib, "_fetch_detail", lambda *args, **kwargs: result)
    assert lib._fetch_bank_detail(
        lib._BankWork(pid="usd_fccy_account", leaf=leaf, prefetched=None),
        "https://example",
        timeout=1, max_retries=0, sleep_ms=0, date_root=tmp_path / "banks",
        bank_dir_name="Bank of Sydney", failure_lock=None,
    ) is True
    assert not (leaf / "product-detail.error.txt").exists()
    assert not (leaf / "product-detail.failure.json").exists()
    assert json.loads((leaf / "product-detail.json").read_text(encoding="utf-8"))["data"]["productId"] == "usd_fccy_account"


def test_recovered_product_with_stale_error_file_is_not_counted(tmp_path):
    row = _row("usd_fccy_account")
    leaf = _leaf(tmp_path, "Savings", "Bank of Sydney", "usd_fccy_account", row["body"])
    (leaf / "product-detail.json").write_text(
        json.dumps({"data": {"productId": "usd_fccy_account", "depositRates": [{"depositRateType": "VARIABLE", "rate": "0.01"}]}}),
        encoding="utf-8",
    )
    summary = account.summarize_detail_errors(tmp_path)
    assert summary["totalDetailErrorLeaves"] == 0


def test_malformed_sidecar_category_stays_unexplained(tmp_path):
    leaf = _leaf(tmp_path, "Mortgage", "CommFCU", "bad-sidecar", "opaque")
    (leaf / "product-detail.failure.json").write_text(
        json.dumps({"status": 400, "failureCategory": ["not", "a", "string"], "retryable": False}),
        encoding="utf-8",
    )
    classified = account.classify_detail_error_leaf(leaf)
    assert classified["accountedTerminal"] is False
    assert classified["disposition"] == "unexplained_detail_error"


def test_persist_ingest_status_includes_detail_error_accounting(tmp_path, monkeypatch):
    banks = tmp_path / "banks"
    journal_root = tmp_path / "journal"
    journal_root.mkdir()
    for product_id, category, status_code in PERSISTENT:
        row = _row(product_id)
        provider = row["request"]["provider_dir"]
        dataset = "Mortgage" if provider == "CommFCU" else "Savings"
        leaf = _leaf(banks, dataset, provider, product_id, row["body"])
        account.write_detail_failure(
            leaf,
            body=row["body"],
            record=account.failure_record(
                product_id=product_id, status=status_code, text=row["body"],
                failure_category=category, retryable=False, version=row["version"],
            ),
        )
    monkeypatch.setattr(lib, "summarize_failures", lambda _root: {
        "total": 4, "by_provider": {}, "by_provider_failure_category": {},
        "failure_provenance_complete": True, "incomplete": True,
    })
    monkeypatch.setattr(lib, "_provider_index_diagnostics", lambda *_args, **_kwargs: {})

    class Journal:
        root = journal_root

        def summary(self, **kwargs):
            return {}

    import cdr_recovery_queue as recovery_queue
    monkeypatch.setattr(recovery_queue, "add_recovery_requests", lambda *a, **k: None)
    status = lib._persist_ingest_status(
        banks_root=banks,
        run_root=tmp_path,
        snapshot=type("S", (), {
            "register_attempts": [], "register_provenance_complete": True,
            "banking_count_before_filter": 0,
        })(),
        bank_work=[],
        attempt_journal=Journal(),
    )
    accounting = status["detail_error_accounting"]
    assert accounting["accountedTerminal"] == 4
    assert accounting["unexplained"] == 0
    assert (banks / "ingest-status.json").is_file()


def test_commfcu_and_banksyd_public_rates_do_not_become_cdr_product_keys():
    from cdr_public_rates_sources import reviewed_register

    mortgage = extract_reference(*capture("commfcu-investment-fixed"))
    assert mortgage["status"] == "validated"
    assert len(mortgage["referenceRates"]) == 3
    for rate in mortgage["referenceRates"]:
        assert rate["role"] == "reference"
        assert "productKey" not in rate

    foreign = extract_reference(*capture("banksyd-foreign-currency"))
    assert foreign["status"] == "validated"
    assert foreign["referenceRates"]
    for rate in foreign["referenceRates"]:
        assert rate["role"] == "reference"
        assert "productKey" not in rate
        assert rate["name"] == "USD Foreign Currency Account"

    # Register bindings stay reference-only; they must not invent CDR product keys.
    sources = {row["sourceId"]: row for row in reviewed_register()["sources"]}
    assert sources["commfcu-investment-fixed"]["supportedPricingStructures"] == ["reference_only"]
    assert sources["banksyd-foreign-currency"]["supportedPricingStructures"] == ["reference_only"]
    assert sources["commfcu-investment-fixed"].get("productBindings") in ([], None)


def test_archive_scope_treats_failure_sidecar_as_wire_raw():
    from pi_daily_cdr_day_archive_scope import _WIRE_BASENAMES, _is_wire_logical_path

    assert "product-detail.failure.json" in _WIRE_BASENAMES
    logical = "data/runs/2026-12-05/banks/Mortgage/CommFCU/Boost/BP/product-detail.failure.json"
    assert _is_wire_logical_path(logical, "2026-12-05") is True
