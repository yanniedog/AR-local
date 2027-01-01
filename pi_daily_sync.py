"""Run the Raspberry Pi daily CDR ingest without changing deployed code."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from ar_local_backup_policy import atomic_replace_json, fsync_directory, utc_now
from ar_local_launcher_constants import DAILY_WORKER_COUNT
from ar_local_operation_lock import production_lock
from ar_local_pi_runtime import (
    data_runs_root,
    data_state_root,
    ensure_runtime_data_writable,
    is_raspberry_pi,
)
from ar_local_subprocess import run_checked
import app_payload_observation_gate as gate
from cdr_export_contract import contract_validation_cache, load_contract
from cdr_file_lock import FileLock
from cdr_finalization import verify_completion_marker
from cdr_macro_ingest import DEFAULT_STORE_PATH as DEFAULT_MACRO_STORE_PATH
from cdr_macro_refresh import refresh_macro_store
from pi_ingest_terminal import record_failure
from pi_payload_retry_policy import (
    ATTEMPT_ID_ENV, classify_macro_sidecar, macro_sidecar_hold, payload_retry_window_reason,
    publication_retry_candidates, publication_source_key,
)

REPO_ROOT = Path(__file__).resolve().parent
PENDING_PAYLOAD_FILENAME = "app-payload-publication-pending.json"
DASHBOARD_UNIT = "ar-local-dashboard.service"
DASHBOARD_CONTROL_TIMEOUT_SEC = 120

# Outcomes of maybe_publish_app_payload. "withheld" is a deliberate policy no-op
# (nothing was eligible to publish), so it neither raises a pending retry nor
# clears one an earlier day left behind; only a confirmed upload settles it.
# A verified same-day population successor can replace its own withheld intent,
# preserving the superseded record in an immutable policy receipt.
PUBLISH_PUBLISHED = "published"
PUBLISH_WITHHELD = "withheld"
PUBLISH_FAILED = "failed"
PUBLISH_SUPERSEDED = "superseded"
# Dated v1 verified; macro, outlook, or dates-index readback has not released the pin.
PUBLISH_HELD = "held"
DEFER_PAYLOAD_SIDECAR_ENV = "AR_LOCAL_DEFER_PAYLOAD_SIDECAR"
DATED_SETTLEMENT_FILENAME = "app-payload-dated-settlement.json"


def dated_settlement_path(repo_root: Path, source_key: str) -> Path:
    """One receipt per source so concurrent retries cannot replace each other."""
    if len(source_key) != 64 or any(char not in "0123456789abcdef" for char in source_key):
        raise ValueError("settlement source key must be a sha256 hex digest")
    stem = DATED_SETTLEMENT_FILENAME.removesuffix(".json")
    name = f"{stem}-{source_key}.json"
    return data_state_root(repo_root) / name
V2_SOURCE_FILENAME = "app-payload-v2-source.json"
# The publication policy itself lives in app_payload_observation_gate so the
# backfill path cannot drift away from it. Re-exported here because operators and
# tests have long referred to these names through pi_daily_sync.
PARTIAL_V1_MAX_FAILURE_RECORDS = gate.PARTIAL_V1_MAX_FAILURE_RECORDS
PARTIAL_V1_MAX_FAILURE_RATIO = gate.PARTIAL_V1_MAX_FAILURE_RATIO
PARTIAL_V1_MAX_PARTIAL_PROVIDER_RATIO = gate.PARTIAL_V1_MAX_PARTIAL_PROVIDER_RATIO


def refresh_economic_data(repo_root: Path) -> dict:
    """Source outages must not suppress or invalidate a completed bank capture."""
    try:
        result = refresh_macro_store(DEFAULT_MACRO_STORE_PATH, repo_root=repo_root)
    except Exception as error:
        result = {"status": "error", "message": type(error).__name__}
    print(f"[pi_daily_sync] macro refresh {json.dumps(result, sort_keys=True)}")
    return result


def pause_dashboard_for_ingest() -> bool:
    """Reserve dashboard preload memory for the mandatory Pi ingest."""
    if not is_raspberry_pi():
        return False
    try:
        result = subprocess.run(
            ["sudo", "systemctl", "stop", DASHBOARD_UNIT],
            check=False,
            shell=False,
            timeout=DASHBOARD_CONTROL_TIMEOUT_SEC,
        )
    except (FileNotFoundError, subprocess.SubprocessError) as exc:
        print(f"[pi_daily_sync] dashboard pause failed (non-fatal): {exc}", file=sys.stderr)
        return False
    if result.returncode != 0:
        print(
            f"[pi_daily_sync] dashboard pause failed (non-fatal) exit={result.returncode}",
            file=sys.stderr,
        )
        return False
    print("[pi_daily_sync] dashboard paused for daily ingest")
    return True


def resume_dashboard_after_ingest() -> None:
    """Best-effort dashboard recovery without changing ingest outcome."""
    try:
        result = subprocess.run(
            ["sudo", "systemctl", "start", DASHBOARD_UNIT],
            check=False,
            shell=False,
            timeout=DASHBOARD_CONTROL_TIMEOUT_SEC,
        )
    except (FileNotFoundError, subprocess.SubprocessError) as exc:
        print(f"[pi_daily_sync] dashboard resume failed (non-fatal): {exc}", file=sys.stderr)
        return
    if result.returncode != 0:
        print(
            f"[pi_daily_sync] dashboard resume failed (non-fatal) exit={result.returncode}",
            file=sys.stderr,
        )
        return
    print("[pi_daily_sync] dashboard resumed after daily ingest")


def v2_publication_allowed() -> bool:
    """V2 is plaintext-only today; preserve ciphertext-only mode when enabled."""
    return (os.environ.get("AR_LOCAL_PAYLOAD_ENC") or "").strip().lower() not in {
        "1",
        "true",
        "yes",
    }


def prune_payload_staging(out_dir: Path, manifest_name: str) -> int:
    """Remove stale staged assets while retaining the current manifest contract."""
    manifest_path = out_dir / manifest_name
    if not manifest_path.is_file():
        return 0
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        from app_payload_optional_assets import iter_payload_assets
        keep = {manifest_name}
        keep.update(
            str(entry.get("name"))
            for _, entry in iter_payload_assets(manifest)
            if isinstance(entry, dict) and entry.get("name")
        )
    except (OSError, ValueError, TypeError):
        return 0
    removed = 0
    for path in out_dir.iterdir():
        if path.is_file() and path.name not in keep:
            path.unlink()
            removed += 1
    return removed


class DailyIngestLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._context = None

    def __enter__(self) -> "DailyIngestLock":
        self._context = production_lock(self.path, "ingest")
        self._context.__enter__()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        context = self._context
        self._context = None
        if context is not None:
            context.__exit__(exc_type, exc, tb)


def _app_payload_enabled() -> bool:
    return os.environ.get("AR_LOCAL_APP_PAYLOAD", "").strip().lower() in ("1", "true", "yes", "on")


def _same_payload_revision(left: dict, right: dict) -> bool:
    if str(left.get("run_date") or "") != str(right.get("run_date") or ""):
        return False
    for namespace in ("bank_rate_history_catalogue", "bank_rate_history_catalogue_packed", "bank_rate_history_ready"):
        if namespace not in left and namespace not in right:
            continue
        from app_payload_optional_assets import iter_payload_assets
        try:
            a, b = (dict(iter_payload_assets(value)).get(namespace) for value in (left, right))
        except (ValueError, TypeError):
            return False
        if a is None or b is None or any(a.get(key) != b.get(key) for key in ("sha256", "bytes", "enc")):
            return False
    left_files = left.get("files") or {}
    right_files = right.get("files") or {}
    if left.get("payload_revision") or right.get("payload_revision"):
        if (left.get("payload_revision") != right.get("payload_revision")
                or left.get("source_observation") != right.get("source_observation")
                or set(left_files) != set(right_files)):
            return False
        kinds = tuple(left_files)
    else:
        kinds = ("core", "details")
    return all(
        str((left_files.get(kind) or {}).get("sha256") or "")
        and str((left_files.get(kind) or {}).get("sha256") or "")
        == str((right_files.get(kind) or {}).get("sha256") or "")
        for kind in kinds
    )


def queue_drive_backup(reason: str) -> None:
    """Record terminal evidence for the independent Pi backup queue."""
    try:
        from pi_drive_backup import request_backup

        request_backup(reason)
    except Exception as exc:  # backup status never changes the ingest outcome
        print(f"[pi_daily_sync] Drive backup queue failed: {exc}", file=sys.stderr)


def payload_publication_pending_path(repo_root: Path) -> Path:
    return data_state_root(repo_root) / PENDING_PAYLOAD_FILENAME


def payload_publication_pending(repo_root: Path) -> bool:
    return payload_publication_pending_path(repo_root).is_file()


def mark_payload_publication_pending(
    repo_root: Path, reason: str, pointer: Optional[dict] = None, *, allow_policy_supersession: bool = False
) -> None:
    # Late deterministic source checks use this existing lane concurrently with
    # the publisher. Serialize read/merge/write so neither request is lost.
    with FileLock(payload_publication_pending_path(repo_root).with_suffix('.lock')):
        _mark_payload_publication_pending(
            repo_root, reason, pointer, allow_policy_supersession=allow_policy_supersession
        )


def _mark_payload_publication_pending(
    repo_root: Path, reason: str, pointer: Optional[dict], *, allow_policy_supersession: bool = False
) -> None:
    """Record an outstanding upload, including *which* observation it was.

    The marker used to carry only a reason and a timestamp, so the retry could not
    tell which day had failed: it re-read ``latest-observation.json`` and
    republished whatever was current. When a later day was withheld by policy the
    retry returned "withheld" forever and the failed day never landed — that is how
    app-payload-latest sat two ingest cycles behind the dated releases on
    2026-08-15. Keeping the pointer lets the retry go back for the right day.
    """
    if isinstance(pointer, dict) and 'optional_product_evidence_intent' in pointer:
        from pi_product_evidence_intent import validate_pointer
        validate_pointer(pointer)
    path = payload_publication_pending_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = read_payload_publication_pending(repo_root)
    if path.exists() and not previous:
        raise ValueError('publication_pending_state_unreadable')
    record = {
        "reason": str(reason),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if isinstance(pointer, dict) and pointer:
        record["run_date"] = str(pointer.get("observation_date") or "")
        record["pointer"] = pointer
    if previous.get("pointer"):
        from pi_population_publication import supersede_population_pending
        replacement = (supersede_population_pending(data_state_root(repo_root),previous,pointer,record)
                       if allow_policy_supersession else None)
        if replacement is not None:
            record = replacement
            if any(key in previous for key in ('optional_candidate_pins','optional_product_evidence_intents')):
                from pi_product_evidence_intent import preserve_pending_references
                record = preserve_pending_references(previous, record)
        else:
            queued = list(previous.get("queued_pointers") or [])
            if pointer and pointer != previous["pointer"] and pointer not in queued:
                queued.append(pointer)
            record = {**previous, "queued_pointers": queued}
    atomic_replace_json(path, record)


def read_payload_publication_pending(repo_root: Path) -> dict:
    """The pending marker's contents ({} when absent or unreadable)."""
    try:
        payload = json.loads(
            payload_publication_pending_path(repo_root).read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def pending_publication_pointer(repo_root: Path) -> Optional[dict]:
    """The observation pointer a pending retry should republish, when recorded."""
    pointer = read_payload_publication_pending(repo_root).get("pointer")
    return pointer if isinstance(pointer, dict) and pointer else None


def clear_payload_publication_pending(repo_root: Path, pointer: Optional[dict] = None) -> None:
    """A successful upload settles only that observation, never other queued work."""
    with FileLock(payload_publication_pending_path(repo_root).with_suffix('.lock')):
        _clear_payload_publication_pending(repo_root, pointer)


def _clear_payload_publication_pending(repo_root: Path, pointer: Optional[dict]) -> None:
    path = payload_publication_pending_path(repo_root)
    record = read_payload_publication_pending(repo_root)
    queued = list(record.get("queued_pointers") or [])
    settled = pointer or record.get('pointer')
    if settled and (settled == record.get('pointer') or settled in queued) and any(
            key in record for key in ('optional_candidate_pins','optional_product_evidence_intents')):
        try:
            from pi_product_evidence_intent import settled_candidate_pin
            record = settled_candidate_pin(record, settled)
        except Exception as optional_error:
            # Optional metadata cannot keep an already published financial
            # observation pending. Preserve its original record for diagnosis;
            # no optional ready package is accepted through this failure path.
            try:
                import hashlib
                from cdr_atomic import atomic_write_json, canonical_json_bytes
                checksum = hashlib.sha256(canonical_json_bytes(record)).hexdigest()
                retained = path.parent / 'product-evidence-pending-errors' / (checksum + '.json')
                retained.parent.mkdir(exist_ok=True)
                if not retained.exists():
                    atomic_write_json(retained, record, create_once=True)
            except Exception:
                pass  # Diagnostic storage failure cannot reverse publication.
            print('[pi_daily_sync] optional pending cleanup failed reason=' + type(optional_error).__name__)
    if pointer and record.get("pointer") and record["pointer"] != pointer:
        record["queued_pointers"] = [item for item in queued if item != pointer]
        atomic_replace_json(path, record)
        return
    if queued:
        next_pointer = queued.pop(0)
        atomic_replace_json(path, {**record, "pointer": next_pointer,
                                  "run_date": next_pointer["observation_date"],
                                  "queued_pointers": queued})
    else:
        path.unlink(missing_ok=True)
        fsync_directory(path.parent)


def _run_post_proof_sidecars(repo_root: Path, exports: Path, manifest: dict,
                             payload_state: Path) -> str:
    """Refresh macro and v2 after dated proof. Return a hold reason, or ''."""
    import app_payload
    caught = None
    try:
        macro = refresh_economic_data(repo_root) or {}
    except (OSError, subprocess.SubprocessError) as error:
        print(f"[pi_daily_sync] macro refresh isolated error={type(error).__name__}",
              file=sys.stderr)
        if not isinstance(error, (subprocess.TimeoutExpired, OSError)):
            return "sidecar_oserror"
        caught = error
        macro = {}
    macro = classify_macro_sidecar(macro, caught)
    status = macro_sidecar_hold(macro)
    if status == "timeout":
        print("[pi_daily_sync] macro refresh isolated status=timeout", file=sys.stderr)
        return "sidecar_timeout"
    if status:
        print(f"[pi_daily_sync] macro refresh isolated status={status}", file=sys.stderr)
        return f"sidecar_{status}"
    try:
        v2_manifest, published_v2 = app_payload.build_and_publish_v2(
            exports, v1_manifest=manifest, out_dir=payload_state / "v2",
            economic_store_path=DEFAULT_MACRO_STORE_PATH,
        )
        pruned_v2 = prune_payload_staging(payload_state / "v2", app_payload.V2_MANIFEST_FILENAME)
        print(
            "[pi_daily_sync] app_payload v2 finished "
            f"run_date={v2_manifest.get('run_date', '')} "
            f"capabilities={v2_manifest.get('capabilities', [])} "
            f"published={published_v2} pruned_local_assets={pruned_v2} exit=0"
        )
        if not published_v2:
            return "sidecar_v2_not_confirmed"
    except (OSError, subprocess.SubprocessError) as error:
        print(f"[pi_daily_sync] economic outlook isolated error={type(error).__name__}",
              file=sys.stderr)
        if isinstance(error, (subprocess.TimeoutExpired, OSError)):
            return "sidecar_timeout"
        return "sidecar_oserror"
    except Exception as error:  # noqa: BLE001 - dated v1 is already verified
        print(f"[pi_daily_sync] economic outlook isolated error={type(error).__name__}",
              file=sys.stderr)
        return "sidecar_outlook"
    return ""


def _publication_source_key(pointer: Optional[dict]) -> str:
    if not isinstance(pointer, dict) or not pointer:
        return ""
    return publication_source_key({"pointer": pointer})


def _dates_index_readback_ok(repo_root: Path, run_date: str) -> bool:
    """True only after encrypted readback, not because the date is already indexed."""
    if not run_date:
        return False
    from app_payload_revisions import verified_public_head
    state = data_state_root(repo_root) / "app-payload" / "v1" / "revision-history"
    return verified_public_head(run_date, state_dir=state) is not None


def _write_deferred_v2_source(repo_root: Path, pointer: Optional[dict], manifest: dict,
                              v2_eligible: bool) -> None:
    atomic_replace_json(data_state_root(repo_root) / V2_SOURCE_FILENAME, {
        "attempt_id": os.environ.get(ATTEMPT_ID_ENV, ""),
        "exports_relative": str((pointer or {}).get("export_path") or ""),
        "v2_eligible": bool(v2_eligible),
        "v1_manifest": manifest,
    })


def _deferred_v2_eligible(repo_root: Path, attempt: str) -> bool:
    path = data_state_root(repo_root) / V2_SOURCE_FILENAME
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return False
    return (isinstance(blob, dict) and blob.get("attempt_id") == attempt
            and blob.get("v2_eligible") is True)


def _write_dated_settlement(repo_root: Path, *, run_date: str, source_key: str,
                            index_readback: bool) -> None:
    attempt = os.environ.get(ATTEMPT_ID_ENV, "")
    atomic_replace_json(dated_settlement_path(repo_root, source_key), {
        "schema_version": 1, "dated_verified": True, "run_date": run_date,
        "source_key": source_key, "attempt_id": attempt,
        "index_readback": bool(index_readback),
        "v2_eligible": _deferred_v2_eligible(repo_root, attempt),
    })


def release_publication_pin(repo_root: Path, outcome: str, pointer: Optional[dict],
                            *, source_key: str = "") -> str:
    """Advance the pending pin only after dates-index encrypted readback.

    The watchdog child records settlement and leaves the pin for the sidecar,
    which runs outside the history budget. A sidecar or readback failure keeps
    the current day pending and does not roll back the dated publish.
    """
    from app_payload_revisions import revision_mode_enabled
    if outcome == PUBLISH_SUPERSEDED:
        clear_payload_publication_pending(repo_root, pointer)
        return "cleared"
    if outcome not in {PUBLISH_PUBLISHED, PUBLISH_HELD}:
        return outcome
    day = str((pointer or {}).get("observation_date") or "")
    index_ok = not revision_mode_enabled() or _dates_index_readback_ok(repo_root, day)
    if os.environ.get(DEFER_PAYLOAD_SIDECAR_ENV) == "1":
        key = source_key or _publication_source_key(pointer)
        if not key or not day:
            print(f"[pi_daily_sync] dated publish verified; pending pin held "
                  f"reason=unresolved_observation run_date={day}", file=sys.stderr)
            return "held"
        _write_dated_settlement(repo_root, run_date=day, source_key=key,
                                index_readback=index_ok and outcome == PUBLISH_PUBLISHED)
        print(f"[pi_daily_sync] dated publish verified; sidecar deferred "
              f"run_date={day} index_readback={index_ok}")
        return "deferred"
    if outcome == PUBLISH_HELD or not index_ok:
        reason = "sidecar" if outcome == PUBLISH_HELD else "dates_index_readback_pending"
        print(f"[pi_daily_sync] dated publish verified; pending pin held "
              f"run_date={day} reason={reason}", file=sys.stderr)
        return "held"
    clear_payload_publication_pending(repo_root, pointer)
    return "cleared"


def _read_observation_pointer(state_dir: Path, name: str) -> dict:
    path = state_dir / "observation-pointers-v2" / name
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _exports_from_pointer(state_dir: Path, pointer: dict) -> Optional[Path]:
    relative = str(pointer.get("export_path") or "")
    if not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
        return None
    data_root = state_dir.parent.resolve()
    candidate = (data_root / relative).resolve()
    try:
        candidate.relative_to(data_root)
    except ValueError:
        return None
    return candidate if candidate.is_dir() else None


def _bounded_partial_v1_allowed(contract: dict) -> bool:
    """Allow a current v1 payload without mislabelling the observation complete."""
    return contract.get("observation_state") == "partial" and gate.publication_allowed(contract)[0]


def current_publication_pointer(repo_root: Path, *, evidence_delivery=None) -> dict:
    """The observation this run would publish: today's partial, else latest complete."""
    runtime_state = data_state_root(repo_root)
    latest_observation = _read_observation_pointer(
        runtime_state, "latest-observation.json"
    )
    pointer = (latest_observation if latest_observation.get("observation_state") == "partial"
               else _read_observation_pointer(runtime_state, "latest-complete.json"))
    if os.environ.get('AR_LOCAL_PUBLIC_RATES_PUBLISH', '0') == '1':
        from cdr_public_rates_runtime import enrich_publication_pointer
        try:
            pointer = enrich_publication_pointer(repo_root, pointer)
        except (OSError, ValueError, KeyError, TypeError) as error:
            # Missing pricing evidence cannot fail the completed bank ingest.
            # The publication worker fails closed and keeps its retry intent.
            print(f'[pi_daily_sync] public pricing pointer unavailable: {error}', file=sys.stderr)
    # Only explicit already-prepared callers enrich here. Ordinary optional
    # setup belongs inside the nonfatal publication boundary, after pending CAS.
    if evidence_delivery is not None:
        from pi_product_evidence_intent import enrich_pointer
        pointer = enrich_pointer(repo_root, pointer, delivery=evidence_delivery)
    return pointer


def _contract_from_completion(runtime_state: Path, completion: dict) -> dict:
    """Load the export contract a completion marker points at ({} when unusable)."""
    relative = str(completion.get("export_contract_path") or "")
    part = Path(relative)
    if not relative or part.is_absolute() or ".." in part.parts:
        return {}
    try:
        return load_contract(runtime_state / part)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


@contract_validation_cache()
def maybe_publish_app_payload(repo_root: Path, pointer: Optional[dict] = None, *, offer_capture_window=None) -> str:
    """Build + publish the mobile-app payload after a successful ingest.

    Opt-in (AR_LOCAL_APP_PAYLOAD=1) and strictly non-fatal: a publish failure must
    never fail the daily ingest. Publishing itself is token-gated inside
    app_payload (no GH_TOKEN -> builds locally and skips the upload).

    Returns one of PUBLISH_PUBLISHED / PUBLISH_WITHHELD / PUBLISH_FAILED. A build
    that never reached the release (no gh auth, a swallowed upload error, a live
    manifest that still does not match this revision) is PUBLISH_FAILED so the
    pending marker survives and the watchdog retries it, rather than being
    reported as success because no exception escaped.
    """
    if not _app_payload_enabled():
        return PUBLISH_WITHHELD
    try:
        import app_payload

        runtime_state = data_state_root(repo_root)
        if pointer is None:
            pointer = current_publication_pointer(repo_root)
        bounded_partial = pointer.get("observation_state") == "partial"
        exports = _exports_from_pointer(runtime_state, pointer)
        if exports is None:
            print(
                "[pi_daily_sync] app_payload promotion withheld "
                "reason=missing_or_invalid_observation_pointer"
            )
            return PUBLISH_WITHHELD
        observation_date = str(pointer.get("observation_date") or "")
        marker_relative = str(pointer.get("marker_path") or "")
        marker_part = Path(marker_relative)
        if (
            pointer.get("observation_state") not in {"complete", "partial"}
            or not marker_relative
            or marker_part.is_absolute()
            or ".." in marker_part.parts
        ):
            print(
                "[pi_daily_sync] app_payload promotion withheld "
                "reason=invalid_observation_pointer"
            )
            return PUBLISH_WITHHELD
        completion_marker = runtime_state / marker_part
        try:
            completion = json.loads(completion_marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            completion = {}
        if not verify_completion_marker(completion, runtime_state, observation_date):
            print(
                "[pi_daily_sync] app_payload promotion withheld "
                f"run_date={observation_date or 'unknown'} "
                "reason=unverified_completion_marker"
            )
            return PUBLISH_WITHHELD
        # Loaded for every path, not just the partial one: its coverage block is the
        # audited provider accounting the payload must advertise.
        contract = _contract_from_completion(runtime_state, completion)
        if bounded_partial:
            if not _bounded_partial_v1_allowed(contract):
                print(
                    "[pi_daily_sync] app_payload promotion withheld "
                    f"run_date={observation_date} observation_state=partial "
                    "reason=outside_bounded_v1_policy"
                )
                return PUBLISH_WITHHELD
            policy = gate.publication_allowed(contract)[1]
            from app_payload_source_verification import verify_reconciled_source
            if not verify_reconciled_source(runtime_state, exports, observation_date, contract):
                print("[pi_daily_sync] app_payload promotion withheld reason=unverified_reconciled_source")
                return PUBLISH_WITHHELD
            qualifier = {"reconciled_partial": "reconciled",
                         "retained_partial": "retained"}.get(policy, "bounded")
            print(
                f"[pi_daily_sync] app_payload {qualifier} partial v1 promotion "
                f"run_date={observation_date} "
                f"policy={policy} "
                f"nonblocking_authentication_failures={gate.authentication_exclusions(contract)['failure_records']}"
            )
        elif (
            completion.get("finalization_schema_version") == 2
            and completion.get("observation_state") != "complete"
        ):
            print(
                "[pi_daily_sync] app_payload promotion withheld "
                f"run_date={observation_date} "
                f"observation_state={completion.get('observation_state', 'unknown')}"
            )
            # Withholding an incomplete candidate is a successful policy outcome,
            # not a publication failure that the watchdog should retry forever.
            return PUBLISH_WITHHELD
        payload_state = runtime_state / "app-payload"
        pricing_kwargs = {}
        if os.environ.get('AR_LOCAL_PUBLIC_RATES_PUBLISH', '0') == '1':
            from cdr_public_rates_runtime import publication_kwargs
            pricing_kwargs = publication_kwargs(repo_root, contract, pointer)
        # Optional capture, configuration and package validation run only after
        # verified financial publication. Even a retained claimed-ready package
        # must use the separate revision/retry route, never gate today's rates.
        offer_source = None
        if offer_capture_window is not None:
            from app_payload_offer_journal import admitted_selected_offer_source
            offer_source = admitted_selected_offer_source(runtime_state, exports, observation_date, contract,
                                                          capture_window=offer_capture_window)
        print(f"[pi_daily_sync] app_payload publish starting exports={exports}")
        manifest, published_dated, published_latest = app_payload.build_and_publish_dual(
            exports,
            state_dir=payload_state / "v1",
            contract_coverage=gate.contract_coverage(contract),
            source_observation={key: contract[key] for key in (
                "generation_id", "observation_date", "observation_state", "contract_digest", "source_path"
            ) if key in contract},
            **pricing_kwargs,
            **({"offer_source": offer_source} if offer_source is not None else {}),
        )
        pruned_v1 = sum(
            prune_payload_staging(payload_state / "v1" / folder, "manifest.json")
            for folder in ("v1-dated", "v1-latest")
        )
        run_date = str(manifest.get("run_date") or "")
        dated_tag = app_payload.dated_tag(run_date)
        core_name = manifest.get("files", {}).get("core", {}).get("name", "")
        details_name = manifest.get("files", {}).get("details", {}).get("name", "")
        state = "published" if (published_dated or published_latest) else "built_or_skipped"
        print(
            f"[pi_daily_sync] app_payload publish finished run_date={run_date} "
            f"dated_tag={dated_tag} published_dated={published_dated} "
            f"published_latest={published_latest} state={state} "
            f"core={core_name} details={details_name} exit=0"
            f" pruned_local_assets={pruned_v1}"
        )
        # Neither published_dated nor published_latest is a reliable success signal on
        # its own: publish_payload returns False (never raises) when gh auth is
        # missing or the live manifest check errors, and build_and_publish_dual
        # swallows a failed dated upload. The rolling app-payload-latest manifest is
        # what the mobile app actually polls, so confirm against it.
        v2_eligible = published_latest
        rolling_superseded = False
        rolling_confirmed = published_latest
        if not v2_eligible:
            try:
                live_status, live_v1 = app_payload._live_manifest_status(
                    app_payload.DEFAULT_REPO, app_payload.DEFAULT_TAG
                )
                if live_status == "present" and live_v1 is not None:
                    v2_eligible = _same_payload_revision(manifest, live_v1)
                    rolling_confirmed = v2_eligible
                    # A backfill may legitimately hold a newer run_date on the
                    # rolling tag; that is a correct skip, not a lost upload.
                    rolling_superseded = not v2_eligible and (
                        str(live_v1.get("run_date") or "") > run_date
                    )
            except Exception as live_exc:  # noqa: BLE001 - optional sidecar check
                print(
                    "[pi_daily_sync] app_payload v2 skipped "
                    f"reason=v1_revision_check_failed error={live_exc!r}"
                )
        dated_confirmed = published_dated
        if not dated_confirmed:
            try:
                dated_status, live_dated = app_payload._live_manifest_status(
                    app_payload.DEFAULT_REPO, dated_tag
                )
                dated_confirmed = (dated_status == "present" and isinstance(live_dated, dict)
                                   and _same_payload_revision(manifest, live_dated))
            except Exception as dated_exc:  # noqa: BLE001 - keep publication retry pending
                print(f"[pi_daily_sync] dated revision check failed error={dated_exc!r}")
        outcome = (
            PUBLISH_PUBLISHED
            if dated_confirmed and (rolling_confirmed or rolling_superseded)
            else PUBLISH_FAILED
        )
        publication_failure_reason = ("rolling_manifest_not_confirmed" if dated_confirmed
                                      else "dated_manifest_not_confirmed")
        post_proof_hold = ""
        defer_sidecar = os.environ.get(DEFER_PAYLOAD_SIDECAR_ENV) == "1"
        if v2_eligible and not v2_publication_allowed():
            print(
                "[pi_daily_sync] app_payload v2 skipped "
                "reason=payload_encryption_enabled_plaintext_v2_forbidden"
            )
        elif v2_eligible and not defer_sidecar and outcome == PUBLISH_PUBLISHED:
            # Macro and the economic outlook run after the dated proof. Their
            # failure must not un-publish that proof or share its deadline.
            post_proof_hold = _run_post_proof_sidecars(
                repo_root, exports, manifest, payload_state)
        from app_payload_revisions import revision_mode_enabled

        if (published_dated or published_latest) and not revision_mode_enabled():
            try:
                runs_root = data_runs_root(repo_root)
                app_payload.refresh_dates_index(
                    runs_root, out_dir=payload_state / "v1-dates-index"
                )
            except Exception as idx_exc:  # noqa: BLE001 - dated proof stays settled
                post_proof_hold = post_proof_hold or "dates_index"
                print(
                    f"[pi_daily_sync] app_payload dates-index refresh failed "
                    f"(dated publish preserved) error={idx_exc!r}"
                )
        if post_proof_hold and outcome == PUBLISH_PUBLISHED:
            print(
                "[pi_daily_sync] dated publish verified; pending pin held "
                f"run_date={run_date} reason={post_proof_hold}",
                file=sys.stderr,
            )
            return PUBLISH_HELD
        if outcome != PUBLISH_PUBLISHED:
            print(
                "[pi_daily_sync] app_payload publication incomplete "
                f"run_date={run_date} published_dated={published_dated} "
                f"published_latest={published_latest} "
                f"reason={publication_failure_reason} (retry pending)",
                file=sys.stderr,
            )
        elif rolling_confirmed and pricing_kwargs:
            from cdr_public_rates_runtime import acknowledge_warning_publication
            acknowledge_warning_publication(pricing_kwargs['public_rates_root'], manifest)
        if outcome == PUBLISH_PUBLISHED:
            # Preparation is separate from this frozen financial transaction.
            # A setup failure cannot undo success or skip terminal backup.
            try:
                from pi_product_evidence_dispatch import enqueue_after_financial
                optional_queue = enqueue_after_financial(repo_root, manifest)
                if optional_queue.get('status') != 'disabled':
                    print('[pi_daily_sync] optional evidence preparation ' + json.dumps(optional_queue, sort_keys=True))
            except Exception as optional_error:
                print('[pi_daily_sync] optional evidence enqueue failed reason=' + type(optional_error).__name__)
        if defer_sidecar and outcome == PUBLISH_PUBLISHED:
            _write_deferred_v2_source(
                repo_root, pointer, manifest, bool(v2_eligible and v2_publication_allowed()))
        return outcome
    except Exception as exc:  # noqa: BLE001 - never fail the ingest on payload errors
        if os.environ.get('AR_LOCAL_PUBLIC_RATES_PUBLISH', '0') == '1':
            from cdr_public_rates_runtime import PublicPricingSourcePending, SupersededCandidate
            if isinstance(exc, PublicPricingSourcePending):
                print(f'[pi_daily_sync] pricing publication deferred reason={exc}')
                return PUBLISH_WITHHELD
            if isinstance(exc, SupersededCandidate):
                print('[pi_daily_sync] public pricing retry settled reason=public_pricing_candidate_superseded')
                return PUBLISH_SUPERSEDED
        print(f"[pi_daily_sync] app_payload publish failed (non-fatal) error={exc!r} exit=0")
        return PUBLISH_FAILED


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Pi daily ingest without changing either production checkout."
    )
    parser.add_argument(
        "--skip-git-sync",
        action="store_true",
        help="Compatibility no-op; ingest never changes production checkouts.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Forward --force to cdr_daily.py, ignoring today's completion marker.",
    )
    parser.add_argument(
        "--resume-same-day",
        action="store_true",
        help="Fill coverage gaps using verified source responses from today's selected observation.",
    )
    parser.add_argument("--quality-recapture", action="store_true", help="Full current-day recapture after a verified quality repair; requires --force.")
    parser.add_argument("--manual-ingest", action="store_true", help="Apply the legacy manual-service window and full lifetime reserve.")
    parser.add_argument("--date", default="", help="Run date YYYY-MM-DD; defaults to cdr_daily.py local date.")
    parser.add_argument("--banks-only", action="store_true", help="Run the daily banking ingest only.")
    parser.add_argument(
        "--publish-existing-payload",
        action="store_true",
        help="Retry a pending app-payload publication from existing exports without ingesting.",
    )
    parser.add_argument("--publication-source-key", help="Bind a watchdog retry to its admitted queued observation.")
    parser.add_argument("--final-gap-generation", help="Capture only outstanding gaps from today's primary")
    parser.add_argument('--final-gap-reservation', help='Capture reservation containing the positive probe identities')
    args = parser.parse_args(argv)
    if args.publication_source_key and (
        not args.publish_existing_payload or len(args.publication_source_key) != 64
        or any(c not in "0123456789abcdef" for c in args.publication_source_key)
    ):
        parser.error("--publication-source-key requires a SHA-256 and --publish-existing-payload")
    if bool(args.final_gap_generation) != bool(args.final_gap_reservation):
        parser.error('final gap capture requires both a generation and a reservation')
    if args.final_gap_generation and not args.resume_same_day:
        parser.error("--final-gap-generation requires --resume-same-day")
    if args.resume_same_day and not args.force:
        parser.error("--resume-same-day requires --force")
    if args.quality_recapture and (not args.force or args.resume_same_day):
        parser.error("--quality-recapture requires --force and cannot reuse --resume-same-day")
    if args.manual_ingest and (not args.force or args.quality_recapture or args.resume_same_day):
        parser.error("--manual-ingest requires --force and cannot use a bounded recovery mode")
    if args.publish_existing_payload and (args.force or args.date or args.banks_only):
        parser.error("--publish-existing-payload cannot be combined with ingest options")
    return args


def main(argv: Optional[list[str]] = None) -> int:
    effective_argv = list(argv) if argv is not None else sys.argv[1:]
    args = parse_args(effective_argv)
    from pi_manual_ingest_window import manual_service, require_window
    manual = args.manual_ingest or manual_service()
    if manual:
        require_window()
    exact_command = shlex.join([sys.executable, str(Path(__file__).resolve()), *effective_argv])
    ensure_runtime_data_writable(REPO_ROOT)
    if args.publish_existing_payload and (reason := payload_retry_window_reason()):
        print(f"[pi_daily_sync] app_payload retry deferred reason={reason}", flush=True)
        return 0
    lock_path = data_state_root(REPO_ROOT) / "daily-ingest.lock"
    try:
        lock_context = DailyIngestLock(lock_path)
        with lock_context:
            if manual:
                require_window()  # Recheck after queue admission and lock acquisition.
            if getattr(args, "resume_same_day", False) or getattr(args, "quality_recapture", False):
                from pi_cdr_recovery import assert_recovery_start_safe

                assert_recovery_start_safe(REPO_ROOT)
            if getattr(args, "quality_recapture", False):
                from pi_cdr_quality_repair import verify_candidate

                verify_candidate(REPO_ROOT, os.environ.get("AR_LOCAL_QUALITY_EXPECTED_COMMIT", ""))
                if payload_publication_pending(REPO_ROOT):
                    raise RuntimeError("pending publication must settle before quality recapture")
                today = datetime.now(ZoneInfo("Australia/Hobart")).date().isoformat()
                if args.date and args.date != today:
                    raise RuntimeError("quality recapture can only capture the actual current day")
            if args.publish_existing_payload:
                if reason := payload_retry_window_reason():
                    print(f"[pi_daily_sync] app_payload retry deferred reason={reason}", flush=True)
                    return 0
                if not payload_publication_pending(REPO_ROOT):
                    print("[pi_daily_sync] app_payload retry skipped reason=no_pending_marker")
                elif not _app_payload_enabled():
                    print(
                        "[pi_daily_sync] app_payload retry remains pending "
                        "reason=publication_disabled",
                        file=sys.stderr,
                    )
                else:
                    # Retry the observation that actually failed, when the marker
                    # names one; only an unrecorded (pre-upgrade) marker falls back
                    # to whatever is current.
                    pending_pointer = pending_publication_pointer(REPO_ROOT)
                    if args.publication_source_key:
                        candidates = publication_retry_candidates(read_payload_publication_pending(REPO_ROOT))
                        selected = next((item for item in candidates if
                                         publication_source_key(item) == args.publication_source_key), None)
                        if selected is None:
                            print("[pi_daily_sync] retry deferred reason=source_no_longer_pending", flush=True)
                            return 0
                        pending_pointer = selected.get("pointer")
                    if not pending_pointer:
                        pending_pointer = current_publication_pointer(REPO_ROOT) or None
                    outcome = maybe_publish_app_payload(REPO_ROOT, pending_pointer)
                    disposition = release_publication_pin(
                        REPO_ROOT, outcome, pending_pointer,
                        source_key=str(args.publication_source_key or ""))
                    if disposition == "cleared":
                        # A killed older publisher must not strand a newer finalized
                        # capture whose wrapper never reached publication intent.
                        current = current_publication_pointer(REPO_ROOT)
                        if current and current != pending_pointer:
                            mark_payload_publication_pending(REPO_ROOT, "newer_capture", current)
                        if outcome == PUBLISH_PUBLISHED:
                            queue_drive_backup("repair-publication")
                            print("[pi_daily_sync] app_payload retry completed")
                        else:
                            print('[pi_daily_sync] superseded pricing retry removed; current candidate remains queued')
                    else:
                        # Withheld keeps the marker too: nothing reached the release,
                        # so the upload is still outstanding for the next attempt.
                        print(
                            "[pi_daily_sync] app_payload retry remains pending "
                            f"reason={outcome}",
                            file=sys.stderr,
                        )
                return 0
            sector_args: list[str] = []
            if args.banks_only:
                sector_args = ["--banks-only"]
            force_args = ["--force"] if args.force else []
            resume_args = ["--resume-same-day"] if getattr(args, "resume_same_day", False) else []
            if args.final_gap_generation:
                resume_args.extend(["--final-gap-generation", args.final_gap_generation,
                                    "--final-gap-reservation", args.final_gap_reservation])
            date_args = ["--date", args.date] if args.date else []
            run_date = args.date or datetime.now(ZoneInfo("Australia/Hobart")).date().isoformat()
            ingest_started_at = utc_now()
            # Establish a genuinely empty, prospective initial-capture window
            # under the existing ingest lock, before the actual daily child.
            offer_capture_window = None
            if (not manual and not args.date and not args.force and not getattr(args, "resume_same_day", False)
                    and not getattr(args, "quality_recapture", False) and not args.final_gap_generation
                    and run_date >= "2027-01-03"
                    and run_date == datetime.now(ZoneInfo("Australia/Hobart")).date().isoformat()):
                from app_payload_offer_journal import prepare_initial_capture_offer
                offer_capture_window = prepare_initial_capture_offer(data_state_root(REPO_ROOT), run_date)
            dashboard_paused = pause_dashboard_for_ingest()
            try:
                try:
                    run_checked(
                        [
                            sys.executable,
                            str(REPO_ROOT / "cdr_daily.py"),
                            "--workers",
                            str(DAILY_WORKER_COUNT),
                            "--archive-failed-ram-stage",
                            *sector_args,
                            *force_args,
                            *resume_args,
                            *date_args,
                        ],
                        cwd=REPO_ROOT,
                    )
                    if offer_capture_window is not None and not offer_capture_window.complete():
                        offer_capture_window = None
                except Exception as exc:
                    try:
                        record_path = record_failure(
                            REPO_ROOT,
                            data_state_root(REPO_ROOT),
                            run_date,
                            os.environ.get("USER", "unknown"),
                            exact_command,
                            ingest_started_at,
                            exc,
                        )
                        print(f"[pi_daily_sync] terminal failure recorded path={record_path}", file=sys.stderr)
                    except Exception as record_exc:
                        print(f"[pi_daily_sync] terminal failure record failed: {record_exc}", file=sys.stderr)
                    queue_drive_backup("terminal-ingest-failure")
                    raise
            finally:
                if dashboard_paused:
                    resume_dashboard_after_ingest()
                if not args.final_gap_generation:
                    refresh_economic_data(REPO_ROOT)
            if _app_payload_enabled():
                pointer = current_publication_pointer(REPO_ROOT)
                # Commit retry intent BEFORE expensive work; SIGKILL/timeout cannot
                # otherwise execute the exception path that used to create it.
                mark_payload_publication_pending(REPO_ROOT, "publication_started", pointer,
                                                  allow_policy_supersession=True)
                # A successful child return alone is not a new capture proof.
                # The selected offer admission independently verifies the newly
                # finalized generation, initial event, and target request times.
                outcome = maybe_publish_app_payload(REPO_ROOT, pointer or None,
                    **({"offer_capture_window": offer_capture_window} if offer_capture_window is not None else {}))
                disposition = release_publication_pin(REPO_ROOT, outcome, pointer)
                if disposition == "cleared" and outcome == PUBLISH_SUPERSEDED:
                    current = current_publication_pointer(REPO_ROOT)
                    if current and current != pointer:
                        mark_payload_publication_pending(REPO_ROOT, 'public_pricing_source_changed', current)
                elif outcome == PUBLISH_FAILED:
                    mark_payload_publication_pending(
                        REPO_ROOT, "publish_failed", pointer
                    )
                elif payload_publication_pending(REPO_ROOT):
                    # Today withheld by policy, but an earlier day's upload never
                    # landed. Keep that marker so the watchdog keeps retrying.
                    print(
                        "[pi_daily_sync] app_payload remains pending "
                        "reason=withheld_this_run",
                        file=sys.stderr,
                    )
            elif payload_publication_pending(REPO_ROOT):
                print(
                    "[pi_daily_sync] app_payload remains pending "
                    "reason=publication_disabled",
                    file=sys.stderr,
                )
            queue_drive_backup("terminal-ingest")
    except RuntimeError as exc:
        if str(exc).startswith("production lock"):
            print(f"pi_daily_sync: {exc}")
            return 75
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
