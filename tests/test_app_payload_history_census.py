from datetime import date
import json

import pytest

from app_payload_common import DEFAULT_TAG
from app_payload_history_census import census, capacity, gaps
from app_payload_revisions_state import RevisionError
from tests.test_app_payload_bank_history_asset import real_bundle
from tests.test_app_payload_revisions import MemoryStore, REPO, publish


def mirror(tmp_path):
    store = MemoryStore()
    _, _, core = real_bundle(tmp_path / "payload")
    released = publish(tmp_path, store)
    root = tmp_path / "mirror"
    for (tag, name), raw in store.objects.items():
        if (tag, name) == (DEFAULT_TAG, "dates-index.json") or (
            tag == released.manifest["tag"] and name in ("manifest.json", released.manifest["files"]["core"]["name"])
        ):
            (root / tag).mkdir(parents=True, exist_ok=True)
            (root / tag / name).write_bytes(raw)
    return root, released.manifest, core


def test_decrypted_revision_coverage_is_independent_of_rolling_files(tmp_path):
    root, manifest, core = mirror(tmp_path)
    edition, summary = list(census(root, repo=REPO))
    assert edition["date"] == core["run_date"] == manifest["run_date"]
    assert summary["verified_days"] == 1 and not summary["missing_dates"]
    assert edition["offers"] == sum(len(s["rates"]) for s in core["sections"].values())
    assert sum(row[-1] for row in edition["products"]) == edition["offers"]
    assert edition["priced_brands"] == len({row[1] for row in edition["products"]})
    assert len(list((root / DEFAULT_TAG).iterdir())) == 1


@pytest.mark.parametrize("target", ["core", "manifest", "index"])
def test_incomplete_or_changed_data_never_generates_completion_receipt(tmp_path, target):
    root, manifest, _ = mirror(tmp_path)
    if target == "index":
        path = root / DEFAULT_TAG / "dates-index.json"
        index = json.loads(path.read_bytes())
        index["revision_heads"].clear()
        path.write_text(json.dumps(index))
    else:
        path = root / manifest["tag"] / ("manifest.json" if target == "manifest" else manifest["files"]["core"]["name"])
        path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(RevisionError):
        list(census(root, repo=REPO))


def test_calendar_gaps_are_visible_and_capacity_is_separate():
    assert gaps(date(2026, 10, 6), date(2026, 10, 11), {"2026-10-06", "2026-10-11"}) == [
        "2026-10-07", "2026-10-08", "2026-10-09", "2026-10-10"]
    assert capacity(825, 10)["whole_days_without_pruning"] == 17
    assert capacity(1000, 1)["whole_days_without_pruning"] == 0
    with pytest.raises(ValueError):
        capacity(825, 0)
