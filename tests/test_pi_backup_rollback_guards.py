"""Rollback records stay on the verified backup mount."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_pi_backup_foundation import _git_repo, make_policy

import ar_local_rollback_record as rollback_record


def test_rollback_record_fails_when_the_mount_detaches_during_the_write(monkeypatch, tmp_path: Path) -> None:
    policy = make_policy(tmp_path)
    calls = {"count": 0}

    def flaky_preflight(*_args, **_kwargs):
        calls["count"] += 1
        # The last check runs after the record bytes are written.
        return {"ok": calls["count"] < 6, "findings": [], "mount": {}}

    monkeypatch.setattr(rollback_record, "mount_preflight", flaky_preflight)
    repo = tmp_path / "repo"
    data = tmp_path / "data"
    _git_repo(repo)
    data.mkdir()
    protected = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    with pytest.raises(ValueError, match="backup mount changed during rollback record write"):
        rollback_record.record_rollback_acceptance(
            policy, repo, repo, data, protected, "b" * 40, "pytest",
            ["deploy candidate", "rollback checkout"],
            services_verified=True, dashboard_verified=True,
        )
    assert calls["count"] == 6


def _on_other_device(result: os.stat_result) -> os.stat_result:
    values = list(result[:10])
    values[2] = result.st_dev + 1
    return os.stat_result(values)


def _protected(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _record(policy, repo: Path, data: Path):
    return rollback_record.record_rollback_acceptance(
        policy, repo, repo, data, _protected(repo), "b" * 40, "pytest",
        ["deploy candidate", "rollback checkout"],
        services_verified=True, dashboard_verified=True,
    )


def test_rollback_record_removes_bytes_that_land_off_the_backup_device(monkeypatch, tmp_path: Path) -> None:
    policy = make_policy(tmp_path)
    monkeypatch.setattr(
        rollback_record, "mount_preflight", lambda *_a, **_k: {"ok": True, "findings": [], "mount": {}}
    )
    repo = tmp_path / "repo"
    data = tmp_path / "data"
    _git_repo(repo)
    data.mkdir()
    real_create = rollback_record.atomic_create_json

    def create_then_detach(path: Path, payload):
        real_create(path, payload)
        if path.name.endswith(".record.json"):
            real_stat = Path.stat

            def stat(self, *args, **kwargs):
                result = real_stat(self, *args, **kwargs)
                if self == path:
                    return _on_other_device(result)
                return result

            monkeypatch.setattr(Path, "stat", stat)

    monkeypatch.setattr(rollback_record, "atomic_create_json", create_then_detach)
    with pytest.raises(ValueError, match="during rollback record write"):
        _record(policy, repo, data)
    monkeypatch.undo()
    assert not list((policy.backup_dir / "rollback-records").glob("*.record.json"))


def test_rollback_record_rejects_a_filesystem_nested_over_its_directory(monkeypatch, tmp_path: Path) -> None:
    policy = make_policy(tmp_path)
    monkeypatch.setattr(
        rollback_record, "mount_preflight", lambda *_a, **_k: {"ok": True, "findings": [], "mount": {}}
    )
    repo = tmp_path / "repo"
    data = tmp_path / "data"
    _git_repo(repo)
    data.mkdir()
    nested = (policy.backup_dir / "rollback-records").resolve()
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        if self == nested:
            return _on_other_device(result)
        return result

    (policy.backup_dir / "rollback-records").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Path, "stat", stat)
    with pytest.raises(ValueError, match="not on the verified backup mount"):
        _record(policy, repo, data)
