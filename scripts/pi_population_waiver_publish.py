#!/usr/bin/env python3
"""Publish withheld daily payloads over an operator-waived policy gate.

Operator decisions (repository owner):
- 2026-11-06: observations withheld *only* by ``unverified_provider_population``
  may be published (``--policy population``).
- 2026-11-07: a GitHub payload must exist for every observed date. The CDR source
  data for past dates no longer exists upstream; the Pi's retained capture is the
  only copy. Any policy verdict may be waived (``--policy all``) so the best
  retained capture is published with its coverage disclosed in the payload.

Integrity is never waived. This runner reuses the production checkout's own daily
publication path (``pi_daily_sync.maybe_publish_app_payload``), so the sealed
contract/ledger/marker binding, payload format, revision coordination,
encryption, the dates index and the pending-marker queue behave exactly as on a
natural daily retry. The one change is a scoped wrapper around
``app_payload_observation_gate.publication_allowed`` that admits a refused
verdict only for the authorised dates and the exact contract digests pinned by
the preceding report, and records a receipt for each waived publication.

``--inventory`` lists every finalized ledger generation for a date with its
coverage so the most complete retained capture can be confirmed. ``--report``
and ``--inventory`` write nothing. Run inside a bounded systemd unit as the daily
service user with the daily service environment (the workflow does this).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

WAIVED = "unverified_provider_population"
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
DIGEST = re.compile(r"[0-9a-f]{64}")
APP_REPO = "yanniedog/AR-local"
APP_DATA_HOST = "ar-app-data.jkokavec.workers.dev"
AUTHORITY = {
    "population": "repository owner, 2026-11-06 (population verdict only)",
    "all": "repository owner, 2026-11-07 (payload for every observed date)",
}


def emit(**row):
    print("WAIVER " + json.dumps(row, sort_keys=True), flush=True)


def policy_without_population(gate, contract):
    """``publication_allowed`` after its population check, on the original contract.

    The contract is never modified: its sealed source-generation and contract
    digests cover ``coverage``, and the reconciled-partial policy re-verifies
    them, so a stripped copy would fail integrity rather than policy. These are
    the production gate's own predicates, in its own order.
    """
    state = str(contract.get("observation_state") or "unknown")
    if state == "complete":
        return True, "complete"
    if state == "partial":
        if gate.bounded_partial_v1_allowed(contract):
            if gate.authentication_exclusions(contract)["failure_records"]:
                return True, "bounded_partial_with_nonblocking_authentication"
            return True, "bounded_partial"
        if gate.reconciled_partial_v1_allowed(contract):
            return True, "reconciled_partial"
        return False, "outside_bounded_v1_policy"
    return False, f"observation_state={state}"


def classify(gate, contract, policy="population"):
    """(decision, detail) for one contract under the operator waiver."""
    allowed, reason = gate.publication_allowed(contract)
    if allowed:
        return "admitted", reason
    if policy == "all":
        return "waivable", "operator_waived_all:" + reason
    if reason != WAIVED:
        return "refused", reason
    inner_allowed, inner = policy_without_population(gate, contract)
    return ("waivable", inner) if inner_allowed else ("refused", WAIVED + "+" + inner)


def sealed_status_intact(source, exports, contract):
    """Integrity half of ``reconciled_failure_statuses``: bytes match the seal."""
    import hashlib
    descriptors = [a for a in contract.get("artifacts") or []
                   if isinstance(a, dict) and a.get("path") == "ingest-status.json"]
    if not descriptors:
        return True
    if len(descriptors) != 1:
        return False
    descriptor = descriptors[0]
    try:
        size = descriptor["bytes"]
        if type(size) is not int or not 0 < size <= 8 * 1024 * 1024:
            return False
        with source._within(exports, "ingest-status.json").open("rb") as stream:
            raw = stream.read(size + 1)
        return len(raw) == size and hashlib.sha256(raw).hexdigest() == descriptor["sha256"]
    except (KeyError, OSError, ValueError, TypeError):
        return False


def uploaded_files(files, assets, overhead):
    """Match every declared alias file, not just any older core for that day."""
    if not isinstance(files, dict) or not {"core", "details"} <= files.keys():
        return False
    if not isinstance(assets, list) or any(not isinstance(a, dict) for a in assets):
        raise ValueError("invalid release inventory")
    sizes = {a["name"]: a["size"] for a in assets if a.get("state") == "uploaded"}
    if (len(sizes) != len(assets) or type(sizes.get("manifest.json")) is not int
            or sizes["manifest.json"] <= 0):
        return False
    for entry in files.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            return False
        size = entry.get("bytes")
        if (type(size) is not int or size <= 0
                or sizes.get(entry["name"]) != size + overhead):
            return False
    return True


def alias_matches_selection(raw, manifest, head):
    """Only a confirmed older revision is repairable. Unknown ordering stops the pass."""
    from app_payload_revisions_state import bundle_sha256, revision_tag
    identity = manifest.get("payload_revision")
    if not isinstance(identity, dict) or identity.get("schema_version") != 1:
        raise ValueError("indexed publication alias lacks a revision")
    revision = identity.get("revision")
    if manifest.get("tag") != revision_tag(manifest["run_date"], revision):
        raise ValueError("publication alias tag differs from its revision")
    if revision < head["revision"]:
        bundle = bundle_sha256(manifest)
        if identity.get("bundle_sha256") != bundle or identity.get("generation_id") != "sha256-" + bundle:
            raise ValueError("older publication alias has inconsistent identity")
        return False
    if (revision != head["revision"]
            or identity.get("generation_id") != head["generation_id"]
            or identity.get("bundle_sha256") != head["bundle_sha256"]
            or hashlib.sha256(raw).hexdigest() != head["manifest_sha256"]):
        raise ValueError("publication alias conflicts with selected revision")
    return True


def dated_release_complete(day, *, readback=False, expected_head=None):
    """Scan exact uploaded names and sizes. Authenticate bytes on the due day and after repair."""
    from app_payload import DEFAULT_REPO, dated_tag
    from app_payload_bundle_identity import consumer_numbers_compatible
    from app_payload_revisions_github import GitHubRevisionStore
    from app_payload_revisions_state import decode_document, validate_manifest
    from release_transport import OVERHEAD
    tag = dated_tag(day)
    store = GitHubRevisionStore(DEFAULT_REPO)
    raw = store.read(tag, "manifest.json", 4 * 1024 * 1024, require_encrypted=True)
    if raw is None:
        return False
    live = decode_document(raw)
    if live.get("run_date") != day:
        raise ValueError("cannot verify dated release")
    if expected_head is not None and not alias_matches_selection(raw, live, expected_head):
        return False
    if not isinstance(live.get("files"), dict) or not {"core", "details"} <= live["files"].keys():
        return False
    validate_manifest(live)
    if not consumer_numbers_compatible(live):
        return False
    release = json.loads(store._run(["api", f"repos/{DEFAULT_REPO}/releases/tags/{tag}"]).stdout)
    if release.get("tag_name") != tag:
        raise ValueError("dated release identity differs")
    if not uploaded_files(live["files"], release.get("assets"), OVERHEAD):
        return False
    if readback:
        for kind in ("core", "details"):
            entry = live["files"][kind]
            raw = store.read(tag, entry["name"], entry["bytes"], require_encrypted=True)
            if raw is None or len(raw) != entry["bytes"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                return False
    return True


def due_date(now):
    """Latest 01:00 Hobart capture past its 90-minute publication grace."""
    if now.tzinfo is None:
        raise ValueError("publication check requires an aware timestamp")
    local = (now.astimezone(timezone.utc) - timedelta(minutes=90)).astimezone(ZoneInfo("Australia/Hobart"))
    return local.date() - timedelta(days=int(local.hour < 1))


def rolling_behind(day, result):
    """Only confirmed stale control documents justify replaying an existing date."""
    if result.get("manifest_error") or result.get("dates_index_error"):
        raise ValueError("cannot verify rolling publication")
    stamps = (result.get("manifest_run_date"), result.get("dates_index_latest_date"))
    if any(not isinstance(value, str) or date.fromisoformat(value).isoformat() != value
           or value > day for value in stamps):
        raise ValueError("unexpected rolling publication date")
    return day in indexed_gaps(result) or any(value < day for value in stamps)


def indexed_gaps(result):
    gaps = result.get("missing_dates")
    if not isinstance(gaps, list) or any(calendar_day(d) is None for d in gaps):
        raise ValueError("invalid index gap list")
    return set(gaps)


def due_needs_recovery(day, controls):
    behind = rolling_behind(day, controls)
    head = controls.get("revision_heads", {}).get(day)
    if behind and head is None:
        return True
    complete = dated_release_complete(day, readback=True, expected_head=head)
    return behind or controls.get("rolling_alias_stale") is True or not complete


def scan_controls(day):
    """Capture exact revision heads in the same authenticated freshness reads."""
    from app_payload import DEFAULT_REPO
    from app_payload_revisions_github import GitHubRevisionStore
    from app_payload_revisions_state import decode_document
    from pi_payload_freshness import MAX_DOCUMENT_BYTES, check_publication, configured_publication_urls
    store = GitHubRevisionStore(DEFAULT_REPO)
    manifest_url, index_url = configured_publication_urls()
    documents = {}

    def fetch(url):
        raw = store.read_url(url, MAX_DOCUMENT_BYTES, require_encrypted=True)
        if raw is None:
            raise ValueError("publication control missing")
        document = decode_document(raw)
        documents[url] = (raw, document)
        return document

    controls = check_publication(day, manifest_url=manifest_url, index_url=index_url, fetch=fetch)
    rolling_behind(day, controls)  # Never act on unavailable, invalid or future controls.
    heads = documents[index_url][1].get("revision_heads", {})
    controls["revision_heads"] = heads
    if controls["manifest_run_date"] == day and day in heads:
        controls["rolling_alias_stale"] = not alias_matches_selection(*documents[manifest_url], heads[day])
    return controls


def scan_window(since, due, phase):
    start = date.fromisoformat(since)
    stop = due - timedelta(days=int(phase == "history"))
    if phase == "current":
        start = max(start, due)
    return start, stop


def calendar_day(value):
    if isinstance(value, str) and DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def scan_dates(daily, retry, repo, since, due, phase):
    """The due date gets its own bounded report before the historical scan."""
    start, stop = scan_window(since, due, phase)
    controls = scan_controls(due.isoformat())
    gaps = indexed_gaps(controls)
    first = calendar_day(controls.get("dates_index_first_date"))
    if first is None:
        raise ValueError("missing index start date")
    pending = daily.read_payload_publication_pending(repo)
    selected = set()
    for candidate in retry.publication_retry_candidates(pending):
        pointer = candidate.get("pointer")
        day = pointer.get("observation_date") if isinstance(pointer, dict) else None
        parsed = calendar_day(day)
        if parsed is not None and start <= parsed <= stop:
            selected.add(day)
    day = start
    while day <= stop:
        key = day.isoformat()
        if key not in selected:
            missing = day < first or key in gaps
            if not missing and day == due:
                missing = due_needs_recovery(key, controls)
            elif not missing:
                missing = not dated_release_complete(key, expected_head=controls["revision_heads"].get(key))
            if missing:
                selected.add(key)
        day += timedelta(days=1)
    return sorted(selected, key=lambda key: (key != due.isoformat(), key))


def completeness(contract):
    """Sort key: most complete retained capture first (higher is better)."""
    coverage = contract.get("coverage") or {}
    number = lambda key: coverage.get(key) if type(coverage.get(key)) is int else 0  # noqa: E731
    return (contract.get("observation_state") == "complete", number("eligible_rate_rows"),
            number("products_discovered"), -number("failure_records"),
            -len(coverage.get("provider_population_unverified") or []),
            str(contract.get("generation_id") or ""))


def ledger_candidates(state, day, load_contract, load_pointer_observation):
    """Verified (pointer, contract) pairs for every finalized ledger generation.

    The pointer is built exactly as pi_cdr_selection_recovery builds one and is
    then verified by load_pointer_observation (marker, event, contract binding).
    """
    found = []
    for path in sorted((state / "ledger-v2" / "events" / day).glob("*.json")):
        try:
            event = json.loads(path.read_bytes())
            contract = load_contract((state.resolve() / event["contract_path"]).resolve())
            pointer = {"schema_version": 2, "observation_date": day,
                       "generation_id": contract["generation_id"],
                       "observation_state": contract["observation_state"],
                       "ledger_event_digest": event.get("event_digest"),
                       "marker_path": contract.get("completion_marker_path"),
                       "export_path": contract.get("source_path")}
            found.append((pointer, load_pointer_observation(state, pointer)["contract"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def candidates_by_date(daily, retry, repo, dates):
    pending = daily.read_payload_publication_pending(repo)
    found = {}
    for candidate in retry.publication_retry_candidates(pending):
        pointer = candidate.get("pointer")
        day = pointer.get("observation_date") if isinstance(pointer, dict) else None
        if calendar_day(day) is not None and day in dates:
            found.setdefault(pointer["observation_date"], []).append(pointer)
    return found


def coverage_summary(contract):
    coverage = contract.get("coverage") or {}
    states = {}
    for provider in contract.get("provider_states") or []:
        states[str(provider.get("state"))] = states.get(str(provider.get("state")), 0) + 1
    keys = ("providers_attempted", "products_discovered", "eligible_rate_rows", "failure_records")
    return dict({key: coverage.get(key) for key in keys},
                provider_states=states,
                unverified_providers=len(coverage.get("provider_population_unverified") or []))


def inventory(state, gate, day, pending_ids, load_contract, verify_event):
    """Every finalized generation for ``day`` with its coverage (read-only).

    Each event passes the ledger's own verification (stored-event identity and
    contract binding) before its contract is summarised.
    """
    rows = []
    for path in sorted((state / "ledger-v2" / "events" / day).glob("*.json")):
        event = {"generation_id": path.stem}
        try:
            raw = json.loads(path.read_bytes())
            if not isinstance(raw, dict):
                raise ValueError("ledger event is not an object")
            event = verify_event(state, raw)
            contract = load_contract((state.resolve() / event["contract_path"]).resolve())
            allowed, reason = gate.publication_allowed(contract)
            rows.append(dict(date=day, inventory=event.get("generation_id"),
                             event_type=event.get("event_type"),
                             observation_state=contract.get("observation_state"),
                             pending=event.get("generation_id") in pending_ids,
                             gate=reason, admitted=allowed, **coverage_summary(contract)))
        except (OSError, ValueError, KeyError) as error:
            rows.append(dict(date=day, inventory=event.get("generation_id"), error=str(error)[:200]))
    return rows


def verify_delivery_asset(kind, path, entry, deadline):
    """Stream exactly the authenticated descriptor bytes, without credentials or redirects."""
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ValueError("app delivery deadline exceeded")
    # Direct HTTPS has no implicit proxy, netrc, cookie jar or redirect handler.
    # Allow the service's 20-second upstream fetch before timing out locally.
    connection = HTTPSConnection(APP_DATA_HOST, timeout=min(25, remaining))
    size, digest = entry["bytes"], hashlib.sha256()
    try:
        connection.request("GET", path, headers={"Accept-Encoding": "identity"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"app delivery {kind} HTTP {response.status}")
            declared = response.getheader("Content-Length")
            if ((declared is not None and declared != str(size))
                    or response.getheader("Content-Encoding", "identity").lower() != "identity"):
                raise ValueError(f"app delivery {kind} unexpected size or encoding")
            count = 0
            while count <= size:
                if monotonic() >= deadline:
                    raise ValueError("app delivery deadline exceeded")
                chunk = response.read1(min(65536, size + 1 - count))
                if not chunk:
                    break
                digest.update(chunk)
                count += len(chunk)
            if monotonic() >= deadline:
                raise ValueError("app delivery deadline exceeded")
            if count != size or digest.hexdigest() != entry["sha256"]:
                raise ValueError(f"app delivery {kind} failed size or SHA-256 verification")
    except (HTTPException, OSError) as exc:
        raise ValueError(f"app delivery {kind} unavailable ({type(exc).__name__})") from None
    finally:
        connection.close()


def verify_app_delivery(manifest, day, revision, deadline):
    """Match AR-app automaticDataUrl for the selected immutable core and details."""
    from app_payload_network_budget import CORE_MAX_BYTES, DETAILS_MAX_BYTES
    from app_payload_revisions_state import revision_tag
    tag = revision_tag(day, revision)
    if manifest.get("repo") != APP_REPO or manifest.get("tag") != tag:
        raise ValueError("selected manifest is outside the app release")
    targets = []
    for kind, limit in (("core", CORE_MAX_BYTES), ("details", DETAILS_MAX_BYTES)):
        entry = manifest["files"][kind]
        sha, size = entry.get("sha256"), entry.get("bytes")
        if (not isinstance(sha, str) or not DIGEST.fullmatch(sha)
                or type(size) is not int or not 0 < size <= limit):
            raise ValueError(f"invalid app delivery {kind} descriptor")
        name = f"{kind}-{day}-{sha[:12]}.json.gz" + (".enc" if "enc" in entry else "")
        if (entry.get("name") != name
                or entry.get("url") != f"https://github.com/{APP_REPO}/releases/download/{tag}/{name}"):
            raise ValueError(f"invalid app delivery {kind} identity")
        targets.append((kind, f"/v1/release/{tag}/{name}", entry))
    for kind, path, entry in targets:
        verify_delivery_asset(kind, path, entry, deadline)


def verify_current(day, since):
    """Bind rolling, selected and dated manifests before verifying immutable app delivery."""
    import publication_status as status
    from app_payload_bundle_identity import consumer_numbers_compatible
    from app_payload_common import DEFAULT_REPO
    from app_payload_revisions_github import GitHubRevisionStore
    from app_payload_revisions_state import validate_index, validate_manifest
    from app_payload_secure_upload import decode_public_bytes
    from pi_payload_freshness import missing_calendar_dates
    if DEFAULT_REPO != APP_REPO:
        raise ValueError("publication repository differs from the app release source")
    # Stay inside the workflow's 180-second unit, including the last socket timeout.
    deadline = monotonic() + 150
    store = GitHubRevisionStore(DEFAULT_REPO)
    receipt = status.validate(store.read_wire_url(store.url(status.TAG, status.NAME), 4096))
    if receipt["run_date"] != day:
        raise ValueError("public receipt stale")
    urls = status.urls(store, receipt)
    documents = {}
    for key, url in urls.items():
        wire = store.read_wire_url(url, status.LIMIT)
        expected = receipt["assets"][key]
        if (wire is None or len(wire) != expected["bytes"]
                or hashlib.sha256(wire).hexdigest() != expected["sha256"]):
            raise ValueError("public document differs from receipt")
        documents[key] = decode_public_bytes(wire, status.LIMIT, require_encrypted=True)
    manifest = json.loads(documents["manifest"])
    index = json.loads(documents["index"])
    validate_manifest(manifest)
    validate_index(index, repo=DEFAULT_REPO)
    head = index["revision_heads"].get(day, {})
    if (manifest["run_date"] != day or index["latest_date"] != day
            or documents["selected"] != documents["manifest"]
            or manifest["payload_revision"]["revision"] != receipt["revision"]
            or head.get("revision") != receipt["revision"]
            or head.get("manifest_url") != urls["selected"]
            or head.get("manifest_sha256") != hashlib.sha256(documents["selected"]).hexdigest()):
        raise ValueError("rolling manifest, selected revision and dates index disagree")
    if index["dates"][0] > since or any(d >= since for d in missing_calendar_dates(index["dates"], day)):
        raise ValueError("authorised publication dates missing from the index")
    if not consumer_numbers_compatible(manifest):
        raise ValueError("selected manifest contains numbers unsupported by the app")
    if not dated_release_complete(day, readback=True, expected_head=head):
        raise ValueError("incomplete due dated release")
    # Delivery outages need operator attention, never a new publication intent.
    verify_app_delivery(manifest, day, receipt["revision"], min(deadline, monotonic() + 55))
    emit(date=day, result="VERIFIED", revision=receipt["revision"])


def publish_one(daily, retry, repo, state, policy, item):
    from cdr_atomic import atomic_write_json
    day, pointer, digest, decision, detail, source_kind, others = item
    admission = retry.retry_admission(repo, {"pointer": pointer}, reserve=True)
    if admission["status"] != "ready":
        emit(date=day, result="DEFERRED", reason=admission.get("reason", "retry_not_ready"))
        return False
    succeeded, reason = False, "publication_interrupted"
    try:
        outcome = daily.maybe_publish_app_payload(repo, pointer)
        emit(date=day, result=outcome, contract_digest=digest, decision=decision)
        if outcome != daily.PUBLISH_PUBLISHED:
            reason = "publication_not_confirmed"
            return False
        if not dated_release_complete(day, readback=True):
            reason = "dated_release_incomplete"
            emit(date=day, result="DATED_RELEASE_INCOMPLETE", detail="pointer kept pending")
            return False
        if decision == "waivable":
            # Record the waiver before releasing any original intent.
            receipt = {
                "schema_version": 1, "reason": "operator_waived_" + policy,
                "authority": AUTHORITY[policy],
                "observation_date": day, "contract_digest": digest,
                "generation_id": pointer.get("generation_id"),
                "waived_verdict": detail, "pointer": pointer, "source": source_kind,
                "published_at": datetime.now(timezone.utc).isoformat(),
            }
            receipt_path = state / "population-waiver-publications-v1" / f"{digest}.json"
            if not receipt_path.exists():
                atomic_write_json(receipt_path, receipt, create_once=True)
        if source_kind == "pending":
            daily.clear_payload_publication_pending(repo, pointer)
        for queued in others:
            if retry.retry_admission(repo, {"pointer": queued}, reserve=False)["status"] == "ready":
                daily.clear_payload_publication_pending(repo, queued)
        succeeded, reason = True, ""
        return True
    finally:
        retry.finish_retry(repo, admission, succeeded=succeeded, reason=reason)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--date", action="append", default=[])
    parser.add_argument("--pending-since", metavar="DATE",
                        help="scan pending and missing releases through the latest due Hobart day")
    parser.add_argument("--daily-pass", choices=("current", "history"),
                        help="split the scheduled report so historical work cannot delay today")
    parser.add_argument("--expected-digest", help="bind a single publication to its report digest")
    parser.add_argument("--policy", choices=sorted(AUTHORITY), default="population")
    parser.add_argument("--ledger-fallback", action="store_true",
                        help="serve a date with no pending pointer from its best verified ledger generation"
                             " (implied by --pending-since)")
    parser.add_argument("--allow-digest", action="append", default=[],
                        help="publish mode: date=contract_digest admitted by the gate report")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inventory", action="store_true")
    mode.add_argument("--report", action="store_true")
    mode.add_argument("--publish", action="store_true")
    mode.add_argument("--verify-current", action="store_true")
    args = parser.parse_args(argv)
    if args.verify_current and (not args.pending_since or args.date):
        parser.error("--verify-current requires --pending-since without explicit dates")
    if args.daily_pass and (not args.report or not args.pending_since or args.date):
        parser.error("--daily-pass requires --report --pending-since without explicit dates")
    if args.expected_digest is not None and (not args.publish or len(args.date) != 1
            or args.pending_since or not DIGEST.fullmatch(args.expected_digest)):
        parser.error("--expected-digest requires --publish with a single date and a SHA256")
    dates = sorted(set(args.date))
    if (not all(calendar_day(d) for d in dates)
            or (args.pending_since is not None and calendar_day(args.pending_since) is None)):
        parser.error("dates must be YYYY-MM-DD")
    if not dates and not args.pending_since:
        parser.error("give --date and/or --pending-since")
    allowed_digests = {}
    for item in args.allow_digest:
        day, _, digest = item.partition("=")
        if not calendar_day(day) or not DIGEST.fullmatch(digest) or (
                day not in dates and not (args.pending_since and day >= args.pending_since)):
            parser.error("--allow-digest must be DATE=SHA256 for a requested date")
        allowed_digests[day] = digest
    repo = args.repo.resolve()
    sys.path.insert(0, str(repo))

    import app_payload_observation_gate as gate
    import pi_daily_sync as daily
    import pi_payload_retry_policy as retry
    from ar_local_pi_runtime import data_state_root
    from cdr_observation_selection import load_pointer_observation

    state = data_state_root(repo)
    if args.verify_current:
        verify_current(due_date(datetime.now(timezone.utc)).isoformat(), args.pending_since)
        return 0
    if args.pending_since:
        due = due_date(datetime.now(timezone.utc))
        scanned = scan_dates(daily, retry, repo, args.pending_since, due, args.daily_pass)
        dates = sorted(set(dates).union(scanned), key=lambda d: (d != due.isoformat(), d))
        emit(selected=dates)
        if not dates:
            if args.report:
                print("REPORT_COMPLETE", flush=True)
            return 0
    if args.inventory:
        from cdr_export_contract import load_contract
        from cdr_ledger_v2 import verify_event
        found = candidates_by_date(daily, retry, repo, set(dates))
        for day in dates:
            pending_ids = {p.get("generation_id") for p in found.get(day) or []}
            for row in inventory(state, gate, day, pending_ids, load_contract, verify_event):
                emit(**row)
        return 0
    if (window := retry.payload_retry_window_reason()):
        emit(result="DEFERRED", reason=window)
        return 3
    lock = daily.DailyIngestLock(state / "daily-ingest.lock")
    failures = 0
    with lock:
        found = candidates_by_date(daily, retry, repo, set(dates))
        from cdr_export_contract import load_contract
        plan = []
        for day in dates:
            pending = []
            for pointer in found.get(day) or []:
                try:
                    pending.append((pointer, load_pointer_observation(state, pointer)["contract"]))
                except (OSError, ValueError, KeyError, TypeError) as error:
                    emit(date=day, pending_pointer_invalid=pointer.get("generation_id"), error=str(error)[:200])
            source_kind, options = "pending", pending
            if not options and (args.ledger_fallback or args.pending_since):
                source_kind = "ledger"
                options = ledger_candidates(state, day, load_contract, load_pointer_observation)
            if not options:
                emit(date=day, decision="refused", detail="no_verified_capture")
                failures += 1
                continue
            # Several captures for one date: publish the most complete one.
            pointer, contract = max(options, key=lambda item: completeness(item[1]))
            others = [p for p, _ in pending if p is not pointer]
            decision, detail = classify(gate, contract, args.policy)
            digest = str(contract.get("contract_digest") or "")
            if args.expected_digest is not None and digest != args.expected_digest:
                emit(date=day, decision="refused", detail="capture_changed_since_report")
                failures += 1
                continue
            emit(date=day, decision=decision, detail=detail, contract_digest=digest,
                 generation_id=contract.get("generation_id"), source=source_kind,
                 alternatives=len(options) - 1,
                 observation_state=contract.get("observation_state"),
                 unverified_providers=len((contract.get("coverage") or {}).get("provider_population_unverified") or []))
            if decision == "refused":
                failures += 1
            else:
                plan.append((day, pointer, digest, decision, detail, source_kind, others))
        if args.report:
            print("REPORT_COMPLETE", flush=True)
            return 1 if failures else 0

        authorised = {day: digest for day, digest in allowed_digests.items()}
        original = gate.publication_allowed

        def scoped(contract):
            allowed, reason = original(contract)
            if allowed or not isinstance(contract, dict):
                return allowed, reason
            day = contract.get("observation_date")
            if authorised.get(day) != contract.get("contract_digest"):
                return allowed, reason
            if args.policy == "all":
                return True, "operator_waived_all:" + reason
            if reason != WAIVED:
                return allowed, reason
            inner_allowed, inner = policy_without_population(gate, contract)
            return (True, "operator_waived_population:" + inner) if inner_allowed else (allowed, reason)

        # pi_daily_sync re-checks a partial capture's raw failure statuses inside
        # verify_reconciled_source. Under ``--policy all`` that classification is
        # a policy verdict too, so it is waived for the pinned digests only. The
        # marker/contract binding in verify_reconciled_source still runs, and the
        # contract-bound ingest-status.json must still match its sealed digest.
        import app_payload_source_verification as source
        original_statuses = source.reconciled_failure_statuses

        def scoped_statuses(exports, contract):
            if original_statuses(exports, contract):
                return True
            if args.policy != "all" or not isinstance(contract, dict):
                return False
            if authorised.get(contract.get("observation_date")) != contract.get("contract_digest"):
                return False
            return sealed_status_intact(source, exports, contract)

        gate.publication_allowed = scoped
        source.reconciled_failure_statuses = scoped_statuses
        try:
            for item in plan:
                day, _, digest, decision, *_ = item
                if decision == "waivable" and authorised.get(day) != digest:
                    emit(date=day, result="SKIPPED", reason="digest_not_authorised")
                    failures += 1
                    continue
                if not publish_one(daily, retry, repo, state, args.policy, item):
                    failures += 1
        finally:
            gate.publication_allowed = original
            source.reconciled_failure_statuses = original_statuses
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
