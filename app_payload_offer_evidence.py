"""Bind the legacy exported ordinal to its original CDR rate and all tiers."""
from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any

from cdr_rate_conditions import source_rates

_DIGEST = re.compile("[0-9a-f]{64}")
_RATE_FIELDS = ("rate", "comparisonRate", "currency", "applicationType", "applicationFrequency",
                "calculationFrequency", "additionalValue", "depositRateType", "lendingRateType")
_BAND_FIELDS = ("minimumValue", "maximumValue", "currency", "unitOfMeasure", "rateApplicationMethod")
MAX_EVIDENCE_BYTES = 1024 * 1024
MAX_OCCURRENCES = 2048


def _select(raw, keys):
    """Keep signed decimal strings verbatim. Distinguish blank, absent and invalid."""
    result = {}
    for key in keys:
        if key not in raw:
            continue
        value = raw[key]
        if key in ("rate", "comparisonRate", "minimumValue", "maximumValue") and type(value) in (int, Decimal):
            value = str(value)
        if value is not None and (not isinstance(value, str) or len(value) > 256):
            result.setdefault("invalidFields", []).append(key)
        else:
            result[key] = value
    return result


def _tiers(rate, pointer):
    rows = rate.get("tiers", [])
    if not isinstance(rows, list):
        return None
    if len(rows) > MAX_OCCURRENCES:
        raise ValueError("offer evidence tier count exceeds budget")
    return [
        dict(tierSourcePointer=f"{pointer}/tiers/{i}",
             **(_select(row, _BAND_FIELDS) if isinstance(row, dict) else {"invalid": True}))
        for i, row in enumerate(rows)
    ]


def offer_evidence(product: dict[str, Any], conditions: dict | None) -> dict | None:
    raw = product.get("public_pricing_source_json")
    dataset = product.get("dataset")
    if not raw or dataset not in {"Mortgage", "TD", "Savings"}:
        return None
    capture = json.loads(raw, parse_float=Decimal)
    if not isinstance(capture, dict) or type(capture.get("schemaVersion")) is not int:
        raise ValueError("invalid offer evidence source")
    digest = capture.get("sourceSha256")
    root = capture.get("pointer")
    record = capture.get("record")
    if (capture.get("schemaVersion") != 1 or not isinstance(record, dict)
            or root not in ("", "/data") or not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
            or conditions and conditions.get("sourceSha256") != digest
            or product.get("product_id") and record.get("productId") != product["product_id"]):
        raise ValueError("offer evidence differs from captured source")
    entries = []
    encoded_bytes = 0
    for family, key, index, ordinal, rate in source_rates(record, dataset):
        if index >= MAX_OCCURRENCES:
            raise ValueError("offer evidence rate count exceeds budget")
        pointer = f"{root}/{key}/{index}"
        entry = dict(rateFamily=family, rateIndex=ordinal, rateSourcePointer=pointer,
                     tiers=_tiers(rate, pointer), **_select(rate, _RATE_FIELDS))
        encoded_bytes += len(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode())
        if encoded_bytes > MAX_EVIDENCE_BYTES:
            raise ValueError("offer evidence exceeds product byte budget")
        entries.append(entry)
    if not entries:
        return None
    envelope = dict(schemaVersion=1, sourceSha256=digest, entries=entries)
    if len(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_EVIDENCE_BYTES:
        raise ValueError("offer evidence exceeds product byte budget")
    return envelope
