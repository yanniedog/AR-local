import copy
import json
import shutil

import pytest

import app_payload_browse as browse
from app_payload_build import _package
from app_payload_core_budget import gzip_core
from app_payload_revisions_state import bundle_sha256


def edition(tmp_path, *, missing=False, quarantine=False):
    day = "2026-12-15"
    rows = [{"product_key": str(i), "product_name": "Everyday", "provider": "Bank",
             "broadly_available": True, "account_class": "standard"} for i in range(9)]
    products = {row["product_key"]: {"eligibility": []} for row in rows}
    products["1"]["eligibility"] = [{"label": "STAFF"}]
    if missing:
        del products["3"]
    if quarantine:
        rows[0]["product_name"] = "Fixed Term Deposit"
    rows[2]["account_class"] = "non_standard"
    rows.insert(0, dict(rows[0], ribbon_deposit_kind="bonus"))
    core = {"schema_version": 1, "run_date": day, "sections": {
        "Mortgage": {"rates": []}, "Savings": {"rates": rows}, "TD": {"rates": []}}}
    details = {"schema_version": 1, "detail_schema_version": 2, "run_date": day, "products": products}
    return _package(core, details, day, tmp_path, repo="yanniedog/AR-local", tag="app-payload-latest", counts={})


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for projection compilation")
def test_compact_gate_uses_android_rules_and_binds_both_assets(tmp_path):
    manifest = edition(tmp_path)
    assert json.loads((tmp_path / "manifest.json").read_bytes()) == manifest
    assert manifest["browse_v1"] == {
        "compiler_sha256": browse.COMPILER_SHA,
        "core_sha256": manifest["files"]["core"]["sha256"],
        "details_sha256": manifest["files"]["details"]["sha256"],
        "count": 9, "bits": "f901",
    }
    changed = copy.deepcopy(manifest)
    changed["browse_v1"]["bits"] = "ff01"
    assert bundle_sha256(changed) != bundle_sha256(manifest)


def test_never_publish_partial_projection(tmp_path, monkeypatch):
    assert "browse_v1" not in edition(tmp_path, missing=True)
    assert "browse_v1" not in edition(tmp_path, quarantine=True)
    monkeypatch.setattr(browse.shutil, "which", lambda _: None)
    assert "browse_v1" not in edition(tmp_path)


def test_decoded_ceiling_counts_utf8_and_rejects_high_expansion(tmp_path, monkeypatch):
    assert gzip_core("é", max_decoded=4)
    with pytest.raises(ValueError, match="Decoded mobile payload"):
        gzip_core("é", max_decoded=3)
    monkeypatch.setattr(browse, "MAX_CORE_DECODED", 100)
    with pytest.raises(ValueError, match="Decoded mobile core"):
        edition(tmp_path)
    monkeypatch.setattr(browse, "MAX_CORE_DECODED", 100000)
    monkeypatch.setattr(browse, "MAX_DETAILS_DECODED", 100)
    with pytest.raises(ValueError, match="Decoded mobile payload"):
        edition(tmp_path)
    assert not (tmp_path / "manifest.json").exists()
