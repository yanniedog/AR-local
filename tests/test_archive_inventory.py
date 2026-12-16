from datetime import date
import os

import pytest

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


@pytest.mark.skipif(os.name == "nt", reason="requires unprivileged POSIX symlinks")
def test_links_are_never_counted(tmp_path):
    real = tmp_path / "2026-01-01" / "_exports"
    real.mkdir(parents=True)
    file = real / "local-cdr.sqlite"
    file.touch()
    os.link(file, tmp_path / "shared")
    (tmp_path / "2026-01-02").symlink_to(real.parent)
    assert inventory(tmp_path, date(2026, 12, 16), 100, 1)["inventory"] == []
