"""Deploy-watchdog cloud incident controller — no network."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import pi_deploy_cloud_incident as deploy_inc
from pi_github_alerts import DeliveryError


class GitHubStub:
    def __init__(self):
        self.issues = []
        self.posts = []
        self.patches = []

    def request(self, method, suffix, value=None):
        if method == "GET" and suffix.startswith("issues?"):
            rows = list(self.issues)
            if f"labels={deploy_inc.LABEL}" in suffix:
                rows = [
                    row for row in rows
                    if any(
                        (item.get("name") if isinstance(item, dict) else item) == deploy_inc.LABEL
                        for item in (row.get("labels") or [])
                    )
                ]
            return rows
        if method == "GET" and suffix.startswith("labels/"):
            raise DeliveryError("GITHUB_HTTP_404")
        if method == "POST" and suffix == "labels":
            return {"name": value["name"]}
        if method == "POST" and suffix == "issues":
            number = 900 + len(self.posts)
            row = {"number": number, "state": "open", "title": value["title"],
                   "body": value["body"], "assignees": [{"login": "yanniedog"}],
                   "labels": [{"name": name} for name in value.get("labels", [])]}
            self.posts.append(value)
            self.issues.append(row)
            return row
        if method == "PATCH" and suffix.startswith("issues/"):
            self.patches.append((suffix, value))
            number = int(suffix.split("/")[1])
            for row in self.issues:
                if row["number"] == number:
                    row.update(value)
                    return row
            raise DeliveryError("GITHUB_HTTP_404")
        raise DeliveryError("GITHUB_WORKER_FAILED")


def test_classify_ssh_vs_verify_vs_ok():
    assert deploy_inc.classify(0)["active"] is False
    assert deploy_inc.classify(0, "unknown") == deploy_inc.classify(0, "incomplete")
    assert deploy_inc.classify(3)["title"] == deploy_inc.TITLE_SSH
    assert deploy_inc.classify(1)["title"] == deploy_inc.TITLE_VERIFY


def test_reconcile_creates_and_closes(tmp_path, monkeypatch):
    stub = GitHubStub()
    monkeypatch.setattr(deploy_inc, "GitHub", lambda *_: stub)
    monkeypatch.setenv("GH_TOKEN", "unit-token")
    out = tmp_path / "deploy-watchdog.json"
    assert deploy_inc.main(["--exit-code", "3", "--output", str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["delivery"]["status"] == "CREATED"
    assert report["class"] == "EXIT_SSH"
    assert deploy_inc.MARKER in stub.issues[0]["body"]

    assert deploy_inc.main(["--exit-code", "0", "--output", str(out)]) == 0
    closed = json.loads(out.read_text())
    assert closed["delivery"]["status"] == "UPDATED"
    assert stub.issues[0]["state"] == "closed"


def test_github_failure_is_swallowed(tmp_path, monkeypatch):
    class Boom:
        def __init__(self, *args, **kwargs):
            raise DeliveryError("GITHUB_TOKEN_MISSING_OR_INVALID")

    monkeypatch.setattr(deploy_inc, "GitHub", Boom)
    out = tmp_path / "deploy-watchdog.json"
    assert deploy_inc.main(["--exit-code", "1", "--output", str(out)]) == 0
    assert json.loads(out.read_text())["delivery"]["status"] == "FAILED"


def test_find_incident_requires_label_and_title_prefix():
    stub = GitHubStub()
    stub.issues.append({
        "number": 1,
        "state": "open",
        "title": "forged",
        "body": deploy_inc.MARKER + "\nspoof",
        "labels": [],
    })
    stub.issues.append({
        "number": 2,
        "state": "open",
        "title": deploy_inc.TITLE_VERIFY,
        "body": deploy_inc.MARKER + "\n" + deploy_inc.fence_line(1, 1, 100),
        "labels": [{"name": deploy_inc.LABEL}],
    })
    found = deploy_inc.find_incident(stub)
    assert found["number"] == 2


def test_stale_run_fence_is_skipped(monkeypatch):
    stub = GitHubStub()
    monkeypatch.setattr(deploy_inc, "GitHub", lambda *_: stub)
    monkeypatch.setenv("GH_TOKEN", "unit-token")
    monkeypatch.setenv("GITHUB_RUN_ID", "10")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_RUN_STARTED_AT", "100")
    report = {
        "class": "EXIT_1",
        "title": deploy_inc.TITLE_VERIFY,
        "active": True,
        "exit_code": 1,
        "run_url": None,
        "run_id": 10,
        "run_attempt": 1,
        "run_started_at": 100,
        "scope": "test",
    }
    created = deploy_inc.reconcile(stub, report)
    assert created["status"] == "CREATED"
    newer = dict(report)
    newer.update(run_id=11, run_attempt=1, run_started_at=200, exit_code=0, active=False, class_="OK")
    # classify fields for close
    newer["class"] = "OK"
    assert deploy_inc.reconcile(stub, newer)["status"] == "UPDATED"
    stale = dict(report)
    stale.update(run_id=9, run_attempt=1, run_started_at=50)
    skipped = deploy_inc.reconcile(stub, stale)
    assert skipped["status"] == "STALE_SKIPPED"
    assert stub.issues[0]["state"] == "closed"


def test_missing_configuration_cannot_claim_runtime_drift_or_close_incident():
    # Run 48934121714 failed at SSH configuration. No verifier ran.
    for stage, title in deploy_inc.INCOMPLETE_STAGES.items():
        for code in (1, 0):
            report = deploy_inc.classify(code, stage)
            assert report["active"]
            assert report["title"].endswith(title)
            body = deploy_inc.issue_body({
                **report, "stage": stage, "exit_code": code,
                "run_id": 48934121714, "run_attempt": 1, "run_started_at": 1797051842,
            })
            assert "Verify exit: unavailable" in body
            assert "returned a non-zero exit" not in body
