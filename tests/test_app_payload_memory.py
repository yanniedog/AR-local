"""Keep transient decoded inputs out of the reviewed history compiler's peak."""
import copy
import gc
import json
import weakref

import pytest

import app_payload_bank_history_ready_asset as ready
import app_payload_build as builder
from app_payload_bank_history_asset import NAMESPACE
from tests.test_app_payload_bank_catalogue import FIXTURE, packed


class _Tracked(dict):
    pass


def _observation():
    observations = json.loads(FIXTURE.read_bytes())["observations"]
    last = observations[-1]
    return {
        "run_date": last["date"],
        "core": _Tracked(schema_version=1, run_date=last["date"], **{
            "sections": {k: {"rates": rows} for k, rows in last["sections"].items()},
            NAMESPACE: packed(observations),
        }),
        "details": _Tracked(schema_version=1, run_date=last["date"], products=last["details"]),
        "counts": {"products": len(last["details"])},
        "search_index": _Tracked(),
        "history_banks": None,
        "bank_history": None,
    }


def test_owned_inputs_released_before_compiler_with_identical_receipts(tmp_path, monkeypatch):
    data = _observation()
    original = copy.deepcopy(data)
    borrowed = builder._package_payload(data, tmp_path / "shared")
    assert data == original
    refs = [weakref.ref(data[key]) for key in ("core", "details", "search_index")]
    compile_ready = ready.compile_ready
    checks = []

    def measured(catalogue):
        gc.collect()
        assert all(ref() is None for ref in refs)
        checks.append(True)
        return compile_ready(catalogue)

    monkeypatch.setattr(ready, "compile_ready", measured)
    owned = builder._package_payload(data, tmp_path / "owned", consume=True)
    assert checks == [True] and not data
    assert owned[ready.NAMESPACE] == borrowed[ready.NAMESPACE]
    assert owned["files"] == borrowed["files"]
    for path in (tmp_path / "shared").glob("*.gz"):
        assert path.read_bytes() == (tmp_path / "owned" / path.name).read_bytes()


def test_earlier_release_of_inputs_cannot_skip_required_history(tmp_path, monkeypatch):
    def refused(catalogue):
        raise ValueError("failed compilation")

    monkeypatch.setattr(ready, "compile_ready", refused)
    with pytest.raises(ValueError, match="failed compilation"):
        builder._package_payload(_observation(), tmp_path, consume=True)
    assert not (tmp_path / "manifest.json").exists()
