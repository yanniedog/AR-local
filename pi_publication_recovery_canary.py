"""Private full replay for the December 12–14 publication backlog only.

Run from the reviewed controller checkout under shared Pi admission. This
entrypoint has no seal, activation, upload or pending-state mutation path.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    # Trust only the externally pinned, fresh controller checkout. Never
    # consult in-tree bytecode before the first checkout inventory.
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        raise SystemExit("run the private controller with -I -B")
    sys.pycache_prefix = os.devnull
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"

import pi_cdr_quality_activate as quality
from pi_deploy_checkout import checkout_binding
from pi_cdr_quality_runtime_state import PENDING
from pi_cdr_quality_window import deadline

BASE = "fb00e053df77b283826560379798bec4f2b8fb6e"
REVIEWED_FIX = "78e6457637a68aa5127a5f14fba2ec045d5099ff"
CANDIDATE = "070e4c4ec01760c3b81252828f1fab343c127245"
TREE = "373bbe688c199543db11811b1406ffe47e243e12"
DISPOSITIONS = "2992159f9e656a37a05c40c14a52a8e9b745c9f9841ccf289ef4a1c7986d46e9"
GENERATIONS = (
    "obs-2026-12-12-2a39977e6f71af7e",
    "obs-2026-12-13-710835a375f33b15",
    "obs-2026-12-14-b9261fab8ea55f6a",
)


PENDING_SHA256 = "da1374aeb3567585fdc36286d53b7690dce621bd5af29049408d3ee4b1cd110f"


def verify_bytes(repo: Path, expected: str, *, production=False) -> None:
    # The live application has ignored runtime caches. It is never imported.
    if not production and quality.git(repo, "ls-files", "--others", "-z"):
        raise ValueError("unexpected files in replay checkout")
    if checkout_binding(repo)["head"] != expected:
        raise ValueError("checkout moved during verification")


def observations(pending: dict) -> None:
    pointers = [pending["pointer"], *pending["queued_pointers"]]
    if [(p["generation_id"], p["observation_date"]) for p in pointers] != [
            (generation, generation[4:14]) for generation in GENERATIONS]:
        raise ValueError("publication queue differs from reviewed observations")


def verify_inputs(args) -> dict:
    controller = Path(__file__).resolve().parent
    if (quality.clean_commit(controller) != args.controller_commit
            or quality.main_commit(controller) != args.controller_commit):
        raise ValueError("recovery controller must match exact authoritative main")
    quality.git(controller, "--no-replace-objects", "merge-base", "--is-ancestor",
                REVIEWED_FIX, args.controller_commit)
    if quality.clean_commit(args.production) != BASE:
        raise ValueError("production predecessor changed")
    if (quality.clean_commit(args.source) != CANDIDATE
            or quality.git(args.source, "--no-replace-objects", "rev-parse", "HEAD^{tree}") != TREE):
        raise ValueError("unapproved recovery candidate")
    verify_bytes(controller, args.controller_commit)
    verify_bytes(args.production, BASE, production=True)
    verify_bytes(args.source, CANDIDATE)
    if (args.dispositions.resolve() != args.dispositions or quality.sha(args.dispositions) != DISPOSITIONS):
        raise ValueError("unreviewed dispositions")
    controls = quality.control_state(args.data_root)
    marker = args.data_root / "state" / PENDING
    if quality.sha(marker) != PENDING_SHA256:
        raise ValueError("pending state differs from reviewed bytes")
    observations(quality.read(marker))
    quality.require_controls(args.data_root, controls, quality.rollback_contract(args.source, args.production))
    if quality.current_state(args.data_root)[:2] != ("2026-12-14", GENERATIONS[-1]):
        raise ValueError("latest observation differs from recovery scope")
    return controls


def replay(args) -> None:
    quality.layout(args.source, args.production, args.data_root, args.operation)
    quality.guard(args.data_root, args.production)
    with quality.production_lock(args.data_root / "state/daily-ingest.lock", "publication-replay"):
        quality.guard(args.data_root, args.production)
        _locked_replay(args)


def _locked_replay(args) -> None:
    before = verify_inputs(args)
    args.expected_commit = CANDIDATE
    # Full real-history replays on the Pi exceeded 106 minutes in December.
    # Use the existing bounded profile, with the normal earlier quiet cutoff.
    args.canary_minutes = 150
    args.python = Path(sys.executable)
    closing = deadline(datetime.now(quality.TZ), None)
    result = quality._run_canary_unit(args, None, None, closing)
    if (result.get("result") != "PASS" or result.get("target_commit") != CANDIDATE
            or result.get("generation_id") != GENERATIONS[-1]
            or result.get("publication_controls") != before or verify_inputs(args) != before):
        raise ValueError("recovery evidence or source changed")
    quality.write(args.operation / "publication-replay.json", {
        "schema": "ar-local-publication-replay-v1", "result": "PASS",
        "controller": args.controller_commit, "production": BASE, "tree": TREE,
        "replayed_generation": GENERATIONS[-1], "pending_sha256": PENDING_SHA256,
        "scope": "Latest observation only. Earlier dates require independent verification.",
        "replay": result,
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("source", "production", "data-root", "operation", "dispositions"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--controller-commit", required=True)
    replay(parser.parse_args())
