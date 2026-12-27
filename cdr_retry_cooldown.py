"""Current-journal Retry-After receipts and bounded recovery origin admission.

Only actual completed transport observations populate the tracker. It is not
persistent admission authority; another ingest session starts unknown.
"""
from __future__ import annotations

import math
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from cdr_http_policy import HttpPolicyError, canonical_https_url


def retry_origin(url):
    try:
        return canonical_https_url(url).origin
    except (HttpPolicyError, TypeError, ValueError):
        return None


def raw_retry_after_for_admission(headers, *, response_received, completed_utc):
    """Return raw server delay and whether it is known, independently of capped fetch waits.

    An unreturned/ambiguous transport response is not proof of header absence.
    Valid finite long delays remain exact; the shared recovery budget, not the
    legacy 60-second wait cap, decides whether a future admission is possible.
    """
    if response_received is not True or not isinstance(headers, Mapping):
        return None, False
    if "retry-after" not in headers:
        return None, True
    value = headers["retry-after"]
    if not isinstance(value, str) or not value.strip():
        return None, False
    value = value.strip()
    try:
        if re.fullmatch(r"[0-9]+", value):
            delay = float(value)
        else:
            when = parsedate_to_datetime(value)
            if when is None or when.tzinfo is None:
                return None, False
            completed = datetime.fromisoformat(completed_utc.replace("Z", "+00:00"))
            if completed.tzinfo is None:
                return None, False
            delay = max(0.0, (when.astimezone(timezone.utc) - completed.astimezone(timezone.utc)).total_seconds())
        return (delay, True) if math.isfinite(delay) and delay >= 0 else (None, False)
    except (TypeError, ValueError, IndexError, OverflowError, AttributeError):
        return None, False


def retry_after_for_redirect_chain(headers, redirects, *, response_received, completed_utc):
    """Strongest actual header across same-origin redirects and final response.

    Delta seconds on earlier hops use the final completion anchor conservatively:
    never release an origin earlier than a server-requested wait. Unknown earlier
    or final responses remain unknown, even if another hop has a valid header.
    """
    delay, known = raw_retry_after_for_admission(
        headers, response_received=response_received, completed_utc=completed_utc)
    delays = [delay] if delay is not None else []
    for hop in redirects:
        observed = getattr(hop, "retry_after_observed", False)
        value = getattr(hop, "retry_after_header", None)
        hop_headers = {"retry-after": value} if value is not None else {}
        hop_delay, hop_known = raw_retry_after_for_admission(
            hop_headers, response_received=observed, completed_utc=completed_utc)
        known = known and hop_known
        if hop_delay is not None:
            delays.append(hop_delay)
    return max(delays) if delays else None, known


@dataclass(frozen=True)
class OriginCooldown:
    session: str
    origin: str
    known: bool
    not_before: float | None
    observed_monotonic: float

    def receipt(self):
        return {"session": self.session, "origin": self.origin,
                "known": self.known, "not_before_monotonic": self.not_before,
                "observed_monotonic": self.observed_monotonic}


def strongest_cooldown(previous, current):
    if previous is None:
        return current
    if current is None:
        return previous
    if (previous.session, previous.origin) != (current.session, current.origin):
        raise ValueError("retry cooldown identity changed within one logical fetch")
    deadlines = [value for value in (previous.not_before, current.not_before) if value is not None]
    return OriginCooldown(previous.session, previous.origin, previous.known and current.known,
                          max(deadlines) if deadlines else None,
                          max(previous.observed_monotonic, current.observed_monotonic))


def cooldown_observation(session, url, *, retry_after, header_known, completed_monotonic):
    origin = retry_origin(url)
    if origin is None:
        return None
    valid_observed = (type(completed_monotonic) in (int, float)
                      and math.isfinite(completed_monotonic) and completed_monotonic >= 0)
    known = (header_known is True and valid_observed
             and (retry_after is None or (type(retry_after) in (int, float)
                  and math.isfinite(retry_after) and retry_after >= 0)))
    not_before = completed_monotonic + retry_after if known and retry_after is not None else None
    if not_before is not None and not math.isfinite(not_before):
        known, not_before = False, None
    return OriginCooldown(session, origin, known, not_before,
                             completed_monotonic if valid_observed else 0.0)


class RetryCooldownTracker:
    def __init__(self, session):
        self.session = session
        self._lock = threading.Lock()
        self._observed = {}

    def observe(self, url, *, retry_after, header_known, completed_monotonic):
        current = cooldown_observation(self.session, url, retry_after=retry_after,
                                       header_known=header_known, completed_monotonic=completed_monotonic)
        if current is None:
            return None
        origin = current.origin
        with self._lock:
            strongest = strongest_cooldown(self._observed.get(origin), current)
            self._observed[origin] = strongest
            return strongest

    def snapshot(self, url):
        origin = retry_origin(url)
        with self._lock:
            return self._observed.get(origin)


def recovery_authority(tracker, url, now):
    """Snapshot the exact current-session authority used to decide admission."""
    if tracker is None or not math.isfinite(now) or now < 0:
        return None
    value = tracker.snapshot(url)
    if value is None or value.session != tracker.session or not value.known or now < value.observed_monotonic:
        return None
    return value


def recovery_due(tracker, url, now):
    """None means missing/invalid current-session authority; never retry it."""
    value = recovery_authority(tracker, url, now)
    if value is None:
        return None
    return max(now, value.not_before) if value.not_before is not None else now


def wait_fits_shared_budget(wait_seconds, remaining_seconds):
    """Strictly positive time must remain for a request after the wait."""
    return (math.isfinite(wait_seconds) and math.isfinite(remaining_seconds)
            and 0 <= wait_seconds < remaining_seconds)
