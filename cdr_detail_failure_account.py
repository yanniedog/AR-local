"""Account classified terminal CDR detail failures without inventing product bodies.

Daily audits previously counted every ``product-detail.error.txt`` as an unexplained
gap. Upstream defects such as CommFCU ``product_inactive`` (HTTP 400) and Bank of
Sydney ``upstream_schema_invalid`` / PCUA008 (HTTP 422) are decisive and repeatable:
they must remain on disk as wire evidence, but they are not recoverable by retries
and must not be filled from public reference-rate adapters.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from cdr_atomic import atomic_write_json, canonical_json_bytes
from cdr_compatibility import classify_fetch_failure

FAILURE_SIDECAR = "product-detail.failure.json"
ERROR_BODY = "product-detail.error.txt"
PRODUCT_ID_FILE = "product-id.txt"

# Decisive upstream rejections: keep wire evidence, do not treat as unexplained.
ACCOUNTED_TERMINAL_CATEGORIES = frozenset({
    "product_inactive",
    "upstream_schema_invalid",
    "endpoint_not_found",
    "incompatible_version",
    "public_endpoint_auth_required",
    "access_denied",
    "upstream_rejection",
})


def failure_record(
    *,
    product_id: str,
    status: Any,
    text: str = "",
    failure_category: Optional[str] = None,
    retryable: Optional[bool] = None,
    version: Optional[int] = None,
) -> dict[str, Any]:
    """Build the leaf sidecar for one detail GET failure."""
    classified = classify_fetch_failure(status, text)
    category = failure_category or classified.category
    retry = classified.retryable if retryable is None else bool(retryable)
    record: dict[str, Any] = {
        "schemaVersion": 1,
        "productId": product_id,
        "status": status,
        "failureCategory": category,
        "retryable": retry,
        "accountedTerminal": category in ACCOUNTED_TERMINAL_CATEGORIES and not retry,
        "sourceKind": "cdr_product_detail",
        "publicReferenceRates": "separate_stream_only",
    }
    if version is not None:
        record["version"] = version
    return record


def write_detail_failure(leaf: Path, record: Mapping[str, Any]) -> None:
    """Persist classified failure metadata next to the opaque error body."""
    atomic_write_json(leaf / FAILURE_SIDECAR, dict(record))


def read_detail_failure(leaf: Path) -> Optional[dict[str, Any]]:
    path = leaf / FAILURE_SIDECAR
    try:
        raw = path.read_bytes()
        if len(raw) > 64 * 1024:
            return None
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def iter_detail_error_leaves(banks_root: Path) -> Iterator[Path]:
    """Yield product leaves that retain a detail error body under banks/."""
    root = Path(banks_root)
    for dataset in ("Mortgage", "Savings", "TD"):
        base = root / dataset
        if not base.is_dir():
            continue
        for path in base.glob("*/*/*/product-detail.error.txt"):
            yield path.parent


def leaf_product_id(leaf: Path) -> str:
    path = leaf / PRODUCT_ID_FILE
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def classify_detail_error_leaf(leaf: Path) -> dict[str, Any]:
    """Classify one error leaf as accounted terminal or unexplained."""
    product_id = leaf_product_id(leaf)
    sidecar = read_detail_failure(leaf)
    body = ""
    try:
        body = (leaf / ERROR_BODY).read_text(encoding="utf-8", errors="replace")[:65536]
    except OSError:
        pass
    status = sidecar.get("status") if isinstance(sidecar, dict) else None
    category = sidecar.get("failureCategory") if isinstance(sidecar, dict) else None
    retryable = sidecar.get("retryable") if isinstance(sidecar, dict) else None
    if category is None or status is None:
        status, category, retryable = _classify_body(body, status)
    accounted = bool(category in ACCOUNTED_TERMINAL_CATEGORIES and not retryable)
    return {
        "leaf": str(leaf),
        "productId": product_id,
        "status": status,
        "failureCategory": category,
        "retryable": bool(retryable),
        "accountedTerminal": accounted,
        "hasFailureSidecar": sidecar is not None,
        "disposition": "accounted_terminal_upstream" if accounted else "unexplained_detail_error",
    }


def summarize_detail_errors(banks_root: Path) -> dict[str, Any]:
    """Roll up accounted vs unexplained detail error leaves for audits."""
    rows = [classify_detail_error_leaf(leaf) for leaf in sorted(iter_detail_error_leaves(banks_root))]
    accounted = [row for row in rows if row["accountedTerminal"]]
    unexplained = [row for row in rows if not row["accountedTerminal"]]
    return {
        "schemaVersion": 1,
        "totalDetailErrorLeaves": len(rows),
        "accountedTerminal": len(accounted),
        "unexplained": len(unexplained),
        "byFailureCategory": _counts(row["failureCategory"] for row in rows),
        "accountedLeaves": accounted,
        "unexplainedLeaves": unexplained,
        "digest": _digest({
            "accounted": [(row["productId"], row["failureCategory"], row["status"]) for row in accounted],
            "unexplained": [(row["productId"], row["failureCategory"], row["status"]) for row in unexplained],
        }),
    }


def _classify_body(body: str, status: Any) -> tuple[Any, str, bool]:
    """Recover a classification from retained error text when the sidecar is absent."""
    if status is not None:
        classified = classify_fetch_failure(status, body)
        return status, classified.category, classified.retryable
    for candidate in (400, 422, 404, 410, 500):
        classified = classify_fetch_failure(candidate, body)
        if classified.category in ACCOUNTED_TERMINAL_CATEGORIES:
            return candidate, classified.category, classified.retryable
    classified = classify_fetch_failure(0, body)
    return 0, classified.category, classified.retryable


def _counts(values) -> dict[str, int]:
    out: dict[str, int] = {}
    for value in values:
        key = str(value or "unknown")
        out[key] = out.get(key, 0) + 1
    return out


def _digest(value: Mapping[str, Any]) -> str:
    import hashlib
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()
