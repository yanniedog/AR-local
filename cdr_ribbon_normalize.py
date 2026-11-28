"""AustralianRates-aligned ribbon facets for flattened CDR rate rows.

Imports cdr_taxonomy at call-time (not module-load) to avoid a circular
dependency — cdr_taxonomy is a leaf module with no upward imports.

Logic mirrors dashboard/cdr-ribbon-map.js so export JSON/SQLite can stay slim without
embedding full cleaned rate payloads in ``details_json``.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

from cdr_lvr import intersect_bounds, interval_tier, invalid_structured_bounds, minimum_inclusive, percent as lvr_percent

_YEARS_AND_MONTHS = re.compile(r"^P(\d+)Y(\d+)M$", re.IGNORECASE)
_ISO_DURATION = re.compile(r"^P(\d+)([DMYW])$", re.IGNORECASE)
_MONTH_RE = re.compile(r"(\d+)\s*(?:MONTH|MTH|MO)", re.IGNORECASE)
_DAY_RE = re.compile(r"(\d+)\s*DAY", re.IGNORECASE)
_YEAR_RE = re.compile(r"(\d+)\s*YEAR", re.IGNORECASE)
_LVR_RANGE = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*(?:-|to)\s*(\d{1,2}(?:\.\d+)?)\s*%")
_LVR_LE = re.compile(r"(?:<=|under|up to|maximum|max)\s*(\d{1,2}(?:\.\d+)?)\s*%")
_ANY_PCT_FOR_LVR = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*%")
_BOUNDS_PAIR = re.compile(
    r"(\d{1,3}(?:\.\d+)?)\s*(?:-|to)\s*(\d{1,3}(?:\.\d+)?)\s*%?",
)
_BOUND_LE = re.compile(r"(?:<=|under|up to|maximum|max|below)\s*(\d{1,3}(?:\.\d+)?)\s*%?")
_BOUND_GE = re.compile(r"(?:>=|over|above|from)\s*(\d{1,3}(?:\.\d+)?)\s*%?")
_BOUND_SINGLE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")
_FIXED_TERM_YEARS = re.compile(r"fixed[^0-9]*(\d+)", re.IGNORECASE)
_FIXED_TERM_ISO = re.compile(r"\bp(\d+)y\b", re.IGNORECASE)
_BUNDLE_VARIABLE = re.compile(r"^bundle[_-]?discount[_-]?variable\b", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# Ribbon aggregate - the SINGLE source of truth shared by the dashboard server
# (cdr_dashboard_server.bank_ribbon_payload) and the mobile payload builder
# (app_payload.build_payload). Both must rank/aggregate on the same rate metric,
# so the implementation lives here and is imported by both. Do not re-inline it.
# --------------------------------------------------------------------------- #
def normalized_rate_value(raw: Any, dataset: str, percent_style: bool) -> Optional[float]:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not value or value <= 0:
        return None
    if percent_style:
        return value / 100.0
    if dataset == "Mortgage" and 0.3 < value <= 1:
        return value / 10.0
    return value / 100.0 if value > 1 else value


def ribbon_stats(values: List[float]) -> Dict[str, Optional[float]]:
    if not values:
        return {"min": None, "max": None, "mean": None, "median": None}
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    median = ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return {
        "min": ordered[0],
        "max": ordered[-1],
        "mean": sum(ordered) / n,
        "median": median,
    }


# Comparison rate (fees folded in) is the default metric for every ranking and
# aggregation; deposits carry none, so this falls back to the headline rate.
def effective_rate(row: Mapping[str, Any]) -> Any:
    comparison = row.get("comparison_rate")
    try:
        value = float(comparison)
    except (TypeError, ValueError):
        value = None
    if value is not None and value > 0:
        return comparison
    return row.get("rate")


def aggregate_ribbon(rows: List[Mapping[str, Any]], section: str, *, include_provenance: bool = False) -> Dict[str, Any]:
    keys = [
        str(row.get("product_key") or row.get("product_id") or row.get("product_name") or "")
        for row in rows
    ]
    percent_style: set[str] = set()
    for key, row in zip(keys, rows):
        try:
            raw = float(effective_rate(row))
        except (TypeError, ValueError):
            continue
        if key and raw > 1:
            percent_style.add(key)

    providers: Dict[str, Dict[str, Any]] = {}
    rates: List[float] = []
    products: set[str] = set()
    carry_count = 0
    for key, row in zip(keys, rows):
        rate = normalized_rate_value(effective_rate(row), section, key in percent_style)
        if rate is None:
            continue
        provider = str(row.get("provider") or "Unknown")
        products.add(key)
        rates.append(rate)
        bucket = providers.setdefault(provider, {"rates": [], "products": set(), "carry_count": 0})
        bucket["rates"].append(rate)
        bucket["products"].add(key)
        if row.get("carry_forward") == "1":
            carry_count += 1
            bucket["carry_count"] += 1

    return {
        "counts": {
            "rates": len(rates),
            "products": len(products),
            "providers": len(providers),
            **({"observed_rates": len(rates) - carry_count, "carry_forward_rates": carry_count}
               if include_provenance else {}),
        },
        "range": ribbon_stats(rates),
        "providers": [
            {
                "provider": provider,
                "rates": len(bucket["rates"]),
                "products": len(bucket["products"]),
                **({"observed_rates": len(bucket["rates"]) - bucket["carry_count"],
                    "carry_forward_rates": bucket["carry_count"]} if include_provenance else {}),
                **ribbon_stats(bucket["rates"]),
            }
            for provider, bucket in sorted(providers.items())
        ],
    }


def compact_history(
    run_dates: List[str],
    aggregates: Mapping[str, Mapping[str, Any]],
    *, include_provenance: bool = False,
) -> Dict[str, Any]:
    """Reshape per-day ``aggregate_ribbon`` outputs into a compact history series.

    ``aggregates`` maps each run_date to ``aggregate_ribbon(rows, section)`` for
    that day. ``points`` is dense — one entry per ``run_dates`` day, with nulls on
    days that have no data. ``providers[*].by_date`` is a SPARSE date->stats map
    (only the days a provider published), so callers index it by date, not by
    position. This compact shape replaces shipping raw per-product history rows to
    the client, while staying on the same comparison-rate metric the live ribbon uses.
    """
    ordered = list(run_dates)
    points: List[Dict[str, Any]] = []
    prov_series: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for date in ordered:
        agg = aggregates.get(date)
        if not agg:
            points.append({"date": date, "min": None, "max": None, "mean": None, "median": None, "count": 0,
                           **({"observed_count": 0, "carry_forward_count": 0} if include_provenance else {})})
            continue
        rng = agg.get("range") or {}
        counts = agg.get("counts") or {}
        points.append({
            "date": date,
            "min": rng.get("min"),
            "max": rng.get("max"),
            "mean": rng.get("mean"),
            "median": rng.get("median"),
            "count": counts.get("rates", 0),
            **({"observed_count": counts.get("observed_rates", 0),
                "carry_forward_count": counts.get("carry_forward_rates", 0)} if include_provenance else {}),
        })
        for prov in agg.get("providers") or []:
            name = prov.get("provider") or "Unknown"
            prov_series.setdefault(name, {})[date] = {
                "min": prov.get("min"),
                "max": prov.get("max"),
                "mean": prov.get("mean"),
                "median": prov.get("median"),
                "count": prov.get("rates", 0),
                **({"observed_count": prov.get("observed_rates", 0),
                    "carry_forward_count": prov.get("carry_forward_rates", 0)} if include_provenance else {}),
            }
    providers = [
        {"provider": name, "by_date": series}
        for name, series in sorted(prov_series.items())
    ]
    return {"run_dates": ordered, "points": points, "providers": providers}


def _lower_join(*parts: Any) -> str:
    """Lowercase phrase from joined non-empty trimmed string parts.

    None is skipped; booleans are skipped (ribbon hints should be strings — use
    literal "true"/"false" if needed). Numeric 0 becomes "0"; we do not apply
    Python truthiness on non-bools so emptiness is only from str(p).strip().
    """

    bits: List[str] = []
    for p in parts:
        if p is None or isinstance(p, bool):
            continue
        s = str(p).strip()
        if s:
            bits.append(s)
    return " ".join(bits).lower()


def _lower(text: Any) -> str:
    return str(text or "").strip().lower()


def _days_in_months(days: float) -> float:
    # A 27-day term is shorter than one month. Keep that distinction until the
    # ribbon omits fractional months and the exact day term is displayed.
    return days / 30 if days < 30 else math.floor(days / 30 + 0.5)


def parse_term_months(duration: Any) -> Optional[float]:
    t = str(duration or "").strip().upper()
    compound = _YEARS_AND_MONTHS.fullmatch(t)
    if compound:
        return int(compound[1]) * 12 + int(compound[2])
    m = _ISO_DURATION.match(t)
    if m:
        n = float(m.group(1))
        unit = m.group(2).upper()
        if unit == "M":
            return n
        if unit == "D":
            return _days_in_months(n)
        if unit == "Y":
            return n * 12
        if unit == "W":
            return _days_in_months(n * 7)

    tm = _MONTH_RE.search(t)
    if tm:
        return float(tm.group(1))

    dm = _DAY_RE.search(t)
    if dm:
        return _days_in_months(float(dm.group(1)))

    ym = _YEAR_RE.search(t)
    if ym:
        return float(ym.group(1)) * 12

    try:
        num = float(t)
    except ValueError:
        return None
    if math.isfinite(num) and 0 < num <= 1200:
        return num

    return None


def extract_fixed_rate_term_years(text: str) -> str:
    """Years for ribbon fixed_rate_term tier (matches site ar-ribbon-format.js)."""
    value = _lower(text)
    if not value or value == "variable":
        return ""
    m = re.match(r"^fixed_(\d+)yr$", value)
    if m:
        return str(int(m.group(1)))
    m = _FIXED_TERM_YEARS.search(value)
    if m:
        return str(int(m.group(1)))
    m = _FIXED_TERM_ISO.search(value)
    if m:
        return str(int(m.group(1)))
    return ""


def normalize_rate_structure_group(text: str) -> str:
    """Collapse CDR rate text to ribbon tree keys: variable | fixed."""
    value = _lower(text)
    if not value:
        return ""
    if value == "variable" or re.match(r"^variable\b", value) or _BUNDLE_VARIABLE.match(value):
        return "variable"
    if value == "fixed" or re.match(r"^fixed\b", value):
        return "fixed"
    if extract_fixed_rate_term_years(value):
        return "fixed"
    head = value.split(None, 1)[0] if value.split() else value
    if head in ("variable", "var"):
        return "variable"
    if head == "fixed":
        return "fixed"
    if re.search(r"\bvariable\b", value[:96]) and not re.match(r"^fixed\b", value):
        return "variable"
    return ""


def normalize_td_rate_structure_group(text: str, deposit_kind: str) -> str:
    """Deposit ribbon rate_structure tier keys (short slugs for the tree)."""
    kind = _lower(deposit_kind)
    if kind in ("base", "bonus", "introductory", "bundle", "total"):
        return kind
    value = _lower(text)
    if not value:
        return "base"
    if "intro" in value:
        return "introductory"
    if "bonus" in value:
        return "bonus"
    if "bundle" in value:
        return "bundle"
    if "total" in value:
        return "total"
    grouped = normalize_rate_structure_group(value)
    if grouped:
        return grouped
    return kind or "base"


def normalize_repayment_type(hints: str) -> str:
    t = _lower(hints)
    if (
        "interest only" in t
        or "interest_only" in t
        or "interestonly" in t
        or re.search(r"\binterest[_\s]*only[_\s]*(?:fixed|variable)?\b", t)
    ):
        return "interest_only"
    return "principal_and_interest"


def tier_for_boundary(percent: Any) -> str:
    try:
        p = float(percent)
    except (TypeError, ValueError):
        return "lvr_unspecified"

    if 0 < p <= 1:
        p = round(p * 100, 4)
    if p <= 60:
        return "lvr_=60%"
    if p <= 70:
        return "lvr_60-70%"
    if p <= 80:
        return "lvr_70-80%"
    if p <= 85:
        return "lvr_80-85%"
    if p <= 90:
        return "lvr_85-90%"
    return "lvr_90-95%"


# LVR/LTV encoded in free text with a BARE number (no % sign) and plain </>/<=/>=
# operators — the %-anchored regexes above miss these. Real examples from the feed:
# Cairns Bank "CLASSIC HOME LOAN VARIABLE <60 LVR IO", "... >90 LVR PI".
_LVR_SIGNAL_RE = re.compile(r"(?<![a-z])(?:lvr|ltv|loan[\s_-]*to[\s_-]*value)(?![a-z])", re.IGNORECASE)
_LVR_LABEL = r"(?:lvr|ltv|loan[\s_-]*to[\s_-]*value)"
_LVR_NAME_RANGE = re.compile(
    rf"(\d{{1,3}}(?:\.\d+)?)\s*%?\s*(?:-|to)\s*(\d{{1,3}}(?:\.\d+)?)\s*%?\s*{_LVR_LABEL}"
    rf"|{_LVR_LABEL}\s*:?\s*(\d{{1,3}}(?:\.\d+)?)\s*%?\s*(?:-|to)\s*(\d{{1,3}}(?:\.\d+)?)",
    re.IGNORECASE,
)
# Operator alternation: symbols, natural-language comparators, and bound words.
# Operator is OPTIONAL in both forms below so a bare "80 LVR" / "LVR 80" parses.
_LVR_OP = (
    r"<=|>=|<|>|less[\s_-]*than[\s_-]*or[\s_-]*equal[\s_-]*to|greater[\s_-]*than[\s_-]*or[\s_-]*equal[\s_-]*to"
    r"|less[\s_-]*than|greater[\s_-]*than|more[\s_-]*than|no[\s_-]*more[\s_-]*than"
    r"|at[\s_-]*least|at[\s_-]*most|under|below|over|above|from"
    r"|max(?:imum)?|min(?:imum)?|up[\s_-]*to"
)
_LVR_NAME_OP = re.compile(
    rf"(?:({_LVR_OP})\s*)?(\d{{1,3}}(?:\.\d+)?)\s*%?\s*{_LVR_LABEL}"
    rf"|{_LVR_LABEL}\s*:?\s*(?:({_LVR_OP})\s*)?(\d{{1,3}}(?:\.\d+)?)",
    re.IGNORECASE,
)
_LVR_TIER_ORDER = ("lvr_=60%", "lvr_60-70%", "lvr_70-80%", "lvr_80-85%", "lvr_85-90%", "lvr_90-95%")
_LVR_LOWER_BOUND_OPS = frozenset(
    {">", ">=", "over", "above", "greater than", "greater than or equal to",
     "more than", "at least", "from", "min", "minimum"}
)


def _bump_tier_up(tier: str) -> str:
    try:
        i = _LVR_TIER_ORDER.index(tier)
    except ValueError:
        return tier
    return _LVR_TIER_ORDER[min(i + 1, len(_LVR_TIER_ORDER) - 1)]


def _is_lower_bound_op(op: Optional[str]) -> bool:
    # Normalize whitespace/underscore/hyphen joins so "greater_than" == "greater than".
    o = re.sub(r"[\s_-]+", " ", (op or "").strip().lower())
    return o in _LVR_LOWER_BOUND_OPS


def named_lvr_tier(text: str) -> str:
    """Tier from LVR/LTV stated with a bare number, e.g. '<60 LVR', '>90 LVR',
    '70-80 LVR', '80 LVR', 'LVR less than 70', 'greater than 90 LVR'. Returns ''
    when there is no LVR signal or no parseable number.

    A range, a bare number, or an upper-bound operator (``<``/``<=``/under/max/
    'less than') maps on its upper value; a lower-bound operator (``>``/``>=``/
    over/min/'greater than'/'more than') bumps one tier up so '>90 LVR' lands in
    lvr_90-95% rather than lvr_85-90%.
    """
    txt = _lower(text)
    if not txt or not _LVR_SIGNAL_RE.search(txt):
        return ""
    m = _LVR_NAME_RANGE.search(txt)
    if m:
        hi = m.group(2) or m.group(4)
        if hi is not None:
            return tier_for_boundary(float(hi))
    m = _LVR_NAME_OP.search(txt)
    if m:
        op = m.group(1) or m.group(3)
        num = m.group(2) or m.group(4)
        if num is not None:
            base = tier_for_boundary(float(num))
            return _bump_tier_up(base) if _is_lower_bound_op(op) else base
    return ""


def normalize_lvr_tier(context_text: str, min_lvr: Any, max_lvr: Any) -> str:
    hi_finite = isinstance(max_lvr, (int, float)) and math.isfinite(float(max_lvr))
    lo_finite = isinstance(min_lvr, (int, float)) and math.isfinite(float(min_lvr))

    if hi_finite or lo_finite:
        return interval_tier(min_lvr, max_lvr)

    txt = _lower(context_text)

    rg = _LVR_RANGE.search(txt)
    if rg:
        hi2 = float(rg.group(2))
        if math.isfinite(hi2):
            return tier_for_boundary(hi2)

    le = _LVR_LE.search(txt)
    if le:
        hi3 = float(le.group(1))
        if math.isfinite(hi3):
            return tier_for_boundary(hi3)

    ap = _ANY_PCT_FOR_LVR.search(txt)
    if ap and ("lvr" in txt or "loan to value" in txt or "ltv" in txt):
        hi4 = float(ap.group(1))
        if math.isfinite(hi4):
            return tier_for_boundary(hi4)

    return "lvr_unspecified"


def _text_has_lvr_signal(text: str) -> bool:
    t = _lower(text)
    return "lvr" in t or "loan to value" in t or "ltv" in t


def parse_lvr_bounds_from_text_blob(text: str) -> Tuple[Optional[float], Optional[float]]:
    """Parse LVR-ish percent bounds from free text that already mentions LVR/LTV."""
    txt = _lower(text)
    if not txt.strip() or not _text_has_lvr_signal(txt):
        return (None, None)

    bp = _BOUNDS_PAIR.search(txt)
    if bp:
        lo, hi = float(bp.group(1)), float(bp.group(2))
        if math.isfinite(lo) and math.isfinite(hi):
            return (lo, hi)

    le2 = _BOUND_LE.search(txt)
    if le2:
        return (None, float(le2.group(1)))

    ge = _BOUND_GE.search(txt)
    if ge:
        return (float(ge.group(1)), None)

    sg = _BOUND_SINGLE.search(txt)
    if sg:
        return (None, float(sg.group(1)))

    return (None, None)


def extract_product_lvr_constraints(product_rec: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """CDR product-level constraints that mention LVR/LTV."""
    out: List[Dict[str, Any]] = []
    raw = product_rec.get("constraints")
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        blob = _lower_join(
            item.get("constraintType"),
            item.get("additionalInfo"),
            item.get("additionalValue"),
            item.get("name"),
        )
        if "lvr" in blob or "loan to value" in blob or "ltv" in blob:
            out.append(dict(item))
    return out


def resolve_lvr_tier(
    context_text: str,
    rate_item: Mapping[str, Any],
    product_constraints: Optional[List[Mapping[str, Any]]] = None,
) -> Tuple[str, str]:
    """Return (lvr_tier slug, lvr_source) for a mortgage lending rate."""
    product_constraints = product_constraints or []
    if invalid_structured_bounds(rate_item, product_constraints):
        return "lvr_unspecified", "rate_structured"
    l_min, l_max = parse_lvr_bounds_from_rate_item(rate_item, include_text=False)
    source = "rate_structured" if l_min is not None or l_max is not None else "none"
    product_bounds = parse_lvr_bounds_from_constraints(
        [x for x in product_constraints if isinstance(x, Mapping)]
    ) or (None, None)
    inclusive = minimum_inclusive(rate_item, l_min, lvr_bounds_from_context)
    # A named lower bound must survive a product-wide upper limit. The cap
    # constrains the rate interval; it does not replace its lower boundary.
    if source == "none" and _text_has_lvr_signal(context_text):
        named_bounds = lvr_bounds_from_context(context_text)
        if named_bounds is not None:
            l_min, l_max, inclusive = named_bounds
            source = "context_text"
    if source == "none" and product_bounds != (None, None):
        l_min, l_max = product_bounds
        source = "product_constraints"
    if l_min is not None or l_max is not None:
        if product_bounds[0] is not None and (l_min is None or lvr_percent(product_bounds[0]) > lvr_percent(l_min)):
            inclusive = True  # A stricter structured product minimum is inclusive.
        l_min, l_max = intersect_bounds((l_min, l_max), product_bounds)
        return interval_tier(l_min, l_max, inclusive=inclusive), source

    if context_text.strip() and _text_has_lvr_signal(context_text):
        # Operator-aware name parser FIRST: it handles lower-bound forms
        # ("over 80 LVR", ">90 LVR", "from 80 LVR") that the %-bounds heuristics
        # below would otherwise mis-read as an upper bound (Codex PR #146).
        named = named_lvr_tier(context_text)
        if named:
            return named, "context_text"
        tier = normalize_lvr_tier(context_text, None, None)
        if tier != "lvr_unspecified":
            return tier, "context_text"
        ctx_min, ctx_max = parse_lvr_bounds_from_text_blob(context_text)
        if ctx_min is not None or ctx_max is not None:
            tier2 = normalize_lvr_tier("", ctx_min, ctx_max)
            if tier2 != "lvr_unspecified":
                return tier2, "context_text"

    if product_constraints:
        return "lvr_unspecified", "product_unparsed"
    return "lvr_unspecified", source


def lvr_bounds_from_context(text: str, *, explicit_only: bool = False) -> Optional[Tuple[Optional[float], Optional[float], bool]]:
    """Operator-aware text bounds; a bare named number is an upper boundary."""
    txt = _lower(text)
    if not _LVR_SIGNAL_RE.search(txt):
        return None
    match = _LVR_NAME_RANGE.search(txt)
    if match:
        lo, hi = float(match.group(1) or match.group(3)), float(match.group(2) or match.group(4))
        return (lo, hi, not lo.is_integer())
    suffix_bound = re.search(rf"(\d{{1,3}}(?:\.\d+)?)\s*%?\s*(?:or more|or above|and above|or greater)\s*{_LVR_LABEL}", txt)
    if suffix_bound:
        return (float(suffix_bound[1]), None, True)
    match = _LVR_NAME_OP.search(txt)
    if not match:
        return None
    op = match.group(1) or match.group(3)
    number = float(match.group(2) or match.group(4))
    suffix = txt[match.end():]
    if re.match(r"\s*%?\s*(?:or more|or above|and above|or greater)", suffix):
        return (number, None, True)
    if _is_lower_bound_op(op):
        inclusive = re.sub(r"[\s_-]+", " ", (op or "").strip()) in {
            ">=", "greater than or equal to", "at least", "from", "min", "minimum"
        }
        return (number, None, inclusive)
    if explicit_only and not op:
        return None
    return (None, number, True)


def parse_numeric(value: Any) -> Optional[float]:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def parse_lvr_bounds_from_constraints(constraints: List[Mapping[str, Any]]) -> Optional[Tuple[Optional[float], Optional[float]]]:
    min_lo: Optional[float] = None
    max_hi: Optional[float] = None
    for c in constraints:
        ctype = _lower(c.get("constraintType") or "")
        info = _lower(c.get("additionalInfo") or "")
        if "lvr" not in ctype and "loan to value" not in ctype and "ltv" not in ctype:
            if "lvr" not in info and "loan to value" not in info and "ltv" not in info:
                continue
        additional = parse_numeric(c.get("additionalValue"))
        min_value = parse_numeric(c.get("minValue"))
        max_value = parse_numeric(c.get("maxValue"))
        if "min" in ctype:
            candidate = additional if additional is not None else min_value
            min_lo, _ = intersect_bounds((min_lo, None), (candidate, None))
        elif "max" in ctype:
            candidate = additional if additional is not None else max_value
            _, max_hi = intersect_bounds((None, max_hi), (None, candidate))
        else:
            if min_value is not None:
                min_lo, _ = intersect_bounds((min_lo, None), (min_value, None))
            if max_value is not None:
                _, max_hi = intersect_bounds((None, max_hi), (None, max_value))
            elif additional is not None:
                _, max_hi = intersect_bounds((None, max_hi), (None, additional))
    return (min_lo, max_hi) if (min_lo is not None or max_hi is not None) else None


def parse_lvr_bounds_from_rate_item(item: Mapping[str, Any], *, include_text: bool = True) -> Tuple[Optional[float], Optional[float]]:
    conc = item.get("constraints")
    structured = (None, None)
    if isinstance(conc, list):
        parsed = parse_lvr_bounds_from_constraints([x for x in conc if isinstance(x, Mapping)])
        if parsed is not None:
            structured = parsed

    tiers = item.get("tiers")
    if isinstance(tiers, list):
        for tier in tiers:
            if not isinstance(tier, Mapping):
                continue
            tier_name = _lower_join(
                str(tier.get("name") or ""),
                str(tier.get("unitOfMeasure") or ""),
                str(tier.get("rateApplicationMethod") or ""),
            )
            if not _LVR_SIGNAL_RE.search(tier_name):
                continue
            t_min = parse_numeric(tier.get("minimumValue"))
            t_max = parse_numeric(tier.get("maximumValue"))
            named = lvr_bounds_from_context(str(tier.get("name") or ""), explicit_only=t_min is not None or t_max is not None)
            if named:
                t_min = t_min if t_min is not None else named[0]
                t_max = t_max if t_max is not None else named[1]
            if t_min is not None or t_max is not None:
                structured = intersect_bounds(structured, (t_min, t_max))

    if structured != (None, None):
        return structured

    if not include_text:
        return (None, None)
    extra = "|".join(
        str(item.get(part) or "")
        for part in ("additionalValue", "additionalInfo", "name")
    )
    if not extra.strip("|"):
        return (None, None)

    txt = _lower(extra)
    if not _text_has_lvr_signal(txt):
        return (None, None)
    named_bounds = lvr_bounds_from_context(txt)
    if named_bounds is not None:
        return named_bounds[:2]
    bp = _BOUNDS_PAIR.search(txt)
    if bp:
        lo, hi = float(bp.group(1)), float(bp.group(2))
        if math.isfinite(lo) and math.isfinite(hi):
            return (lo, hi)

    le2 = _BOUND_LE.search(txt)
    if le2:
        return (None, float(le2.group(1)))

    ge = _BOUND_GE.search(txt)
    if ge:
        return (float(ge.group(1)), None)

    sg = _BOUND_SINGLE.search(txt)
    if sg:
        return (None, float(sg.group(1)))

    return (None, None)


def normalize_feature_set(text: str, annual_fee: Optional[float]) -> str:
    t = _lower(text)
    if (
        "package" in t
        or "advantage" in t
        or "premium" in t
        or "offset" in t
        or (annual_fee is not None and annual_fee > 0)
    ):
        return "premium"
    return "basic"


def parse_tier_bounds(rate_rec: Mapping[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    tiers = rate_rec.get("tiers")
    if not isinstance(tiers, list):
        return (None, None)
    for tier in tiers:
        if not isinstance(tier, Mapping):
            continue
        unit = str(tier.get("unitOfMeasure") or "").upper()
        if unit and unit not in ("DOLLAR", "AMOUNT"):
            continue
        t_min = parse_numeric(tier.get("minimumValue"))
        t_max = parse_numeric(tier.get("maximumValue"))
        if t_min is not None or t_max is not None:
            return (t_min, t_max)
    return (None, None)


def normalize_account_type(product_hint: str) -> str:
    t = _lower(product_hint)
    if "at call" in t or "at_call" in t:
        return "at_call"
    if "savings" in t or "saver" in t or "save account" in t:
        return "savings"
    if "transaction" in t or "everyday" in t or "spending" in t:
        return "transaction"
    return "savings"


def normalize_deposit_rate_kind(raw: Any) -> str:
    t = _lower(raw)
    if "bonus" in t:
        return "bonus"
    if "introductory" in t or "intro" in t:
        return "introductory"
    if "bundle" in t or "bundled" in t:
        return "bundle"
    if "total" in t:
        return "total"
    return "base"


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
    r"\binterest\b.*\b(?:paid|payment|maturity|fortnightly|weekly|monthly|quarterly|annually|annual|semi[- ]annually)\b"
)


def normalize_interest_payment(item: Mapping[str, Any], term_months: Optional[float]) -> str:
    app_type = _lower(item.get("applicationType"))
    frequency = str(item.get("applicationFrequency") or "").strip().upper()
    cadence = {"P14D": "fortnightly", "P2W": "fortnightly", "P28D": "four_weekly", "P4W": "four_weekly",
               "P1M": "monthly", "P3M": "quarterly", "P6M": "semi_annually",
               "P12M": "annually", "P1Y": "annually"}.get(frequency)
    text = [item.get("additionalInfo")]
    text.extend(tier.get("additionalInfo") for tier in (item.get("tiers") or []) if isinstance(tier, Mapping))
    explicit = set()
    unreviewed_payment_prose = False
    for value in text:
        if not isinstance(value, str):
            continue
        lowered = _lower(value)
        match = _PAYMENT_STATEMENT.fullmatch(lowered)
        if match:
            explicit.add(_PAYMENT_LABELS[match[1]])
        # Bank First allows the customer to nominate either payment schedule.
        elif lowered == "interest paid - fortnightly or monthly as nominated and balance on maturity":
            explicit.add("fortnightly_or_monthly")
        elif _PAYMENT_PROSE.search(lowered):
            unreviewed_payment_prose = True
    if unreviewed_payment_prose or len(explicit) > 1:
        return "unknown"
    named = next(iter(explicit), None)
    if named == "fortnightly_or_monthly":
        return named if app_type == "periodic" and cadence in {"fortnightly", "monthly"} else "unknown"
    if app_type in {"maturity", "at_maturity"}:
        if named and named != "at_maturity":
            # Two agreeing source fields can identify a periodic option even
            # when its enum says MATURITY. A lone contradiction stays unknown.
            return named if named == cadence else "unknown"
        return "at_maturity"
    if named:
        if app_type == "periodic" and cadence and named != cadence:
            # NAB encodes a single payment at the contractual maturity as PERIODIC.
            if named != "at_maturity" or not term_months or parse_term_months(frequency) != term_months:
                return "unknown"
        return named
    return cadence or "unknown"


def _num_or_empty(val: Optional[float]) -> str:
    if val is None or not math.isfinite(val):
        return ""
    nearest = round(val)
    # Never rstrip("0") on integer-form strings: "100".rstrip("0") → "10".
    # abs_tol only — rel_tol allows O(magnitude) slack and mis-formats large non-integers.
    if math.isclose(val, nearest, rel_tol=0.0, abs_tol=1e-9):
        return str(int(nearest))
    text = f"{val:.12g}"
    if "e" not in text.lower():
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def ribbon_columns_for_bank_rate_row(
    dataset: str,
    rate_family: str,
    flat_base: Mapping[str, Any],
    cleaned_item: Mapping[str, Any],
    *,
    product_lvr_constraints: Optional[List[Mapping[str, Any]]] = None,
    product_eligibility: Optional[List[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return discrete ribbon-aligned columns merged into export bank rate rows."""
    from cdr_taxonomy import (
        classify_account_standardness as _classify_standardness,
        classify_bank_rate_row as _classify,
    )

    defaults: Dict[str, Any] = {
        "ribbon_normalized": False,
        "security_purpose": "",
        "ribbon_repayment_type": "",
        "lvr_tier": "",
        "lvr_source": "",
        "ribbon_rate_structure": "",
        "ribbon_fixed_term": "",
        "account_type": "",
        "ribbon_deposit_kind": "",
        "balance_min": "",
        "balance_max": "",
        "term_months": "",
        "interest_payment": "",
        "feature_set": "",
        "taxonomy_path": "",
        "account_class": "",
    }
    # Standard vs non-standard applies to every section/dataset (loans included).
    # Set on defaults so it rides through each branch's `dict(defaults)` copy and
    # the fallthrough return without per-branch wiring.
    defaults["account_class"] = _classify_standardness(
        flat_base.get("product_name"),
        flat_base.get("category"),
        dataset,
        eligibility=product_eligibility,
    )

    if dataset == "Mortgage" and rate_family == "lending":
        structured = _lower_join(flat_base.get("loan_purpose") or "", str(cleaned_item.get("loanPurpose") or ""))
        security_purpose = "investment" if "invest" in structured else "owner_occupied"
        repayment_hints = " ".join(
            str(x or "")
            for x in (flat_base.get("repayment_type"), cleaned_item.get("repaymentType"))
        )
        ribbon_repayment = normalize_repayment_type(repayment_hints)
        lending_rate_type = str(cleaned_item.get("lendingRateType") or flat_base.get("rate_type") or "").strip()
        context_parts = [
            str(cleaned_item.get("additionalInfo") or ""),
            str(cleaned_item.get("additionalValue") or ""),
            str(cleaned_item.get("name") or ""),
        ]
        context_text = " | ".join(p for p in context_parts if p)
        rate_structure_text = " ".join(
            str(p).strip()
            for p in (
                lending_rate_type,
                str(cleaned_item.get("name") or ""),
                flat_base.get("term") or "",
                context_text,
            )
            if p
        ).strip()
        full_context = " ".join(p for p in (context_text, flat_base.get("product_name") or "") if p)
        lvr_tier, lvr_source = resolve_lvr_tier(
            full_context,
            cleaned_item,
            product_lvr_constraints,
        )
        feature_set = normalize_feature_set(full_context, None)
        rate_structure_group = normalize_rate_structure_group(rate_structure_text)
        fixed_term = (
            extract_fixed_rate_term_years(rate_structure_text) if rate_structure_group == "fixed" else ""
        )
        out = dict(defaults)
        out.update(
            {
                "ribbon_normalized": True,
                "security_purpose": security_purpose,
                "ribbon_repayment_type": ribbon_repayment,
                "lvr_tier": lvr_tier,
                "lvr_source": lvr_source,
                "ribbon_rate_structure": rate_structure_group,
                "ribbon_fixed_term": fixed_term,
                "feature_set": feature_set,
            }
        )
        out["taxonomy_path"] = _classify(dataset, flat_base, out)
        return out

    if dataset == "Savings" and rate_family == "deposit":
        product_hint = " ".join(
            str(x or "")
            for x in (flat_base.get("product_name"), flat_base.get("category"))
        )
        account_type = normalize_account_type(product_hint)
        rate_kind = normalize_deposit_rate_kind(
            cleaned_item.get("depositRateType")
            or cleaned_item.get("rateType")
            or cleaned_item.get("type")
            or flat_base.get("rate_type")
        )
        b_min, b_max = parse_tier_bounds(cleaned_item)
        feature_set = normalize_feature_set(
            product_hint + " " + str(cleaned_item.get("additionalInfo") or ""),
            None,
        )
        out = dict(defaults)
        out.update(
            {
                "ribbon_normalized": True,
                "account_type": account_type,
                "ribbon_deposit_kind": rate_kind,
                "balance_min": _num_or_empty(b_min),
                "balance_max": _num_or_empty(b_max),
                "feature_set": feature_set,
            }
        )
        # All at-call savings accounts are non-standard, keyed on the authoritative
        # normalized account_type (not just the name marker) so none slip through.
        if account_type == "at_call":
            out["account_class"] = "non_standard"
        from cdr_savings_conditions import winner_rate_ribbons

        out.update(winner_rate_ribbons(cleaned_item))
        out["taxonomy_path"] = _classify(dataset, flat_base, out)
        return out

    if dataset == "TD" and rate_family == "deposit":
        term_m = parse_term_months(cleaned_item.get("additionalValue") or "") or parse_term_months(
            flat_base.get("term") or ""
        ) or parse_term_months(cleaned_item.get("name") or "") or parse_term_months(
            flat_base.get("product_name") or ""
        )
        if term_m is None or not math.isfinite(term_m) or term_m < 1:
            term_m = None

        b_min, b_max = parse_tier_bounds(cleaned_item)
        payment_text = str(cleaned_item.get("additionalInfo") or "")
        interest_payment = normalize_interest_payment(cleaned_item, term_m)
        deposit_rate_display = str(
            cleaned_item.get("depositRateType")
            or cleaned_item.get("rateType")
            or flat_base.get("rate_type")
            or ""
        ).strip()
        ribbon_kind = normalize_deposit_rate_kind(deposit_rate_display)
        rate_structure_text = " ".join(
            str(p).strip() for p in (deposit_rate_display, str(cleaned_item.get("name") or "")) if p
        ).strip()
        feature_set = normalize_feature_set(
            " ".join(p for p in (flat_base.get("product_name") or "", payment_text) if p),
            None,
        )

        rate_structure_group = normalize_td_rate_structure_group(rate_structure_text, ribbon_kind)
        out = dict(defaults)
        out.update(
            {
                "ribbon_normalized": True,
                "ribbon_deposit_kind": ribbon_kind,
                "term_months": _num_or_empty(term_m),
                "interest_payment": interest_payment,
                "ribbon_rate_structure": rate_structure_group,
                "feature_set": feature_set,
                "balance_min": _num_or_empty(b_min),
                "balance_max": _num_or_empty(b_max),
            }
        )
        out["taxonomy_path"] = _classify(dataset, flat_base, out)
        return out

    defaults["taxonomy_path"] = _classify(dataset, flat_base, defaults)
    return defaults
