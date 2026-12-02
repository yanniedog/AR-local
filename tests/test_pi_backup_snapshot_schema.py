"""A snapshot whose manifest breaks its schema is never published."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pi_backup_foundation as backup  # noqa: E402
from test_pi_backup_foundation import _git_repo, isolated_snapshot_host, make_policy  # noqa: E402,F401


def test_snapshot_with_an_empty_operator_is_not_published(
    monkeypatch, tmp_path: Path, isolated_snapshot_host: Path,  # noqa: F811
) -> None:
    policy = make_policy(tmp_path)
    repo, site, data = tmp_path / "repo", tmp_path / "site", tmp_path / "data"
    _git_repo(repo)
    _git_repo(site)
    (data / "runs/2026-08-24/_exports").mkdir(parents=True)
    (data / "runs/2026-08-24/_exports/evidence.json").write_text("{}\n", encoding="utf-8")
    (data / "state").mkdir()
    macro = repo / "state/local-macro.sqlite"
    macro.parent.mkdir()
    with sqlite3.connect(macro) as connection:
        connection.execute("CREATE TABLE series_observations(id INTEGER)")
        connection.execute("CREATE TABLE ingest_runs(id INTEGER)")
    monkeypatch.setattr(backup, "mount_preflight", lambda *_a, **_k: {"ok": True, "findings": [], "mount": {}})
    monkeypatch.setattr(backup, "verify_plan_document", lambda *_args: {"ok": True, "findings": []})
    with pytest.raises(ValueError, match="violates its schema"):
        backup.create_snapshot(policy, repo, site, data, macro, "", config_path=isolated_snapshot_host)
    snapshots_dir = policy.backup_dir / "snapshots"
    published = list(snapshots_dir.glob("*")) if snapshots_dir.exists() else []
    assert published == []
    assert not list(policy.backup_dir.glob(".partial-*"))
