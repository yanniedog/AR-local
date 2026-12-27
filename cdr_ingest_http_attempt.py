"""Bounded HTTP attempt and immutable cooldown evidence, separate from ingest orchestration."""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, Iterable, Mapping, Optional

from cdr_http_policy import DEFAULT_HTTP_POLICY, HttpPolicyError
from cdr_raw_attempt_journal import RawAttemptJournal
from cdr_retry_cooldown import OriginCooldown, cooldown_observation, retry_after_for_redirect_chain
from cdr_compatibility import _looks_like_html_gateway

@dataclass(frozen=True)
class HttpRequestResult:
    """Original byte digest plus the established three-value request interface."""
    status: int
    text: str
    retry_after: Optional[float]
    body_sha256: Optional[str]
    retry_cooldown: Optional[OriginCooldown] = None

    def __iter__(self):
        yield self.status
        yield self.text
        yield self.retry_after


# Cap a server-requested Retry-After: an absurd or malicious value must not be
# able to park an ingest worker thread (and starve the pool) for a long time.
MAX_RETRY_AFTER_SECONDS = DEFAULT_HTTP_POLICY.max_retry_after_seconds


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    """Parse a Retry-After header (delta-seconds or HTTP-date) to seconds-from-now.

    Returns None when absent/unparseable; an already-elapsed HTTP-date clamps to 0;
    the result is capped at MAX_RETRY_AFTER_SECONDS so a huge value can't hang the
    worker pool.
    """
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return min(float(value), MAX_RETRY_AFTER_SECONDS)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    secs = max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    return min(secs, MAX_RETRY_AFTER_SECONDS)


def http_request_attempt(
    url: str,
    headers: Dict[str, str],
    *,
    timeout: float,
    request_https: Callable,
    user_agent: str,
    attempt_utc_now: Callable[[], str],
    attempt_journal: Optional[RawAttemptJournal] = None,
    attempt_key: Optional[str] = None,
    attempt_context: Optional[Mapping[str, Any]] = None,
) -> HttpRequestResult:
    """GET ``url``; return (status, body, retry_after_seconds). retry_after is the
    parsed Retry-After header (None when absent), surfaced so the caller can honor
    a server-requested backoff on 429/503."""
    request_headers = {"User-Agent": user_agent, **(headers or {})}
    started_at = attempt_utc_now()
    response_headers: Mapping[str, str] = {}
    response_received = False
    body = b""
    body_sha256: Optional[str] = None
    wire_bytes = 0
    inflated_bytes = 0
    wire_sha256 = hashlib.sha256(b"").hexdigest()
    peer_ip: Optional[str] = None
    redirects: Iterable[Any] = ()
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    try:
        response = request_https(url, request_headers, timeout=timeout)
        status = response.status
        response_headers = response.headers
        response_received = True
        body = response.body
        body_sha256 = hashlib.sha256(body).hexdigest()
        wire_bytes = response.wire_bytes
        inflated_bytes = response.inflated_bytes
        wire_sha256 = response.wire_sha256
        peer_ip = response.peer_ip
        redirects = response.redirects
        try:
            retry_after = _parse_retry_after(response.headers.get("retry-after"))
        except (ValueError, TypeError, OverflowError):
            retry_after = None  # invalid legacy parse is accounted as unknown by raw admission
        text = body.decode("utf-8", errors="replace")
        if status < 400 and _looks_like_html_gateway(text):
            # Wire status is 2xx, but the body is a gateway interstitial — not CDR JSON.
            outcome = "http_error"
            error_code = "upstream_gateway_html"
            error_message = "HTML gateway interstitial instead of CDR JSON"
        else:
            outcome = "success" if status < 400 else "http_error"
    except HttpPolicyError as error:
        redirects = error.redirects
        status = error.status
        retry_after = None
        text = f"{error.code}: {error.public_message}"
        error_code = error.code
        error_message = error.public_message
        outcome = "transport_error" if status == 599 else "policy_rejected"

    completed_at = attempt_utc_now()
    completed_monotonic = time.monotonic() if attempt_journal is not None else None
    cooldown = None
    if attempt_journal is not None:
        key = attempt_key or hashlib.sha256(
            f"{started_at}\0{url}".encode("utf-8")
        ).hexdigest()
        admission_delay, admission_known = retry_after_for_redirect_chain(
            response_headers, redirects, response_received=response_received, completed_utc=completed_at,
        )
        observation = cooldown_observation(
            attempt_journal.session_id, url, retry_after=admission_delay,
            header_known=admission_known, completed_monotonic=completed_monotonic,
        )
        attempt_journal.record(
            key,
            request_url=url,
            request_headers=request_headers,
            started_at=started_at,
            completed_at=completed_at,
            status=status,
            outcome=outcome,
            response_headers=response_headers,
            body=body,
            wire_bytes=wire_bytes,
            inflated_bytes=inflated_bytes,
            wire_sha256=wire_sha256,
            peer_ip=peer_ip,
            redirects=redirects,
            retry_after_seconds=retry_after,
            error_code=error_code,
            error_message=error_message,
            context=attempt_context,
            retry_cooldown=observation,
        )
        # Only the durable attempt evidence can update the current-session tracker.
        cooldown = attempt_journal.retry_cooldowns.observe(
            url, retry_after=admission_delay, header_known=admission_known,
            completed_monotonic=completed_monotonic,
        )
    return HttpRequestResult(status, text, retry_after, body_sha256, cooldown)

