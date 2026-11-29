"""Each job that runs gh pr commands must know which repository it targets."""
import re
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
GH_PR = re.compile(r"\bgh pr (view|comment|edit|list|checks|merge|diff|review|close)\b")


def _has_repo_env(*envs) -> bool:
    return any(isinstance(env, dict) and "GH_REPO" in env for env in envs)


def _job_offends(workflow: dict, job: dict) -> bool:
    steps = job.get("steps") or []
    if any("actions/checkout" in str(step.get("uses", "")) for step in steps):
        return False
    for step in steps:
        run = str(step.get("run", ""))
        lines = [line for line in run.splitlines() if GH_PR.search(line)]
        if not lines or _has_repo_env(workflow.get("env"), job.get("env"), step.get("env")):
            continue
        if not all("--repo" in line or " -R " in line for line in lines):
            return True
    return False


def offenders() -> list[str]:
    found = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for name, job in (workflow.get("jobs") or {}).items():
            if isinstance(job, dict) and _job_offends(workflow, job):
                found.append(f"{path.name}:{name}")
    return found


def test_gh_pr_commands_name_their_repository_in_every_job():
    assert offenders() == []


def test_guard_checks_each_job_separately():
    workflow = {"jobs": {
        "with-checkout": {"steps": [{"uses": "actions/checkout@v4"}, {"run": "gh pr view 1"}]},
        "bare": {"steps": [{"run": "gh pr view 1"}]},
        "named": {"steps": [{"run": "gh pr view 1 --repo o/r"}]},
        "env": {"env": {"GH_REPO": "o/r"}, "steps": [{"run": "gh pr comment 1"}]},
    }}
    assert [n for n, j in workflow["jobs"].items() if _job_offends(workflow, j)] == ["bare"]
