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


def test_current_missing_in_both_real_complete_release_inventories():
    fixture_root = ROOT / "tests/fixtures"
    rolling = json.loads((fixture_root / "v2-release-rolling-observed-20261224.json").read_bytes())
    dated = json.loads((fixture_root / "v2-release-dated-observed-20261224.json").read_bytes())
    assert rolling["exact_pair_set_match"] is True
    assert [len(page) for page in rolling["pages"]] == [100] * 9 + [15]
    pairs = [pair for page in rolling["pages"] for pair in page]
    assert len({pair[0] for pair in pairs}) == rolling["tag_count"] == 915
    rolling_names = {pair[1] for pair in pairs}
    assert len(rolling_names) == 915
    dated_names = {asset["name"] for asset in dated["assets"]}
    actual = report("2026-12-24", rolling_names, dated_names)
    assert actual["status"] == "MISSING_CURRENT_HISTORY"
    assert actual["selector_present"] is True
    assert actual["rolling_current_history_name_present"] is False
    assert actual["dated_current_history_name_present"] is False
    assert history_present(rolling_names, "2026-12-23") is True
    # Morning audit #1337 independently recorded the same absent names.
    assert assess(True, False, False) == "MISSING_CURRENT_HISTORY"
