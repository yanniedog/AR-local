"""Use the captured failure class to ration probes within one observation day."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta


def failure_class(row: dict) -> str:
    # The exporter records the original category. Never infer withdrawal from
    # the body hash of a local error envelope or a temporarily empty page.
    category = row.get("failure_category")
    status = str(row.get("status", ""))
    if status == "conflicting_product_identity":
        return "identity"
    if category == "upstream_schema_invalid":
        return "schema"
    if category == "endpoint_not_found":
        return "endpoint"
    if category == "transport":
        return "transport"
    if category and category != "transient_upstream":
        return "other"
    if status == "429":
        return "throttled"
    if category == "transient_upstream" or status in {"500", "502", "503", "504"}:
        return "gateway"
    if status == "599":
        return "transport"
    if status == "404":
        return "endpoint"
    return "other"


def provider_delay(requests: list[dict], attempts: int) -> timedelta:
    """The first retry remains available at 15 minutes for every provider."""
    if attempts < 1:
        return timedelta()
    seconds = min(7200, 900 * 2 ** min(attempts - 1, 3))
    # A persistent endpoint or malformed disclosure seldom changes between
    # polls. Never delay a sibling transport failure or shorten a cooldown.
    if attempts >= 2 and requests and all(
        failure_class(r) in {"endpoint", "schema", "identity"} for r in requests
    ):
        seconds = 7200
    return timedelta(seconds=seconds)


def schedule_details(requests, probes):
    providers = {}
    for row in requests:
        providers.setdefault(row["provider_dir"], []).append(row)
    counts = Counter(row.get("provider_dir") for row in probes)
    return {
        name: {
            "failures": dict(sorted(Counter(map(failure_class, rows)).items())),
            "probe_attempts_today": counts[name],
            "cooldown_seconds": int(provider_delay(rows, counts[name]).total_seconds()),
        }
        for name, rows in sorted(providers.items())
    }
