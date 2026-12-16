"""Calendar continuity for sparse v2 product series."""

import app_payload_v2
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
    assert _moves([.04, .05], ["2024-02-28", "2024-03-01"]) == []


def test_only_canonical_calendar_dates_consume_history_slots(tmp_path, monkeypatch):
    monkeypatch.setattr(app_payload_v2, "MAX_HISTORY_DATES", 2)
    days = ["2024-02-29", "2026-03-01"]
    for name in days + ["2024-02-29-copy", "2025-02-29", "20250301", "2025-W02-1"]:
        folder = tmp_path / "dashboard-cache" / name
        folder.mkdir(parents=True)
        (folder / "banks.json").write_text('{"rates":[]}' if name in days else "invalid")
    history = app_payload_v2.build_product_history(tmp_path, run_date=days[-1])
    assert history["run_dates"] == days
    assert history["coverage"]["date_count"] == 2
    assert history["coverage"]["move_count"] == 0
