"""Withdrawn-ID ledger marks known #1244 gaps as expected, not catalogue bugs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import cdr_withdrawn_id_ledger as ledger


BANKVIC_TEN = {
    "L6_Variable_Home_Loan_IC70",
    "L6_Police_Variable_Home_Loan_IC72",
    "L6_Offset_Variable_Home_Loan_IC82",
    "L6_Offset_Police_Variable_Home_Loan_IC83",
    "L7_Investment_Varioable_Rate_IC76",
    "L7_Investment_Variable_IO_Loan_IC77",
    "L7_Investment_Police_Variable_Rate_IC78",
    "L7_Police_Investor_IO_Variable_IC79",
    "L7_Investment_Offset_Variable_Rate_IC85",
    "L7_Investment_Offset_Police_Variable_Rate_IC84",
}

BA_WITHDRAWN = {
    "a2b5b53d-d5a8-4ad0-bfbf-20e6dfeeb142",
    "21c92bb6-21ed-427a-9e1e-2b10a38532cf",
}

COMMFCU_TERMINAL = {
    "BP-INVPI-1YRF-LVR80",
    "BP-INVPI-1YRF-LVR95",
    "CA-INVPI-2YRF",
}


@pytest.fixture(autouse=True)
def _clear_ledger_cache():
    ledger.load_ledger.cache_clear()
    yield
    ledger.load_ledger.cache_clear()


def test_repo_ledger_loads_and_covers_1244_classifications():
    doc = ledger.load_ledger()
    assert doc["schemaVersion"] == 1
    assert doc["sourceIssue"] == 1244
    assert set(doc["sourcePrs"]) >= {1248, 1249}
    counts = ledger.summary_counts(doc)
    assert counts["total"] == 17
    assert counts["byDisposition"]["source_withdrawal"] == 13
    assert counts["byDisposition"]["accounted_terminal_upstream"] == 4
    assert ledger.product_ids_for("BankVic") == frozenset(BANKVIC_TEN)
    assert ledger.product_ids_for("Bank Australia") == frozenset(BA_WITHDRAWN)
    assert ledger.product_ids_for("Defence Bank") == frozenset({"240"})
    assert ledger.product_ids_for("CommFCU") == frozenset(COMMFCU_TERMINAL)
    assert ledger.product_ids_for("Bank of Sydney") == frozenset({"usd_fccy_account"})


def test_bankvic_and_ba_and_defence_are_expected_withdrawals():
    for product_id in BANKVIC_TEN:
        assert ledger.is_expected_missing("BankVic", product_id, dataset="Mortgage")
        assert not ledger.is_accounted_terminal_id("BankVic", product_id)
    for product_id in BA_WITHDRAWN:
        assert ledger.is_expected_missing("Bank Australia", product_id, dataset="Savings")
    assert ledger.is_expected_missing("Defence Bank", "240", dataset="TD")
    assert not ledger.is_expected_missing("Bank of China", "10391158IIO")


def test_commfcu_and_bos_are_accounted_terminal_not_source_withdrawal():
    for product_id in COMMFCU_TERMINAL:
        assert ledger.is_accounted_terminal_id("CommFCU", product_id, dataset="Mortgage")
        assert not ledger.is_expected_missing("CommFCU", product_id)
        row = ledger.classify_catalogue_gap("CommFCU", product_id, dataset="Mortgage")
        assert row["auditLabel"] == "expected_accounted_terminal"
        assert row["failureCategory"] == "product_inactive"
    bos = ledger.classify_catalogue_gap("Bank of Sydney", "usd_fccy_account", dataset="Savings")
    assert bos["expected"] is True
    assert bos["disposition"] == "accounted_terminal_upstream"
    assert bos["failureCategory"] == "upstream_schema_invalid"


def test_annotate_gaps_accepts_provider_dir_snake_case():
    report = ledger.annotate_gaps([
        {"provider_dir": "BankVic", "product_id": "L6_Variable_Home_Loan_IC70"},
        {"providerDir": "Bank Australia", "productId": "a2b5b53d-d5a8-4ad0-bfbf-20e6dfeeb142"},
        {"provider_dir": "CommFCU", "product_id": "BP-INVPI-1YRF-LVR80",
         "failure_category": "product_inactive"},
        {"providerDir": "Bank of China", "productId": "10391158IIO"},
        {"bank": "Mystery Bank", "productId": "unknown-1"},
    ])
    assert report["expectedCount"] == 3
    assert report["unexplainedCount"] == 2
    labels = {row["productId"]: row["auditLabel"] for row in report["expected"]}
    assert labels["L6_Variable_Home_Loan_IC70"] == "expected_withdrawal"
    assert labels["BP-INVPI-1YRF-LVR80"] == "expected_accounted_terminal"


def test_failure_category_mismatch_is_unexplained():
    row = ledger.classify_catalogue_gap(
        "CommFCU", "BP-INVPI-1YRF-LVR80",
        dataset="Mortgage",
        observed_failure_category="upstream_schema_invalid",
    )
    assert row["expected"] is False
    assert row["disposition"] == "failure_category_mismatch"
    assert row["auditLabel"] == "bug_candidate"


def test_dataset_disambiguates_cross_section_ids():
    doc = {
        "schemaVersion": 1,
        "schemaId": "ar-local-withdrawn-product-ids-v1",
        "entries": [
            {
                "providerDir": "Example Bank",
                "productId": "shared-id",
                "dataset": "Mortgage",
                "disposition": "source_withdrawal",
            },
            {
                "providerDir": "Example Bank",
                "productId": "shared-id",
                "dataset": "Savings",
                "disposition": "accounted_terminal_upstream",
                "failureCategory": "product_inactive",
            },
        ],
    }
    ledger.validate_ledger(doc)
    mortgage = ledger.lookup_entry("Example Bank", "shared-id", dataset="Mortgage", ledger=doc)
    savings = ledger.lookup_entry("Example Bank", "shared-id", dataset="Savings", ledger=doc)
    assert mortgage["disposition"] == "source_withdrawal"
    assert savings["disposition"] == "accounted_terminal_upstream"
    assert ledger.lookup_entry("Example Bank", "shared-id", ledger=doc) is None


def test_health_payload_ok_and_serialisable():
    payload = ledger.health_payload()
    assert payload["ok"] is True
    assert payload["service"] == "catalogue"
    assert payload["api_base_path"] == "/api/catalogue"
    assert payload["counts"]["total"] == 17
    assert len(payload["entries"]) == 17
    body, ctype = ledger.health_payload_bytes()
    assert ctype.startswith("application/json")
    decoded = json.loads(body.decode("utf-8"))
    assert decoded["ok"] is True
    assert decoded["ledgerPath"] == "contracts/catalogue/withdrawn-product-ids-v1.json"


def test_boolean_schema_version_and_bad_lists_rejected():
    with pytest.raises(ledger.LedgerError, match="schemaVersion"):
        ledger.validate_ledger({
            "schemaVersion": True,
            "schemaId": "ar-local-withdrawn-product-ids-v1",
            "entries": [{
                "providerDir": "BankVic",
                "productId": "L6_Variable_Home_Loan_IC70",
                "dataset": "Mortgage",
                "disposition": "source_withdrawal",
            }],
        })
    with pytest.raises(ledger.LedgerError, match="notes"):
        ledger.validate_ledger({
            "schemaVersion": 1,
            "schemaId": "ar-local-withdrawn-product-ids-v1",
            "notes": "not-a-list",
            "entries": [{
                "providerDir": "BankVic",
                "productId": "L6_Variable_Home_Loan_IC70",
                "dataset": "Mortgage",
                "disposition": "source_withdrawal",
            }],
        })
    payload = ledger.health_payload(ledger={"schemaVersion": 2})
    assert payload["ok"] is False


def test_duplicate_entry_same_dataset_rejected():
    with pytest.raises(ledger.LedgerError, match="duplicate"):
        ledger.validate_ledger({
            "schemaVersion": 1,
            "schemaId": "ar-local-withdrawn-product-ids-v1",
            "entries": [
                {
                    "providerDir": "BankVic",
                    "productId": "L6_Variable_Home_Loan_IC70",
                    "dataset": "Mortgage",
                    "disposition": "source_withdrawal",
                },
                {
                    "providerDir": "BankVic",
                    "productId": "L6_Variable_Home_Loan_IC70",
                    "dataset": "Mortgage",
                    "disposition": "source_withdrawal",
                },
            ],
        })


def test_dashboard_route_serves_catalogue_health(tmp_path, monkeypatch):
    import cdr_dashboard_server as server

    exports = tmp_path / "exports"
    exports.mkdir()
    (exports / "dashboard-cache").mkdir()
    (exports / "dashboard-cache" / "latest.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "latest_exports_root", lambda: exports)
    monkeypatch.setattr(server, "selected_exports_root", lambda: None)
    resolver = server.ExportResolver(str(exports), tmp_path)
    handler_cls = server.make_handler(resolver, tmp_path, preload=False)
    handler = handler_cls.__new__(handler_cls)
    body, ctype, _gz = handler.route("/api/catalogue/health", {})
    assert ctype.startswith("application/json")
    payload = json.loads(body.decode("utf-8"))
    assert payload["ok"] is True
    assert payload["counts"]["byProvider"]["BankVic"] == 10
    assert Path(ledger.LEDGER_PATH).is_file()


def test_expected_source_withdrawal_keys_cover_bankvic():
    keys = ledger.expected_source_withdrawal_keys()
    assert {pid for provider, pid in keys if provider == "BankVic"} == BANKVIC_TEN
    assert ("CommFCU", "BP-INVPI-1YRF-LVR80") not in keys


def test_quality_section_gaps_mark_1244_ids_expected():
    from cdr_quality_section_coverage import _section_gaps, unexplained_membership_gaps

    bankvic = ledger.product_ids_for("BankVic", dataset="Mortgage")
    previous = {"BankVic": set(bankvic) | {"still-here"}}
    current = {"BankVic": {"still-here"}}
    gaps = _section_gaps(previous, current, set(), dataset="Mortgage")
    assert gaps[0]["expected_ledger_absent"] == 10
    assert gaps[0]["unexplained_absent"] == 0
    assert unexplained_membership_gaps({"comparisons": [{"membership_gaps": {"Mortgage": gaps}}]}) is False
    previous["BankVic"].add("mystery")
    gaps2 = _section_gaps(previous, current, set(), dataset="Mortgage")
    assert gaps2[0]["unexplained_absent"] == 1
    assert unexplained_membership_gaps({"comparisons": [{"membership_gaps": {"Mortgage": gaps2}}]}) is True
