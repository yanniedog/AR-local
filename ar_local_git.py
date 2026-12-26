"""Git fetch / upstream / pull helpers for the local launcher."""

from __future__ import annotations

import http.client
import json
import os
import re
import ssl
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath
from typing import Optional, Tuple

from ar_local_platform import HostKind, host_kind
from ar_local_subprocess import run_capture, run_checked


PI_MAIN_HOST = "api.github.com"
PI_MAIN_PATH = "/repos/yanniedog/AR-local/git/ref/heads/main"
PI_MAIN_MAX_BYTES = 16 * 1024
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
    # All Raspberry Pi launchers are status-only, including alternate runtime
    # roots. Recognise the canonical runtime and its external Git worktrees too.
    try:
        # Generic developer commands still inherit their environment. Refuse
        # ambiguous routing/config overrides rather than inspect one repo and
        # subsequently fetch or pull a different one.
        routing = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE",
                   "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}
        if any(key.upper() in routing or key.upper().startswith("GIT_CONFIG") for key in os.environ):
            return True
        if host_kind() == HostKind.RASPBERRY_PI:
            return True
        if any(is_pi_runtime_path(PurePosixPath(path.as_posix()))
               for path in (repo_root.absolute(), repo_root.resolve(strict=True))):
            return True
        top = Path(_read_git_identity(repo_root, "rev-parse", "--show-toplevel"))
        if not top.is_absolute() or top.resolve(strict=True) != repo_root.resolve(strict=True):
            return True
        common = Path(_read_git_identity(repo_root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        if not common.is_absolute():
            return True
        return any(is_pi_runtime_path(PurePosixPath(path.as_posix()))
                   for path in (common, common.resolve(strict=True)))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return True


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate API key")
        result[key] = value
    return result


def _parse_main_ref(body: bytes) -> str:
    value = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_json_object)
    if not isinstance(value, dict) or value.get("ref") != "refs/heads/main":
        raise ValueError("No unique main ref")
    obj = value.get("object")
    if not isinstance(obj, dict) or obj.get("type") != "commit":
        raise ValueError("Main ref is not a commit")
    sha = obj.get("sha")
    if not isinstance(sha, str) or not COMMIT.fullmatch(sha):
        raise ValueError("Invalid main commit")
    if obj.get("url") != f"https://{PI_MAIN_HOST}/repos/yanniedog/AR-local/git/commits/{sha}":
        raise ValueError("Main ref is not bound to the expected repository")
    return sha


def public_main_commit() -> str:
    # A direct TLS-verified public GET: no Git URL rewriting, proxy settings,
    # credentials, redirects, remote helpers or local Git configuration.
    deadline = time.monotonic() + 15
    connection = http.client.HTTPSConnection(
        PI_MAIN_HOST, timeout=8, context=ssl.create_default_context()
    )
    try:
        connection.request("GET", PI_MAIN_PATH, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "ar-local-pi-update-status/1",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Public main lookup unavailable")
        body = bytearray()
        while True:
            if time.monotonic() >= deadline:
                raise ValueError("Public main lookup timed out")
            chunk = response.read1(min(4096, PI_MAIN_MAX_BYTES + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
            if len(body) > PI_MAIN_MAX_BYTES:
                raise ValueError("Public main response exceeds limit")
        return _parse_main_ref(bytes(body))
    finally:
        connection.close()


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
    except (OSError, ValueError, http.client.HTTPException):
        main = None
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


def git_prep_fetch(repo_root: Path) -> Tuple[bool, str]:
    if protected_pi_checkout(repo_root):
        return False, "Protected Pi checkout: generic fetch refused. Use protected update status."
    try:
        run_capture(["git", "rev-parse", "--git-dir"], cwd=repo_root)
    except RuntimeError:
        return False, "Not a git checkout."
    try:
        run_capture(["git", "remote", "get-url", "origin"], cwd=repo_root)
    except RuntimeError:
        return False, "No git remote 'origin'."
    try:
        proc = subprocess.run(
            ["git", "fetch", "origin"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
            shell=False,
        )
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "git fetch failed").strip()
            return False, msg
    except OSError as e:
        return False, f"git fetch failed: {e}"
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


def git_compare_upstream(repo_root: Path) -> Tuple[Optional[int], Optional[str], str]:
    ok, err = git_prep_fetch(repo_root)
    if not ok:
        return None, None, err
    upstream: Optional[str] = None
    try:
        upstream = run_capture(["git", "rev-parse", "--abbrev-ref", "@{upstream}"], cwd=repo_root)
    except RuntimeError:
        pass
    if not upstream or upstream == "HEAD":
        ref = git_default_remote_ref(repo_root)
        if not ref:
            return None, None, "Cannot determine origin default branch."
        upstream = ref
    try:
        behind_txt = run_capture(["git", "rev-list", "--count", f"HEAD..{upstream}"], cwd=repo_root)
        ahead_txt = run_capture(["git", "rev-list", "--count", f"{upstream}..HEAD"], cwd=repo_root)
        behind = int(behind_txt)
        ahead = int(ahead_txt)
    except (RuntimeError, ValueError) as e:
        return None, upstream, str(e)
    if behind == 0 and ahead == 0:
        return 0, upstream, f"Up to date with {upstream}."
    if behind > 0 and ahead == 0:
        return behind, upstream, f"Update available: {behind} commit(s) behind {upstream}."
    if ahead > 0 and behind == 0:
        return 0, upstream, f"Local branch is {ahead} commit(s) ahead of {upstream} (no pull needed)."
    return (
        behind,
        upstream,
        f"Diverged: {behind} behind, {ahead} ahead of {upstream}. git pull --ff-only may fail.",
    )


def git_pull_ff_only(repo_root: Path) -> None:
    if protected_pi_checkout(repo_root):
        print("Protected Pi checkout: generic pull refused. Use protected update status.", file=sys.stderr)
        raise SystemExit(1)
    if git_status_dirty(repo_root):
        print("Working tree is dirty. Commit or stash before updating.", file=sys.stderr)
        raise SystemExit(1)
    upstream: Optional[str] = None
    try:
        upstream = run_capture(["git", "rev-parse", "--abbrev-ref", "@{upstream}"], cwd=repo_root)
    except RuntimeError:
        upstream = None
    if not upstream or upstream == "HEAD":
        ref = git_default_remote_ref(repo_root)
        if not ref:
            print("No upstream branch; set branch tracking or pull manually.", file=sys.stderr)
            raise SystemExit(1)
        run_checked(
            ["git", "pull", "--ff-only", "origin", ref.split("/", 1)[-1]],
            cwd=repo_root,
        )
        return
    run_checked(["git", "pull", "--ff-only"], cwd=repo_root)
