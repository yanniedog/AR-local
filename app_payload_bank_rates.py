"""Compact, exact-tier history embedded in the normal verified core download.

Consecutive identical observations use run-length encoding. Missing observations
are never filled. A separate row map supplies section-local tier IDs so consumers can
apply their ordinary eligibility/profile filters before aggregating history.
"""
from __future__ import annotations

import math
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from time import monotonic

from app_payload_common import VALID_SECTIONS, section_filter
from app_payload_mobile import _history_dates
from app_payload_bank_rate_source import historical_banks
from app_payload_tier_identity import (
    OBSERVATIONS as OBSERVATION_FIELDS, comparable, project_history_rate, reused_occurrences,
    scalar_scope, tier_signature,
)


def rate_percent(value):
    if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool):
        return None
    try:
        text = str(value)
    except ValueError:
        return None
    # Millions of occurrences share a small vocabulary. Key by the exact
    # decimal text (including signed zero), never a rounded or binary rate.
    return _common_percent(text) if len(text) <= 32 else _decimal_percent(text)


def _decimal_percent(text):
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number < 0:
        return None
    # Scale the source decimal before encoding a JSON number. Scaling a
    # binary float first turns e.g. 0.0689 into 6.890000000000001 in every span.
    if 0 < number <= 1:
        sign, digits, exponent = number.as_tuple()
        number = Decimal((sign, digits, exponent + 2))
    percent = float(number)
    return percent if math.isfinite(percent) else None


_common_percent = lru_cache(maxsize=4096)(_decimal_percent)


MOVE_ENCODING = "decimal-fraction-v1"


def rate_fraction(value):
    """Scale a valid source rate directly to its exact decimal fraction float."""
    if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool):
        return None
    try:
        text = str(value)
    except ValueError:
        return None
    return _common_fraction(text) if len(text) <= 32 else _decimal_fraction(text)


def _decimal_fraction(text):
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number < 0:
        return None
    if number > 1:
        sign, digits, exponent = number.as_tuple()
        number = Decimal((sign, digits, exponent - 2))
    fraction = float(number)
    return fraction if math.isfinite(fraction) else None


_common_fraction = lru_cache(maxsize=4096)(_decimal_fraction)


@lru_cache(maxsize=4096)
def movement_fraction(percent):
    """Invert the decimal scale used for spans before converting to a JSON number."""
    # Dividing a binary 5.2 by 100 yields 0.052000000000000005. Shift the
    # exponent instead, preserving the source precision without a digit cap.
    sign, digits, exponent = Decimal(str(percent)).as_tuple()
    return float(Decimal((sign, digits, exponent - 2)))


def latest_tier_move(dates, spans, current, last_invalid=-1):
    """Only consecutive unambiguous observations ending at the current rate."""
    previous = change = None
    end = 0
    for start, length, values in spans:
        if start + length <= last_invalid + 1:
            continue
        if start <= last_invalid:
            length -= last_invalid + 1 - start
            start = last_invalid + 1
        if start != end or len(values) != 1:
            previous = change = None
        end = start + length
        if len(values) != 1:
            continue
        rate = values[0]
        if previous is not None and not math.isclose(previous, rate, abs_tol=1e-10):
            change = [dates[start - 1], movement_fraction(previous), dates[start], movement_fraction(rate)]
        previous = rate
    if end == len(dates) and previous is not None and current is not None and math.isclose(previous, current, abs_tol=1e-10):
        return change
    return None


class _History:
    """One pass, bounded memory: encoded tier series, never daily catalogues."""

    def __init__(self, core, dates):
        self.core, self.dates = core, dates
        self.ids, self.sections, self.row_tiers = {}, {}, {}
        self.date_index = {day: index for index, day in enumerate(dates)}
        self.seen = set()
        self.last_invalid = {}
        self.exact_state = {}
        # A compact sequence may omit a missing calendar day entirely. Drop
        # any previous change even when a constant-value span crosses the gap.
        self.last_gap = max(
            (i for i, (a, b) in enumerate(zip(dates, dates[1:]))
             if (date.fromisoformat(b) - date.fromisoformat(a)).days != 1), default=-1)

        for section in VALID_SECTIONS:
            self.ids[section], self.sections[section], self.row_tiers[section] = {}, [], []
            for row in core["sections"][section]["rates"]:
                key = tier_signature(row)
                if key not in self.ids[section]:
                    self.ids[section][key] = len(self.sections[section])
                    self.sections[section].append([])
                self.row_tiers[section].append(self.ids[section][key])

    def observe(self, day, rows_by_section):
        if day not in self.date_index or day in self.seen:
            raise ValueError("Unknown or duplicate bank-rate observation date")
        self.seen.add(day)
        index = self.date_index[day]
        for section in VALID_SECTIONS:
            buckets = {}
            exact_single = {}
            rows = rows_by_section.get(section, [])
            repeated = reused_occurrences(rows)
            for row in rows:
                if not comparable(row, repeated):
                    continue
                tier = self.ids[section].get(tier_signature(row))
                raw = row.get("rate")
                value = rate_percent(raw)
                if tier is not None and value is None:
                    self.last_invalid[section, tier] = max(index, self.last_invalid.get((section, tier), -1))
                if tier is not None and value is not None:
                    bucket = buckets.setdefault(tier, [])
                    bucket.append(value)
                    if len(bucket) == 1:
                        exact_single[tier] = rate_fraction(raw)
            for tier, values in buckets.items():
                values.sort()
                spans = self.sections[section][tier]
                if spans and spans[-1][0] + spans[-1][1] == index and spans[-1][2] == values:
                    spans[-1][1] += 1
                else:
                    spans.append([index, 1, values])
                if len(values) == 1 and index > self.last_invalid.get((section, tier), -1):
                    self._record_exact_observation(section, tier, index, values[0], exact_single[tier])
                else:
                    self.exact_state.pop((section, tier), None)

    def _record_exact_observation(self, section, tier, index, pct, frac):
        key = (section, tier)
        state = self.exact_state.get(key)
        if state is None or state[0] != index - 1:
            self.exact_state[key] = (index, pct, frac, None)
            return
        prev_index, prev_pct, prev_frac, move = state
        if not math.isclose(prev_pct, pct, abs_tol=1e-10):
            move = (prev_index, prev_frac, index, frac)
        elif move is not None and frac != move[3]:
            # A silent exact-decimal drift within float tolerance cannot pass
            # strict equality on every day between after_day and the edition.
            move = None
        self.exact_state[key] = (index, pct, frac, move)

    def _exact_move(self, section, tier, current_raw):
        state = self.exact_state.get((section, tier))
        if state is None:
            return None
        last_index, last_pct, _, move = state
        if move is None or last_index != len(self.dates) - 1:
            return None
        before_index, before_frac, after_index, after_frac = move
        cutoff = max(self.last_gap, self.last_invalid.get((section, tier), -1))
        if before_index <= cutoff:
            return None
        current_pct = rate_percent(current_raw)
        if current_pct is None or not math.isclose(last_pct, current_pct, abs_tol=1e-10):
            return None
        if rate_fraction(current_raw) != after_frac:
            return None
        return [self.dates[before_index], before_frac, self.dates[after_index], after_frac]

    def finish(self, unavailable=None):
        self.core["bank_rate_history"] = {
            "schema_version": 1, "run_dates": self.dates,
            "row_tiers": self.row_tiers, "sections": self.sections,
        }
        moves = {}
        for section in VALID_SECTIONS:
            by_product = {}
            multiplicity = Counter(self.row_tiers[section])
            for row, tier in zip(self.core["sections"][section]["rates"], self.row_tiers[section]):
                index = row.get("rate_index")
                if not scalar_scope(row):
                    row["exact_alert_eligible"] = False
                if not row.get("product_key") or type(index) is not int or index < 1:
                    continue
                move = None
                if multiplicity[tier] == 1 and row.get("exact_alert_eligible") is not False:
                    move = self._exact_move(section, tier, row.get("rate"))
                entries = by_product.setdefault(row["product_key"], {})
                # An index collision cannot identify a selected occurrence.
                entries[index] = None if index in entries else move
            moves[section] = {key: {idx: move for idx, move in entries.items() if move}
                              for key, entries in by_product.items() if any(entries.values())}
        self.core["exact_rate_moves"] = moves
        self.core["exact_rate_move_encoding"] = MOVE_ENCODING
        if unavailable:
            self.core["bank_rate_history"]["unavailable_dates"] = unavailable


def attach_history(core, observations, dates):
    history = _History(core, dates)
    for day, rows in observations:
        history.observe(day, rows)
    history.finish()


def bank_rate_history_rows(core, exports_dir):
    """Encode tiers while yielding each selected day's rows to other reducers."""
    from app_payload_bank_catalogue import HistoricalCatalogue, RetainedEvidenceCache, UNKNOWN, StreamedRetainedEvidence
    from app_payload_history_projection import RetainedPrices

    observed = _history_dates(exports_dir, core["run_date"])
    if not observed:
        return
    start, end = date.fromisoformat(observed[0]), date.fromisoformat(core["run_date"])
    count = (end - start).days + 1
    if not 0 < count <= 5000:
        raise ValueError("Bank-rate history date range exceeds budget")
    dates = [(start + timedelta(days=i)).isoformat() for i in range(count)]
    history = _History(core, dates)
    catalogue = HistoricalCatalogue(dates)
    evidence_cache = RetainedEvidenceCache()
    unavailable, sources = {}, {}
    started = monotonic()
    print(f"[app_payload] bank-rate history starting dates={len(observed)} run_date={core['run_date']}", flush=True)
    for position, day in enumerate(observed, 1):
        projected = StreamedRetainedEvidence(cache=evidence_cache)
        prices = RetainedPrices()

        def consume(product):
            projected.consume(product)
            prices.consume(product)

        banks = historical_banks(exports_dir, day, unavailable, sources, product_consumer=consume)
        rows = prices.apply([row for row in (banks.get("rates") or []) if isinstance(row, dict)], day=day)
        del prices  # Release retained disclosures before encoding or yielding this day.
        sections = {}
        for section in VALID_SECTIONS:
            sections[section] = [project_history_rate(row, section) for row in rows
                                 if row.get("dataset") == section and section_filter(section, row)]
        history.observe(day, sections)
        evidence = projected.result
        catalogue.observe(day, sections, lambda row, section: evidence.get(row.get("product_key"), UNKNOWN),
                          sources.get(day))
        yield day, rows
        if position % 10 == 0 or position == len(observed):
            print(f"[app_payload] bank-rate history completed={position}/{len(observed)} "
                  f"date={day} elapsed_seconds={monotonic() - started:.1f}", flush=True)
    history.finish(unavailable)
    core["bank_rate_history_catalogue"] = catalogue.finish(unavailable)


def embed_bank_rate_history(core, exports_dir):
    for _ in bank_rate_history_rows(core, exports_dir):
        pass
