"""Genuine 25 December published population evidence; no new provider requests."""
import json
from pathlib import Path
from scripts import pi_coverage_report as report


def actual_population():
    fixture = json.loads((Path(__file__).parent / "fixtures" / "coverage-population-public-20261225.json").read_text(encoding="utf-8"))
    assert fixture["sourceCoreSha256"] == "8557c3076e476d72f92e18d968425ddc3111c3f58723cae8f2a312fcf1407956"
    assert fixture["run_date"] == "2026-12-25"
    return fixture["findings"]


def test_retained_actual_all_fifteen_visible_not_old_twelve():
    actual = actual_population()
    assert len(actual) == 15
    # Reproduce the old silent truncation on genuine captured data.
    legacy = [report.safe(f.get("provider"), 64) for f in actual[:12]]
    assert len(legacy) == 12
    legacy_sample, result = report.population_display(actual)
    assert legacy_sample == legacy and result["legacy_sample_count"] == 12
    assert result["legacy_sample_omitted_shown_findings"] == 3
    assert result["reported_findings"] == result["shown_findings"] == 15
    assert result["omitted_findings"] == result["malformed_sampled_findings"] == result["unknown_dispositions"] == 0
    assert result["capped"] is False and result["enumeration_complete"] is True
    assert result["label_withheld_findings"] == 0
    assert all(report.public_population_label(row["provider"]) == row["provider"] for row in actual)
    assert result["findings"] == actual
    assert [row["provider"] for row in result["findings"] if row["provider"] not in legacy] == [
        "ORANGE CREDIT UNION LTD", "LJ Hooker Home Loans_prd_pm_productdata_au",
        "Royal Automobile Club of Queensland (RACQ)",
    ]


def test_retained_actual_disposition_and_last_nonempty_not_withdrawal():
    result = report.project_population_findings(actual_population())
    assert all(row["disposition"] == "UNVERIFIED_SOURCE_ABSENCE" and row["population_known"] is False for row in result["findings"])
    by_provider = {row["provider"]: row for row in result["findings"]}
    assert by_provider["Royal Automobile Club of Queensland (RACQ)"]["last_nonempty"] == {"observation_date": "2026-11-23", "products": 27, "rates": 81}
    assert by_provider["Central West CUL"]["last_nonempty"] == {"observation_date": "2026-12-19", "products": 31, "rates": 100}
    assert all(set(row) == {"provider", "disposition", "population_known", "last_nonempty"} for row in result["findings"])
