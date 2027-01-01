"""Bind the legacy exported ordinal to its original CDR rate and all tiers."""
from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any

from app_payload_offer_source import retained_bytes, verified_record
from app_payload_offer_terms import offer_terms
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
        limit = 16_384 if key == "additionalValue" else 256
        if value is not None and (not isinstance(value, str) or len(value) > limit):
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


def _verify_conditions(conditions, entries, rates):
    """Bind separately validated disclosures to the actual ordinal, tier and source text."""
    for condition in (conditions or {}).get("entries", []):
        ordinal = condition["rateIndex"]
        if type(ordinal) is not int or not 1 <= ordinal <= len(entries):
            raise ValueError("offer condition missing rate")
        entry = entries[ordinal - 1]
        pointer = entry["rateSourcePointer"]
        if condition["rateFamily"] != entry["rateFamily"] or condition["rateSourcePointer"] != pointer:
            raise ValueError("offer condition rate pointer mismatch")
        if "tierSourcePointer" in condition and not isinstance(entry["tiers"], list):
            raise ValueError("offer condition malformed tier collection")
        # validate_rate_conditions permits only keys and array indices beneath this rate.
        value = rates[int(pointer.rsplit("/", 1)[1])]
        suffix = condition["sourcePointer"][len(pointer) + 1:]
        for field in suffix.split("/"):
            if isinstance(value, dict):
                value = value.get(field)
            elif isinstance(value, list) and field.isdigit() and int(field) < len(value):
                value = value[int(field)]
            else:
                raise ValueError("offer condition source pointer mismatch")
        if value != condition["text"]:
            raise ValueError("offer condition source text mismatch")


def _verified_offer(product, conditions, source):
    raw = product.get("public_pricing_source_json")
    dataset = product.get("dataset")
    if not raw or dataset not in {"Mortgage", "TD", "Savings"} or source is None:
        return None, None
    capture = json.loads(raw)
    if not isinstance(capture, dict) or type(capture.get("schemaVersion")) is not int:
        raise ValueError("invalid offer evidence source")
    digest = capture.get("sourceSha256")
    root = capture.get("pointer")
    record = capture.get("record")
    if (capture.get("schemaVersion") != 1 or not isinstance(record, dict)
            or root not in ("", "/data") or not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
            or conditions and conditions.get("sourceSha256") != digest):
        raise ValueError("offer evidence differs from captured source")
    record = verified_record(product, capture, source)
    return _project(record, dataset, digest, root, conditions), record


def _project(record, dataset, digest, root, conditions):
    collection = "lendingRates" if dataset == "Mortgage" else "depositRates"
    rates = record.get(collection, [])
    if not isinstance(rates, list):
        _verify_conditions(conditions, [], [])
        # No ordinal can be assigned. Retain the failed collection as evidence
        # without making a single occurrence eligible for financial validation.
        return dict(schemaVersion=1, sourceSha256=digest, entries=[],
                    invalidCollection=f"{root}/{collection}",
                    collectionState="null" if rates is None else "malformed")
    if len(rates) > MAX_OCCURRENCES:
        raise ValueError("offer evidence rate count exceeds budget")
    invalid = [f"{root}/{collection}/{i}" for i, row in enumerate(rates) if not isinstance(row, dict)]
    entries = []
    encoded_bytes = 0
    for family, key, index, ordinal, rate in source_rates(record, dataset):
        pointer = f"{root}/{key}/{index}"
        entry = dict(rateFamily=family, rateIndex=ordinal, rateSourcePointer=pointer,
                     tiers=_tiers(rate, pointer), **_select(rate, _RATE_FIELDS))
        if entry["tiers"] is None and rate.get("tiers") is not None:
            entry.setdefault("invalidFields", []).append("tiers")
        encoded_bytes += len(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode())
        if encoded_bytes > MAX_EVIDENCE_BYTES:
            raise ValueError("offer evidence exceeds product byte budget")
        entries.append(entry)
    _verify_conditions(conditions, entries, rates)
    if not entries and not invalid:
        return None
    envelope = dict(schemaVersion=1, sourceSha256=digest, entries=entries)
    if invalid:
        envelope["invalidRatePointers"] = invalid
    if len(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_EVIDENCE_BYTES:
        raise ValueError("offer evidence exceeds product byte budget")
    return envelope


def packed_offer_evidence(envelope: dict | None) -> dict | None:
    """Encode dense, structurally valid rates. Retain explicit v1 pointers otherwise.

    The low nine rate bits and low five band bits follow _RATE_FIELDS and
    _BAND_FIELDS respectively. These column orders are frozen for version 2.
    A present field always consumes one value, including nulls and blanks.
    Keep zero-based source positions and counts to reject reordered or
    incomplete arrays even when an incorrect package was freshly signed.
    """
    if not envelope or set(envelope) != {"schemaVersion", "sourceSha256", "entries"}:
        return envelope
    entries = envelope["entries"]
    if envelope["schemaVersion"] != 1 or not entries:
        return envelope
    path = entries[0]["rateSourcePointer"].rsplit("/", 1)[0]
    family = entries[0]["rateFamily"]
    if path not in (f"/data/{family}Rates", f"/{family}Rates") or family not in ("deposit", "lending"):
        return envelope
    rows = []
    for i, entry in enumerate(entries):
        pointer = f"{path}/{i}"
        if (entry["rateIndex"] != i + 1 or entry["rateFamily"] != family
                or entry["rateSourcePointer"] != pointer or not isinstance(entry["tiers"], list)
                or set(entry).difference(_RATE_FIELDS, ("rateIndex", "rateFamily", "rateSourcePointer", "tiers"))):
            return envelope
        tiers = []
        for j, tier in enumerate(entry["tiers"]):
            if (tier.get("tierSourcePointer") != f"{pointer}/tiers/{j}"
                    or set(tier).difference(_BAND_FIELDS, ("tierSourcePointer",))):
                return envelope
            tiers.append([j, *_values(tier, _BAND_FIELDS)])
        rows.append([i, _values(entry, _RATE_FIELDS), len(tiers), tiers])
    return dict(schemaVersion=2, sourceSha256=envelope["sourceSha256"], path=path, count=len(rows), entries=rows)


def _values(row: dict, columns: tuple[str, ...]) -> list:
    mask = sum(1 << i for i, key in enumerate(columns) if key in row)
    return [mask, *(row[key] for key in columns if key in row)]


def original_offer_evidence(product: dict[str, Any], conditions: dict | None, *, source: bytes) -> dict | None:
    return _verified_offer(product, conditions, source)[0]


def offer_evidence(product: dict[str, Any], conditions: dict | None, *, source: bytes) -> dict | None:
    return packed_offer_evidence(original_offer_evidence(product, conditions, source=source))


def offer_fields(product, conditions, exports, *, offer_source=None):
    if not product.get("public_pricing_source_json") or product.get("dataset") not in {"Mortgage", "TD", "Savings"}:
        return {}
    source = retained_bytes(exports, product, **({"offer_source": offer_source} if offer_source is not None else {}))
    if source is None:
        return {"offerEvidenceStatus": "retained_source_unavailable"}
    envelope, record = _verified_offer(product, conditions, source)
    if not envelope:
        return {}
    remaining = MAX_EVIDENCE_BYTES - len(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode())
    terms = offer_terms(record, product["dataset"], envelope, remaining)
    return {"offerEvidence": packed_offer_evidence(envelope), "offerTerms": terms}
