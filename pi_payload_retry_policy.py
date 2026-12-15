"""Bound low-priority publication retries around the mandatory natural ingest."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import uuid
from contextlib import nullcontext
from datetime import datetime, time as daytime, timedelta, timezone
from pathlib import Path

from ar_local_ingest_schedule import DAILY_INGEST_TZ, maintenance_closes_at, maintenance_window_open
from ar_local_pi_runtime import data_state_root
from cdr_atomic import atomic_write_json, canonical_json_bytes
from cdr_file_lock import FileLock
from cdr_macro_refresh import REFRESH_TIMEOUT_SECONDS

# History rebuild, upload, bundle_sha256, and encrypted readback only.
# Measured 2026-12-14: bank-rate history inside build_and_publish_dual took 1403s
# of this 1800s child budget, then the same process was killed during macro refresh.
# Do not fold macro or the economic-outlook sidecar back into this clock. Raise it
# only when a later history-plus-upload-plus-readback run exceeds 1800s on purpose.
PAYLOAD_TIMEOUT_SECONDS = 30 * 60
CLEANUP_SECONDS = 45
# Macro refresh and the v2 product history + outlook have separate deadlines.
# On 15 Dec the 14 Dec v2 build started at 19:36:55 AEDT and its selector
# appeared at 19:44:41. The macro-only 180s allowance cannot cover that scan.
SIDECAR_DEADLINE_SECONDS = REFRESH_TIMEOUT_SECONDS
OUTLOOK_DEADLINE_SECONDS = 12 * 60
RETRY_BUDGET_SECONDS = (PAYLOAD_TIMEOUT_SECONDS + SIDECAR_DEADLINE_SECONDS
                        + OUTLOOK_DEADLINE_SECONDS + CLEANUP_SECONDS)
ATTEMPT_ID_ENV = "AR_LOCAL_PAYLOAD_ATTEMPT_ID"
RETRY_BASE_SECONDS = 60 * 60
RETRY_MAX_SECONDS = 6 * 60 * 60
RETRY_STATE_DIRECTORY = "app-payload-retries"


def payload_retry_window_reason(now_utc: datetime | None = None) -> str:
    now = now_utc or datetime.now(timezone.utc)
    local = now.astimezone(DAILY_INGEST_TZ)
    if not maintenance_window_open(local):
        from pi_daily_repair_admission import early_daily_allowed
        if not early_daily_allowed(now):
            return "protected_natural_ingest_window"
    closing = maintenance_closes_at(local)
    if (closing - local).total_seconds() < RETRY_BUDGET_SECONDS:
        return "insufficient_publication_window"
    return ""


def sidecar_window_reason(now_utc: datetime | None = None, *, needed_seconds: int | None = None) -> str:
    """Refuse post-proof work that would run into the quiet cutoff."""
    now = now_utc or datetime.now(timezone.utc)
    local = now.astimezone(DAILY_INGEST_TZ)
    if not maintenance_window_open(local):
        return "protected_natural_ingest_window"
    closing = maintenance_closes_at(local)
    needed = SIDECAR_DEADLINE_SECONDS + CLEANUP_SECONDS if needed_seconds is None else needed_seconds
    if (closing - local).total_seconds() < needed:
        return "insufficient_sidecar_window"
    return ""


def macro_result_is_sidecar_timeout(result: object) -> bool:
    """True when macro refresh hit TimeoutExpired or OSError."""
    if not isinstance(result, dict):
        return False
    status = str(result.get("status") or "")
    if status == "timeout":
        return True
    if status != "error":
        return False
    name = str(result.get("message") or "").rsplit(": ", 1)[-1].strip()
    if name == "TimeoutExpired":
        return True
    candidate = getattr(sys.modules["builtins"], name, None)
    return isinstance(candidate, type) and issubclass(candidate, OSError)


def _carry_previous(result: object, payload: dict) -> dict:
    if isinstance(result, dict) and result.get("previous_status"):
        payload["previous_status"] = result["previous_status"]
    return payload


def classify_macro_sidecar(result: object, error: BaseException | None = None) -> dict:
    """Record TimeoutExpired and OSError as one timeout sidecar result."""
    message = str(result.get("message") or "") if isinstance(result, dict) else ""
    timed_out = isinstance(error, (subprocess.TimeoutExpired, OSError)) or macro_result_is_sidecar_timeout(result)
    if timed_out:
        if not message and error is not None:
            message = type(error).__name__
        return _carry_previous(result, {"status": "timeout", "message": message or "timeout"})
    if not message and error is not None:
        message = type(error).__name__
    if not isinstance(result, dict):
        fallback = "error" if error is not None else "ok"
        return {"status": fallback, "message": message}
    fallback = "error" if error is not None else "ok"
    payload = {"status": str(result.get("status") or fallback), "message": message}
    return _carry_previous(result, payload)


def macro_sidecar_hold(result: object) -> str:
    """Return a hold status, or '' when this macro result may release the pin."""
    if not isinstance(result, dict):
        return "error"
    status = str(result.get("status") or "")
    previous = str(result.get("previous_status") or "")
    if status == "cooldown":
        if previous not in {"timeout", "error", "partial"}:
            return ""
        status = previous
    if status in {"", "ok"}:
        return ""
    if status == "timeout" or macro_result_is_sidecar_timeout(result):
        return "timeout"
    if status in {"error", "partial", "busy"}:
        return status
    return ""


def publication_source_key(pending: dict) -> str:
    # Failure reason/time can change while retrying the same immutable source.
    pointer = pending.get("pointer")
    source = pointer if isinstance(pointer, dict) and pointer else pending
    return hashlib.sha256(canonical_json_bytes(source)).hexdigest()


def publication_retry_candidates(pending: dict) -> list[dict]:
    """Keep the legacy head and every queued immutable pointer eligible to retry."""
    if not pending:
        return []
    result = [pending]
    seen = {publication_source_key(pending)}
    queued = pending.get("queued_pointers")
    for pointer in queued if isinstance(queued, list) else []:
        if not isinstance(pointer, dict) or not pointer:
            continue
        candidate = {"pointer": pointer}
        key = publication_source_key(candidate)
        if key not in seen:
            result.append(candidate)
            seen.add(key)
    return result


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("retry timestamp requires a timezone")
    return parsed.astimezone(timezone.utc)


def retry_state_path(repo_root: Path, source_key: str) -> Path:
    if len(source_key) != 64 or any(char not in "0123456789abcdef" for char in source_key):
        raise ValueError("invalid publication source key")
    return data_state_root(repo_root) / RETRY_STATE_DIRECTORY / f"{source_key}.json"


def _read_state(path: Path) -> dict:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or value.get("schema_version") != 1
            or not isinstance(value.get("source_key"), str)
            or not isinstance(value.get("attempts"), int) or value["attempts"] < 1):
        raise ValueError("invalid publication retry state")
    _timestamp(value["next_attempt_at"])
    return value


def retry_admission(repo_root: Path, pending: dict, *, now_utc: datetime | None = None,
                    reserve: bool = False) -> dict:
    """Reserve before spawning so a killed watchdog also observes a cooldown."""
    now = now_utc or datetime.now(timezone.utc)
    reason = payload_retry_window_reason(now)
    if reason:
        return {"status": "deferred", "reason": reason}
    source_key = publication_source_key(pending)
    path = retry_state_path(repo_root, source_key)
    with FileLock(path.with_suffix(".lock")) if reserve else nullcontext():
        try:
            previous = _read_state(path)
        except (OSError, ValueError, KeyError, TypeError):
            return {"status": "deferred", "reason": "publication_retry_state_unreadable"}
        if previous and previous.get("source_key") != source_key:
            return {"status": "deferred", "reason": "publication_retry_source_mismatch"}
        if previous and now < _timestamp(previous["next_attempt_at"]):
            return {"status": "deferred", "reason": "publication_retry_cooldown",
                    "next_attempt_at": previous["next_attempt_at"]}
        attempt = int(previous.get("attempts", 0)) + 1
        delay = min(RETRY_BASE_SECONDS * 2 ** min(attempt - 1, 3), RETRY_MAX_SECONDS)
        record = {"schema_version": 1, "source_key": source_key, "attempts": attempt,
                  "attempt_id": uuid.uuid4().hex, "status": "running",
                  "started_at": now.isoformat(), "cooldown_seconds": delay,
                  "next_attempt_at": (now + timedelta(
                      seconds=RETRY_BUDGET_SECONDS + delay)).isoformat()}
        if reserve:
            atomic_write_json(path, record)
        return {**record, "status": "ready"}


def finish_retry(repo_root: Path, reservation: dict, *, succeeded: bool,
                 reason: str = "", now_utc: datetime | None = None, held: bool = False) -> None:
    """Preserve a concurrent newer source reservation and back off from completion."""
    now = now_utc or datetime.now(timezone.utc)
    path = retry_state_path(repo_root, reservation["source_key"])
    with FileLock(path.with_suffix(".lock")):
        previous = _read_state(path)
        if previous.get("attempt_id") != reservation.get("attempt_id"):
            return
        status = "held" if held else "published" if succeeded else "failed"
        previous.update(status=status, reason=reason,
                        finished_at=now.isoformat(),
                        next_attempt_at=(now + timedelta(
                            seconds=previous["cooldown_seconds"])).isoformat())
        atomic_write_json(path, previous)
