#!/usr/bin/env python3
"""Pi runtime health probes and self-heal (dashboard, nginx, tailscaled)."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
import inspect
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ar_local_operation_lock import production_lock
from ar_local_pi_runtime import (
    PI_DASHBOARD_PORT,
    PI_TAILSCALE_HOST,
    data_state_root,
    ensure_runtime_data_writable,
    export_manifest_is_valid,
    is_raspberry_pi,
)
from ar_local_pi_service_heal import (
    restart_dashboard_and_nginx,
    restart_tailscaled,
    unit_is_active,
)

REPO_ROOT = Path(__file__).resolve().parent
QUEUE_ROOT = Path('/var/lib/shared-pi-queue')
STATE_NAME = "runtime_health.json"
PROBE_PATH = "/api/latest"
DEFAULT_PROBE_TIMEOUT_SEC = 15.0
DEFAULT_PROBE_RETRIES = 2
DEFAULT_FAIL_THRESHOLD = 3
DEFAULT_TAILSCALE_FAIL_THRESHOLD = 2
DEFAULT_HEAL_COOLDOWN_SEC = 300
DEFAULT_TAILSCALE_HEAL_COOLDOWN_SEC = 600
JOURNAL_LOOKBACK_SEC = 300
EXIT_OK = 0
EXIT_UNHEALTHY = 1
EXIT_CONFIG = 2


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().isoformat()


def state_path() -> Path:
    return data_state_root(REPO_ROOT) / STATE_NAME


def load_state() -> dict[str, Any]:
    path = state_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state_unlocked(state: dict[str, Any]) -> None:
    ensure_runtime_data_writable(REPO_ROOT)
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def save_state(state: dict[str, Any]) -> bool:
    # Even the writability probes mutate production directory identities. Keep
    # them inside the same exclusion as the state replacement, before any mkdir.
    with _state_write_guard() as reason:
        if reason:
            print(f"pi_runtime_health: state persistence deferred ({reason})")
            return False
        _write_state_unlocked(state)
    return True


def update_state(mutator: Callable[[dict[str, Any]], None]) -> bool:
    """Re-read and merge state under the write guard so concurrent checks do not clobber each other."""
    with _state_write_guard() as reason:
        if reason:
            print(f"pi_runtime_health: state persistence deferred ({reason})")
            return False
        current = load_state()
        mutator(current)
        _write_state_unlocked(current)
    return True


@contextmanager
def _state_write_guard():
    # Admission stays excluded until the native lease and write have completed.
    # Catch entry failures only: actual persistence/cleanup errors must propagate.
    with ExitStack() as stack:
        reason = "shared_queue_occupied_or_unavailable"
        try:
            stack.enter_context(_queue_network_guard())
            reason = _production_activity_block_reason()
            if not reason:
                reason = "production_lock_unavailable"
                stack.enter_context(production_lock(
                    data_state_root(REPO_ROOT) / "daily-ingest.lock", "runtime-health-state"))
                reason = _production_activity_block_reason(include_ingest_lock=False)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            reason = reason or "production_activity_unavailable"
        yield reason


def probe_urls() -> tuple[str, ...]:
    return (
        f"http://127.0.0.1{PROBE_PATH}",
        f"http://127.0.0.1:{PI_DASHBOARD_PORT}{PROBE_PATH}",
    )


def http_probe(url: str, *, timeout: float, retries: int) -> tuple[bool, str]:
    last_err = "unknown"
    for attempt in range(max(1, retries + 1)):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                if int(resp.status) != 200:
                    last_err = f"HTTP {resp.status}"
                    continue
                payload = json.loads(resp.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    last_err = "invalid JSON object"
                    continue
                if not export_manifest_is_valid(payload):
                    last_err = "manifest missing rates"
                    continue
                return True, f"OK run_date={payload.get('run_date')!r}"
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code}"
        except Exception as exc:
            last_err = str(exc)
        if attempt < retries:
            time.sleep(0.5)
    return False, last_err


def run_http_probes(*, timeout: float, retries: int) -> tuple[bool, list[str]]:
    messages: list[str] = []
    all_ok = True
    for url in probe_urls():
        ok, detail = http_probe(url, timeout=timeout, retries=retries)
        messages.append(f"{url}: {detail}")
        if not ok:
            all_ok = False
    return all_ok, messages


def tailnet_ip() -> str:
    try:
        proc = subprocess.run(
            ["tailscale", "ip", "-4"],
            capture_output=True,
            text=True,
            shell=False,
            check=False,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return PI_TAILSCALE_HOST
    if proc.returncode == 0:
        lines = (proc.stdout or "").strip().splitlines()
        if lines:
            return lines[0].strip()
    return PI_TAILSCALE_HOST


def tcp_probe(host: str, port: int, *, timeout: float = 5.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def tailscale_journal_unhealthy() -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["journalctl", "-u", "tailscaled.service", "--since", f"{JOURNAL_LOOKBACK_SEC}s", "--no-pager", "-o", "cat"],
            capture_output=True,
            text=True,
            shell=False,
            check=False,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.SubprocessError) as exc:
        return False, f"journal unavailable ({exc})"
    if proc.returncode != 0:
        return False, "journal unavailable"
    text = (proc.stdout or "").lower()
    patterns = ("derp-5", "magicsock", "receiveipv4", "derp send", "connection reset")
    hits = [p for p in patterns if p in text]
    if hits:
        return True, f"journal patterns: {', '.join(hits)}"
    return False, "journal clean"


def tailscale_check_applicable() -> bool:
    try:
        proc = subprocess.run(
            ["systemctl", "list-unit-files", "tailscaled.service", "--no-pager"],
            capture_output=True,
            text=True,
            shell=False,
            check=False,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and "tailscaled.service" in (proc.stdout or "")


def check_tailscale(*, http_timeout: float, probe_application: bool = True) -> tuple[bool, list[str]]:
    messages: list[str] = []
    if not tailscale_check_applicable():
        messages.append("tailscale checks skipped (tailscaled unit not present)")
        return True, messages
    if not unit_is_active("tailscaled.service"):
        messages.append("tailscaled.service not active")
        return False, messages
    try:
        subprocess.run(["tailscale", "version"], capture_output=True, shell=False, check=False, timeout=5)
    except (FileNotFoundError, subprocess.SubprocessError):
        messages.append("tailscale CLI unavailable")
        return True, messages
    ip = tailnet_ip()
    messages.append(f"tailnet ip={ip}")
    tailnet_ok = False
    if tcp_probe(ip, 80, timeout=min(http_timeout, 8.0)):
        if not probe_application:
            messages.append("tailnet TCP :80 OK; application probe deferred during coordinated work")
            tailnet_ok = True
        else:
            ok, detail = http_probe(f"http://{ip}{PROBE_PATH}", timeout=http_timeout, retries=1)
            if ok:
                messages.append(f"tailnet HTTP: OK {detail}")
                tailnet_ok = True
            else:
                messages.append(f"tailnet HTTP failed: {detail}")
    else:
        messages.append(f"TCP :80 on {ip} failed")
    journal_bad, journal_detail = tailscale_journal_unhealthy()
    messages.append(f"journal: {journal_detail}")
    return tailnet_ok and not journal_bad, messages


def cooldown_elapsed(state: dict[str, Any], key: str, cooldown_sec: int) -> bool:
    raw = state.get(key)
    if not raw:
        return True
    try:
        last = datetime.fromisoformat(str(raw))
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return (_utc_now() - last).total_seconds() >= cooldown_sec


def cmd_check(args: argparse.Namespace) -> int:
    http_ok, http_msgs = run_http_probes(timeout=args.timeout, retries=args.retries)
    for line in http_msgs:
        print(f"pi_runtime_health: {line}")
    tail_ok: Optional[bool] = None
    if args.check_tailscale:
        tail_ok, tail_msgs = check_tailscale(http_timeout=args.timeout)
        for line in tail_msgs:
            print(f"pi_runtime_health: tailscale {line}")
    state = load_state()
    http_streak = 0 if http_ok else int(state.get("http_fail_streak") or 0) + 1
    tail_streak = (
        0 if tail_ok else int(state.get("tailscale_fail_streak") or 0) + 1
    ) if tail_ok is not None else state.get("tailscale_fail_streak")

    def _apply(current: dict[str, Any]) -> None:
        current["last_check_at"] = _utc_iso()
        current["http_fail_streak"] = 0 if http_ok else int(current.get("http_fail_streak") or 0) + 1
        if tail_ok is not None:
            current["tailscale_fail_streak"] = 0 if tail_ok else int(current.get("tailscale_fail_streak") or 0) + 1

    update_state(_apply)
    if http_ok and (tail_ok is None or tail_ok):
        print("pi_runtime_health: check OK")
        return EXIT_OK
    print(
        f"pi_runtime_health: check FAIL (http_streak={http_streak}, "
        f"tailscale_streak={tail_streak})",
        file=sys.stderr,
    )
    return EXIT_UNHEALTHY


def _production_activity_block_reason(*, include_ingest_lock: bool = True) -> str:
    # The shared lease below applies on every host; systemd and /proc are Pi-only.
    if not is_raspberry_pi():
        return ""
    try:
        # Lazy import keeps the health CLI independent of ingest module loading.
        from pi_cdr_recovery import recovery_block_reason

        return recovery_block_reason(REPO_ROOT, include_ingest_lock=include_ingest_lock)
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return "production_activity_unavailable"


def _guarded_dashboard_heal(
    *,
    dry_run: bool,
    on_healed: Optional[Callable[[dict[str, Any]], None]] = None,
) -> tuple[Optional[int], str]:
    """Serialize both service mutations with ingest, backup and deployment."""
    return _guarded_service_heal(restart_dashboard_and_nginx, dry_run=dry_run, on_healed=on_healed)


def _guarded_tailscale_heal(
    *,
    dry_run: bool,
    on_healed: Optional[Callable[[dict[str, Any]], None]] = None,
) -> tuple[Optional[int], str]:
    """Serialize host-wide recovery with every occupied queue claim."""
    try:
        with _queue_network_guard():
            return _guarded_service_heal(
                restart_tailscaled,
                dry_run=dry_run,
                role="runtime-health-network",
                on_healed=on_healed,
                queue_guarded=True,
            )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return None, "shared_queue_occupied_or_unavailable"


@contextmanager
def _queue_network_guard(*, timeout_seconds: float = 5.0):
    root = QUEUE_ROOT
    # Legacy hosts without a commissioned queue retain their native lease.
    if not is_raspberry_pi() or not root.exists() and not root.is_symlink():
        yield
        return
    from pi_shared_queue_store import Store

    store = Store(root)
    # Keep admission excluded throughout the mutation, so a job cannot start
    # between the ownership readback and the Tailscale restart.
    tx_kwargs = {"timeout_seconds": timeout_seconds} if "timeout_seconds" in inspect.signature(store.transaction).parameters else {}
    with store.transaction(**tx_kwargs) as state:
        if not store.reconcile(state) or any(job['state'] == 'running' for job in state['jobs']):
            raise RuntimeError('shared queue is occupied or ownership is unknown')
        yield


def _guarded_service_heal(
    restart,
    *,
    dry_run: bool,
    role: str = "runtime-health",
    on_healed: Optional[Callable[[dict[str, Any]], None]] = None,
    queue_guarded: bool = False,
) -> tuple[Optional[int], str]:
    reason = _production_activity_block_reason()
    if reason:
        return None, reason
    if dry_run:
        return restart(dry_run=True), ""
    try:
        with production_lock(data_state_root(REPO_ROOT) / "daily-ingest.lock", role):
            reason = _production_activity_block_reason(include_ingest_lock=False)
            if reason:
                return None, reason
            code = restart(dry_run=False)
            if code == 0 and on_healed is not None:
                try:
                    with ExitStack() as stack:
                        if not queue_guarded:
                            stack.enter_context(_queue_network_guard())
                        if not _production_activity_block_reason(include_ingest_lock=False):
                            current = load_state()
                            on_healed(current)
                            _write_state_unlocked(current)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                    pass
            return code, ""
    except (OSError, RuntimeError):
        return None, "production_lock_unavailable"


def _heal_http(args: argparse.Namespace, state: dict[str, Any]) -> tuple[bool, bool, str]:
    """A planned pause is deferred, never counted or recorded as a successful heal."""
    reason = _production_activity_block_reason()
    if reason:
        return False, False, reason
    http_ok, http_msgs = run_http_probes(timeout=args.timeout, retries=args.retries)
    for line in http_msgs:
        print(f"pi_runtime_health: {line}")
    reason = _production_activity_block_reason()
    if reason:
        return http_ok, False, reason
    previous_streak = int(state.get("http_fail_streak") or 0)
    state["http_fail_streak"] = 0 if http_ok else previous_streak + 1
    if http_ok or state["http_fail_streak"] < args.fail_threshold:
        return http_ok, False, ""
    if not cooldown_elapsed(state, "last_http_heal_at", args.heal_cooldown):
        print("pi_runtime_health: HTTP heal skipped (cooldown)", file=sys.stderr)
        return http_ok, False, ""
    def _record_http_heal(target: dict[str, Any]) -> None:
        target.pop("http_heal_deferred_reason", None)
        target["last_http_heal_at"] = _utc_iso()
        target["http_fail_streak"] = 0

    code, reason = _guarded_dashboard_heal(dry_run=args.dry_run, on_healed=_record_http_heal)
    if reason:
        state["http_fail_streak"] = previous_streak
        return http_ok, False, reason
    if code != 0:
        return False, False, ""
    _record_http_heal(state)
    if not args.dry_run:
        time.sleep(8)
        reason = _production_activity_block_reason()
        if reason:
            return False, True, reason
        http_ok, http_msgs = run_http_probes(timeout=args.timeout, retries=args.retries)
        for line in http_msgs:
            print(f"pi_runtime_health: post-heal {line}")
    return http_ok, True, ""


def cmd_heal(args: argparse.Namespace) -> int:
    state = load_state()
    state["last_check_at"] = _utc_iso()
    http_ok, healed, deferred_reason = _heal_http(args, state)
    if deferred_reason:
        state["http_heal_deferred_reason"] = deferred_reason
        state["last_http_heal_deferred_at"] = _utc_iso()
        print(f"pi_runtime_health: HTTP heal deferred ({deferred_reason})")
        tail_ok, tail_msgs = check_tailscale(http_timeout=args.timeout, probe_application=False)
    else:
        state.pop("http_heal_deferred_reason", None)
        tail_ok, tail_msgs = check_tailscale(http_timeout=args.timeout)
    for line in tail_msgs:
        print(f"pi_runtime_health: tailscale {line}")
    previous_tail_streak = int(state.get("tailscale_fail_streak") or 0)
    state["tailscale_fail_streak"] = 0 if tail_ok else previous_tail_streak + 1
    state.pop("tailscale_heal_deferred_reason", None)
    tail_deferred_reason = ""
    tail_streak = int(state.get("tailscale_fail_streak") or 0)
    if not tail_ok and tail_streak >= args.tailscale_fail_threshold:
        if cooldown_elapsed(state, "last_tailscale_heal_at", args.tailscale_heal_cooldown):
            def _record_tailscale_heal(target: dict[str, Any]) -> None:
                target.pop("tailscale_heal_deferred_reason", None)
                target["last_tailscale_heal_at"] = _utc_iso()
                target["tailscale_fail_streak"] = 0

            code, tail_deferred_reason = _guarded_tailscale_heal(
                dry_run=args.dry_run,
                on_healed=_record_tailscale_heal,
            )
            if tail_deferred_reason:
                state["tailscale_fail_streak"] = previous_tail_streak
                state["tailscale_heal_deferred_reason"] = tail_deferred_reason
                state["last_tailscale_heal_deferred_at"] = _utc_iso()
                print(f"pi_runtime_health: tailscale heal deferred ({tail_deferred_reason})")
            elif code != 0:
                update_state(lambda current: current.update(state))
                return EXIT_UNHEALTHY
            else:
                _record_tailscale_heal(state)
                healed = True
        else:
            print("pi_runtime_health: tailscale heal skipped (cooldown)", file=sys.stderr)
    patch: dict[str, Any] = {}
    for key in (
        "last_check_at",
        "http_fail_streak",
        "tailscale_fail_streak",
        "last_http_heal_at",
        "http_heal_deferred_reason",
        "last_http_heal_deferred_at",
        "last_tailscale_heal_at",
        "tailscale_heal_deferred_reason",
        "last_tailscale_heal_deferred_at",
    ):
        if key in state:
            patch[key] = state[key]

    def _merge_heal_state(current: dict[str, Any]) -> None:
        current.update(patch)
        if not deferred_reason:
            current.pop("http_heal_deferred_reason", None)
        if not tail_deferred_reason:
            current.pop("tailscale_heal_deferred_reason", None)

    update_state(_merge_heal_state)
    if tail_deferred_reason:
        print("pi_runtime_health: coordinated work active; tailscale heal deferred")
        return EXIT_OK
    if deferred_reason and tail_ok:
        print("pi_runtime_health: coordinated work active; dashboard heal deferred")
        return EXIT_OK
    if http_ok and tail_ok:
        print("pi_runtime_health: heal OK (healthy)")
        return EXIT_OK
    if healed:
        print("pi_runtime_health: heal applied; re-check on next timer tick")
        return EXIT_OK
    print("pi_runtime_health: still unhealthy (below heal threshold or cooldown)", file=sys.stderr)
    return EXIT_UNHEALTHY


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Pi runtime HTTP probes and self-heal.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--timeout", type=float, default=DEFAULT_PROBE_TIMEOUT_SEC)
    parser.add_argument("--retries", type=int, default=DEFAULT_PROBE_RETRIES)
    parser.add_argument("--fail-threshold", type=int, default=DEFAULT_FAIL_THRESHOLD)
    parser.add_argument("--tailscale-fail-threshold", type=int, default=DEFAULT_TAILSCALE_FAIL_THRESHOLD)
    parser.add_argument("--heal-cooldown", type=int, default=DEFAULT_HEAL_COOLDOWN_SEC)
    parser.add_argument("--tailscale-heal-cooldown", type=int, default=DEFAULT_TAILSCALE_HEAL_COOLDOWN_SEC)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--heal", action="store_true")
    parser.add_argument("--check-tailscale", action="store_true")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.heal:
        args.check_tailscale = True
    if args.check and not args.check_tailscale and not is_raspberry_pi():
        args.check_tailscale = False
    if args.check:
        return cmd_check(args)
    if args.heal:
        return cmd_heal(args)
    return EXIT_CONFIG


if __name__ == "__main__":
    sys.exit(main())
