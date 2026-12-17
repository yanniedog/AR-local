"""Additional CDR qualifiers for both frozen offerEvidence wire formats."""
from __future__ import annotations

from decimal import Decimal
import json

from cdr_rate_conditions import source_rates

_TERMS = ("repaymentType", "loanPurpose", "interestPaymentDue", "interestPaymentFrequency",
          "paymentTiming", "paymentFrequency", "interestPayment", "repaymentFrequency")
_CONDITION = ("rateApplicabilityType", "additionalValue", "additionalInfo", "additionalInfoUri")


def _condition(value):
    if not isinstance(value, dict) or set(value).difference(_CONDITION):
        return {"invalid": True}
    return {name: _text(token) for name, token in value.items()}


def _text(value):
    if type(value) in (int, Decimal):
        value = str(value)
    if value is None or isinstance(value, str) and len(value) <= 16_384:
        return value
    return {"invalid": True}


def _terms(row):
    result = {key: _text(row[key]) for key in _TERMS if key in row}
    if "applicabilityConditions" in row:
        conditions = row["applicabilityConditions"]
        if isinstance(conditions, list):
            conditions = [_condition(item) for item in conditions]
        elif conditions is not None:
            conditions = _condition(conditions)
        result["applicabilityConditions"] = conditions
    return result


def offer_terms(record, dataset, evidence, budget):
    """One slot per exported rate, one item per original tier.

    The ordinal joins the validated v1 or v2 evidence, including a sparse
    original pointer when non-object rates were skipped. Shared values are
    numbered in first-seen order. Bound the expanded form as well as wire
    bytes. Older readers ignore this sibling of the two frozen layouts.
    """
    if not evidence or not evidence["entries"]:
        return None
    slots, values, indexes = [], [], {}
    used = False
    size = 0
    for _, _, _, _, rate in source_rates(record, dataset):
        tiers = rate.get("tiers", [])
        bands = ([_terms(tier) if isinstance(tier, dict) else None for tier in tiers]
                 if isinstance(tiers, list) else None)
        terms = _terms(rate)
        used |= bool(terms or any(bands or []))
        item = [terms, bands]
        token = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        size += len(token)
        if size > budget:
            raise ValueError("offer terms exceed product byte budget")
        if token not in indexes:
            indexes[token] = len(values)
            values.append(item)
        slots.append(indexes[token])
    if not used:
        return None
    result = dict(schemaVersion=1, sourceSha256=evidence["sourceSha256"], values=values, slots=slots)
    if (len(slots) != len(evidence["entries"])
            or len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) > budget):
        raise ValueError("offer terms inconsistent or over budget")
    return result
