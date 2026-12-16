from datetime import date
import json
import os

import pytest

import pi_archive_inventory as archive
from pi_archive_inventory import inventory


def test_only_old_regular_outputs_are_review_candidates(tmp_path):
    for day in ("2026-09-16", "2026-09-17", "2026-12-16", "2025-02-29"):
        base = tmp_path / day / "_exports"
        cache = base / "dashboard-cache" / day
        cache.mkdir(parents=True)
        (base / "local-cdr.sqlite").write_bytes(b"abc")
        (cache / "banks.json").write_bytes(b"keep")
        (base / "other").write_bytes(b"unrelated")
    result = inventory(tmp_path, date(2026, 12, 16), 10, 2)
    assert [r["role"] for r in result["inventory"]] == ["database", "history_input"]
    assert result["candidate_logical_bytes"] == 3
    assert result["current_days"] == 5 and result["optimistic_days"] == 6
    assert result["approval_for_removal"] is False and result["authorized_removals"] == []
    assert (tmp_path / result["inventory"][0]["path"]).read_bytes() == b"abc"
    assert inventory(tmp_path, date(2026, 12, 16), 10, None)["current_days"] is None


def test_include_revision_recovery_sets_and_sidecars_without_crossing_hot_boundary(tmp_path):
    day = "2026-09-16"
    primary = tmp_path / day / "_exports"
    revision = primary.parent / "_revisions" / "20260916T031111_123456" / "_exports"
    hot = tmp_path / "2026-09-17" / "_revisions" / "20260917T031111_123456" / "_exports"
    for generation in (primary, revision, hot):
        generation.mkdir(parents=True)
        for suffix, data in (("", b"db"), ("-wal", b"wal"), ("-shm", b"shm"), ("-journal", b"journal")):
            (generation / ("local-cdr.sqlite" + suffix)).write_bytes(data)
    result = inventory(tmp_path, date(2026, 12, 16), 10, 2)
    assert {r["path"] for r in result["inventory"]} == {
        p.relative_to(tmp_path).as_posix() for base in (primary, revision) for p in base.iterdir()
    }
    assert result["candidate_logical_bytes"] == 30
    assert result["optimistic_days"] == 20
    assert result["authorized_removals"] == []


def test_inventory_supports_missing_and_configured_state(tmp_path, capsys):
    (tmp_path / "runs").mkdir()
    args = ["--data-root", str(tmp_path)]
    archive.main(args)
    missing = json.loads(capsys.readouterr().out)
    assert missing["sampled_at"] is None and missing["current_days"] is None
    assert missing["optimistic_days"] is None and missing["p90_growth_bytes_per_day"] is None
    state = tmp_path / "monitor.json"
    state.write_text(json.dumps({"growth_bytes_per_day_p90": 11, "checked_at": "2026-12-16T00:00:00Z"}))
    archive.main([*args, "--state", str(state)])
    report = json.loads(capsys.readouterr().out)
    assert report["p90_growth_bytes_per_day"] == 11
    assert report["sampled_at"] == "2026-12-16T00:00:00Z"
    assert report["current_days"] == report["free_bytes"] // 11


def test_entry_budget_fails_instead_of_reporting_partial_inventory(tmp_path, monkeypatch):
    revision = tmp_path / "2026-01-01" / "_revisions" / "stamp"
    revision.mkdir(parents=True)
    monkeypatch.setattr(archive, "MAX_ENTRIES", 1)
    with pytest.raises(ValueError, match="limit"):
        inventory(tmp_path, date(2026, 12, 16), 1, None)


@pytest.mark.skipif(os.name == "nt", reason="requires unprivileged POSIX symlinks")
def test_links_are_never_counted(tmp_path):
    real = tmp_path / "2026-01-01" / "_exports"
    real.mkdir(parents=True)
    file = real / "local-cdr.sqlite"
    file.touch()
    os.link(file, tmp_path / "shared")
    (tmp_path / "2026-01-02").symlink_to(real.parent)
    external = tmp_path / "outside" / "_exports"
    external.mkdir(parents=True)
    (external / "local-cdr.sqlite").write_bytes(b"outside")
    (real / "local-cdr.sqlite-wal").symlink_to(external / "local-cdr.sqlite")
    revisions = real.parent / "_revisions"
    revisions.mkdir()
    (revisions / "stamp").symlink_to(external.parent)
    (tmp_path / "2026-01-03").mkdir()
    (tmp_path / "2026-01-03" / "_revisions").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="directory"):
        inventory(tmp_path / "2026-01-02", date(2026, 12, 16), 100, 1)
    assert inventory(tmp_path, date(2026, 12, 16), 100, 1)["inventory"] == []
