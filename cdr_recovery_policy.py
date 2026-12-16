"""Use the captured failure class to ration probes within one observation day."""
from __future__ import annotations

import json
import stat
from collections import Counter, defaultdict
from pathlib import Path

from cdr_recovery_queue import request_key


_DETERMINISTIC = {"endpoint", "schema", "identity"}
_POPULATION = "provider_population_unverified"


def failure_class(row: dict) -> str:
    # The exporter records the original category. Never infer withdrawal from
    # the body hash of a local error envelope or a temporarily empty page.
    category = row.get("failure_category")
    status = str(row.get("status", ""))
    if status in ("conflicting_product_identity", "resume_identity_conflict"):
        return "identity"
    if category == "product_index_conflict_unconfirmed":
        return "identity"
    if category == "upstream_schema_invalid":
        return "schema"
    if category == "endpoint_not_found":
        return "endpoint"
    if category == "transport":
        return "transport"
    if category in ("dns_name_unavailable", "dns_resolution_failed", "dns_temporary_failure", "dns_no_addresses"):
        return "dns"
    if category and category not in ("transient_upstream", "unknown"):
        return "other"
    if status == "429":
        return "throttled"
    if category == "transient_upstream" or status in {"500", "502", "503", "504"}:
        return "gateway"
    if status == "599":
        return "transport"
    if status in ("404", "410"):
        return "endpoint"
    return "other"


def probe_outcome(report: dict) -> str:
    """A probe records reachability, never a new capture or a resolved gap."""
    if report.get("ok") is True:
        return "reachable"
    attempts = report.get("attempts")
    if (report.get("ok") is not False or not isinstance(attempts, list)
            or not attempts or not isinstance(attempts[-1], dict)):
        return "unconfirmed"
    if report.get("failure_category"):
        return failure_class(report)
    return failure_class(attempts[-1]) if attempts[-1].get("valid") is False else "unconfirmed"


def recorded_outcome(reserved: Path, row: dict) -> str:
    """Only a bounded, matching result may justify a longer wait after restart."""
    suffix = ".reserved.json"
    result = reserved.with_name(reserved.name[:-len(suffix)] + ".result.json")
    if reserved.name != str(row.get("reservation_id")) + suffix:
        return "unconfirmed"
    try:
        info = result.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024:
            return "unconfirmed"
        with result.open("rb") as stream:
            raw = stream.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024:
            return "unconfirmed"
        report = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return "unconfirmed"
    if (not isinstance(report, dict) or report.get("schema_version") != 1 or any(
        not row.get(key) or row[key] != report.get(key)
        for key in ("reservation_id", "provider_dir", "request_key")
    )):
        return "unconfirmed"
    return probe_outcome(report)


def _persistent(row: dict, probes: list[dict], generation: str) -> bool:
    expected = failure_class(row)
    if expected not in _DETERMINISTIC or len(probes) < 2:
        return False
    return all(probe.get("generation_id") == generation and probe.get("outcome") == expected
               for probe in probes[-2:])


def schedule_details(requests, probes, *, complete: bool, generation: str | None):
    """Consume reservations in chronological order, including interrupted work."""
    providers = defaultdict(list)
    for row in requests:
        providers[row["provider_dir"]].append(row)
    outcomes = defaultdict(list)
    by_provider = defaultdict(Counter)
    for probe in probes:
        name = probe.get("provider_dir")
        outcomes[name, probe.get("request_key")].append(probe)
        by_provider[name][probe.get("outcome", "unconfirmed")] += 1

    details = {}
    for name, rows in sorted(providers.items()):
        failures = [row for row in rows if row.get("failure_category") != _POPULATION]
        counts = by_provider[name]
        attempts = sum(counts.values())
        # Every reservation consumes the original exponential delay and quota.
        # Extend it only for a complete queue with repeated confirmed failures
        # on every unresolved HTTP request in this generation.
        seconds = min(7200, 900 * 2 ** min(attempts - 1, 3)) if attempts else 0
        if complete and generation and failures and all(
            _persistent(row, outcomes.get((name, row.get("request_key") or request_key(row)), []), generation)
            for row in failures
        ):
            seconds = 7200
        details[name] = {
            "failures": dict(sorted(Counter(map(failure_class, failures)).items())),
            "population_checks": len(rows) - len(failures),
            "probe_attempts_today": attempts,
            "probe_outcomes_today": dict(sorted(counts.items())),
            "cooldown_seconds": seconds,
        }
    return details
