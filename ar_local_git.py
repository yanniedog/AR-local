"""Git fetch / upstream / pull helpers for the local launcher."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Optional, Tuple

from ar_local_git_binding import bound_windows_repo, ordinary_windows_repo
from ar_local_subprocess import run_capture


PI_UPDATE_URL = "https://github.com/yanniedog/AR-local/actions/workflows/pi-deploy-on-main.yml"
PI_CANARY_URL = "https://github.com/yanniedog/AR-local/actions/workflows/pi-quality-canary.yml"
COMMIT = re.compile(r"[0-9a-f]{40}\Z")


def is_pi_runtime_path(path: PurePosixPath) -> bool:
    return path.is_relative_to(PurePosixPath("/srv/ar-local"))


def _read_git_identity(repo_root: Path, *args: str) -> str:
    # Ignore process-level Git overrides that could redirect the local identity.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args],
        cwd=str(repo_root), capture_output=True, text=True, check=True,
        timeout=20, env=env,
    )
    return result.stdout.strip()


def protected_pi_checkout(repo_root: Path) -> bool:
    if is_pi_runtime_path(PurePosixPath(repo_root.as_posix())):
        return True
    return not ordinary_windows_repo(repo_root)


def _run_bounded_worker(timeout: float = 15) -> str:
    # The command is fixed to this interpreter and reviewed sibling worker;
    # callers cannot supply executable names, arguments or repository paths.
    # Kill and reap on timeout, including DNS, TLS and response-header stalls.
    worker = Path(__file__).resolve().with_name("ar_local_public_main.py")
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(worker)],
        capture_output=True, text=True, check=True, shell=False,
        timeout=timeout, stdin=subprocess.DEVNULL,
    )
    return result.stdout.strip()


def public_main_commit() -> str:
    value = _run_bounded_worker()
    if not COMMIT.fullmatch(value):
        raise ValueError("Invalid public main worker response")
    return value


def pi_update_status(repo_root: Path) -> int:
    """Compare this checkout's commit with public main, without fetch or SSH."""
    print("Protected Pi update: checkout commit status only (no fetch, pull, SSH or deployment).")
    print("This is the checkout running this launcher, not a remote Pi measurement.")
    local = main = None
    try:
        observed = _read_git_identity(repo_root, "rev-parse", "--verify", "HEAD")
        if COMMIT.fullmatch(observed):
            local = observed
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    try:
        main = public_main_commit()
    except (OSError, ValueError, subprocess.SubprocessError):
        main = None
    if local is not None:
        try:
            if local != _read_git_identity(repo_root, "rev-parse", "--verify", "HEAD"):
                local = None
        except (OSError, ValueError, subprocess.SubprocessError):
            local = None
    print(f"Checkout HEAD: {local or 'UNKNOWN'}")
    print(f"GitHub main:   {main or 'UNKNOWN'}")
    if local is None or main is None:
        print("UNKNOWN: no complete commit comparison; do not assume current.")
        code = 2
    elif local == main:
        print("MATCH: commit IDs agree; working-tree integrity, running services and acceptance are NOT verified.")
        code = 0
    else:
        print("DIFFERENT: commit IDs differ; run the guarded update path, not git pull.")
        code = 1
    print("1. Prepare exact-current-main canary and verify recovery evidence:")
    print(f"   {PI_CANARY_URL}")
    print("   See docs/PI_QUALITY_ADMISSION.md and docs/CDR_QUALITY_DEPLOY.md.")
    print("2. Obtain the immutable canary receipt and independently approved root plan.")
    print("3. Use the existing protected production workflow, never git pull or restart:")
    print(f"   {PI_UPDATE_URL}")
    print("   Required: exact main SHA, canary manifest SHA-256, immutable release tag,")
    print("   approved plan SHA-256, production approval and explicit deploy confirmation.")
    print("   These must match the protected environment's AR_PI_CANARY_APPROVED_COMMIT,")
    print("   AR_PI_CANARY_MANIFEST_SHA256, AR_PI_CANARY_RELEASE_TAG and AR_PI_APPROVED_PLAN.")
    print("   Defaults leave activation unconfirmed/dry-run; dry-run alone is not readiness.")
    print("   The approved live run uses DEPLOY_VERIFIED_CANARY and dry_run=false.")
    print("   See docs/CI_PI_ACCESS.md for the existing restricted credentials and gates.")
    return code


def _fetch_bound(git) -> None:
    git.read("remote", "get-url", "origin")
    git.run("fetch", "origin")


def git_prep_fetch(repo_root: Path) -> Tuple[bool, str]:
    try:
        with bound_windows_repo(repo_root) as git:
            try:
                _fetch_bound(git)
            except (OSError, subprocess.SubprocessError):
                return False, "Bound developer Git fetch failed."
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False, "Protected Pi checkout or ambiguous developer identity: generic fetch refused. Use protected update status."
    return True, ""


def git_status_dirty(repo_root: Path) -> bool:
    try:
        out = run_capture(["git", "status", "--porcelain"], cwd=repo_root)
    except RuntimeError:
        return True
    return bool(out.strip())


def git_default_remote_ref(repo_root: Path) -> Optional[str]:
    try:
        sym = run_capture(["git", "symbolic-ref", "refs/remotes/origin/HEAD"], cwd=repo_root).strip()
        if sym.startswith("refs/remotes/"):
            return sym.split("refs/remotes/", 1)[1]
    except RuntimeError:
        pass
    for candidate in ("origin/main", "origin/master"):
        try:
            subprocess.run(
                ["git", "rev-parse", candidate],
                cwd=str(repo_root),
                capture_output=True,
                check=True,
                shell=False,
            )
            return candidate
        except subprocess.CalledProcessError:
            continue
    return None


def _bound_default_ref(git) -> Optional[str]:
    try:
        symbolic = git.read("symbolic-ref", "refs/remotes/origin/HEAD")
        if symbolic.startswith("refs/remotes/origin/"):
            return symbolic.removeprefix("refs/remotes/")
    except subprocess.CalledProcessError:
        pass
    for candidate in ("origin/main", "origin/master"):
        try:
            git.read("rev-parse", "--verify", candidate)
            return candidate
        except subprocess.CalledProcessError:
            continue
    return None


def _bound_comparison(git) -> Tuple[Optional[int], Optional[str], str]:
    try:
        upstream = git.read("rev-parse", "--abbrev-ref", "@{upstream}")
    except subprocess.CalledProcessError:
        upstream = ""
    if not upstream or upstream == "HEAD":
        upstream = _bound_default_ref(git)
        if not upstream:
            return None, None, "Cannot determine origin default branch."
    behind = int(git.read("rev-list", "--count", f"HEAD..{upstream}"))
    ahead = int(git.read("rev-list", "--count", f"{upstream}..HEAD"))
    if behind == 0 and ahead == 0:
        return 0, upstream, f"Up to date with {upstream}."
    if behind > 0 and ahead == 0:
        return behind, upstream, f"Update available: {behind} commit(s) behind {upstream}."
    if ahead > 0 and behind == 0:
        return 0, upstream, f"Local branch is {ahead} commit(s) ahead of {upstream} (no pull needed)."
    return (
        behind, upstream,
        f"Diverged: {behind} behind, {ahead} ahead of {upstream}. git pull --ff-only may fail.",
    )


def git_compare_upstream(repo_root: Path) -> Tuple[Optional[int], Optional[str], str]:
    try:
        with bound_windows_repo(repo_root) as git:
            _fetch_bound(git)
            return _bound_comparison(git)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return None, None, "Protected/ambiguous checkout or bound developer Git check failed; use protected update status."


def git_pull_ff_only(repo_root: Path) -> None:
    try:
        with bound_windows_repo(repo_root) as git:
            if git.read("status", "--porcelain"):
                print("Working tree is dirty. Commit or stash before updating.", file=sys.stderr)
                raise SystemExit(1)
            try:
                upstream = git.read("rev-parse", "--abbrev-ref", "@{upstream}")
            except subprocess.CalledProcessError:
                upstream = ""
            if not upstream or upstream == "HEAD":
                ref = _bound_default_ref(git)
                if not ref:
                    raise ValueError("No upstream branch")
                result = git.run("pull", "--ff-only", "origin", ref.split("/", 1)[-1])
            else:
                result = git.run("pull", "--ff-only")
            if result.stdout:
                print(result.stdout.rstrip())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        print("Protected Pi checkout, ambiguous developer Git identity or failed bound pull; no update accepted.", file=sys.stderr)
        raise SystemExit(1) from None
