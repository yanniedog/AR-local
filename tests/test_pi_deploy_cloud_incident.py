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
            return list(self.issues)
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
