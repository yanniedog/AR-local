"""Track missing SSH/Tailscale configuration, incomplete runs and Pi verify outcomes.

Hosted Actions previously failed only into the step summary, so EXIT_SSH=3 and
checkout drift stayed invisible as issues. This script is read-only for the Pi:
it never activates or repairs production.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pi_github_alerts import DeliveryError, GitHub

REPOSITORY = "yanniedog/AR-local"
OWNER = "yanniedog"
LABEL = "deploy-watchdog"
MARKER = "<!-- ar-local-cloud-deploy-watchdog:v1 -->"
FENCE_RE = re.compile(
    r"<!-- ar-local-cloud-deploy-watchdog-run:(\d+):(\d+):(\d+) -->"
)
TITLE_SSH = "Pi deploy watchdog: restricted CI SSH failed"
TITLE_VERIFY = "Pi deploy watchdog: verify failed"
TITLE_PREFIX = "Pi deploy watchdog:"


INCOMPLETE_STAGES = {
    "ssh_config": "SSH configuration missing",
    "tailscale_config": "Tailscale configuration missing",
    "ssh_and_tailscale_config": "SSH and Tailscale configuration missing",
    "incomplete": "verification incomplete",
}


def classify(exit_code: int, stage: str = "verify") -> dict:
    if stage != "verify" and stage not in INCOMPLETE_STAGES:
        stage = "incomplete"
    if stage != "verify":
        return {
            "class": stage.upper(),
            "title": TITLE_PREFIX + " " + INCOMPLETE_STAGES[stage],
            "active": True,
            "scope": (
                "No confirmed verification result. Check the hosted runner steps and "
                "docs/CI_PI_ACCESS.md. Pi deployment and runtime remain unverified."
            ),
        }
    if exit_code == 0:
        return {"class": "OK", "title": TITLE_VERIFY, "active": False}
    if exit_code == 3:
        return {
            "class": "EXIT_SSH",
            "title": TITLE_SSH,
            "active": True,
            "scope": (
                "Restricted transport/auth failed (User ar-local-watchdog). "
                "Commission per docs/CI_PI_ACCESS.md before treating as checkout drift."
            ),
        }
    return {
        "class": "EXIT_" + str(exit_code),
        "title": TITLE_VERIFY,
        "active": True,
        "scope": (
            "pi_deploy_verify.py --restricted-ci --verify returned a non-zero exit. "
            "Investigate drift/runtime before canary-gated deploy."
        ),
    }


def run_fence() -> tuple[int, int, int]:
    run_id = int(os.environ.get("GITHUB_RUN_ID") or "0")
    attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT") or "1")
    started = int(os.environ.get("GITHUB_RUN_STARTED_AT") or time.time())
    return run_id, attempt, started


def fence_line(run_id: int, attempt: int, started: int) -> str:
    return f"<!-- ar-local-cloud-deploy-watchdog-run:{run_id}:{attempt}:{started} -->"


def parse_fence(body: str) -> tuple[int, int, int] | None:
    match = FENCE_RE.search(body or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def fence_is_newer(candidate: tuple[int, int, int], current: tuple[int, int, int]) -> bool:
    """True when candidate should win over current (higher run/attempt/start)."""
    return candidate > current


def issue_body(report: dict) -> str:
    scope = report.get("scope") or "Watchdog outcome only; no production change."
    fence = fence_line(report["run_id"], report["run_attempt"], report["run_started_at"])
    exit_line = (
        "- Verify exit: `" + str(report["exit_code"]) + "`"
        if report.get("stage", "verify") == "verify"
        else "- Verify exit: unavailable"
    )
    return "\n".join(
        [
            MARKER,
            fence,
            "",
            "Hosted `pi-deploy-watchdog` verify class: **" + report["class"] + "**.",
            "",
            exit_line,
            "- Actions run: `" + str(report.get("run_url") or "unknown") + "`",
            "- Run fence: `" + str(report["run_id"]) + ":" + str(report["run_attempt"]) + "`",
            "",
            "Evidence scope: " + scope,
            "",
            "This issue tracks the deploy watchdog only. It does not authorize "
            "`pi:deploy` or change the Pi checkout.",
            "A successful verification closes this issue.",
        ]
    )


def ensure_label(client: GitHub) -> None:
    try:
        client.request("GET", "labels/" + LABEL)
    except DeliveryError as error:
        if str(error) != "GITHUB_HTTP_404":
            raise
        client.request(
            "POST",
            "labels",
            {
                "name": LABEL,
                "color": "D93F0B",
                "description": "Pi watchdog configuration, incomplete verification or verifier failure",
            },
        )


def _has_label(row: dict) -> bool:
    labels = row.get("labels") or []
    names = []
    for item in labels:
        if isinstance(item, dict):
            names.append(str(item.get("name") or ""))
        else:
            names.append(str(item))
    return LABEL in names


def find_incident(client: GitHub):
    matches = []
    for page in range(1, 21):
        rows = client.request(
            "GET", f"issues?state=all&labels={LABEL}&per_page=100&page={page}"
        )
        if not isinstance(rows, list):
            raise DeliveryError("GITHUB_INVALID_ISSUE_LIST")
        for row in rows:
            if "pull_request" in row:
                continue
            body = str(row.get("body", ""))
            title = str(row.get("title", ""))
            if MARKER not in body:
                continue
            if not title.startswith(TITLE_PREFIX):
                continue
            if not _has_label(row):
                continue
            matches.append(row)
        if len(rows) < 100:
            break
    else:
        raise DeliveryError("GITHUB_ISSUE_ENUMERATION_LIMIT")
    if len(matches) > 1:
        raise DeliveryError("GITHUB_AMBIGUOUS_DEPLOY_WATCHDOG_INCIDENT")
    return matches[0] if matches else None


def reconcile(client: GitHub, report: dict) -> dict:
    issue = find_incident(client)
    state = "open" if report["active"] else "closed"
    body = issue_body(report)
    title = report["title"]
    current_fence = (report["run_id"], report["run_attempt"], report["run_started_at"])
    if issue is None:
        if not report["active"]:
            return {"status": "HEALTHY_NO_INCIDENT"}
        ensure_label(client)
        created = client.request(
            "POST",
            "issues",
            {
                "title": title,
                "body": body,
                "labels": [LABEL],
                "assignees": [OWNER],
            },
        )
        number = created.get("number") if isinstance(created, dict) else None
        if type(number) is not int or number <= 0:
            raise DeliveryError("GITHUB_INVALID_CREATED_ISSUE")
        return {"status": "CREATED", "issue": number, "new_attention": True}
    number = issue.get("number")
    if type(number) is not int or number <= 0:
        raise DeliveryError("GITHUB_INVALID_INCIDENT")
    prior = parse_fence(str(issue.get("body") or ""))
    if prior is not None and fence_is_newer(prior, current_fence):
        return {
            "status": "STALE_SKIPPED",
            "issue": number,
            "new_attention": False,
            "reason": "NEWER_RUN_FENCE",
        }
    changes = {}
    if issue.get("title") != title:
        changes["title"] = title
    stored = issue.get("body")
    if not isinstance(stored, str) or stored.replace("\r\n", "\n") != body:
        changes["body"] = body
    if issue.get("state") != state:
        changes["state"] = state
    if changes:
        client.request("PATCH", f"issues/{number}", changes)
    return {
        "status": "UPDATED" if changes else "UNCHANGED",
        "issue": number,
        "new_attention": bool(report["active"] and changes),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exit-code", type=int, required=True)
    parser.add_argument("--stage", choices=["verify", *INCOMPLETE_STAGES], default="verify")
    parser.add_argument("--output", type=Path, default=Path("deploy-watchdog.json"))
    parser.add_argument("--run-url", default=os.environ.get("GITHUB_RUN_URL", ""))
    args = parser.parse_args(argv)
    if args.exit_code < 0 or args.exit_code > 255:
        raise SystemExit("exit-code out of range")
    classified = classify(args.exit_code, args.stage)
    run_id, run_attempt, run_started_at = run_fence()
    report = {
        "schema_version": 1,
        "exit_code": args.exit_code,
        "stage": args.stage,
        "run_url": args.run_url or None,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "run_started_at": run_started_at,
        **classified,
        "delivery": {"status": "NOT_ATTEMPTED"},
    }
    try:
        client = GitHub(REPOSITORY, os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", ""))
        report["delivery"] = reconcile(client, report)
    except (DeliveryError, OSError, ValueError, TypeError, KeyError):
        report["delivery"] = {"status": "FAILED", "reason": "INCIDENT_DELIVERY_FAILED"}
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
            stream.write(
                f"Deploy watchdog incident class **{report['class']}**; "
                f"delivery **{report['delivery'].get('status')}**.\n"
            )
    print(json.dumps(report, sort_keys=True))
    # Never mask the verify failure: delivery failure is logged but exit stays 0
    # so the workflow's verify step remains the red signal.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
