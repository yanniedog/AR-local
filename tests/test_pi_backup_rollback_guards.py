"""Rollback guards: records stay on the verified mount, targets stay on main."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_pi_backup_foundation import _git_repo, make_policy

import ar_local_checkout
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


def test_trusted_rollback_checkout_refuses_a_commit_outside_main(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _git_repo(repo)
    subprocess.run(("git", "switch", "-qc", "side"), cwd=repo, check=True)
    (repo / "tracked.txt").write_text("unreviewed\n", encoding="utf-8")
    subprocess.run(("git", "commit", "-qam", "unreviewed"), cwd=repo, check=True)
    side = subprocess.run(
        ("git", "rev-parse", "HEAD"), cwd=repo, text=True, capture_output=True, check=True
    ).stdout.strip()
    subprocess.run(("git", "switch", "-q", "main"), cwd=repo, check=True)
    data = tmp_path / "data"
    (data / "state").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="not part of the production main history"):
        ar_local_checkout.rollback_candidate(repo, data, side)
