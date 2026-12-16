"""Cross-repository contract for the exact archive and sparse v2 series."""
import json
from pathlib import Path

from app_payload_bank_rates import OBSERVATION_FIELDS, tier_signature
from app_payload_v2 import _moves


def test_tier_identity_v1():
    spec = json.loads((Path(__file__).parents[1] / "contracts/rate-tier-identity-v1.json").read_text())
    assert spec["version"] == 1
    assert sorted(spec["observationFields"]) == sorted(OBSERVATION_FIELDS)
    descriptor = dict(product_key="p", lvr_tier="60-70", currency="GBP", interest_payment="P6M",
                      balance_min=10, balance_max=20, term_months=12, future_dimension="x")
    assert tier_signature({**descriptor, **dict.fromkeys(OBSERVATION_FIELDS, 1)}) == tier_signature(descriptor)
    for key in descriptor:
        assert tier_signature({**descriptor, key: None}) != tier_signature(descriptor)


def test_daily_moves_do_not_bridge_missing_publications_or_products():
    days = ["2026-06-25", "2026-06-27", "2026-06-28", "2026-10-06", "2026-10-11",
            "2026-10-12", "2026-10-13", "2026-10-14"]
    events = _moves([.03, .04, .05, .06, .07, None, .08, .09], days)
    assert [m["date"] for m in events] == ["2026-06-28", "2026-10-14"]
    assert _moves([.04, .05], ["2024-02-29", "2024-03-01"])[0]["bps"] == 100
    assert not _moves([.04, .05], ["2024-02-28", "2024-03-01"])
