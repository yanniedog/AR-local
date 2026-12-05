"""Catalogue drop SLO: floors, T-1 drops, and withdrawn-ledger exclusions.

``evaluate_inventories`` / ``missing_product_gaps`` are pure helpers (literal
inputs allowed). SQLite column coverage mirrors ``cdr_outputs.bank_products``.
"""
from __future__ import annotations

import json
from pathlib import Path

import catalogue_drop_slo as slo


def inventory(*pairs: tuple[str, set[tuple[str, str]]]) -> dict[str, set[tuple[str, str]]]:
    return {provider: set(ids) for provider, ids in pairs}


def pad_providers(base: dict[str, set[tuple[str, str]]], *, n: int = 90) -> dict[str, set[tuple[str, str]]]:
    out = {k: set(v) for k, v in base.items()}
    for i in range(n):
        out[f"Pad{i}"] = {("Savings", f"x{i}")}
    return out


LEDGER = {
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
            "productId": "L6_Police_Variable_Home_Loan_IC72",
            "dataset": "Mortgage",
            "disposition": "source_withdrawal",
        },
    ],
}


def test_floor_breach_is_incident_without_prior():
    current = inventory(("TinyBank", {("Mortgage", f"p{i}") for i in range(10)}))
    report = slo.evaluate_inventories(current, None, run_date="2026-12-05", ledger=LEDGER)
    assert report["status"] == "FAIL"
    assert report["incident"] is True
    assert report["clears_incident"] is False
    assert "products_below_floor" in report["reasons"]


def test_healthy_scale_skips_without_prior():
    current = {
        f"Bank{i}": {("Savings", f"p{j}") for j in range(30)} for i in range(90)
    }
    report = slo.evaluate_inventories(current, None, run_date="2026-12-05", ledger=LEDGER)
    assert report["current"]["products"] == 2700
    assert report["status"] == "SKIP"
    assert report["incident"] is False
    assert report["clears_incident"] is False


def test_unexplained_drop_vs_t_minus_1_is_incident_even_when_above_floor():
    previous = {
        f"Bank{i}": {("Savings", f"p{j}") for j in range(30)} for i in range(90)
    }
    current = {k: set(v) for k, v in previous.items()}
    current["Bank0"] = set()
    report = slo.evaluate_inventories(
        current, previous, run_date="2026-12-05", prior_date="2026-12-04", ledger=LEDGER
    )
    assert report["incident"] is True
    assert report["status"] == "FAIL"
    assert "silent_bank_drop" in report["reasons"]
    assert "unexplained_product_drop_vs_t_minus_1" in report["reasons"]
    assert report["gaps"]["unexplainedCount"] == 30
    assert report["silent_bank_drops"][0]["providerDir"] == "Bank0"


def test_dataset_scoped_drop_is_detected():
    previous = pad_providers(
        inventory(("SameBank", {("Mortgage", "shared"), ("Savings", "shared")})),
        n=90,
    )
    # Pad products for floor.
    previous["Bulk"] = {("TD", f"t{i}") for i in range(2500)}
    current = {k: set(v) for k, v in previous.items()}
    current["SameBank"] = {("Savings", "shared")}  # Mortgage shared gone
    report = slo.evaluate_inventories(
        current, previous, run_date="2026-12-05", prior_date="2026-12-04", ledger=LEDGER
    )
    assert report["incident"] is True
    assert report["gaps"]["unexplainedCount"] == 1
    assert report["gaps"]["unexplained"][0]["dataset"] == "Mortgage"


def test_ledger_withdrawals_excluded_via_real_annotate_missing():
    previous = pad_providers(
        inventory(
            (
                "BankVic",
                {
                    ("Mortgage", "L6_Variable_Home_Loan_IC70"),
                    ("Mortgage", "L6_Police_Variable_Home_Loan_IC72"),
                    ("Mortgage", "keep"),
                },
            )
        ),
        n=90,
    )
    previous["Bulk"] = {("TD", f"t{i}") for i in range(2500)}
    current = {k: set(v) for k, v in previous.items()}
    current["BankVic"] = {("Mortgage", "keep")}
    report = slo.evaluate_inventories(
        current, previous, run_date="2026-12-05", prior_date="2026-12-04", ledger=LEDGER
    )
    assert report["gaps"]["expectedCount"] == 2
    assert report["gaps"]["unexplainedCount"] == 0
    assert report["incident"] is False
    assert report["status"] == "PASS"
    assert report["clears_incident"] is True


def test_annotate_missing_soft_fails_without_ledger_document():
    gaps = [{"providerDir": "BankVic", "productId": "L6_Variable_Home_Loan_IC70"}]
    annotated = slo.annotate_missing(gaps, ledger=None)
    assert annotated["unexplainedCount"] == 1
    assert annotated["expectedCount"] == 0
    assert annotated["ledgerUnavailable"] is True


def test_annotate_missing_uses_ledger_entries_without_module():
    gaps = [
        {
            "providerDir": "BankVic",
            "productId": "L6_Variable_Home_Loan_IC70",
            "dataset": "Mortgage",
        },
        {
            "providerDir": "BankVic",
            "productId": "unexpected-loss",
            "dataset": "Mortgage",
        },
    ]
    annotated = slo.annotate_missing(gaps, ledger=LEDGER)
    assert annotated["expectedCount"] == 1
    assert annotated["unexplainedCount"] == 1
    assert annotated["unexplained"][0]["productId"] == "unexpected-loss"


def test_fallback_matcher_requires_dataset_not_cross_section_collision():
    """Mortgage withdrawal must not suppress a Savings gap with the same ID."""
    ledger = {
        "schemaVersion": 1,
        "schemaId": "ar-local-withdrawn-product-ids-v1",
        "entries": [
            {
                "providerDir": "SameBank",
                "productId": "shared",
                "dataset": "Mortgage",
                "disposition": "source_withdrawal",
            }
        ],
    }
    gaps = [
        {"providerDir": "SameBank", "productId": "shared", "dataset": "Savings"},
        {"providerDir": "SameBank", "productId": "shared", "dataset": "Mortgage"},
    ]
    annotated = slo._annotate_from_entries(gaps, ledger)
    assert annotated["expectedCount"] == 1
    assert annotated["unexplainedCount"] == 1
    assert annotated["expected"][0]["dataset"] == "Mortgage"
    assert annotated["unexplained"][0]["dataset"] == "Savings"


def test_fallback_ambiguous_without_dataset_refuses_guess():
    ledger = {
        "schemaVersion": 1,
        "schemaId": "ar-local-withdrawn-product-ids-v1",
        "entries": [
            {
                "providerDir": "SameBank",
                "productId": "shared",
                "dataset": "Mortgage",
                "disposition": "source_withdrawal",
            },
            {
                "providerDir": "SameBank",
                "productId": "shared",
                "dataset": "Savings",
                "disposition": "source_withdrawal",
            },
        ],
    }
    gaps = [{"providerDir": "SameBank", "productId": "shared"}]
    annotated = slo._annotate_from_entries(gaps, ledger)
    assert annotated["expectedCount"] == 0
    assert annotated["unexplainedCount"] == 1


def test_malformed_ledger_document_rejected_by_fallback_validator():
    bad = {
        "schemaVersion": 1,
        "schemaId": "wrong-schema",
        "entries": [
            {
                "providerDir": "BankVic",
                "productId": "x",
                "dataset": "Mortgage",
                "disposition": "source_withdrawal",
            }
        ],
    }
    try:
        slo.validate_ledger_document(bad)
        raise AssertionError("expected LedgerFallbackError")
    except slo.LedgerFallbackError:
        pass
    annotated = slo._annotate_from_entries(
        [{"providerDir": "BankVic", "productId": "x", "dataset": "Mortgage"}],
        bad,
    )
    assert annotated["ledgerUnavailable"] is True
    assert annotated["expectedCount"] == 0
    assert annotated["unexplainedCount"] == 1


def test_module_rejection_does_not_soft_accept_json(tmp_path, monkeypatch):
    """When AR-60 load_ledger raises, do not accept the same file via weak parse."""
    path = tmp_path / "withdrawn-product-ids-v1.json"
    path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "schemaId": "ar-local-withdrawn-product-ids-v1",
                "entries": [
                    {
                        "providerDir": "BankVic",
                        "productId": "x",
                        "dataset": "Mortgage",
                        "disposition": "source_withdrawal",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    class FakeLedger:
        @staticmethod
        def load_ledger(_path=None):
            raise ValueError("schemaId mismatch")

    import sys

    monkeypatch.setitem(sys.modules, "cdr_withdrawn_id_ledger", FakeLedger)
    assert slo.load_withdrawn_ledger(path) is None


def test_ledger_unavailable_skips_drop_compare_without_false_incident():
    previous = {
        f"Bank{i}": {("Savings", f"p{j}") for j in range(30)} for i in range(90)
    }
    current = {k: set(v) for k, v in previous.items()}
    current["Bank0"] = set()
    report = slo.evaluate_inventories(
        current, previous, run_date="2026-12-05", prior_date="2026-12-04", ledger=None
    )
    assert report["status"] == "SKIP"
    assert report["incident"] is False
    assert report["clears_incident"] is False
    assert "ledger_unavailable_skip_drop_compare" in report["reasons"]


def test_read_product_inventory_includes_dataset(tmp_path):
    import sqlite3

    db = tmp_path / "local-cdr.sqlite"
    with sqlite3.connect(db) as connection:
        connection.execute(
            "create table bank_products("
            "provider text, dataset text, product_id text, run_date text)"
        )
        connection.executemany(
            "insert into bank_products values(?,?,?,?)",
            [
                ("BankVic", "Mortgage", "a", "2026-12-05"),
                ("BankVic", "Savings", "a", "2026-12-05"),
                ("Other", "TD", "c", "2026-12-05"),
                ("Other", "TD", "d", "2026-12-04"),
            ],
        )
        connection.commit()
    inv = slo.read_product_inventory(db, "2026-12-05")
    assert inv == {
        "BankVic": {("Mortgage", "a"), ("Savings", "a")},
        "Other": {("TD", "c")},
    }


def test_evaluate_catalogue_drop_slo_with_injected_inventories(tmp_path):
    previous = {
        f"Bank{i}": {("Savings", f"p{j}") for j in range(30)} for i in range(90)
    }
    current = {k: set(v) for k, v in previous.items()}
    current["Bank0"].discard(("Savings", "p0"))
    report = slo.evaluate_catalogue_drop_slo(
        tmp_path,
        "2026-12-05",
        ledger=LEDGER,
        current_inventory=current,
        prior_inventory=previous,
    )
    assert report["incident"] is True
    assert report["gaps"]["unexplainedCount"] == 1


def test_catalogue_drop_check_observes_incident(monkeypatch):
    import pi_issue_watchdog as watch

    observed = []

    class Store:
        def observe(self, key, title, category, *, healthy, **_kwargs):
            observed.append((key, title, category, healthy))

    monkeypatch.setattr(
        "catalogue_drop_slo.evaluate_catalogue_drop_slo",
        lambda *_a, **_k: {
            "status": "FAIL",
            "incident": True,
            "clears_incident": False,
            "reasons": ["unexplained_product_drop_vs_t_minus_1"],
        },
    )
    monkeypatch.setattr("catalogue_drop_slo.write_report", lambda *_a, **_k: None)
    result = watch.catalogue_drop_check(
        Store(), Path("/tmp"), "2026-12-05", capture_ok=True, complete=True
    )
    assert result["incident"] is True
    assert observed == [
        ("catalogue-slo:2026-12-05", "Pi catalogue drop SLO: 2026-12-05", "CATALOGUE_DROP_SLO", False)
    ]


def test_catalogue_drop_check_skip_does_not_clear(monkeypatch):
    import pi_issue_watchdog as watch

    class Store:
        def observe(self, *args, **kwargs):
            raise AssertionError("SKIP must not observe healthy/clear")

    monkeypatch.setattr(
        "catalogue_drop_slo.evaluate_catalogue_drop_slo",
        lambda *_a, **_k: {
            "status": "SKIP",
            "incident": False,
            "clears_incident": False,
            "reasons": ["prior_inventory_unavailable"],
        },
    )
    result = watch.catalogue_drop_check(
        Store(), Path("/tmp"), "2026-12-05", capture_ok=True, complete=True,
        persist_report=False,
    )
    assert result["status"] == "SKIP"


def test_catalogue_drop_check_skipped_when_capture_not_ok():
    import pi_issue_watchdog as watch

    class Store:
        def observe(self, *args, **kwargs):
            raise AssertionError("must not observe when capture is unhealthy")

    assert watch.catalogue_drop_check(
        Store(), Path("/tmp"), "2026-12-05", capture_ok=False, complete=False
    )["status"] == "SKIPPED"


def test_write_report_uses_unique_temp(tmp_path):
    path = tmp_path / "2026-12-05.json"
    slo.write_report(path, {"status": "PASS", "incident": False})
    assert json.loads(path.read_text())["status"] == "PASS"
    assert not list(tmp_path.glob(".*.tmp"))
