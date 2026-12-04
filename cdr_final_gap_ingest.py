"""Collect only unresolved primary-observation gaps into a seeded same-day revision."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from cdr_atomic import atomic_write_json
from cdr_export_contract import read_json
from cdr_ingest_recovery import MAX_RETAINED_FAILURE_BYTES, _read_failures, _reconcile, _write_failures
from cdr_ingest_support import allocate_bank_dir, collect_register_snapshot
from cdr_observation_selection import (
    load_pointer_observation, provider_directories, safe_child, selected_observation,
)
from cdr_population_recovery import population_recovery_requests
from cdr_raw_attempt_journal import RawAttemptJournal, new_session_id
from cdr_recovery_queue import request_key
from cdr_reuse_identity import captured_provider_directories
from cdr_same_day_reuse import MANIFEST_PATH, _journal_events


def primary_observation(state, day, selected):
    """Revisions cannot authorize gaps absent from the day's immutable primary."""
    name = f"{day}.done.json"
    if selected["pointer"]["marker_path"] == name:
        return selected
    marker = json.loads(safe_child(state, name).read_bytes())
    generation = marker["generation_id"]
    contract = json.loads(safe_child(state, marker["export_contract_path"]).read_bytes())
    return load_pointer_observation(state, {
        "marker_path": name, "generation_id": generation, "observation_date": day,
        "observation_state": marker["observation_state"], "export_path": contract["source_path"],
        "ledger_event_digest": marker["ledger_event_digest"],
    })


def requests_for(observation):
    status = observation["status"]
    providers = captured_provider_directories(status, provider_directories(status))
    requests = status.get("unresolved_requests")
    if not isinstance(requests, list):
        raise ValueError("missing dated gap inventory")
    return [*requests, *population_recovery_requests(observation, providers)]


def provider_gaps(rows):
    result = {}
    for row in rows:
        uid, name = row["provider_uid"], row["provider_dir"]
        if not uid or not name:
            raise ValueError("missing gap provider identity")
        pid = row.get("product_id")
        phase = row["phase"]
        if phase not in {"products_index", "product_detail", "classification_detail"} or (
                not pid and phase != "products_index"):
            raise ValueError("invalid gap request scope")
        result.setdefault((uid, name), set()).add(pid or None)
    return result


def gap_scope(primary, current):
    """An index gap can cover previously undiscoverable products at that holder."""
    old, new = provider_gaps(primary), provider_gaps(current)
    scope = {}
    for identity in old.keys() & new.keys():
        before, after = old[identity], new[identity]
        ids = before & after
        if None in before:
            ids = after
        elif None in after:
            ids = before
        if ids:
            scope[identity[1]] = None if None in ids else sorted(ids)
    return scope


def original_failures(status):
    expected = status.get('unresolved_requests_source_sha256')
    journal = status.get("terminal_failure_journal")
    if journal is None:
        recovery = status.get('recovery') or {}
        journal = recovery.get('initial_failure_journal', '')
        if not isinstance(journal, str) or len(journal.encode()) > MAX_RETAINED_FAILURE_BYTES:
            raise ValueError('terminal failure source exceeds its evidence bound')
        initial_hash = hashlib.sha256(journal.encode()).hexdigest()
        if initial_hash != expected and initial_hash == recovery.get('initial_failure_sha256'):
            # The preceding producer kept the initial bytes and a digest of the
            # terminal file. The dated inventory can select candidate lines,
            # but only the terminal digest can establish their exact contents.
            targets = {(r['provider_dir'], r['phase'], r.get('product_id') or '')
                       for r in status.get('unresolved_requests') or []}
            candidates = []
            for line in journal.splitlines():
                if line.strip():
                    row = json.loads(line)
                    if (row.get('bank'), row.get('phase'), row.get('product_id') or '') in targets:
                        candidates.append(line + '\n')
            journal = ''.join(candidates)
    if not isinstance(journal, str) or hashlib.sha256(journal.encode()).hexdigest() != expected:
        raise ValueError("terminal failures cannot be reconciled to selected source")
    rows = [json.loads(line) for line in journal.splitlines() if line.strip()]
    if len(rows) != status["total"] or any(not row.get("bank") for row in rows):
        raise ValueError("incomplete terminal failure attribution")
    return rows


def capture_deadline(day):
    local = datetime.now(timezone.utc).astimezone(ZoneInfo("Australia/Hobart"))
    if local.date().isoformat() != day or local.hour != 23:
        raise ValueError("final gap capture requires the current Hobart date at 23:00–23:59")
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    remaining = (midnight - local).total_seconds() - 90
    if remaining < 60:
        raise ValueError("insufficient time before local midnight")
    return time.monotonic() + remaining


def verified_register(journal, previous):
    from cdr_provider_participation_evidence import provider_uid

    snapshot = collect_register_snapshot(timeout=12, max_retries=1, sleep_ms=40,
                                         holders_filter=None, attempt_journal=journal)
    seen = set()
    work = [(brand, allocate_bank_dir(brand["brand_name"], brand["legal_entity_name"],
                                      brand["endpoint_url"], seen)) for brand in snapshot.banking_brands]
    if not snapshot.register_provenance_complete or set(previous) != {name for _, name in work}:
        raise ValueError("register scope changed since the selected observation")
    for brand, name in work:
        unavailable = brand.get("prd_availability") == "UNAVAILABLE"
        if (provider_uid(brand) != previous[name]["provider_uid"]
                or unavailable != (previous[name].get("prd_availability") == "UNAVAILABLE")):
            raise ValueError("provider identity or participation changed since the selected observation")
    return snapshot, work


def reconcile_failures(banks, before, after, provider, excluded_ids):
    reconciled = _reconcile(banks, before, after, provider)
    if excluded_ids:
        def protected(row):
            return row['bank'] == provider and row.get('product_id') in excluded_ids

        reconciled = [row for row in reconciled if not protected(row)] + [row for row in before if protected(row)]
    # An empty or partial listing cannot establish recovery of an index gap.
    index = banks / "_holders" / provider / "_products-index" / "diagnostics.json"
    diagnostic = json.loads(index.read_bytes()) if index.is_file() else {}
    if not (diagnostic.get("pagination_complete") and diagnostic.get("unique_products", 0) > 0):
        for row in before:
            if row["bank"] == provider and row.get("phase") == "products_index" and row not in reconciled:
                reconciled.append(row)
    return reconciled


def approved_targets(state, day, selected, primary, reservation_id):
    if not isinstance(reservation_id, str) or not re.fullmatch(r'[0-9a-f]{32}', reservation_id):
        raise ValueError('invalid final gap reservation ID')
    path = safe_child(state, f'cdr-recovery-v1/{day}/{reservation_id}.reserved.json')
    if path.with_name(reservation_id + '.result.json').exists():
        raise ValueError('final gap capture reservation has already finished')
    reservation = read_json(path, max_bytes=64 * 1024)
    if (reservation.get('schema_version') != 1 or reservation.get('kind') != 'capture'
            or reservation.get('reservation_id') != reservation_id or reservation.get('run_date') != day
            or reservation.get('generation_id') != selected['contract']['generation_id']
            or reservation.get('final_gap_event_digest') != selected['event']['event_digest']):
        raise ValueError('final gap reservation differs from the selected source')
    proofs = reservation['proofs']
    if not proofs or any(proof.get('ok') is not True for proof in proofs):
        raise ValueError('final gap reservation lacks positive probes')
    keys = {proof['request_key'] for proof in proofs}
    current = requests_for(selected)
    approved = [row for row in current if request_key(row) in keys]
    if {request_key(row) for row in approved} != keys:
        raise ValueError('final gap reservation differs from the dated requests')
    scope = gap_scope(requests_for(primary), approved)
    approved_products = {(row['provider_dir'], row.get('product_id')) for row in approved}
    excluded = {}
    for row in current:
        if row.get('product_id') and (row['provider_dir'], row['product_id']) not in approved_products:
            excluded.setdefault(row['provider_dir'], set()).add(row['product_id'])
    return scope, excluded


def capture_targets(banks, state, day, generation, reservation_id):
    manifest = json.loads((banks / MANIFEST_PATH).read_bytes())
    selected = selected_observation(state, day)
    if (not selected or selected["contract"]["generation_id"] != generation
            or manifest["baseline"]["ledger_event_digest"] != selected["event"]["event_digest"]):
        raise ValueError("evening capture source changed")
    primary = primary_observation(state, day, selected)
    scope, excluded = approved_targets(state, day, selected, primary, reservation_id)
    if not scope:
        raise ValueError("no remaining primary gaps")
    if selected["status"].get("failure_provenance_complete") is not True:
        raise ValueError("cannot carry incomplete failure evidence into evening revision")
    return manifest, primary['contract']['generation_id'], selected['status'], scope, excluded


def collect_holders(banks, work, scope, excluded, failures, journal, deadline):
    from cdr_ingest_lib import ingest_brand

    log = banks / "failures.jsonl"
    _write_failures(log, failures)
    for brand, name in work:
        holder = banks / "_holders" / name
        holder.mkdir(parents=True, exist_ok=True)
        atomic_write_json(holder / "_register-brand.json", brand)
        if name not in scope or brand.get("prd_availability") == "UNAVAILABLE" or time.monotonic() >= deadline:
            continue
        ids = scope[name]
        ingest_brand(brand, date_root=banks, resume=True, sleep_ms=40, timeout=12,
                     max_retries=1, max_pages=None, max_products=None, fetch_unknown_detail=True,
                     bank_dir_name=name, detail_workers=2, log=print, attempt_journal=journal,
                     allowed_product_ids=None if ids is None else set(ids),
                     excluded_product_ids=excluded.get(name), deadline=deadline)
        # Only a positively captured detail or a complete index can retire a
        # recorded failure. Unrelated failures survive with their original fields.
        failures = reconcile_failures(banks, failures, _read_failures(log), name, excluded.get(name))
        _write_failures(log, failures)


def collect(run_root: Path, state: Path, day: str, generation: str, reservation_id: str):
    from cdr_ingest_lib import _persist_ingest_status

    banks = run_root / 'banks'
    manifest, primary, parent, scope, excluded = capture_targets(banks, state, day, generation, reservation_id)
    failures = original_failures(parent)
    journal = RawAttemptJournal(run_root / '_raw-attempt-journals-v1', new_session_id())
    deadline = capture_deadline(day)
    snapshot, work = verified_register(journal, provider_directories(parent))
    collect_holders(banks, work, scope, excluded, failures, journal, deadline)
    if datetime.now(timezone.utc).astimezone(ZoneInfo("Australia/Hobart")).date().isoformat() != day:
        raise ValueError("evening capture crossed local midnight")
    status = _persist_ingest_status(banks_root=banks, run_root=run_root, snapshot=snapshot,
                                   bank_work=work, attempt_journal=journal)
    # Status persistence has verified the completed journal. A holder can run
    # out of time before its first HTTP attempt, even after passing the scope check.
    contacted = {event["context"]["provider"] for event in _journal_events(journal)
                 if event["context"].get("provider")}
    if not contacted.issubset(scope):
        raise ValueError("evening journal contains an out-of-scope provider")
    for row in status["provider_states"]:
        name = row["provider_dir"]
        if name not in contacted:
            row["same_day_source_generation"] = generation
            status["index_diagnostics"][name] = parent["index_diagnostics"].get(name, {"available": False})
    manifest["final_gap_pass"] = {"primary_generation": primary, "reservation_id": reservation_id,
                                  "excluded_product_ids": {name: sorted(ids) for name, ids in excluded.items() if ids},
                                  "targets": scope, "providers_contacted": sorted(contacted),
                                  "providers_attempted": len(contacted)}
    # Additive recovery: all original products retain their verified body and
    # timestamp. A changed evening list cannot authorize withdrawals in this pass.
    # The common reconciler rechecks every seed and the fresh journal before finalization.
    atomic_write_json(banks / MANIFEST_PATH, manifest)
    atomic_write_json(banks / "ingest-status.json", status)
