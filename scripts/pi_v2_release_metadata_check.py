"""Report v2 release-name evidence independently of the encrypted v1 receipt.

No payload keys, Pi access, publication mutations or incident decisions. A name
can prove presence in a complete inventory, never the selector's decrypted
date, hash binding, consumer correctness or producer runtime.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REPO = "yanniedog/AR-local"
ROLLING = "app-payload-latest"
SELECTOR = "manifest-v2.json"
SCOPE = "release_names_only"
GRACE = timedelta(minutes=90)


def history_present(names, day):
    if names is None:
        return None
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("invalid expected day")
    pattern = re.compile(r"v2-product-history-" + re.escape(day) + r"-[0-9a-f]{12}\.json\.gz")
    return any(pattern.fullmatch(name) for name in names)


def assess(selector, rolling_history, dated_history, *, negative_confirmed=False):
    """Tri-state evidence. An unavailable listing is not an empty listing."""
    if selector is False:
        return "MISSING_SELECTOR" if negative_confirmed else "UNKNOWN"
    if rolling_history is False and dated_history is False:
        return "MISSING_CURRENT_HISTORY" if negative_confirmed else "UNKNOWN"
    if selector is True and (rolling_history is True or dated_history is True):
        return "PRESENT_UNVERIFIED_BINDING"
    return "UNKNOWN"


def report(day, rolling, dated, *, recheck=None):
    selector = SELECTOR in rolling if rolling is not None else None
    rolling_history = history_present(rolling, day)
    dated_history = history_present(dated, day)
    # Negative evidence requires both complete layouts to agree across a second
    # observation. This is still a bounded name snapshot, not a publication lock.
    if recheck is None:
        consistency = "NOT_RECHECKED"
    elif rolling is None or dated is None or any(names is None for names in recheck):
        consistency = "UNAVAILABLE"
    elif (rolling, dated) == recheck:
        consistency = "STABLE"
    else:
        consistency = "CHANGED"
    return {
        "schema_version": 1, "expected_run_date": day,
        "verification_scope": SCOPE,
        "status": ("UNKNOWN" if consistency in {"CHANGED", "UNAVAILABLE"} else
                   assess(selector, rolling_history, dated_history,
                          negative_confirmed=consistency == "STABLE")),
        "negative_inventory_recheck": consistency,
        "rolling_inventory_complete": rolling is not None,
        "dated_inventory_complete": dated is not None,
        "selector_present": selector,
        "rolling_current_history_name_present": rolling_history,
        "dated_current_history_name_present": dated_history,
    }


def collect(day):
    from app_payload_publication_listing import list_asset_names
    from app_payload_revisions_state import RevisionError

    deadline = time.monotonic() + 100

    def bounded_runner(args, **kwargs):
        # The shared listing helper emits exactly one tag request or one
        # paginated asset-ID request. Do not pass arbitrary flags to gh.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RevisionError("release inventory deadline exceeded")
        timeout = min(25, remaining)
        tag_args = ["gh", "api", "--jq", "{id,tag_name,assets:(.assets|map({id,name}))}"]
        page_args = ["gh", "api", "--paginate", "--jq", "map({id,name})"]
        if (args[:-1] == tag_args and args[-1] in {
                f"repos/{REPO}/releases/tags/{ROLLING}",
                f"repos/{REPO}/releases/tags/app-payload-{day}"}):
            return subprocess.run(["gh", "api", "--jq", tag_args[-1], args[-1]],
                                  shell=False, capture_output=True, text=True, timeout=timeout)
        if (args[:-1] == page_args and re.fullmatch(
                rf"repos/{re.escape(REPO)}/releases/[1-9][0-9]*/assets\?per_page=100", args[-1])):
            return subprocess.run(["gh", "api", "--paginate", "--jq", page_args[-1], args[-1]],
                                  shell=False, capture_output=True, text=True, timeout=timeout)
        raise RevisionError("unexpected release listing command")


    def snapshot():
        names = []
        # Both layouts exist in retained publications; never assume the Pi
        # already runs main's dated-sidecar routing.
        for tag in (ROLLING, "app-payload-" + day):
            try:
                names.append(list_asset_names("gh", REPO, tag, runner=bounded_runner))
            except (RevisionError, OSError, subprocess.SubprocessError):
                names.append(None)
        return tuple(names)

    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("invalid expected day")
    rolling, dated = snapshot()
    value = report(day, rolling, dated)
    # Only attempt confirmation of a negative finding when both initial
    # inventories completed. Any drift, failure or deadline becomes UNKNOWN.
    if rolling is not None and dated is not None and value["status"] == "UNKNOWN":
        value = report(day, rolling, dated, recheck=snapshot())
    return value


def main(argv=None):
    from ar_local_ingest_schedule import expected_run_date_for_due, latest_daily_due_utc

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("v2-check.json"))
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    due = latest_daily_due_utc(now)
    day = expected_run_date_for_due(due)
    if now < due + GRACE:
        value = report(day, None, None)
        value["status"] = "GRACE"
    else:
        value = collect(day)
    value["observed_at"] = now.isoformat()
    raw = json.dumps(value, sort_keys=True) + "\n"
    temporary = args.output.with_name(args.output.name + ".tmp")
    temporary.write_text(raw, encoding="utf-8")
    temporary.replace(args.output)
    print(raw, end="")
    status = value["status"]
    if status in {"MISSING_SELECTOR", "MISSING_CURRENT_HISTORY", "UNKNOWN"}:
        print("::warning::V2 release names require attention; see v2-check.json. V1 receipt status is independent.")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
            stream.write(
                f"\nV2 release-name check: **{status}** for {day}. "
                "Separate from V1. Name presence is not decrypted selector binding, consumer or runtime verification.\n"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
