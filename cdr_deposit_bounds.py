"""Lossless CDR deposit amounts shared by retained pricing and flat exports."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import re
from typing import Any


def _amount_tiers(payload):
    if not isinstance(payload, dict):
        return
    record = payload.get("data", payload)
    rates = record.get("depositRates") if isinstance(record, dict) else None
    for rate in rates if isinstance(rates, list) else ():
        tiers = rate.get("tiers") if isinstance(rate, dict) else None
        for tier in tiers if isinstance(tiers, list) else ():
            if isinstance(tier, dict) and str(tier.get("unitOfMeasure") or "").upper() in ("DOLLAR", "AMOUNT", ""):
                yield tier


def decode_product_detail(source: bytes) -> Any:
    """Keep the original monetary token when a holder supplied a JSON number.

    The normal CDR representation uses strings. Reparse only documents with
    numeric decimal amounts. Leave every other numeric field and all original
    source bytes alone, including the original response used for SHA-256.
    """
    payload = json.loads(source)
    bounds = ("minimumValue", "maximumValue")
    if not any(type(tier.get(field)) is float for tier in _amount_tiers(payload) for field in bounds):
        return payload
    try:
        exact = json.loads(source, parse_float=Decimal)
    except InvalidOperation as exc:
        raise ValueError("invalid numeric deposit detail") from exc
    for tier, original in zip(_amount_tiers(payload), _amount_tiers(exact), strict=True):
        for field in bounds:
            value = original.get(field)
            if isinstance(value, Decimal):
                amount = balance_text(value)
                if not amount:
                    raise ValueError("deposit amount outside supported precision")
                if Decimal(str(tier[field])) != value:
                    tier[field] = amount
    return payload


def balance_text(value: Any) -> str:
    """Canonical decimal amount, without float rounding or exponent expansion attacks."""
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip()
    if len(text) > 260 or not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
        return ""
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return ""
    if not amount:
        return "0"
    # Bound both sides of the point before fixed-point formatting. Decimal
    # normalize() and the term formatter would round financial distinctions.
    if amount.adjusted() > 127 or amount.as_tuple().exponent < -128:
        return ""
    result = format(amount, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result
