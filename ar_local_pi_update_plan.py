"""Read-only operator preparation for the existing protected Pi deployment.

This never dispatches, contacts a Pi, or grants approval. A packet is an
input convenience only; the protected workflow independently checks authority.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from pi_canary_acceptance import MAX_MANIFEST_BYTES, verify_canary_acceptance

REPO = "yanniedog/AR-local"
HOST_REPO = f"github.com/{REPO}"
API = f"repos/{REPO}"
NAMES = {
    "AR_PI_CANARY_APPROVED_COMMIT": "target_commit",
    "AR_PI_CANARY_MANIFEST_SHA256": "canary_manifest_sha256",
    "AR_PI_CANARY_RELEASE_TAG": "canary_release_tag",
    "AR_PI_APPROVED_PLAN": "approved_plan",
}
WORKFLOWS = (
    "pi-deploy-on-main.yml", "pi-quality-canary.yml",
    "pi-payload-backfill.yml", "pi-day-archive-backfill.yml",
)
ACTIVE_STATES = ("in_progress", "queued", "requested", "waiting", "pending")


class PlanError(ValueError):
    """Only a fixed, public-safe diagnostic category is exposed."""
    def __init__(self, category: str):
        super().__init__(category)
        self.category = category


def diagnostic(exc: Exception) -> str:
    if isinstance(exc, PlanError):
        return exc.category
    if isinstance(exc, subprocess.TimeoutExpired):
        return "READ_TIMEOUT"
    if isinstance(exc, subprocess.SubprocessError):
        return "GITHUB_READ_FAILED"
    if isinstance(exc, OSError):
        return "LOCAL_IO_UNAVAILABLE"
    return "INVALID_EVIDENCE"


def api(endpoint: str, *, jq: str | None = None, paginate: bool = False,
        asset: bool = False) -> bytes:
    # All routes are fixed to GitHub.com and this repository, with only bounded
    # ref/digest/asset identifiers allowed in their designated path segments.
    # No generic CLI arguments, shell interpolation or external command input.
    routes = (
        r"user",
        rf"{API}/actions/variables\?per_page=100",
        rf"{API}/environments/pi-production/variables\?per_page=100",
        rf"{API}/actions/runs\?per_page=100&status=(?:{'|'.join(ACTIVE_STATES)})",
        rf"{API}/releases/tags/[A-Za-z0-9._-]+",
        rf"{API}/git/ref/tags/[A-Za-z0-9._-]+",
        rf"{API}/git/tags/[0-9a-f]{{40}}",
        rf"{API}/releases/assets/[1-9][0-9]*",
    )
    if not any(re.fullmatch(route, endpoint) for route in routes):
        raise PlanError("INVALID_GITHUB_ROUTE")
    if endpoint.rsplit("/", 1)[-1] in {".", ".."}:
        raise PlanError("INVALID_GITHUB_ROUTE")
    if asset != bool(re.fullmatch(rf"{API}/releases/assets/[1-9][0-9]*", endpoint)):
        raise PlanError("INVALID_GITHUB_ROUTE")
    exe = shutil.which("gh")
    if not exe or (os.name == "nt" and Path(exe).suffix.lower() != ".exe"):
        raise PlanError("GITHUB_CLI_UNAVAILABLE")
    executable = Path(exe).resolve()
    if (not executable.is_file() or
            executable.is_relative_to(Path(__file__).resolve().parent)):
        raise PlanError("GITHUB_CLI_UNAVAILABLE")
    # Use the operator's normal github.com gh login only. Environment tokens
    # and alternate configurations must not silently select a different identity.
    env = os.environ.copy()
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN",
                 "GITHUB_ENTERPRISE_TOKEN", "GH_HOST", "GH_REPO",
                 "GH_CONFIG_DIR", "GH_DEBUG", "GH_FORCE_TTY", "CLICOLOR_FORCE"):
        env.pop(name, None)
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    argv = [str(executable), "api", "--hostname", "github.com", "--method", "GET", endpoint]
    if paginate:
        argv.append("--paginate")
    if jq is not None:
        argv.extend(("--jq", jq))
    if asset:
        argv.extend(("-H", "Accept: application/octet-stream"))
    result = subprocess.run(argv, env=env, capture_output=True, check=True,
                            timeout=20, shell=False)
    return result.stdout


def owner_login() -> str:
    login = json.loads(api("user", jq=".login | @json"))
    if login != REPO.split("/", 1)[0]:
        raise PlanError("GITHUB_OWNER_LOGIN_REQUIRED")
    return login


def main_ref() -> str:
    # Trusted sibling source and the running interpreter; no caller-provided path
    # or remote content is executed. The worker has its own transport bounds.
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("ar_local_public_main.py"))],
            capture_output=True, check=True, timeout=16, shell=False,
        )
        value = result.stdout.decode("ascii").strip()
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise PlanError("PUBLIC_MAIN_UNAVAILABLE") from exc
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise PlanError("PUBLIC_MAIN_UNAVAILABLE")
    return value


def json_pages(raw: bytes) -> list[dict]:
    # gh may emit one compact or pretty-printed JSON document per page.
    # Decode complete documents rather than physical lines.
    content = raw.decode("utf-8")
    decoder = json.JSONDecoder()
    pages = []
    pos = 0
    while pos < len(content):
        while pos < len(content) and content[pos].isspace():
            pos += 1
        if pos == len(content):
            break
        page, pos = decoder.raw_decode(content, pos)
        if not isinstance(page, dict):
            raise PlanError("INVALID_GITHUB_INVENTORY")
        pages.append(page)
    return pages


def complete_pages(raw: bytes) -> list[dict]:
    pages = json_pages(raw)
    if not pages or any(
        type(page["total"]) is not int or type(page["observed"]) is not int
        or page["total"] != pages[0]["total"]
        or page["observed"] != len(page["ids"]) for page in pages
    ):
        raise PlanError("INCOMPLETE_GITHUB_INVENTORY")
    ids = [identity for page in pages for identity in page["ids"]]
    if len(ids) != pages[0]["total"] or len(set(ids)) != len(ids):
        raise PlanError("INCOMPLETE_GITHUB_INVENTORY")
    return pages


def variables(scope: str) -> dict[str, str]:
    # Exhaustive REST pagination with consistency checks. Only relevant approval
    # values leave the CLI process; other variables are represented by names.
    if scope not in {"", "pi-production"}:
        raise PlanError("INVALID_GITHUB_ROUTE")
    path = (f"{API}/environments/pi-production/variables" if scope
            else f"{API}/actions/variables")
    predicates = " or ".join(f".name == {json.dumps(name)}" for name in NAMES)
    jq = ("{total:.total_count,observed:(.variables|length),ids:[.variables[].name],"
          f"selected:[.variables[]|select({predicates})|{{name,value}}]}}")
    pages = complete_pages(api(path + "?per_page=100", jq=jq, paginate=True))
    result = {}
    for page in pages:
        for entry in page["selected"]:
            name, value = entry["name"], entry["value"]
            if name not in NAMES or name in result or not isinstance(value, str):
                raise PlanError("INVALID_APPROVAL_INVENTORY")
            result[name] = value
    return result


def active_runs(status: str) -> list[dict]:
    # Query only nonterminal states across the repo. Count every returned run,
    # then select all paths sharing the protected deployment concurrency group.
    predicates = " or ".join(
        f"(.path // \"\" | split(\"@\")[0]) == {json.dumps('.github/workflows/' + name)}" for name in WORKFLOWS
    )
    jq = ("{total:.total_count,observed:(.workflow_runs|length),ids:[.workflow_runs[].id],"
          'unknown:([.workflow_runs[]|select((.path|type)!="string" or (.status|type)!="string")]|length),'
          f'active:[.workflow_runs[]|select({predicates})|{{id,status,path:(.path|split("@")[0])}}]}}')
    pages = complete_pages(api(f"{API}/actions/runs?per_page=100&status={status}",
                               jq=jq, paginate=True))
    if any(page["unknown"] != 0 for page in pages):
        raise PlanError("INVALID_WORKFLOW_INVENTORY")
    rows = [row for page in pages for row in page["active"]]
    if any(type(row["id"]) is not int or row["status"] not in ACTIVE_STATES
           or row["path"] not in {f".github/workflows/{name}" for name in WORKFLOWS}
           for row in rows):
        raise PlanError("INVALID_WORKFLOW_INVENTORY")
    return [{"workflow": row["path"].rsplit("/", 1)[-1],
             "id": row["id"], "status": row["status"]} for row in rows]


def snapshot() -> dict:
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        login = pool.submit(owner_login)
        main = pool.submit(main_ref)
        # Do not read protected identifier values under an unverified account.
        login.result()
        environment = pool.submit(variables, "pi-production")
        repository = pool.submit(variables, "")
        return {
            "main": main.result(),
            "environment": environment.result(),
            "repository": repository.result(),
        }


def active_snapshot() -> list[dict]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        jobs = [pool.submit(active_runs, status) for status in ACTIVE_STATES]
        rows = [run for job in jobs for run in job.result()]
    return sorted(rows, key=lambda row: (row["workflow"], row["id"], row["status"]))


def resolve(snap: dict) -> tuple[dict, list[str], list[str]]:
    packet, missing, conflicts = {}, [], []
    for name, field in NAMES.items():
        env = snap["environment"].get(name)
        repo = snap["repository"].get(name)
        # Do not guess precedence for differing configured authorities.
        if env is not None and repo is not None and env != repo:
            conflicts.append(name)
        elif not (env or repo):
            missing.append(name)
        else:
            packet[field] = env or repo
    return packet, missing, conflicts


def peel_tag(obj: dict) -> str:
    # Follow annotated tags to the commit as git's ^{commit} does; guard cycles
    # and transport duration instead of rejecting a fixed nesting depth.
    deadline = time.monotonic() + 60
    seen = set()
    while obj["type"] == "tag":
        sha = obj["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", sha) or sha in seen:
            raise PlanError("INVALID_TAG_CHAIN")
        if time.monotonic() >= deadline:
            raise PlanError("TAG_RESOLUTION_TIMEOUT")
        seen.add(sha)
        response = json.loads(api(f"{API}/git/tags/{sha}"))
        if response["sha"] != sha:
            raise PlanError("INVALID_TAG_CHAIN")
        obj = response["object"]
    if obj["type"] != "commit" or not re.fullmatch(r"[0-9a-f]{40}", obj["sha"]):
        raise PlanError("INVALID_TAG_CHAIN")
    return obj["sha"]


def verify_manifest(packet: dict, main: str) -> None:
    target = packet["target_commit"]
    tag = packet["canary_release_tag"]
    digest = packet["canary_manifest_sha256"]
    plan = packet["approved_plan"]
    if target != main or tag in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9._-]+", tag):
        raise ValueError("Approval not bound to exact main")
    if not all(re.fullmatch(r"[0-9a-f]{64}", value) for value in (digest, plan)):
        raise ValueError("Invalid approval digest")

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        release_job = pool.submit(api, f"{API}/releases/tags/{tag}")
        ref_job = pool.submit(api, f"{API}/git/ref/tags/{tag}")
        release, ref = json.loads(release_job.result()), json.loads(ref_job.result())
    if (release["draft"] is not False or release["immutable"] is not True
            or release["tag_name"] != tag or ref["ref"] != f"refs/tags/{tag}"):
        raise ValueError("Release not immutable or tag mismatch")
    if peel_tag(ref["object"]) != target:
        raise ValueError("Tag does not resolve to approved commit")
    assets = [a for a in release["assets"] if a["name"] == "canary-acceptance.json"]
    if len(assets) != 1:
        raise ValueError("No unique acceptance asset")
    asset = assets[0]
    if (type(asset["id"]) is not int or type(asset["size"]) is not int
            or not 0 < asset["size"] <= MAX_MANIFEST_BYTES):
        raise ValueError("Invalid acceptance asset")
    body = api(f"{API}/releases/assets/{asset['id']}", asset=True)
    if len(body) != asset["size"]:
        raise ValueError("Acceptance asset length mismatch")
    with tempfile.TemporaryDirectory(prefix="ar-pi-plan-") as directory:
        path = Path(directory) / "canary-acceptance.json"
        path.write_bytes(body)
        verify_canary_acceptance(path, expected_sha256=digest,
                                 expected_commit=target, expected_repository=REPO)


def prepare() -> dict:
    result = {
        "state": "UNKNOWN", "deployment_ready": False, "dispatched": False,
        "pi_observed": False, "root_plan_verified": False,
        "next": "Restore read-only GitHub access and run this plan again.",
    }
    try:
        snap = snapshot()
        result["main"] = snap["main"]
        packet, missing, conflicts = resolve(snap)
        if conflicts:
            return result | {"state": "APPROVAL_CONFLICT", "conflicts": conflicts,
                             "missing": missing,
                             "next": "Deployment owner reconcile the differing exact approvals."}
        if missing:
            return result | {"state": "NO_APPROVED_PACKET", "missing": missing,
                             "next": "Deployment owner prepare/reuse only eligible exact-main evidence and obtain the existing root-plan approval; no manual hash entry."}
        if packet["target_commit"] != snap["main"]:
            return result | {"state": "STALE_APPROVAL",
                             "next": "Deployment owner obtain approval for current main; do not reuse stale authority."}
        active = active_snapshot()
        if active:
            return result | {"state": "WAIT_ACTIVE", "active": active,
                             "next": "Let the existing guarded operation finish; do not start another."}
        try:
            verify_manifest(packet, snap["main"])
        except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as exc:
            category = diagnostic(exc)
            next_action = ("Restore GitHub access and run this plan again."
                           if category in {"READ_TIMEOUT", "GITHUB_READ_FAILED", "GITHUB_CLI_UNAVAILABLE"}
                           else "Deployment owner verify the exact immutable acceptance release.")
            return result | {"state": "CANARY_UNVERIFIED", "diagnostic": category,
                             "next": next_action}
        # Fresh bracket check after immutable evidence verification, not a new
        # canary or Pi run. Existing protected workflow still rechecks all gates.
        if snapshot() != snap or active_snapshot():
            return result | {"state": "CHANGED", "next": "Evidence changed; run the plan again."}
        return result | {
            "state": "INPUTS_PREPARED",
            "next": "Obtain the existing exact deployment authorization, then use the prepared dry-run command; dry run is not deployment acceptance.",
            "dry_run_command": [
                "gh", "workflow", "run", WORKFLOWS[0], "--repo", HOST_REPO,
                "--ref", "main",
                *[field for name, value in packet.items()
                  for field in ("-f", f"{name}={value}")],
                "-f", "confirm_deploy=DEPLOY_VERIFIED_CANARY", "-f", "dry_run=true",
            ],
        }
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as exc:
        category = diagnostic(exc)
        action = ("Use the normal github.com GitHub CLI login for the repository owner, then run the plan again."
                  if category == "GITHUB_OWNER_LOGIN_REQUIRED"
                  else "Restore read-only GitHub access and run this plan again."
                  if category in {"GITHUB_READ_FAILED", "READ_TIMEOUT", "GITHUB_CLI_UNAVAILABLE", "PUBLIC_MAIN_UNAVAILABLE"}
                  else "Verify GitHub evidence is complete and readable, then run the plan again.")
        return result | {"diagnostic": category, "next": action}


def operator_detail_lines(result: dict) -> list[str]:
    """Expose only already-resolved, public-safe status details; no new reads."""
    if result["state"] == "NO_APPROVED_PACKET":
        return ["Missing approval identifiers: " + ", ".join(result["missing"])]
    if result["state"] == "APPROVAL_CONFLICT":
        lines = ["Conflicting approval identifiers: " + ", ".join(result["conflicts"])]
        if result.get("missing"):
            lines.append("Missing approval identifiers: " + ", ".join(result["missing"]))
        return lines
    if result["state"] == "WAIT_ACTIVE":
        return [f"Active guarded run: {row['workflow']} #{row['id']} ({row['status']})"
                for row in result["active"]]
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = prepare()
    if args.json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(f"State: {result['state']}")
        if "main" in result:
            print(f"GitHub main: {result['main']}")
        if "diagnostic" in result:
            print(f"Diagnostic: {result['diagnostic']}")
        for line in operator_detail_lines(result):
            print(line)
        print(f"Next: {result['next']}")
        if "dry_run_command" in result:
            print("Prepared dry run (not executed): " + " ".join(result["dry_run_command"]))
    return 0 if result["state"] == "INPUTS_PREPARED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
