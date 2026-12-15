"""Check the handoff from a verified observation to the private payload build."""
from unittest.mock import Mock

import pytest

import app_payload_build
import cdr_observation_selection
from pi_cdr_quality_activate import build_canary_payload


@pytest.fixture
def selection(tmp_path, monkeypatch):
    day = "2026-12-16"
    key = f"runs/{day}/_exports"
    row = dict(run_date=day, key=key, generation_id="obs-" + day + "-" + "a" * 16,
               contract_digest="b" * 64, observation_state="partial")
    contract = dict(
        observation_date=day, source_path=key, generation_id=row["generation_id"],
        contract_digest=row["contract_digest"], observation_state="partial",
        coverage=dict(providers_registered=3, providers_attempted=2, providers_complete=1,
                      providers_partial=0, providers_failed=1, providers_prd_unavailable=1),
        provider_states=[
            dict(provider_uid="1", state="complete", endpoint="private"),
            dict(provider_uid="2", state="failed", failure_records=1),
            dict(provider_uid="3", state="not_attempted", prd_availability="UNAVAILABLE"),
        ],
    )
    exports = tmp_path / key
    lookup = Mock(return_value=dict(export_root=exports, contract=contract))
    monkeypatch.setattr(cdr_observation_selection, "selected_observation", lookup)
    builder = Mock()
    monkeypatch.setattr(app_payload_build, "build_payload", builder)
    return row, contract, lookup, builder, (tmp_path, exports, tmp_path / "payload", row)


def test_private_build_uses_the_selected_register_including_unpriced_holders(selection):
    row, contract, lookup, builder, args = selection
    assert build_canary_payload(*args) is builder.return_value
    lookup.assert_called_once_with(args[0] / "state", row["run_date"])
    assert builder.call_args.args == args[1:3]
    identity = builder.call_args.kwargs["source_observation"]
    assert identity == {k: contract[k] for k in (
        "observation_date", "source_path", "generation_id", "observation_state", "contract_digest")}
    coverage = builder.call_args.kwargs["contract_coverage"]
    assert coverage["provider_observations"] == [
        {"provider_uid": "1", "state": "complete"},
        {"provider_uid": "2", "state": "failed", "failure_records": 1},
        {"provider_uid": "3", "state": "not_attempted", "prd_availability": "UNAVAILABLE"},
    ]
    # Confirm that the actual producer replaces an incomplete row-based count.
    counts = {"providers_registered": 1, "providers_failed": 0}
    app_payload_build._apply_contract_provider_counts({"counts": counts}, coverage)
    assert counts["provider_counts_source"] == "export_contract_v2"
    assert counts["providers_registered"] == 3
    assert counts["providers_attempted"] == 2
    assert counts["providers_failed"] == 1


@pytest.mark.parametrize("field", [
    "generation_id", "contract_digest", "observation_state", "key", "run_date",
])
def test_source_must_still_match_the_audit(selection, field):
    row, _, _, builder, args = selection
    row[field] = "changed"
    with pytest.raises(ValueError, match="differs from audited observation"):
        build_canary_payload(*args)
    builder.assert_not_called()


@pytest.mark.parametrize("problem", ["absent", "moved", "no_states", "short", "no_counts", "invalid"])
def test_no_fallback_to_unaudited_rows(selection, problem):
    _, contract, lookup, builder, args = selection
    if problem == "absent":
        lookup.return_value = None
    elif problem == "moved":
        lookup.return_value["export_root"] = args[0] / "other"
    elif problem == "no_states":
        del contract["provider_states"]
    elif problem == "short":
        contract["provider_states"].pop()
    elif problem == "no_counts":
        del contract["coverage"]["providers_partial"]
    else:
        contract["coverage"]["providers_registered"] = True
    with pytest.raises(ValueError, match="canary selection|audited provider register"):
        build_canary_payload(*args)
    builder.assert_not_called()


@pytest.mark.parametrize("field", [
    "providers_registered", "providers_attempted", "providers_complete",
    "providers_partial", "providers_failed", "providers_prd_unavailable",
])
def test_register_totals_must_match_the_observed_states(selection, field):
    _, contract, _, builder, args = selection
    contract["coverage"][field] += 1
    with pytest.raises(ValueError, match=field):
        build_canary_payload(*args)
    builder.assert_not_called()


@pytest.mark.parametrize("change", [
    {"provider_uid": "2"}, {"state": "unrecognised"}, {"state": "not_attempted"},
    {"prd_availability": "UNAVAILABLE"},
])
def test_register_row_must_be_unique_and_reconcile_with_availability(selection, change):
    _, contract, _, builder, args = selection
    contract["provider_states"][0].update(change)
    with pytest.raises(ValueError, match="invalid audited provider register entry"):
        build_canary_payload(*args)
    builder.assert_not_called()


def test_empty_and_partial_providers_count_as_attempts_only(selection):
    _, contract, _, builder, args = selection
    contract["provider_states"] = [
        {"provider_uid": "1", "state": "empty"},
        {"provider_uid": "2", "state": "partial"},
    ]
    contract["coverage"].update(providers_registered=2, providers_attempted=2,
                                providers_complete=0, providers_partial=1, providers_failed=0)
    del contract["coverage"]["providers_prd_unavailable"]
    assert build_canary_payload(*args) is builder.return_value
