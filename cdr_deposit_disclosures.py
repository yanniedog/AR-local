"""Reviewed deposit disclosures that do not quote a payable rate."""
from typing import Any, Mapping


WITHDRAWAL_PENALTY_DISPOSITION = "withdrawal_penalty_disclosure"
_TCU_PENALTY_NOTE = (
    "Early withdrawal of a Term Deposit may incur an interest rate penalty. "
    "Daily market interest rate."
)


def is_withdrawal_penalty_disclosure(product: Mapping[str, Any], rate: Mapping[str, Any]) -> bool:
    """Identify TCU0030's standalone penalty notice in raw and cleaned CDR."""
    return (
        product.get("productId") == "TCU0030"
        and product.get("brand") == "TCU"
        and product.get("productCategory") == "TERM_DEPOSITS"
        and rate.get("depositRateType") == "FIXED"
        and rate.get("rate") == "0"
        and rate.get("additionalInfo") == _TCU_PENALTY_NOTE
        and rate.get("tiers", []) == []
        and rate.keys() <= {"depositRateType", "rate", "additionalInfo", "tiers"}
    )
