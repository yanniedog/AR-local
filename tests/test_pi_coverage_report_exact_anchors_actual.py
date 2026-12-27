"""Exact horizon selection and real retained-source filesystem controls."""
from pathlib import Path
import hashlib
import shutil
import subprocess
import sys

from scripts import pi_coverage_report as report

FIXTURES = Path(__file__).parent / "fixtures"


def test_exact_december_27_audit_horizons():
    # Actual dated daily audit #1350, 27 December 2026 AEDT.
    assert report.exact_coverage_anchors("2026-12-27") == [
        ("today", "2026-12-27"), ("1d", "2026-12-26"),
        ("3d", "2026-12-24"), ("7d", "2026-12-20"),
        ("14d", "2026-12-13"), ("1m", "2026-11-27"),
        ("3m", "2026-09-27"), ("6m", "2026-06-27"),
        ("9m", "2026-03-27"), ("12m", "2025-12-27"),
    ]


def test_calendar_month_end_not_fixed_days():
    # Gregorian arithmetic only, not fabricated capture data.
    a = dict(report.exact_coverage_anchors("2026-03-31"))
    assert a["1m"] == "2026-02-28" and a["3m"] == "2025-12-31"
    a = dict(report.exact_coverage_anchors("2024-03-31"))
    assert a["1m"] == "2024-02-29"


def test_actual_retained_status_is_read_only_and_never_nearest(tmp_path, capsys):
    # Genuine, unmodified captured status and independently published field-only
    # population evidence. Stage each at its real observation date; neither is
    # relabelled nor represented as a new Pi capture.
    status = FIXTURES / "coverage-report-20261113.json"
    public = FIXTURES / "coverage-population-public-20261225.json"
    a = tmp_path / "runs" / "2026-11-13" / "_exports"
    b = tmp_path / "runs" / "2026-12-25" / "_exports"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    shutil.copyfile(status, a / "ingest-status.json")
    # This authentic field-only projection is not a full selected run receipt;
    # expected UNKNOWN, not invented ingest results or publication proof.
    shutil.copyfile(public, b / "provider-population-report.json")
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest()
              for p in tmp_path.rglob("*") if p.is_file()}
    assert report.main([str(tmp_path), "--anchor-date", "2026-12-13"]) == 2
    output = capsys.readouterr().out
    assert "ANCHOR 1m 2026-11-13 status=STATUS_READ" in output
    assert "DAY 2026-11-13 failure_rows=11" in output
    assert "ANCHOR today 2026-12-13 status=NOT_ASSESSED" in output
    assert "ANCHOR_SUMMARY requested=10 exact_directories=1 status_known=1" in output
    assert "ANCHOR_REPORT_SUMMARY date=2026-11-13" in output
    assert output.count("STATUS_SHAPE ") == output.count("FAILURE_AGGREGATES ") == 1
    assert "ANCHOR_REPORT_SUMMARY date=2026-12-13" not in output
    assert "DAY 2026-12-25" not in output

    assert report.main([str(tmp_path), "--anchor-date", "2026-12-27"]) == 2
    output = capsys.readouterr().out
    assert output.count("status=NOT_ASSESSED") == 10
    assert "DAY 2026-12-25" not in output
    assert "DAY 2026-11-13" not in output
    assert "ANCHOR_SUMMARY requested=10 exact_directories=0 status_known=0" in output
    assert "ANCHOR_REPORT_SUMMARY" not in output

    assert report.main([str(tmp_path), "--anchor-date", "2026-12-25"]) == 3
    output = capsys.readouterr().out
    assert "ANCHOR today 2026-12-25 status=UNKNOWN" in output
    assert "DAY 2026-12-25 failure_rows=UNKNOWN" in output
    assert "ANCHOR_SUMMARY requested=10 exact_directories=1 status_known=0" in output
    assert "PERMISSION_OR_READ_ERRORS 1 FileNotFoundError" in output
    assert "ANCHOR_REPORT_SUMMARY" not in output

    assert report.main([str(tmp_path), "14"]) == 3
    output = capsys.readouterr().out
    assert "DAY 2026-11-13 failure_rows=11" in output
    assert "DAY 2026-12-25 failure_rows=UNKNOWN" in output
    assert "ANCHOR" not in output
    assert before == {p: hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in tmp_path.rglob("*") if p.is_file()}


def test_invalid_anchor_does_not_scan(tmp_path, capsys):
    assert report.main([str(tmp_path), "--anchor-date", "2026-02-30"]) == 2
    assert "INVALID_ANCHOR_DATE" in capsys.readouterr().out
    assert report.main(["--anchor-date", "2026-02-30"]) == 2
    assert "INVALID_ANCHOR_DATE" in capsys.readouterr().out


def test_actual_retained_non_directory_exact_path_is_unknown(tmp_path, capsys):
    # A real retained file at its own dated path is a filesystem-type control,
    # not a run, fabricated capture, or simulated exception.
    source = FIXTURES / "coverage-report-20261113.json"
    runs = tmp_path / "runs"
    runs.mkdir()
    exact = runs / "2026-11-13"
    shutil.copyfile(source, exact)
    before = hashlib.sha256(exact.read_bytes()).hexdigest()
    assert report.main([str(tmp_path), "--anchor-date", "2026-12-13"]) == 2
    output = capsys.readouterr().out
    assert "ANCHOR 1m 2026-11-13 status=UNKNOWN" in output
    assert "DAY 2026-11-13" not in output
    assert output.count("status=NOT_ASSESSED") == 9
    assert "ANCHOR_REPORT_SUMMARY" not in output
    assert "ANCHOR_SUMMARY requested=10 exact_directories=0 status_known=0" in output
    assert hashlib.sha256(exact.read_bytes()).hexdigest() == before
