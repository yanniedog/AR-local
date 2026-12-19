"""Shared normalization for legacy CDR percentage-rate conventions."""
from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from typing import Any, List, Mapping, Optional


from cdr_lending_disclosures import is_lending_loading


def finite_float(value: Any) -> Optional[float]:
    """Return a finite float, rejecting NaN and infinities as non-numeric evidence."""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def rate_divisor(items: List[Mapping[str, Any]], family: str) -> float:
    """Infer the retained feed's product-level percentage convention."""
    values = [
        number for item in items
        if not (family == "lending" and is_lending_loading(item))
        and (number := finite_float(item.get("rate"))) is not None
    ]
    if any(value > 1 for value in values):
        return 100
    if family == "lending" and any(0.3 < value <= 1 for value in values):
        return 10
    if family == "deposit" and any(0.2 <= value <= 1 for value in values):
        return 100
    return 1


def normalized_rate_value(value: Any, divisor: float, family: str) -> Optional[float]:
    """Normalize one rate with the same conventions used by clean exports."""
    number = finite_float(value)
    if number is None:
        return None
    if divisor != 1:
        number /= divisor
    elif number > 1:
        number /= 100
    return number


def unverified_lending_comparison(value: Any, divisor: float) -> bool:
    """A comparison outside the fraction range cannot select a unit of its own.

    The retained disclosure may use percentage points, contain a data error or
    genuinely exceed 100%. None of these can be inferred from magnitude alone.
    Keep product-wide legacy conventions separate from this mixed-unit case.
    """
    if divisor != 1 or value in (None, ""):
        return False
    raw = str(value).strip()
    if not raw or len(raw) > 96:
        return True
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return True
    return not number.is_finite() or number.copy_abs() > 1
