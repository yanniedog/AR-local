"""Workflows without a checkout must name the repository for gh pr commands."""
import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def test_gh_pr_commands_name_their_repository_without_a_checkout():
    offenders = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        if not re.search(r"\bgh pr (view|comment|edit|list|checks|merge)\b", text):
            continue
        if "actions/checkout" in text or "GH_REPO:" in text:
            continue
        if all("--repo" in line or "-R " in line for line in text.splitlines()
               if re.search(r"\bgh pr ", line)):
            continue
        offenders.append(path.name)
    assert offenders == []
