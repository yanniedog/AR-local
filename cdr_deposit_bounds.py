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
    # Only the existing float positions below are replaced. Parsing the
    # second pass as text also handles exponents outside Decimal's range.
    exact = json.loads(source, parse_float=str)
    for tier, original in zip(_amount_tiers(payload), _amount_tiers(exact), strict=True):
        for field in bounds:
            if type(tier.get(field)) is not float or not isinstance(original.get(field), str):
                continue
            token = original[field]
            try:
                if Decimal(str(tier[field])) == Decimal(token):
                    continue
            except InvalidOperation:
                pass
            # Preserve even an unsupported token for the evidence reader.
            # Never turn a single malformed amount into a population failure.
            tier[field] = balance_text(token) or token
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
    parts = amount.as_tuple()
    trailing = len(parts.digits)
    while trailing and parts.digits[trailing - 1] == 0:
        trailing -= 1
    scale = parts.exponent + len(parts.digits) - trailing
    if amount.adjusted() > 255 or scale < -256:
        return ""
    if amount.adjusted() > 127 or scale < -128:
        # Keep large sparse amounts compact and stable across projections.
        return str(Decimal((parts.sign, parts.digits[:trailing], scale)))
    result = format(amount, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result
