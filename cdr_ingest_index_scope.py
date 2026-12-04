"""Attach scoped evidence to an index conflict without clearing the raw failure."""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import quote

from ar_local_ingest_schedule import DAILY_INGEST_TZ
from cdr_ingest_support import FetchResult
from cdr_product_classification import OUT_OF_SCOPE_CATEGORIES, normalize_cdr_product_category


_MAX_PROBES = 2
_MAX_PAGE_HASHES = 4
_PROBE_SECONDS = 6


@dataclass
class _Candidate:
    category: str
    pages: set[str]


def _explicit_out_of_scope(product: Mapping) -> str | None:
    value = product.get("productCategory")
    token = normalize_cdr_product_category(value) if isinstance(value, str) else None
    return token if token in OUT_OF_SCOPE_CATEGORIES else None


class IndexConflictScope:
    """Require every presentation of the ID to agree before probing its detail."""

    def __init__(self) -> None:
        self._candidates: dict[str, _Candidate] = {}
        self._conflicts: set[str] = set()

    def observe(self, pid: str, identity: str, product: Mapping, body_sha256: str | None) -> None:
        category = _explicit_out_of_scope(product)
        if identity == "new":
            if category and body_sha256 and len(pid.encode("utf-8")) <= 128:
                self._candidates[pid] = _Candidate(category, {body_sha256})
            return
        candidate = self._candidates.get(pid)
        if candidate is None:
            return
        if category != candidate.category or not body_sha256:
            self._candidates.pop(pid)
            self._conflicts.discard(pid)
            return
        candidate.pages.add(body_sha256)
        if len(candidate.pages) > _MAX_PAGE_HASHES:
            self._candidates.pop(pid)
            self._conflicts.discard(pid)
        elif identity == "conflicting":
            self._conflicts.add(pid)

    def verify(
        self, endpoint: str, provider: str,
        fetch: Callable[[str, dict, float], FetchResult],
        *, deadline: float | None, sleep_ms: int,
    ) -> list[dict]:
        if not self._conflicts:
            return []
        local = datetime.now(DAILY_INGEST_TZ)
        midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        # An optional probe must not push a same-day journal over midnight.
        limit = time.monotonic() + min(_PROBE_SECONDS, (midnight - local).total_seconds() - 1)
        if deadline is not None:
            limit = min(limit, deadline)
        proofs = []
        for pid in sorted(self._conflicts)[:_MAX_PROBES]:
            remaining = limit - time.monotonic()
            if remaining <= 0:
                break
            if sleep_ms > 0:
                time.sleep(min(remaining, sleep_ms / 1000.0))
            if time.monotonic() >= limit:
                break
            result = fetch(
                f"{endpoint.rstrip('/')}/{quote(pid, safe='')}",
                {"phase": "classification_detail", "provider": provider, "product_id": pid,
                 "request_id": f"holder:{provider}:conflict-scope:{pid}"},
                limit,
            )
            candidate = self._candidates[pid]
            payload = result.data
            detail = payload.get("data") if isinstance(payload, dict) else None
            if (result.ok and result.status == 200 and result.body_sha256 and isinstance(detail, dict)
                    and detail.get("productId") == pid
                    and _explicit_out_of_scope(detail) == candidate.category):
                proofs.append({"product_id": pid, "category": candidate.category,
                               "index_body_sha256s": sorted(candidate.pages),
                               "detail_body_sha256": result.body_sha256})
        return proofs
