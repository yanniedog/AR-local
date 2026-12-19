"""Publish every disjoint whole-balance dollar band from one CDR deposit rate."""
from decimal import Decimal, InvalidOperation

from cdr_deposit_bounds import balance_text

_DOLLAR_UNITS = {"DOLLAR", "AMOUNT"}


def source_rate_position(row):
    """CDR array position for a published row, including an expanded sibling band."""
    raw = row.get("source_rate_index", row.get("rate_index"))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value >= 1 else None


def _amount(value):
    text = balance_text(value)
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


_MAX_DOLLAR_BANDS = 32
_MAX_EXPANDED_TIER_COPIES = 256


def _band_bounds(tier):
    low = _amount(tier.get("minimumValue"))
    raw_high = tier.get("maximumValue") if "maximumValue" in tier else None
    if raw_high in (None, ""):
        high = None
    else:
        high = _amount(raw_high)
        if high is None:
            return None
    if low is None or low < 0 or (high is not None and (high <= 0 or high < low)):
        return None
    return low, high


def expandable_band_variants(cleaned):
    """Return one cleaned rate per valid disjoint dollar band, or None to keep one row."""
    tiers = cleaned.get("tiers") if isinstance(cleaned, dict) else None
    if not isinstance(tiers, list) or len(tiers) < 2:
        return None
    dollar, other = [], []
    for tier in tiers:
        if not isinstance(tier, dict):
            return None
        unit = str(tier.get("unitOfMeasure") or "").upper()
        (dollar if unit in _DOLLAR_UNITS else other).append(tier)
    if (len(dollar) < 2 or len(dollar) > _MAX_DOLLAR_BANDS
            or len(dollar) * (len(other) + 1) > _MAX_EXPANDED_TIER_COPIES):
        return None
    bounds = []
    for tier in dollar:
        method = str(tier.get("rateApplicationMethod") or "WHOLE_BALANCE").upper()
        bound = _band_bounds(tier)
        if method != "WHOLE_BALANCE" or bound is None:
            return None
        bounds.append(bound)
    ordered = sorted(bounds, key=lambda item: (item[0], item[1] if item[1] is not None else Decimal("Infinity")))
    for left, right in zip(ordered, ordered[1:]):
        if left[1] is None or left[1] >= right[0]:
            return None
    return [{**cleaned, "tiers": [tier, *other]} for tier in dollar]


def published_rate_slots(items, family, clean):
    """Yield published occurrence, CDR position, original item and cleaned band variant."""
    first, extras = [], []
    for source_index, item in enumerate(items, 1):
        cleaned = clean(item)
        variants = expandable_band_variants(cleaned) if family == "deposit" else None
        if not variants:
            first.append((source_index, source_index, item, cleaned))
            continue
        first.append((source_index, source_index, item, variants[0]))
        extras.extend((source_index, item, variant) for variant in variants[1:])
    next_index = len(items)
    slots = list(first)
    for source_index, item, variant in extras:
        next_index += 1
        slots.append((next_index, source_index, item, variant))
    return slots
