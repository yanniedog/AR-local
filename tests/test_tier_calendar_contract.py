"""Calendar continuity for sparse v2 product series."""

from app_payload_v2 import _moves


def test_daily_moves_do_not_bridge_missing_publications_or_products():
    days = ["2026-06-25", "2026-06-27", "2026-06-28", "2026-10-06", "2026-10-11",
            "2026-10-12", "2026-10-13", "2026-10-14"]
    events = _moves([.03, .04, .05, .06, .07, None, .08, .09], days)
    assert events == [
        {"date": "2026-06-28", "from_rate": .04, "to_rate": .05, "bps": 100.0},
        {"date": "2026-10-14", "from_rate": .08, "to_rate": .09, "bps": 100.0},
    ]


def test_moves_require_calendar_adjacency_across_leap_day():
    assert _moves([.04, .05], ["2024-02-29", "2024-03-01"])[0]["bps"] == 100
    assert not _moves([.04, .05], ["2024-02-28", "2024-03-01"])
