"""Lossless projection of v1 history dimensions into the pinned ready compiler."""
from collections import defaultdict
from decimal import Decimal
import math

from app_payload_bank_history_asset import canonical


_LVR_FIELDS = ("lvr_min", "lvr_max", "lvr_min_inclusive", "lvr_max_inclusive")


def _ready_mortgage(tier):
    """The signed v1 compiler records only the display interval in each cohort.

    Project authoritative endpoints into its exact interval grammar on a copy.
    Defaults match the native lvrRangeForRow. Leave the original catalogue,
    source evidence and movement identity untouched.
    """
    row = tier["row"]
    if not any(key in row for key in _LVR_FIELDS):
        return tier
    if (not ("lvr_min" in row or "lvr_max" in row)
            or "lvr_min_inclusive" in row and "lvr_min" not in row):
        raise ValueError("LVR flags without endpoints")
    for key in _LVR_FIELDS:
        if key not in row:
            continue
        value = row[key]
        if key.endswith("_inclusive"):
            if type(value) is not bool:
                raise ValueError("Invalid LVR endpoint flag")
        elif type(value) not in (float, int) or not 0 <= value <= 100 or not math.isfinite(value):
            raise ValueError("Invalid LVR endpoint")
    lo, hi = row.get("lvr_min", 0), row.get("lvr_max")
    closed = row.get("lvr_min_inclusive", lo > 0)
    upper_closed = row.get("lvr_max_inclusive", True)
    if hi is not None and (hi <= 0 or hi < lo or hi == lo and not (closed and upper_closed)):
        raise ValueError("Empty LVR interval")
    if hi is None and "lvr_max_inclusive" in row:
        raise ValueError("LVR upper endpoint unavailable")
    if "lvr_tier" in row and (not isinstance(row["lvr_tier"], str) or len(row["lvr_tier"]) > 65536):
        raise ValueError("Invalid LVR label")
    left = ">=" if closed else ">"
    lower = format(Decimal(str(lo or 0)), "f")
    label = f"lvr_{left}{lower}"
    if hi is not None:
        right = "<=" if upper_closed else "<"
        label += f"-{right}{Decimal(str(hi)):f}"
    projected = {k: v for k, v in row.items() if k not in _LVR_FIELDS}
    return dict(tier, row=dict(projected, lvr_tier=label + "%"))


def _ready_deposit(tier):
    """Keep a conditional ribbon visible even if a second structure conflicts."""
    row = tier["row"]
    conditional = {"bonus", "intro", "introductory"}
    explicit = row.get("rate_structure")
    ribbon = row.get("ribbon_rate_structure")
    if (not isinstance(explicit, str) or not isinstance(ribbon, str)
            or explicit.lower().strip() in conditional or ribbon.lower().strip() not in conditional):
        return tier
    projected = dict(row)
    del projected["rate_structure"]
    return dict(tier, row=projected)


def _coalesce(tiers):
    """Merge observed intervals without filling gaps, dropping rates or crossing evidence."""
    if len(tiers) == 1:
        return tiers[0]
    events = defaultdict(list)
    for number, tier in enumerate(tiers):
        for start, length, prices, proof in tier["spans"]:
            events[start].append((number, (prices, proof)))
            events[start + length].append((number, None))
    spans, active = [], {}
    last = 0
    for offset in sorted(events):
        if active:
            evidence = {proof for _, proof in active.values()}
            if len(evidence) != 1:
                raise ValueError("Conflicting simultaneous tier evidence")
            prices = sorted(price for values, _ in active.values() for price in values)
            proof = next(iter(evidence))
            if spans and sum(spans[-1][:2]) == last and spans[-1][2:] == [prices, proof]:
                spans[-1][1] += offset - last
            else:
                spans.append([last, offset - last, prices, proof])
        for number, entry in events[offset]:
            if entry is None:
                del active[number]
            else:
                active[number] = entry
        last = offset
    return dict(tiers[0], spans=spans)


def project_ready(catalogue, *, validate_original):
    """The signed compiler must validate the source before any consolidation."""
    sections = catalogue.get("sections") if isinstance(catalogue, dict) else None
    if not isinstance(sections, dict):
        return catalogue
    output = dict(sections)
    checked = False
    for name, project in (("Mortgage", _ready_mortgage), ("Savings", _ready_deposit), ("TD", _ready_deposit)):
        items = sections.get(name)
        if not isinstance(items, list):
            continue
        projected = [project(tier) for tier in items]
        if all(a is b for a, b in zip(projected, items)):
            continue
        groups = defaultdict(list)
        for tier in projected:
            groups[canonical(tier["row"])].append(tier)
        if len(groups) < len(items) and not checked:
            # A duplicate already present in the input, bad price, unsorted
            # span or evidence mismatch must not be repaired by consolidation.
            validate_original(catalogue)
            checked = True
        output[name] = [_coalesce(group) for group in groups.values()]
    return dict(catalogue, sections=output)
