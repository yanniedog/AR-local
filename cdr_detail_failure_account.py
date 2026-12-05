"""Account classified terminal CDR detail failures without inventing product bodies.

Daily audits previously counted every ``product-detail.error.txt`` as an unexplained
gap. Upstream defects such as CommFCU ``product_inactive`` (HTTP 400) and Bank of
Sydney ``upstream_schema_invalid`` / PCUA008 (HTTP 422) are decisive and repeatable:
they must remain on disk as wire evidence, but they are not recoverable by retries
and must not be filled from public reference-rate adapters.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from cdr_atomic import atomic_write_json, canonical_json_bytes
from cdr_compatibility import classify_fetch_failure
from cdr_ingest_resume import usable_cached_detail

FAILURE_SIDECAR = "product-detail.failure.json"
ERROR_BODY = "product-detail.error.txt"
PRODUCT_ID_FILE = "product-id.txt"

# Only categories with decisive, specific evidence. Broad classifier fallbacks such
# as upstream_rejection / endpoint_not_found stay unexplained in this rollup.
ACCOUNTED_TERMINAL_CATEGORIES = frozenset({
    "product_inactive",
    "upstream_schema_invalid",
})

_INACTIVE_BODY = re.compile(r"product\s+is\s+(?:inactive|closed)", re.IGNORECASE)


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
    category = str(failure_category or classified.category)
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


def write_detail_failure(leaf: Path, *, body: str, record: Mapping[str, Any]) -> None:
    """Replace error body and sidecar together so audits never see a mismatched pair."""
    leaf = Path(leaf)
    sidecar = leaf / FAILURE_SIDECAR
    try:
        sidecar.unlink()
    except FileNotFoundError:
        pass
    (leaf / ERROR_BODY).write_text(body, encoding="utf-8")
    atomic_write_json(sidecar, dict(record))


def clear_detail_failure(leaf: Path) -> None:
    """Drop stale failure artifacts after a successful detail write."""
    leaf = Path(leaf)
    for name in (ERROR_BODY, FAILURE_SIDECAR):
        try:
            (leaf / name).unlink()
        except FileNotFoundError:
            pass


def read_detail_failure(leaf: Path) -> Optional[dict[str, Any]]:
    path = Path(leaf) / FAILURE_SIDECAR
    try:
        raw = path.read_bytes()
        if len(raw) > 64 * 1024:
            return None
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def iter_detail_error_leaves(banks_root: Path) -> Iterator[Path]:
    """Yield product leaves that retain a detail error body and no usable success body."""
    root = Path(banks_root)
    for dataset in ("Mortgage", "Savings", "TD"):
        base = root / dataset
        if not base.is_dir():
            continue
        for path in base.glob("*/*/*/product-detail.error.txt"):
            leaf = path.parent
            product_id = leaf_product_id(leaf)
            if product_id and usable_cached_detail(leaf, product_id):
                continue
            yield leaf


def leaf_product_id(leaf: Path) -> str:
    path = Path(leaf) / PRODUCT_ID_FILE
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def classify_detail_error_leaf(leaf: Path, *, banks_root: Optional[Path] = None) -> dict[str, Any]:
    """Classify one error leaf as accounted terminal or unexplained."""
    leaf = Path(leaf)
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
    if not isinstance(category, str):
        category = None
    if category is None or status is None:
        status, category, retryable = _classify_body(body, status)
    category = str(category or "unknown_legacy_detail_error")
    accounted = bool(category in ACCOUNTED_TERMINAL_CATEGORIES and not retryable)
    relative = _relative_leaf(leaf, banks_root)
    return {
        "leaf": relative,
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
    root = Path(banks_root)
    rows = [
        classify_detail_error_leaf(leaf, banks_root=root)
        for leaf in sorted(iter_detail_error_leaves(root))
    ]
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
            "accounted": [
                (row["leaf"], row["productId"], row["failureCategory"], row["status"])
                for row in accounted
            ],
            "unexplained": [
                (row["leaf"], row["productId"], row["failureCategory"], row["status"])
                for row in unexplained
            ],
        }),
    }


def _classify_body(body: str, status: Any) -> tuple[Any, str, bool]:
    """Recover a classification from retained error text when the sidecar is absent.

    Without an observed HTTP status, invented status codes alone can classify empty
    or opaque bodies as terminal. Only affirmative body evidence may account a leaf.
    """
    text = body or ""
    if status is not None:
        classified = classify_fetch_failure(status, text)
        category = classified.category
        if category not in ACCOUNTED_TERMINAL_CATEGORIES:
            # Observed status with only a broad fallback stays unexplained here.
            return status, category, classified.retryable
        return status, category, classified.retryable
    if _INACTIVE_BODY.search(text):
        classified = classify_fetch_failure(400, text)
        if classified.category == "product_inactive":
            return 400, classified.category, classified.retryable
    lower = text.lower()
    if "should have required property" in lower or "validation failed with invalid data" in lower:
        for candidate in (422, 400, 500):
            classified = classify_fetch_failure(candidate, text)
            if classified.category == "upstream_schema_invalid":
                return candidate, classified.category, classified.retryable
    return None, "unknown_legacy_detail_error", False


def _relative_leaf(leaf: Path, banks_root: Optional[Path]) -> str:
    if banks_root is None:
        return str(leaf)
    try:
        return Path(leaf).resolve().relative_to(Path(banks_root).resolve()).as_posix()
    except ValueError:
        return str(leaf)


def _counts(values) -> dict[str, int]:
    out: dict[str, int] = {}
    for value in values:
        key = str(value or "unknown")
        out[key] = out.get(key, 0) + 1
    return out


def _digest(value: Mapping[str, Any]) -> str:
    import hashlib
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()
