"""Each job that runs gh pr commands must know which repository it targets."""
import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
GH_PR = re.compile(r"\bgh pr (view|comment|edit|list|checks|merge|diff|review|close)\b")
REPO_FLAG = re.compile(r"(?<!\S)(?:--repo(?:=|\s+)\S|-R(?:=|\s*)\S)")
JOB = re.compile(r"^  ([A-Za-z0-9_-]+):\s*$")


def split_jobs(text: str) -> tuple[str, dict[str, str]]:
    """Return the text before ``jobs:`` and each job's block (no YAML dependency)."""
    head, sep, body = text.partition("\njobs:\n")
    if not sep:
        return text, {}
    jobs: dict[str, list[str]] = {}
    current = None
    for line in body.splitlines():
        match = JOB.match(line)
        if match:
            current = match.group(1)
            jobs[current] = []
        elif current is not None:
            jobs[current].append(line)
    return head, {name: "\n".join(lines) for name, lines in jobs.items()}


def job_offends(head: str, job: str) -> bool:
    lines = [line for line in job.splitlines() if GH_PR.search(line)]
    if not lines or "actions/checkout" in job or "GH_REPO:" in job or "GH_REPO:" in head:
        return False
    return not all(REPO_FLAG.search(line) for line in lines)


def offenders() -> list[str]:
    found = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        head, jobs = split_jobs(path.read_text(encoding="utf-8"))
        found += [f"{path.name}:{name}" for name, job in jobs.items() if job_offends(head, job)]
    return found


def test_gh_pr_commands_name_their_repository_in_every_job():
    assert offenders() == []


def test_guard_checks_each_job_separately():
    text = """on: push
jobs:
  with-checkout:
    steps:
      - uses: actions/checkout@v4
      - run: gh pr view 1
  bare:
    steps:
      - run: gh pr view 1
  named:
    steps:
      - run: gh pr view 1 --repo o/r
  env:
    env:
      GH_REPO: o/r
    steps:
      - run: gh pr comment 1
"""
    head, jobs = split_jobs(text)
    assert [name for name, job in jobs.items() if job_offends(head, job)] == ["bare"]


def test_guard_recognizes_short_and_long_repository_options():
    for flag in ("-R owner/name", "-Rowner/name", "-R=owner/name", "--repo=owner/name", "--repo owner/name"):
        assert not job_offends("", f"      - run: gh pr view 1 {flag}")
    assert job_offends("", "      - run: gh pr view 1 --repo-mode")
