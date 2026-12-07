"""Open or close one GitHub incident for pi-deploy-watchdog verify outcomes.

Hosted Actions previously failed only into the step summary, so EXIT_SSH=3 and
checkout drift stayed invisible as issues. This script is read-only for the Pi:
it never activates or repairs production.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pi_github_alerts import DeliveryError, GitHub

REPOSITORY = "yanniedog/AR-local"
OWNER = "yanniedog"
LABEL = "deploy-watchdog"
MARKER = "<!-- ar-local-cloud-deploy-watchdog:v1 -->"
TITLE_SSH = "Pi deploy watchdog: restricted CI SSH failed"
TITLE_VERIFY = "Pi deploy watchdog: verify failed"


def classify(exit_code: int) -> dict:
    if exit_code == 0:
        return {"class": "OK", "title": TITLE_VERIFY, "active": False}
    if exit_code == 3:
        return {
            "class": "EXIT_SSH",
            "title": TITLE_SSH,
            "active": True,
            "scope": (
                "Restricted transport/auth failed (User ar-local-ci). "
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


def issue_body(report: dict) -> str:
    scope = report.get("scope") or "Watchdog outcome only; no production change."
    return "\n".join(
        [
            MARKER,
            "",
            "Hosted `pi-deploy-watchdog` verify class: **" + report["class"] + "**.",
            "",
            "- Verify exit: `" + str(report["exit_code"]) + "`",
            "- Actions run: `" + str(report.get("run_url") or "unknown") + "`",
            "",
            "Evidence scope: " + scope,
            "",
            "This issue tracks the deploy watchdog only. It does not authorize "
            "`pi:deploy` or change the Pi checkout.",
            "Unchanged failures update the same issue; exit 0 closes it.",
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
                "description": "Pi deploy watchdog SSH or verify failure",
            },
        )


def find_incident(client: GitHub):
    matches = []
    for page in range(1, 21):
        rows = client.request("GET", f"issues?state=all&per_page=100&page={page}")
        if not isinstance(rows, list):
            raise DeliveryError("GITHUB_INVALID_ISSUE_LIST")
        for row in rows:
            if "pull_request" in row:
                continue
            if MARKER in str(row.get("body", "")):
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
    parser.add_argument("--output", type=Path, default=Path("deploy-watchdog.json"))
    parser.add_argument("--run-url", default=os.environ.get("GITHUB_RUN_URL", ""))
    args = parser.parse_args(argv)
    if args.exit_code < 0 or args.exit_code > 255:
        raise SystemExit("exit-code out of range")
    classified = classify(args.exit_code)
    report = {
        "schema_version": 1,
        "exit_code": args.exit_code,
        "run_url": args.run_url or None,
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
