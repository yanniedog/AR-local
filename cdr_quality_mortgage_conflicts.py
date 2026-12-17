"""Report incompatible mortgage title and CDR terms without changing a quote."""
from __future__ import annotations

import json
import re

_AXES = {
    "lendingRateType": {"FIXED": r"\bfixed\b", "VARIABLE": r"\bvariable\b"},
    "repaymentType": {
        "INTEREST_ONLY": r"\binterest[\s-]+only\b",
        "PRINCIPAL_AND_INTEREST": r"\bprincipal\s*(?:and|&)\s*interest\b",
    },
    "loanPurpose": {
        "OWNER_OCCUPIED": r"\bowner[\s-]+occupied\b",
        "INVESTMENT": r"\binvestment\b",
    },
}


def _disagreements(name: str, rates: list[dict]) -> list[dict]:
    evidence = []
    for field, patterns in _AXES.items():
        labels = [key for key, pattern in patterns.items() if re.search(pattern, name, re.IGNORECASE)]
        if len(labels) != 1:
            continue
        # A product can include both a fixed period and a reversion or
        # multiple repayment options. A single different row proves nothing.
        opposite = next(value for value in patterns if value != labels[0])
        if all(row.get(field) == opposite for row in rates):
            evidence.append({"field": field, "title_suggests": labels[0], "structured": opposite,
                             "pointers": [f"/data/lendingRates/{i}/{field}" for i in range(len(rates))]})
    return evidence


def mortgage_title_finding(product: dict, reference: dict) -> dict | None:
    """Use an already validated capture_reference, never crosswalk a changed product ID."""
    if product.get("dataset") != "Mortgage" or not reference.get("capture"):
        return None
    record = json.loads(product["public_pricing_source_json"])["record"]
    name, rates = record.get("name"), record.get("lendingRates")
    if not isinstance(name, str) or not isinstance(rates, list) or not rates:
        return None
    if any(not isinstance(r, dict) or r.get("lendingRateType") not in ("FIXED", "VARIABLE") for r in rates):
        return None
    conflicts = _disagreements(name, rates)
    if not conflicts:
        return None
    return {
        "provider": product.get("provider"), "product_id": record["productId"],
        "capture": reference["capture"], "title_pointer": "/data/name", "title": name,
        "conflicts": conflicts,
    }
