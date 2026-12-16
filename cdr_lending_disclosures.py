"""Separate explicit supplementary charges from standalone annual rates."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


# Require both an explicit additive disclosure and agreement with the raw
# fraction. A loan mentioning a loading in its conditions can still quote a
# payable rate. Never infer the base price or add the loading to another row.
_ADDITIVE = re.compile(
    r"^interest[- ]only loading of ([0-9]{1,3}(?:\.[0-9]{1,8})?)\s*% "
    r"to be added to (?:the )?interest rate\b", re.IGNORECASE,
)


def is_lending_loading(rate: Mapping[str, Any]) -> bool:
    if rate.get("repaymentType") != "INTEREST_ONLY":
        return False
    info = rate.get("additionalInfo")
    if not isinstance(info, str):
        return False
    # Only the introductory clause is admissible evidence. Bound both the
    # token count and text allocation, even when a holder appends a long FAQ.
    disclosure = " ".join(info[:4096].split())
    match = _ADDITIVE.match(disclosure)
    if not match:
        return False
    try:
        amount = Decimal(match[1])
        return amount > 0 and Decimal(str(rate.get("rate"))) == amount.scaleb(-2)
    except InvalidOperation:
        return False
