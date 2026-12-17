"""Exercise the standalone restricted reporter against the production finalizer."""
import json
import sys

import pytest

from cdr_finalization import finalize_observation
from cdr_population_sanity import compare_population_counts
from scripts import pi_coverage_report as report
from tests.test_irreplaceable_finalization import make_export

DAY = "2026-11-13"


def finalize(data, day, failures, revision=None, parent=None):
    state = data / "state"
    root = data / "runs" / day
    if revision:
        root = root / "_revisions" / revision
    exports = root / "_exports"
    make_export(exports, observation_date=day, failures=failures)
    population = {"status": "UNKNOWN" if failures else "PASS", "findings": []}
    (exports / "provider-population-report.json").write_text(
        json.dumps({"run_date": day, "provider_population": population}))
    marker = f"{day}.revision.{revision}.json" if revision else f"{day}.done.json"
    result = finalize_observation(exports, state, state / marker, observation_date=day,
                                  result={"run_date": day}, parent_generation_id=parent)
    return result["generation_id"]


@pytest.fixture
def revision(tmp_path):
    initial = finalize(tmp_path, DAY, 2)
    selected = finalize(tmp_path, DAY, 0, "corrected", initial)
    finalize(tmp_path, DAY, 3, "newer-rejected", selected)
    pointer = json.loads((tmp_path / "state/observation-pointers-v2/latest-observation.json").read_bytes())
    assert pointer["generation_id"] == selected
    return tmp_path / pointer["export_path"]


def test_selection_uses_finalized_revision_even_after_global_pointer_advances(tmp_path, revision, capsys):
    for day in (DAY, "2026-11-14"):
        if day != DAY:
            finalize(tmp_path, day, 0)
        assert report.main([str(tmp_path), "2"]) == 0
        line = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("DAY " + DAY))
        assert "failure_rows=0 " in line and 'population=[["PASS", []]]' in line
        assert "source=selected-ingest-status" in line


@pytest.mark.parametrize("fault", ["status", "pointer", "event", "receipt", "contract", "marker"])
def test_broken_selection_never_uses_an_older_primary(tmp_path, revision, fault, capsys):
    state = tmp_path / "state"
    pointer_path = state / "observation-pointers-v2/latest-observation.json"
    pointer = json.loads(pointer_path.read_bytes())
    name = pointer["generation_id"] + ".json"
    if fault == "status":
        (revision / "ingest-status.json").write_bytes((tmp_path / "runs" / DAY / "_exports/ingest-status.json").read_bytes())
    elif fault == "pointer":
        pointer["export_path"] = f"runs/{DAY}/_revisions/../_exports"
        pointer_path.write_text(json.dumps(pointer))
    elif fault == "receipt":
        next((state / "observation-selections-v1" / DAY).glob("*.json")).unlink()
    elif fault == "marker":
        (state / pointer["marker_path"]).write_text("{}")
    else:
        path = state / ("ledger-v2/events" if fault == "event" else "export-contracts-v2") / DAY / name
        value = json.loads(path.read_bytes())
        value["unexpected"] = True
        path.write_text(json.dumps(value))
    assert report.main([str(tmp_path)]) == 2
    assert "failure_rows=UNKNOWN" in capsys.readouterr().out


def test_unbound_population_cannot_replace_selected_population(tmp_path, revision):
    (revision / "provider-population-report.json").write_bytes(
        (tmp_path / "runs" / DAY / "_exports/provider-population-report.json").read_bytes())
    result, _ = report.day_report(tmp_path / "runs" / DAY)
    assert result["total"] == 0 and result["population"] == "NOT_CHECKED"


def test_only_calendar_dates_and_real_directories_consume_report_slots(tmp_path, capsys):
    finalize(tmp_path, DAY, 0)
    runs = tmp_path / "runs"
    (runs / "2026-11-14").touch()
    (runs / "2026-11-31").mkdir()
    if sys.platform == "linux":
        (runs / "2026-11-15").symlink_to(runs / DAY, target_is_directory=True)
    assert report.main([str(tmp_path), "1"]) == 0
    assert f"DAY {DAY} " in capsys.readouterr().out


def test_live_journal_is_an_incomplete_sample(tmp_path, capsys):
    banks = tmp_path / "runs" / DAY / "banks"
    banks.mkdir(parents=True)
    (banks / "failures.jsonl").write_text('{"bank":"MoveBank"}\n')
    assert report.main([str(tmp_path)]) == 2
    output = capsys.readouterr().out
    assert "failure_rows=UNKNOWN reported_total=1" in output
    assert "request_sample=1 sample_complete=False" in output and "failures=UNKNOWN" in output


def test_population_checks_every_finding_before_sampling():
    observed = {f"provider-{number}": 1 for number in range(13)}
    block = compare_population_counts(({}, {}), (observed, observed))
    value = {"run_date": DAY, "provider_population": block}
    status, names = report.population_summary(value, DAY)[0]
    assert status == "WARN" and len(names) == 12
    block["status"] = "PASS"
    assert report.population_summary(value, DAY) == "NOT_CHECKED"
    block["status"] = "WARN"
    block["findings"][-1]["population_known"] = True
    assert report.population_summary(value, DAY) == "NOT_CHECKED"


@pytest.mark.parametrize("status,findings", [
    ("unknown", []), ("PASS", [None]), ("WARN", []), ("WARN", [{}]),
    ("WARN", [{"provider": "MoveBank"}]), ("UNKNOWN", [None]), ("INVALID", []), ([], []),
])
def test_invalid_population_is_not_checked(status, findings):
    block = {"status": status, "findings": findings}
    assert report.population_summary({"run_date": DAY, "provider_population": block}, DAY) == "NOT_CHECKED"
