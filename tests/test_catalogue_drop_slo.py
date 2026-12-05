"""Catalogue drop SLO: floors, T-1 drops, and withdrawn-ledger exclusions."""
from __future__ import annotations

import json
from pathlib import Path

import catalogue_drop_slo as slo


def inventory(*pairs: tuple[str, set[str]]) -> dict[str, set[str]]:
    return {provider: set(ids) for provider, ids in pairs}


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
        {
            "providerDir": "Bank of China",
            "productId": "ghost",
            "dataset": "TD",
            "disposition": "source_withdrawal",
        },
    ],
}


def test_floor_breach_is_incident_without_prior():
    current = inventory(("TinyBank", {f"p{i}" for i in range(10)}))
    report = slo.evaluate_inventories(current, None, run_date="2026-12-05", ledger=LEDGER)
    assert report["status"] == "FAIL"
    assert report["incident"] is True
    assert "products_below_floor" in report["reasons"]


def test_healthy_scale_skips_without_prior():
    current = {
        f"Bank{i}": {f"p{j}" for j in range(30)} for i in range(90)
    }
    report = slo.evaluate_inventories(current, None, run_date="2026-12-05", ledger=LEDGER)
    assert report["current"]["products"] == 2700
    assert report["status"] == "SKIP"
    assert report["incident"] is False


def test_unexplained_drop_vs_t_minus_1_is_incident_even_when_above_floor():
    previous = {
        f"Bank{i}": {f"p{j}" for j in range(30)} for i in range(90)
    }
    current = {k: set(v) for k, v in previous.items()}
    # Silent BOC-style wipe of one bank while totals stay near floor+.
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


def test_ledger_withdrawals_are_not_false_incidents(monkeypatch):
    def fake_annotate(gaps, *, ledger=None, **_kwargs):
        expected, unexplained = [], []
        for gap in gaps:
            provider = gap["providerDir"]
            product = gap["productId"]
            known = {
                (row["providerDir"], row["productId"]) for row in ledger["entries"]
            }
            row = {
                "providerDir": provider,
                "productId": product,
                "expected": (provider, product) in known,
                "input": dict(gap),
            }
            (expected if row["expected"] else unexplained).append(row)
        return {
            "schemaVersion": 1,
            "expectedCount": len(expected),
            "unexplainedCount": len(unexplained),
            "expected": expected,
            "unexplained": unexplained,
        }

    monkeypatch.setattr(slo, "annotate_missing", lambda gaps, ledger=None: fake_annotate(gaps, ledger=ledger))

    previous = inventory(
        ("BankVic", {"L6_Variable_Home_Loan_IC70", "L6_Police_Variable_Home_Loan_IC72", "keep"}),
        ("Other", {f"p{i}" for i in range(2600)}),
    )
    current = inventory(
        ("BankVic", {"keep"}),
        ("Other", {f"p{i}" for i in range(2600)}),
    )
    # Pad nonempty providers for floor.
    for i in range(90):
        previous[f"Pad{i}"] = {f"x{i}"}
        current[f"Pad{i}"] = {f"x{i}"}

    report = slo.evaluate_inventories(
        current, previous, run_date="2026-12-05", prior_date="2026-12-04", ledger=LEDGER
    )
    assert report["gaps"]["expectedCount"] == 2
    assert report["gaps"]["unexplainedCount"] == 0
    assert report["incident"] is False
    assert report["status"] == "PASS"


def test_annotate_missing_soft_fails_without_ledger_document():
    gaps = [{"providerDir": "BankVic", "productId": "L6_Variable_Home_Loan_IC70"}]
    annotated = slo.annotate_missing(gaps, ledger=None)
    assert annotated["unexplainedCount"] == 1
    assert annotated["expectedCount"] == 0
    assert annotated["ledgerUnavailable"] is True


def test_annotate_missing_uses_withdrawn_ledger_when_present(tmp_path, monkeypatch):
    """Integration with AR-60 module when available on PYTHONPATH / tree."""
    try:
        import cdr_withdrawn_id_ledger as ledger_mod
    except ImportError:
        # Sibling PR not merged into this tree yet — soft-consume path remains covered.
        return
    ledger_file = tmp_path / "withdrawn-product-ids-v1.json"
    ledger_file.write_text(json.dumps(LEDGER), encoding="utf-8")
    doc = ledger_mod.validate_ledger(json.loads(ledger_file.read_text(encoding="utf-8")))
    gaps = [
        {"providerDir": "BankVic", "productId": "L6_Variable_Home_Loan_IC70"},
        {"providerDir": "BankVic", "productId": "unexpected-loss"},
    ]
    annotated = slo.annotate_missing(gaps, ledger=doc)
    assert annotated["expectedCount"] == 1
    assert annotated["unexplainedCount"] == 1
    assert annotated["unexplained"][0]["productId"] == "unexpected-loss"


def test_read_product_inventory_from_sqlite(tmp_path):
    import sqlite3

    db = tmp_path / "local-cdr.sqlite"
    with sqlite3.connect(db) as connection:
        connection.execute(
            "create table bank_products(provider text, product_id text, run_date text)"
        )
        connection.executemany(
            "insert into bank_products values(?,?,?)",
            [
                ("BankVic", "a", "2026-12-05"),
                ("BankVic", "b", "2026-12-05"),
                ("Other", "c", "2026-12-05"),
                ("Other", "d", "2026-12-04"),
            ],
        )
        connection.commit()
    inv = slo.read_product_inventory(db, "2026-12-05")
    assert inv == {"BankVic": {"a", "b"}, "Other": {"c"}}


def test_evaluate_catalogue_drop_slo_with_injected_inventories(tmp_path):
    previous = {
        f"Bank{i}": {f"p{j}" for j in range(30)} for i in range(90)
    }
    current = {k: set(v) for k, v in previous.items()}
    current["Bank0"].discard("p0")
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
            "reasons": ["unexplained_product_drop_vs_t_minus_1"],
        },
    )
    monkeypatch.setattr("catalogue_drop_slo.write_report", lambda *_a, **_k: None)
    result = watch.catalogue_drop_check(Store(), Path("/tmp"), "2026-12-05", capture_ok=True)
    assert result["incident"] is True
    assert observed == [
        ("catalogue-slo:2026-12-05", "Pi catalogue drop SLO: 2026-12-05", "CATALOGUE_DROP_SLO", False)
    ]


def test_catalogue_drop_check_skipped_when_capture_not_ok():
    import pi_issue_watchdog as watch

    class Store:
        def observe(self, *args, **kwargs):
            raise AssertionError("must not observe when capture is unhealthy")

    assert watch.catalogue_drop_check(Store(), Path("/tmp"), "2026-12-05", capture_ok=False)[
        "status"
    ] == "SKIPPED"
