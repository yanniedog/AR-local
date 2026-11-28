"""Focused term-deposit duration and payment-cadence normalisation."""
from __future__ import annotations

import math
import re
from typing import Any, Mapping, Optional

_YEARS_AND_MONTHS = re.compile(r"^P(\d+)Y(\d+)M$", re.IGNORECASE)
_ISO_DURATION = re.compile(r"^P(\d+)([DMYW])$", re.IGNORECASE)
_MONTH_RE = re.compile(r"(\d+)\s*(?:MONTH|MTH|MO)", re.IGNORECASE)
_DAY_RE = re.compile(r"(\d+)\s*DAY", re.IGNORECASE)
_YEAR_RE = re.compile(r"(\d+)\s*YEAR", re.IGNORECASE)

_PAYMENT_LABELS = {
    "fortnightly": "fortnightly", "every 14 days": "fortnightly",
    "four weekly": "four_weekly", "four-weekly": "four_weekly", "every 28 days": "four_weekly",
    "monthly": "monthly", "quarterly": "quarterly", "half yearly": "semi_annually",
    "half-yearly": "semi_annually", "semi-annually": "semi_annually", "6 monthly": "semi_annually",
    "annually": "annually", "at maturity": "at_maturity", "on maturity": "at_maturity",
}
_PAYMENT_STATEMENT = re.compile(
    r"(?:[\w -]+,\s*(?:,\s*)?|\d+ months? td )?interest (?:paid )?(" + "|".join(_PAYMENT_LABELS) + r")\.?"
)
_PAYMENT_PROSE = re.compile(
    r"\b(?:interest\b.*\b(?:paid|payment|maturity|fortnightly|weekly|monthly|quarterly|annually|annual|semi[- ]annually)"
    r"|(?:paid|payable)\s+(?:fortnightly|weekly|monthly|quarterly|annually|annual|semi[- ]annually|at maturity))\b"
)
_EXACT_PAYMENT_DISCLOSURES = {
    "12 months - interest paid fortnightly (every 14 days)": "fortnightly",
    "interest paid - fortnightly or monthly as nominated and balance on maturity": "fortnightly_or_monthly",
}


def _lower(text: Any) -> str:
    return str(text or "").strip().lower()


def _days_in_months(days: float) -> float:
    # Preserve sub-month terms and match JavaScript Math.round for positive ties.
    return days / 30 if days < 30 else math.floor(days / 30 + 0.5)


def parse_term_months(duration: Any) -> Optional[float]:
    t = str(duration or "").strip().upper()
    compound = _YEARS_AND_MONTHS.fullmatch(t)
    if compound:
        return int(compound[1]) * 12 + int(compound[2])
    match = _ISO_DURATION.match(t)
    if match:
        number = float(match.group(1))
        unit = match.group(2).upper()
        if unit == "M":
            return number
        if unit == "D":
            return _days_in_months(number)
        if unit == "Y":
            return number * 12
        if unit == "W":
            return _days_in_months(number * 7)

    month = _MONTH_RE.search(t)
    if month:
        return float(month.group(1))
    day = _DAY_RE.search(t)
    if day:
        return _days_in_months(float(day.group(1)))
    year = _YEAR_RE.search(t)
    if year:
        return float(year.group(1)) * 12

    try:
        number = float(t)
    except ValueError:
        return None
    return number if math.isfinite(number) and 0 < number <= 1200 else None


def normalize_interest_payment(item: Mapping[str, Any], term_months: Optional[float]) -> str:
    app_type = _lower(item.get("applicationType"))
    frequency = str(item.get("applicationFrequency") or "").strip().upper()
    cadence = {"P14D": "fortnightly", "P2W": "fortnightly", "P28D": "four_weekly", "P4W": "four_weekly",
               "P1M": "monthly", "P3M": "quarterly", "P6M": "semi_annually",
               "P12M": "annually", "P1Y": "annually"}.get(frequency)
    text = [item.get("additionalInfo")]
    tiers = item.get("tiers")
    if isinstance(tiers, list):
        text.extend(tier.get("additionalInfo") for tier in tiers if isinstance(tier, Mapping))
    explicit = set()
    unreviewed_payment_prose = False
    for value in text:
        if not isinstance(value, str):
            continue
        lowered = _lower(value)
        exact = _EXACT_PAYMENT_DISCLOSURES.get(lowered)
        match = _PAYMENT_STATEMENT.fullmatch(lowered)
        if exact:
            explicit.add(exact)
        elif match:
            explicit.add(_PAYMENT_LABELS[match[1]])
        elif _PAYMENT_PROSE.search(lowered):
            unreviewed_payment_prose = True
    if unreviewed_payment_prose or len(explicit) > 1:
        return "unknown"
    named = next(iter(explicit), None)
    if named == "fortnightly_or_monthly":
        return named if app_type == "periodic" and cadence in {"fortnightly", "monthly"} else "unknown"
    if app_type in {"maturity", "at_maturity"}:
        if named and named != "at_maturity":
            return named if named == cadence else "unknown"
        return "at_maturity"
    if named:
        if app_type == "periodic" and cadence and named != cadence:
            if named != "at_maturity" or not term_months or parse_term_months(frequency) != term_months:
                return "unknown"
        return named
    return cadence or "unknown"
