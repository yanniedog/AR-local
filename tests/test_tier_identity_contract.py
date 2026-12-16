"""Cross-repository contract for the exact archive and mobile reader."""
import json
from pathlib import Path

from app_payload_bank_rates import OBSERVATION_FIELDS, tier_signature


def test_tier_identity_v1():
    spec = json.loads((Path(__file__).parents[1] / "contracts/rate-tier-identity-v1.json").read_text())
    assert spec["version"] == 1
    assert sorted(spec["observationFields"]) == sorted(OBSERVATION_FIELDS)
    descriptor = dict(product_key="p", lvr_tier="60-70", currency="GBP", interest_payment="P6M",
                      balance_min=10, balance_max=20, term_months=12, future_dimension="x")
    metadata = {"rate": .04, "rate_index": 1, "broadly_available": True, "last_updated": "2026-12-16"}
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
