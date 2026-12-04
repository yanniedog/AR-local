"""Structured rate-condition parsing and canonical LVR interval helpers."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

from cdr_savings_conditions import winner_rate_disclosures

_WS = re.compile(r"\s+")
_NUM = r"(\d[\d,]*(?:\.\d+)?)"
_MONEY = r"\$\s*(\d[\d,]*(?:\.\d+)?)\s*(k|m)?"

_LVR_BETWEEN_RE = re.compile(
    rf"\b(?:lvr|ltv|loan[\s_-]*to[\s_-]*value)\b[^.;\n]{{0,30}}?(?:between|from)\s+{_NUM}\s*%?\s*(?:and|to|-|–)\s*{_NUM}\s*%",
    re.I,
)
_LVR_PAIR_RE = re.compile(
    rf"\b(?:lvr|ltv|loan[\s_-]*to[\s_-]*value)\b[^.;\n]{{0,24}}?([<>]=?)?\s*{_NUM}\s*%?\s*(?:to|-|–)\s*([<>]=?)?\s*{_NUM}\s*%",
    re.I,
)
_LVR_SINGLE_RE = re.compile(
    rf"\b(?:lvr|ltv|loan[\s_-]*to[\s_-]*value)\b[^.;\n]{{0,24}}?(<=|>=|<|>|up\s+to|at\s+least|over|above|under|below|max(?:imum)?(?:\s+of)?|min(?:imum)?(?:\s+of)?)\s*{_NUM}\s*%",
    re.I,
)
_OP = r"(<=|>=|<|>|up\s+to|at\s+least|over|above|under|below|max(?:imum)?(?:\s+of)?|min(?:imum)?(?:\s+of)?)"
_BAL_RANGE_RE = re.compile(
    rf"\b(?:balance|balances|deposit|deposits)\b[^.;\n]{{0,24}}?(?:between|from)?\s*{_MONEY}\s*(?:and|to|-|–)\s*{_MONEY}",
    re.I,
)
_BAL_SINGLE_RE = re.compile(
    rf"\b(?:balance|balances|deposit|deposits)\b[^.;\n]{{0,24}}?{_OP}\s*{_MONEY}",
    re.I,
)
_BAL_PREFIX_RE = re.compile(
    rf"\b{_OP}\s+(?:(?:account|opening|deposit)\s+)?(?:balance|deposit)\b[^.;\n]{{0,12}}?{_MONEY}",
    re.I,
)
_LOAN_RANGE_RE = re.compile(
    rf"\b(?:loan\s+(?:amount|size)|borrow(?:ing)?)\b[^.;\n]{{0,24}}?(?:between|from)?\s*{_MONEY}\s*(?:and|to|-|–)\s*{_MONEY}",
    re.I,
)
_LOAN_SINGLE_RE = re.compile(
    rf"\b(?:loan\s+(?:amount|size)|borrow(?:ing)?)\b[^.;\n]{{0,24}}?{_OP}\s*{_MONEY}",
    re.I,
)
_LOAN_PREFIX_RE = re.compile(
    rf"\b{_OP}\s+(?:loan\s+(?:amount|size)|borrowing)\b[^.;\n]{{0,12}}?{_MONEY}",
    re.I,
)
_TERM_RANGE_RE = re.compile(
    rf"\b(?:term|period|fixed(?:\s+rate)?\s+period)\b[^.;\n]{{0,24}}?(?:between|from)?\s*{_NUM}\s*(?:to|-|–|and)\s*{_NUM}\s*(days?|months?|years?)\b",
    re.I,
)
_TERM_UPPER_RE = re.compile(
    rf"\b(?:up\s+to|maximum(?:\s+of)?|max(?:\s+of)?|<=)\s*{_NUM}\s*(days?|months?|years?)\s*(?:fixed|interest[\s-]+only|notice)?\s*(?:term|period)\b",
    re.I,
)
_TERM_SINGLE_RE = re.compile(
    rf"(?:\b(?:term|period|fixed(?:\s+rate)?\s+period|for|introductory\s+rate\s+for)\b[^.;\n]{{0,20}}?{_NUM}\s*(days?|months?|years?)\b|\b{_NUM}\s*(days?|months?|years?)\s+(?:notice\s+period|term|period)\b)",
    re.I,
)
_WINNER_RE = re.compile(r"\b(?:eligible\s+)?winners?\b", re.I)

_LVR_TIER_CANONICAL_RE = re.compile(r"^lvr_(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)%$")
_LVR_TIER_UPPER_RE = re.compile(r"^lvr_=(\d+(?:\.\d+)?)%$")
_LVR_TIER_BOUNDED_RE = re.compile(r"^lvr_(>=|>)(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?))?%$")


def _clean_decimal(raw: Optional[str], suffix: Optional[str] = None) -> Optional[str]:
    if not raw:
        return None
    try:
        num = Decimal(raw.replace(",", ""))
        if suffix:
            s = suffix.lower()
            if s == "k":
                num *= Decimal("1000")
            elif s == "m":
                num *= Decimal("1000000")
        text = format(num.normalize(), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"
    except (InvalidOperation, ValueError):
        return None


def _unit_plural(raw_unit: str) -> str:
    u = raw_unit.lower()
    if u.startswith("day"):
        return "days"
    if u.startswith("month"):
        return "months"
    return "years"


def _bound_side(op: str) -> Tuple[str, bool]:
    norm = _WS.sub(" ", op.strip().lower())
    if norm in ("<=", "up to", "max", "maximum", "maximum of"):
        return "upper", True
    if norm in ("<", "under", "below"):
        return "upper", False
    if norm in (">=", "at least", "min", "minimum", "minimum of"):
        return "lower", True
    return "lower", False


def _single_bound_condition(
    kind: str, subject: str, unit: str, op: str, val_text: Optional[str]
) -> Optional[Dict[str, Any]]:
    if val_text is None:
        return None
    side, inclusive = _bound_side(op)
    return {
        "kind": kind,
        "subject": subject,
        "unit": unit,
        side: {"value": val_text, "inclusive": inclusive},
    }


def _range_condition(
    kind: str,
    subject: str,
    unit: str,
    lo_text: Optional[str],
    hi_text: Optional[str],
    *,
    lo_inc: bool = True,
    hi_inc: bool = True,
) -> Optional[Dict[str, Any]]:
    if lo_text is None or hi_text is None:
        return None
    try:
        if Decimal(lo_text) > Decimal(hi_text):
            return None
    except InvalidOperation:
        return None
    return {
        "kind": kind,
        "subject": subject,
        "unit": unit,
        "lower": {"value": lo_text, "inclusive": lo_inc},
        "upper": {"value": hi_text, "inclusive": hi_inc},
    }


def parse_condition_text(text: str) -> Optional[Dict[str, Any]]:
    """Extract a single structured bound from a rate/tier disclosure sentence."""
    clean = _WS.sub(" ", str(text or "")).strip()
    if not clean:
        return None

    m = _LVR_BETWEEN_RE.search(clean)
    if m:
        return _range_condition("lvr", "lvr", "percent", _clean_decimal(m.group(1)), _clean_decimal(m.group(2)))

    m = _LVR_PAIR_RE.search(clean)
    if m:
        lo_inc = m.group(1) != ">"
        hi_inc = m.group(3) != "<"
        return _range_condition(
            "lvr",
            "lvr",
            "percent",
            _clean_decimal(m.group(2)),
            _clean_decimal(m.group(4)),
            lo_inc=lo_inc,
            hi_inc=hi_inc,
        )

    m = _LVR_SINGLE_RE.search(clean)
    if m:
        return _single_bound_condition("lvr", "lvr", "percent", m.group(1), _clean_decimal(m.group(2)))

    m = _LOAN_RANGE_RE.search(clean)
    if m:
        return _range_condition(
            "amount",
            "loan-amount",
            "AUD",
            _clean_decimal(m.group(1), m.group(2)),
            _clean_decimal(m.group(3), m.group(4)),
        )

    m = _LOAN_SINGLE_RE.search(clean) or _LOAN_PREFIX_RE.search(clean)
    if m:
        return _single_bound_condition("amount", "loan-amount", "AUD", m.group(1), _clean_decimal(m.group(2), m.group(3)))

    m = _BAL_RANGE_RE.search(clean)
    if m:
        return _range_condition(
            "balance",
            "balance",
            "AUD",
            _clean_decimal(m.group(1), m.group(2)),
            _clean_decimal(m.group(3), m.group(4)),
        )

    m = _BAL_SINGLE_RE.search(clean) or _BAL_PREFIX_RE.search(clean)
    if m:
        return _single_bound_condition("balance", "balance", "AUD", m.group(1), _clean_decimal(m.group(2), m.group(3)))

    m = _TERM_RANGE_RE.search(clean)
    if m:
        return _range_condition(
            "term",
            "term",
            _unit_plural(m.group(3)),
            _clean_decimal(m.group(1)),
            _clean_decimal(m.group(2)),
        )

    m = _TERM_UPPER_RE.search(clean)
    if m:
        return _single_bound_condition(
            "term",
            "fixed-term" if "fixed" in clean.lower() else "term",
            _unit_plural(m.group(2)),
            "<=",
            _clean_decimal(m.group(1)),
        )

    m = _TERM_SINGLE_RE.search(clean)
    if m:
        num_raw = m.group(1) or m.group(3)
        unit_raw = m.group(2) or m.group(4)
        val = _clean_decimal(num_raw) if num_raw else None
        if val is not None and unit_raw:
            return {
                "kind": "term",
                "subject": "fixed-term" if "fixed" in clean.lower() else "term",
                "unit": _unit_plural(unit_raw),
                "lower": {"value": val, "inclusive": True},
                "upper": {"value": val, "inclusive": True},
            }

    if _WINNER_RE.search(clean):
        return {"kind": "winner_rate", "subject": "rate-eligibility", "unit": "none"}
    return None


def _condition_label(parsed: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    if not parsed:
        return "Rate condition", "generic"
    labels = {
        "lvr": "LVR condition",
        "balance": "Balance condition",
        "term": "Term condition",
        "amount": "Loan amount condition",
        "winner_rate": "Winner-only promotional condition",
    }
    kind = parsed.get("kind") or ""
    return labels.get(kind, "Rate condition"), "reviewed"


def _fact_from_parsed(
    text: str,
    *,
    rate_family: str,
    rate_indices: List[int],
    provenance: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    parsed = parse_condition_text(text)
    label, label_status = _condition_label(parsed)
    canonical_key = f"condition.{parsed['kind']}" if parsed else "condition.rate_scope"
    fact: Dict[str, Any] = {
        "kind": "condition",
        "canonicalKey": canonical_key,
        "groupId": f"rate-scope:{rate_family}",
        "label": label,
        "labelStatus": label_status,
        "valueType": "text" if len(text) <= 160 and "\n" not in text else "none",
        "scope": {
            "rateFamily": rate_family,
            "rateIndices": sorted(set(rate_indices)),
        },
        "conditionStatus": "parsed" if parsed else "unparsed",
        "evidenceState": "conditional",
        "condition": text,
    }
    if fact["valueType"] == "text":
        fact["value"] = text
    if parsed:
        fact["parsedCondition"] = parsed
    if provenance:
        fact["provenance"] = provenance
    return fact


def build_condition_facts(
    rate_conditions: Optional[Mapping[str, Any]],
    record: Mapping[str, Any],
    dataset: str,
) -> List[Dict[str, Any]]:
    """Build grouped, parsed rate-condition facts from rateConditions and winner disclosures."""
    grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    entries = (rate_conditions or {}).get("entries") if isinstance(rate_conditions, Mapping) else None
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            text = _WS.sub(" ", str(entry.get("text") or "")).strip()
            if not text:
                continue
            family = str(entry.get("rateFamily") or ("lending" if dataset == "Mortgage" else "deposit"))
            idx = entry.get("rateIndex")
            key = (family, text)
            bucket = grouped.get(key)
            if bucket is None:
                prov: Dict[str, Any] = {"sourcePathBasis": "raw-cdr"}
                if entry.get("sourcePointer"):
                    prov["sourcePointer"] = entry["sourcePointer"]
                if entry.get("rateSourcePointer"):
                    prov["rateSourcePointer"] = entry["rateSourcePointer"]
                if entry.get("tierSourcePointer"):
                    prov["tierSourcePointer"] = entry["tierSourcePointer"]
                bucket = {"family": family, "text": text, "indices": [], "provenance": prov}
                grouped[key] = bucket
            if isinstance(idx, int) and not isinstance(idx, bool):
                bucket["indices"].append(idx)

    facts = [
        _fact_from_parsed(
            b["text"],
            rate_family=b["family"],
            rate_indices=b["indices"] or [1],
            provenance=b["provenance"],
        )
        for b in grouped.values()
    ]

    if dataset == "Savings" and not grouped:
        for idx, item in enumerate(winner_rate_disclosures(record), 1):
            text = _WS.sub(" ", str(item.get("info") or "")).strip()
            if text:
                facts.append(_fact_from_parsed(text, rate_family="deposit", rate_indices=[idx]))
    return facts


def parse_lvr_tier_bounds(lvr_tier: Any) -> Optional[Dict[str, Any]]:
    """Parse canonical or interval `lvr_tier` string into numeric percent bounds."""
    raw = str(lvr_tier or "").strip()
    if not raw or raw == "lvr_unspecified":
        return None
    m = _LVR_TIER_CANONICAL_RE.fullmatch(raw)
    if m:
        return {
            "lvr_min": float(m.group(1)),
            "lvr_min_inclusive": False,
            "lvr_max": float(m.group(2)),
            "lvr_max_inclusive": True,
        }
    m = _LVR_TIER_UPPER_RE.fullmatch(raw)
    if m:
        return {
            "lvr_min": 0,
            "lvr_min_inclusive": True,
            "lvr_max": float(m.group(1)),
            "lvr_max_inclusive": True,
        }
    m = _LVR_TIER_BOUNDED_RE.fullmatch(raw)
    if m:
        out: Dict[str, Any] = {
            "lvr_min": float(m.group(2)),
            "lvr_min_inclusive": m.group(1) == ">=",
        }
        if m.group(3) is not None:
            out["lvr_max"] = float(m.group(3))
            out["lvr_max_inclusive"] = True
        return out
    return None
