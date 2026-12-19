"""Cross-repository contract for the exact archive and mobile reader."""
import json
from pathlib import Path

from app_payload_bank_rates import OBSERVATION_FIELDS, tier_signature


def test_tier_identity_v1():
    spec = json.loads((Path(__file__).parents[1] / "contracts/rate-tier-identity-v1.json").read_text())
    from app_payload_tier_identity import TIER_RATE_FIELDS
    assert set(spec["descriptorFields"]) <= set(TIER_RATE_FIELDS)
    assert spec["version"] == 1
    assert sorted(spec["observationFields"]) == sorted(set(OBSERVATION_FIELDS) - {"source_rate_index"})
    assert "source_rate_index" in OBSERVATION_FIELDS
    descriptor = dict(product_key="p", lvr_tier="60-70", currency="GBP", interest_payment="P6M",
                      balance_min=10, balance_max=20, term_months=12, future_dimension="x")
    metadata = {"rate": .04, "rate_index": 1, "source_rate_index": 1, "broadly_available": True, "last_updated": "2026-12-16"}
    assert tier_signature({**descriptor, **metadata}) == tier_signature(descriptor)
    for key in descriptor:
        assert tier_signature({**descriptor, key: None}) != tier_signature(descriptor)


def test_only_derivable_eligibility_can_be_removed():
    from app_payload_bank_catalogue import historical_descriptor

    row = dict(product_key="p", lvr_tier="lvr_60-70%", rate_type="VARIABLE",
               balance_min="10", balance_max="20")
    bands = dict(minimum="10", maximum="20", minimumKind="inclusive", maximumKind="inclusive")
    enriched = dict(row, rate_structure="variable", lvr_min=60, lvr_max=70,
                    lvr_min_inclusive=False, lvr_max_inclusive=True, balance_scope_evidence={"cdr": bands})
    assert historical_descriptor(enriched) == row
    assert tier_signature(enriched) == tier_signature(row)
    for conflict in ({"lvr_min_inclusive": True}, {"lvr_max": 80}, {"rate_structure": "fixed"},
                     {"balance_scope_evidence": {"cdr": dict(bands, maximumKind="exclusive")}}):
        assert tier_signature({**enriched, **conflict}) != tier_signature(row)
        assert historical_descriptor({**enriched, **conflict}) != row


def test_sparse_day_breaks_exact_move_even_with_constant_tail():
    from app_payload_bank_rates import attach_history

    dates = ["2026-10-05", "2026-10-06", "2026-10-11", "2026-10-12"]
    row = dict(product_key="p", rate_index=1, rate="0.05")
    core = {"run_date": dates[-1], "sections": {s: {"rates": [row] if s == "TD" else []}
                                                 for s in ("Mortgage", "Savings", "TD")}}
    for rates in (["0.04", "0.05", "0.05", "0.05"], ["0.04", "0.04", "0.05", "0.05"]):
        attach_history(core, [(day, {"TD": [dict(row, rate=r)]}) for day, r in zip(dates, rates)], dates)
        assert core["exact_rate_moves"]["TD"] == {}


def _published_row(section):
    from tests.test_app_payload_bank_catalogue import FIXTURE
    return json.loads(FIXTURE.read_bytes())["observations"][-1]["sections"][section][0]


def _core(section, rows):
    return {"run_date": "2026-09-26", "sections": {s: {"rates": rows if s == section else []}
                                                  for s in ("Mortgage", "Savings", "TD")}}


def test_explicit_eligibility_survives_export_projection_and_enrichment(tmp_path):
    from app_payload_bank_rates import embed_bank_rate_history
    from app_payload_tier_identity import project_core_rate
    from app_payload_detail_standardize import enrich_standardized_core_rows

    # Deliberate conflicts with the projected ribbon and display LVR label.
    row = dict(_published_row("Mortgage"), dataset="Mortgage", rate_family="lending",
               currency="AUD", rate_structure="fixed", lvr_min=65, lvr_min_inclusive=True)
    selected = project_core_rate(row, "Mortgage")
    enrich_standardized_core_rows([selected], {}, "Mortgage")
    assert selected["rate_structure"] == "fixed" and "lvr_max" not in selected
    for day, observation in [("2026-09-25", dict(row, currency="USD", rate="0.063")), ("2026-09-26", row)]:
        folder = tmp_path / "dashboard-cache" / day
        folder.mkdir(parents=True)
        (folder / "banks.json").write_text(json.dumps({"rates": [observation]}))
    current = _core("Mortgage", [selected])
    embed_bank_rate_history(current, tmp_path)
    tiers = current["bank_rate_history_catalogue"]["sections"]["Mortgage"]
    assert len(tiers) == 2
    assert all(t["row"]["rate_structure"] == "fixed" and t["row"]["lvr_min"] == 65 for t in tiers)
    assert {t["row"]["currency"] for t in tiers} == {"USD", "AUD"}
    assert current["bank_rate_history"]["sections"]["Mortgage"] == [[[1, 1, [6.29]]]]
    assert current["exact_rate_moves"]["Mortgage"] == {}


def _calendar_rows():
    """Unmodified core rows from three pinned releases, with a single unrelated Savings observation."""
    return json.loads((Path(__file__).parent / "fixtures/td-calendar-20261210.json").read_bytes())


def _expected_event():
    return {"date": "2026-12-10", "section": "TD", "provider": "Beyond Bank Australia",
            "dir": "hike", "moved": 1, "total": 1, "avg_bps": 15.0}


def test_daily_events_require_adjacent_observations_in_the_same_section(tmp_path):
    from tests.test_app_payload import _history_assets_from, _write_history_day

    first, middle, last = _calendar_rows()
    for name, middle_section, expected in (("missing", None, []), ("other", "Savings", []),
                                            ("observed", "TD", [_expected_event()])):
        runs = tmp_path / name / "runs"
        for day, section in ((first, "TD"), (middle, middle_section), (last, "TD")):
            if section:
                # Public cores separate the dataset at section level. Reattach
                # the export columns without inventing prices or product labels.
                row = dict(day[section], dataset=section, rate_family="deposit")
                exports = _write_history_day(runs, day["date"], [row])
        _, history = _history_assets_from(exports, last["date"])
        observed = [first, middle, last] if middle_section else [first, last]
        assert history["run_dates"] == [day["date"] for day in observed]
        assert history["events"] == expected


def test_duplicate_offers_and_reused_positions_break_exact_history():
    from app_payload_bank_rates import attach_history

    import pytest
    days = ["2026-12-09", "2026-12-10"]
    _, before, after = _calendar_rows()
    old, row = before["TD"], after["TD"]

    def moves(current, prior):
        core = _core("TD", current)
        attach_history(core, [(days[0], {"TD": prior}), (days[1], {"TD": [row]})], days)
        return core["exact_rate_moves"]["TD"]

    assert moves([row], [old]) == {
        row["product_key"]: {1: [days[0], 0.0565, days[1], pytest.approx(0.058, abs=1e-15)]}
    }
    assert not moves([row, dict(row, rate_index=2)], [old])
    assert not moves([row, dict(row, term="P6M")], [old])
    assert not moves([row], [old, dict(old, currency="USD")])
    assert not moves([row], [old, dict(old, rate_index=2)])


def test_provider_events_compare_only_unique_winning_tiers():
    from app_payload_mobile import _provider_events, _section_day
    from cdr_ribbon_normalize import normalized_rate_value

    _, before, after = _calendar_rows()
    row = after["TD"]
    provider = row["provider"]
    old = _section_day([before["TD"]], "TD", normalized_rate_value)
    previous = {provider: old[provider]["best_by_product"]}

    def events(rows):
        observed = _section_day(rows, "TD", normalized_rate_value)
        assert len(observed[provider]["values"]) == len(rows)
        return _provider_events(after["date"], "TD", previous, observed)

    assert events([dict(row, rate_index=2)]) == [_expected_event()]
    assert not events([dict(row, interest_payment="monthly")])
    assert not events([row, dict(row, interest_payment="monthly", rate_index=2)])
    assert not events([row, dict(row, rate=before["TD"]["rate"], rate_index=2)])
    assert not events([row, dict(row, rate=before["TD"]["rate"], interest_payment="monthly")])


def test_product_id_only_winner_cannot_reuse_an_occurrence():
    from app_payload_mobile import _section_day
    from cdr_ribbon_normalize import normalized_rate_value

    _, before, after = _calendar_rows()
    row = after["TD"]
    del row["product_key"]
    assert row["product_id"] and row["rate_index"]
    second = dict(row, interest_payment="monthly", rate=before["TD"]["rate"])
    provider = row["provider"]
    bucket = _section_day([row, second], "TD", normalized_rate_value)[provider]
    assert len(bucket["values"]) == 2 and not bucket["best_by_product"]
    second["rate_index"] = row["rate_index"] + 1
    expected = _section_day([row], "TD", normalized_rate_value)[provider]["best_by_product"]
    assert list(expected.values()) == [0.058]
    assert _section_day([row, second], "TD", normalized_rate_value)[provider]["best_by_product"] == expected
