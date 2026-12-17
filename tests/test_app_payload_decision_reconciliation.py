"""Regressions at the daily decision inventory's reconciliation boundaries."""
import ast
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import app_payload_decision_audit as check
import cdr_atomic
from app_payload_common import CORE_RATE_FIELDS, compact, section_filter
from app_payload_decision_facts import attach_decision_facts
from app_payload_detail_standardize import apply_detail_standardization
from app_payload_details import build_details
from cdr_quality_accounting import SECTIONS, canonical_digest

ROOT = Path(__file__).resolve().parents[1]


def test_canary_rebuilds_inventory_from_export_and_rejects_changed_inventory():
    """Exercise just the canary's local transform and comparison on retained data."""
    path = ROOT / "pi_cdr_quality_activate.py"
    worker = next(n for n in ast.parse(path.read_text(encoding="utf-8")).body
                  if isinstance(n, ast.FunctionDef) and n.name == "canary_worker")
    start = next(i for i, n in enumerate(worker.body) if isinstance(n, ast.ImportFrom)
                 and n.module == "app_payload_common")
    end = next(i for i, n in enumerate(worker.body) if i > start and isinstance(n, ast.If)
               and "canonical_digest" in ast.unparse(n.test))
    reconcile = compile(ast.Module(body=worker.body[start:end + 1], type_ignores=[]), str(path), "exec")

    source = json.loads((ROOT / "tests/fixtures/bankwest_easy_saver_real_2026-09-13.json").read_bytes())
    products = source["products"]
    sections = {s: {"rates": [compact({k: r.get(k) for k in CORE_RATE_FIELDS}) for r in source["rates"]
                                if r.get("dataset") == s and section_filter(s, r)]} for s in SECTIONS}
    candidate = build_details(products)
    apply_detail_standardization(products, candidate, sections)
    attach_decision_facts(candidate, sections, "2026-09-13")
    namespace = dict(exported=source, exports=None, run_date="2026-09-13", details={"products": candidate}, build_details=build_details,
                     SECTIONS=SECTIONS, canonical_digest=canonical_digest)
    exec(reconcile, namespace)
    candidate[products[0]["product_key"]]["decisionFacts"]["version"] = 2
    with pytest.raises(ValueError, match="product details differ"):
        exec(reconcile, namespace)


def run_report(tmp_path, monkeypatch, extra):
    core = {"sections": {k: {"rates": [{"product_key": k}]} for k in SECTIONS},
            "run_date": datetime.now(ZoneInfo("Australia/Hobart")).date().isoformat()}
    core["sections"]["Savings"]["rates"].extend(extra)
    details = {"products": {k: {} for k in SECTIONS}}
    monkeypatch.setattr(check, "selected_edition", lambda: ("abc", core, details))
    monkeypatch.setattr(sys, "argv", ["audit", "--edition-only", "--output", str(tmp_path / "report.json")])
    check.main()


def test_unkeyed_rows_leave_a_report_and_fail_reconciliation(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="row mapping"):
        run_report(tmp_path, monkeypatch, [{}, {"product_key": None}, {"product_key": "missing"}])
    report = json.loads((tmp_path / "report.json").read_bytes())
    assert report["missingDetails"] == {"missing": 1}
    assert report["unkeyedRows"] == [{"section": "Savings", "rowIndex": i} for i in (1, 2)]
    assert report["summary"]["missingDetailRows"] == 3


def test_interrupted_report_install_preserves_previous_result(tmp_path, monkeypatch):
    target = tmp_path / "report.json"
    target.write_bytes(b'{"previous": true}')

    def reject(temporary, destination):
        assert temporary.parent == destination.parent == tmp_path.resolve()
        assert json.loads(temporary.read_bytes())["summary"]["missingDetailRows"] == 0
        raise OSError("interrupted installation")

    with monkeypatch.context() as patch:
        patch.setattr(cdr_atomic.os, "replace", reject)
        with pytest.raises(OSError, match="interrupted installation"):
            run_report(tmp_path, patch, [])
    assert target.read_bytes() == b'{"previous": true}'
    assert list(tmp_path.iterdir()) == [target]
