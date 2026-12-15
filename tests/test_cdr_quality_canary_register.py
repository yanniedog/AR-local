"""Check the private builder using retained September 22 register evidence."""
import gzip
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import app_payload_banks_stream
import app_payload_build
import cdr_observation_selection
import pi_cdr_quality_activate as activation
import pi_cdr_quality_read_io as read_io
from pi_cdr_quality_activate import build_canary_payload
from pi_cdr_quality_read_io import require_dropbehind_reads
from tests.cdr_dropbehind_helpers import dropbehind_syscall_contract  # noqa: F401
from tests.test_app_payload_partial_accounting import contract  # noqa: F401


@pytest.fixture
def selection(tmp_path, contract, monkeypatch):
    row = dict(run_date=contract["observation_date"], key=contract["source_path"],
               generation_id=contract["generation_id"], contract_digest=contract["contract_digest"],
               observation_state=contract["observation_state"])
    exports = tmp_path / row["key"]
    path = tmp_path / "state/observation-pointers-v2/latest-observation.json"
    path.parent.mkdir(parents=True)
    pointer = {k: contract[k] for k in ("observation_date", "generation_id", "observation_state")}
    pointer.update(marker_path=contract["completion_marker_path"], export_path=row["key"])
    path.write_text(json.dumps(pointer), encoding="utf8")
    lookup = Mock(return_value=dict(export_root=exports, contract=contract))
    monkeypatch.setattr(cdr_observation_selection, "load_pointer_observation", lookup)
    return path, lookup, (tmp_path, exports, tmp_path / "payload", row)


@pytest.fixture
def builder(monkeypatch):
    build = Mock()
    monkeypatch.setattr(app_payload_build, "build_payload", build)
    return build


def test_private_build_packages_the_selected_register(selection, contract, monkeypatch):
    path, lookup, args = selection
    _, exports, output, row = args
    # Retained evidence contains register accounting only. Isolate unrelated
    # history, live products and network inputs, keeping real coverage and gzip.
    monkeypatch.setattr(app_payload_build, "_compute_payload",
                        partial(app_payload_build._compute_payload, archive_snapshot=True))
    monkeypatch.setattr(app_payload_build, "_load_json", lambda _: {"run_date": row["run_date"]})
    banks_path = exports / contract["artifacts"][0]["path"]
    monkeypatch.setattr(app_payload_build, "_find_banks_json", lambda *_: banks_path)
    monkeypatch.setattr(app_payload_banks_stream, "read_banks", lambda *a, **kw: ({}, None, None))
    monkeypatch.setattr(app_payload_build.payload_crypto, "resolve_key_from_env", lambda: None)
    with require_dropbehind_reads():
        manifest = build_canary_payload(*args)
    assert lookup.call_args.args == (args[0] / "state", json.loads(path.read_bytes()))
    assert callable(lookup.call_args.kwargs["budget"])
    assert manifest["source_observation"] == {k: contract[k] for k in (
        "observation_date", "source_path", "generation_id", "observation_state", "contract_digest")}
    core = json.loads(gzip.decompress((output / manifest["files"]["core"]["name"]).read_bytes()))
    coverage = core["coverage"]
    counts = coverage["counts"]
    assert counts["provider_counts_source"] == "export_contract_v2"
    for field in ("registered", "attempted", "complete", "partial", "failed"):
        assert counts["providers_" + field] == contract["coverage"]["providers_" + field]
    observed = coverage["provider_observations"]
    assert [(p["provider_uid"], p["state"]) for p in observed] == [
        (p["provider_uid"], p["state"]) for p in contract["provider_states"]]
    assert all("endpoint_url" not in p for p in observed)


@pytest.mark.parametrize("fault", ["missing", "oversize", "wrong_type", "deadline"])
def test_pointer_verification_precedes_lookup(selection, builder, monkeypatch, fault):
    path, lookup, args = selection
    if fault == "missing":
        path.unlink()
        error, message = FileNotFoundError, "latest-observation"
    elif fault == "oversize":
        path.write_bytes(b" " * 65537)
        error, message = ValueError, "exceeds 65536 bytes"
    elif fault == "wrong_type":
        path.write_bytes(b"[]")
        error, message = ValueError, "must be an object"
    else:
        clock = iter((0, 121))
        monkeypatch.setattr(activation, "time", SimpleNamespace(monotonic=lambda: next(clock)))
        error, message = TimeoutError, "exceeded its deadline"
    with require_dropbehind_reads(), pytest.raises(error, match=message):
        build_canary_payload(*args)
    lookup.assert_not_called()
    builder.assert_not_called()


def test_pointer_never_falls_back_when_dropbehind_fails(selection, builder, monkeypatch):
    _, lookup, args = selection
    monkeypatch.setattr(read_io.os, "preadv", Mock(side_effect=OSError("unsupported read flag")))
    with require_dropbehind_reads(), pytest.raises(OSError, match="unsupported read flag"):
        build_canary_payload(*args)
    lookup.assert_not_called()
    builder.assert_not_called()


def test_selection_read_budget_is_shared_with_ledger_check(selection, builder):
    _, lookup, args = selection

    def exhaust(state, pointer, *, budget):
        budget(reserve_bytes=64 * 1024**2)

    lookup.side_effect = exhaust
    with pytest.raises(ValueError, match="exceeded its read budget"):
        build_canary_payload(*args)
    builder.assert_not_called()


@pytest.mark.parametrize("field", [
    "generation_id", "contract_digest", "observation_state", "key", "run_date",
])
def test_source_must_still_match_the_audit(selection, builder, field):
    _, _, args = selection
    args[-1][field] = "changed"
    with pytest.raises(ValueError, match="differs from audited observation"):
        build_canary_payload(*args)
    builder.assert_not_called()


@pytest.mark.parametrize("problem", ["moved", "no_states", "short", "no_counts", "invalid", "empty"])
def test_no_fallback_to_unaudited_rows(selection, contract, builder, problem):
    _, lookup, args = selection
    if problem == "moved":
        lookup.return_value["export_root"] = args[0] / "other"
    elif problem == "no_states":
        del contract["provider_states"]
    elif problem == "short":
        contract["provider_states"].pop()
    elif problem == "no_counts":
        del contract["coverage"]["providers_partial"]
    elif problem == "empty":
        contract["provider_states"].clear()
        for key in contract["coverage"]:
            if key.startswith("providers_"):
                contract["coverage"][key] = 0
    else:
        contract["coverage"]["providers_registered"] = True
    with pytest.raises(ValueError, match="canary selection|audited provider register"):
        build_canary_payload(*args)
    builder.assert_not_called()


@pytest.mark.parametrize("field", [
    "providers_registered", "providers_attempted", "providers_complete",
    "providers_partial", "providers_failed", "providers_prd_unavailable",
])
def test_register_totals_must_match_the_observed_states(selection, contract, builder, field):
    _, _, args = selection
    contract["coverage"][field] = contract["coverage"].get(field, 0) + 1
    with pytest.raises(ValueError, match=field):
        build_canary_payload(*args)
    builder.assert_not_called()


@pytest.mark.parametrize("fault", ["duplicate", "unknown", "not_attempted", "unavailable"])
def test_register_row_must_be_unique_and_reconcile_with_availability(selection, contract, builder, fault):
    _, _, args = selection
    rows = contract["provider_states"]
    if fault == "duplicate":
        rows[0]["provider_uid"] = rows[1]["provider_uid"]
    elif fault == "unavailable":
        rows[0]["prd_availability"] = "UNAVAILABLE"
    else:
        rows[0]["state"] = fault
    with pytest.raises(ValueError, match="invalid audited provider register entry"):
        build_canary_payload(*args)
    builder.assert_not_called()
