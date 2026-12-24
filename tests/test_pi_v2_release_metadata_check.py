"""Use actual retained publication receipts, never fabricated rate or release rows."""
from pathlib import Path
import json

from scripts.pi_v2_release_metadata_check import assess, history_present, report

ROOT = Path(__file__).resolve().parents[1]


def test_today_dated_assets_do_not_clear_unavailable_rolling_check():
    value = json.loads((ROOT / "tests/fixtures/v2-release-dated-observed-20261224.json").read_bytes())
    day = value["tag_name"].removeprefix("app-payload-")
    assert value["pagination"]["link"] is None
    assert {(asset["id"], asset["name"]) for asset in value["assets"]} == {
        (asset["id"], asset["name"]) for asset in value["pagination"]["assets"]}
    names = {asset["name"] for asset in value["assets"]}
    actual = report(day, None, names)
    assert day == "2026-12-24" and len(names) == 10
    assert actual["status"] == "UNKNOWN"
    assert actual["selector_present"] is None
    assert actual["rolling_current_history_name_present"] is None
    assert actual["dated_current_history_name_present"] is False


def test_prior_real_rolling_asset_presence_never_claims_selector_binding():
    root = ROOT / "docs/evidence/backup-observation-20260911/publication"
    manifest = json.loads((root / "manifest-v2.json").read_bytes())
    receipt = json.loads((root / "report.json").read_bytes())
    assert receipt["result"] == "PASS"
    assert receipt["run_date"] == manifest["run_date"]
    assert receipt["manifest_sha256"]["manifest-v2.json"]
    assert any(row["version"] == "v2" and row["asset"] == "product_history"
               and row["result"] == "PASS" for row in receipt["checks"])
    names = {"manifest-v2.json", *(entry["name"] for entry in manifest["files"].values())}
    # The receipt proves these names existed, but is not a full release inventory.
    assert history_present(names, manifest["run_date"]) is True
    assert assess("manifest-v2.json" in names, True, None) == "PRESENT_UNVERIFIED_BINDING"


def test_actual_daily_audit_missing_v2_coverage_is_not_a_v1_pass():
    # AR-local issue #1337, 24 Dec 2026, section 3 records old selector
    # presence and no 24 Dec product-history name in either observed inventory.
    assert assess(True, False, False) == "MISSING_CURRENT_HISTORY"
