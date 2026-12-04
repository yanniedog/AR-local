"""Standardized product detail builder for AR-app (schemaVersion 2)."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from app_payload_detail_access import (
    build_standardized_links,
    classify_product_access,
    normalize_documents,
)
from app_payload_detail_conditions import build_condition_facts, parse_lvr_tier_bounds
from app_payload_detail_vocab import (
    APPLICANT_ELIGIBILITY_TYPES,
    CASHBACK_RANGE_RE,
    CASHBACK_SINGLE_RE,
    CONSTRAINT_LABELS,
    ELIGIBILITY_LABELS,
    FEATURE_ENUM_CODES,
    FEATURE_ENUM_TOKENS,
    FEATURE_LABELS,
    FEE_LABELS,
    MONEY_CONSTRAINTS,
    MONEY_ELIGIBILITY,
    RESIDENCY_TOKENS,
    clean_text,
    concise_title,
    item_pointer,
    lvr_percent,
    matching_doc_ids,
    money_decimal,
    normalize_cadence,
    present,
    resolve_label,
    trim_decimal,
)
from app_payload_feature_facts import feature_facts


def _normalize_discount(disc: Mapping[str, Any]) -> Dict[str, Any]:
    dtype = clean_text(disc.get("discountType")).upper()
    fixed = disc.get("fixedAmount") if isinstance(disc.get("fixedAmount"), Mapping) else {}
    rate_based = disc.get("rateBased") if isinstance(disc.get("rateBased"), Mapping) else {}
    amount_raw = fixed.get("amount") if present(fixed.get("amount")) else disc.get("amount")
    rate_raw = (
        rate_based.get("rate")
        if present(rate_based.get("rate"))
        else next((disc.get(k) for k in ("feeRate", "balanceRate", "transactionRate", "accruedRate") if present(disc.get(k))), None)
    )
    out: Dict[str, Any] = {
        "hasConditions": bool(clean_text(disc.get("additionalInfo")) or disc.get("eligibility")),
    }
    if dtype:
        out["discountType"] = dtype
    if present(amount_raw) and (amt := money_decimal(amount_raw)) is not None:
        out["amountStatus"] = "fixed"
        out["amount"] = amt
        out["currency"] = clean_text(fixed.get("currency") or disc.get("currency") or "AUD") or "AUD"
    elif present(rate_raw) and (rt := trim_decimal(rate_raw)) is not None:
        out["amountStatus"] = "rate"
        out["rate"] = rt
        basis = clean_text(rate_based.get("rateType")).upper()
        if basis in ("BALANCE", "TRANSACTION", "ACCRUED"):
            out["rateBasis"] = basis
    else:
        out["amountStatus"] = "unpublished"
    if (cad := normalize_cadence(disc.get("additionalValue") or disc.get("accrualFrequency"))) is not None:
        out["cadence"] = cad
    return out


def _fee_amount_status(item: Mapping[str, Any]) -> Tuple[str, str]:
    method = clean_text(item.get("feeMethodUType")).lower()
    ftype = clean_text(item.get("feeType")).upper()
    if method == "variable" or ftype == "VARIABLE":
        return "variable", "variable"
    rate_based = item.get("rateBased") if isinstance(item.get("rateBased"), Mapping) else {}
    if method == "ratebased" or present(rate_based.get("rate")) or any(
        present(item.get(k)) for k in ("balanceRate", "transactionRate", "accruedRate")
    ):
        basis = clean_text(rate_based.get("rateType")).upper()
        if basis == "BALANCE" or present(item.get("balanceRate")):
            return "rate", "balance_rate"
        if basis == "TRANSACTION" or present(item.get("transactionRate")):
            return "rate", "transaction_rate"
        if basis == "ACCRUED" or present(item.get("accruedRate")):
            return "rate", "accrued_rate"
        return "rate", "balance_rate"
    fixed = item.get("fixedAmount") if isinstance(item.get("fixedAmount"), Mapping) else {}
    if method == "fixedamount" or present(item.get("amount")) or present(fixed.get("amount")):
        return "fixed", "fixed"
    return "unpublished", "unknown"


def _fee_fact(
    item: Mapping[str, Any],
    record: Mapping[str, Any],
    index: int,
    path_index: Mapping[str, List[str]],
) -> Dict[str, Any]:
    ftype = clean_text(item.get("feeType")).upper() or "OTHER"
    label, label_status = resolve_label(ftype, FEE_LABELS, item.get("name"), item.get("additionalValue"))
    amount_status, method = _fee_amount_status(item)
    cadence = normalize_cadence(item.get("additionalValue")) or normalize_cadence(item.get("accrualFrequency"))
    currency = clean_text(item.get("currency")) or "AUD"
    fixed = item.get("fixedAmount") if isinstance(item.get("fixedAmount"), Mapping) else {}
    variable = item.get("variable") if isinstance(item.get("variable"), Mapping) else {}
    rate_based = item.get("rateBased") if isinstance(item.get("rateBased"), Mapping) else {}

    if isinstance(fixed.get("currency"), str) and fixed["currency"].strip():
        currency = fixed["currency"].strip()

    is_annual = ftype in ("ANNUAL", "ANNUAL_FEE") or (ftype == "PERIODIC" and cadence == "P1Y") or "annual" in label.lower()
    is_upfront = ftype in ("UPFRONT", "UPFRONT_PER_PLAN") or any(
        w in label.lower() for w in ("establishment", "application", "upfront", "settlement")
    )

    fee_meta: Dict[str, Any] = {
        "category": ftype,
        "isAnnual": is_annual,
        "isUpfront": is_upfront,
        "amountStatus": amount_status,
        "method": method,
    }
    value_type = "none"
    value: Any = None
    unit: Optional[str] = None
    val_range: Optional[Dict[str, Any]] = None

    if amount_status == "fixed":
        raw_amt = fixed.get("amount") if present(fixed.get("amount")) else item.get("amount")
        amt = money_decimal(raw_amt)
        if amt is not None:
            value_type, value, unit = "money", amt, currency
    elif amount_status == "rate":
        raw_rate = rate_based.get("rate") if present(rate_based.get("rate")) else next(
            (item.get(k) for k in ("balanceRate", "transactionRate", "accruedRate") if present(item.get(k))),
            None,
        )
        rt = trim_decimal(raw_rate)
        if rt is not None:
            value_type, value, unit = "rate", rt, "fraction"
        basis = {"balance_rate": "BALANCE", "transaction_rate": "TRANSACTION", "accrued_rate": "ACCRUED"}.get(method)
        if basis:
            fee_meta["rateBasis"] = basis
    elif amount_status == "variable":
        lo = money_decimal(variable.get("feeMinimum"))
        hi = money_decimal(variable.get("feeMaximum"))
        if lo is not None or hi is not None:
            value_type, unit = "range", currency
            val_range = {}
            if lo is not None:
                val_range["min"] = lo
                val_range["minInclusive"] = True
            if hi is not None:
                val_range["max"] = hi
                val_range["maxInclusive"] = True

    if present(item.get("feeCap")) and (cap_amt := money_decimal(item.get("feeCap"))) is not None:
        cap: Dict[str, Any] = {"amount": cap_amt, "currency": currency}
        if (cap_per := normalize_cadence(item.get("feeCapPeriod"))) is not None:
            cap["period"] = cap_per
        fee_meta["cap"] = cap

    if isinstance(item.get("discounts"), list) and item["discounts"]:
        discs = [_normalize_discount(d) for d in item["discounts"] if isinstance(d, Mapping)]
        if discs:
            fee_meta["discounts"] = discs

    info = clean_text(item.get("additionalInfo"))
    src_ptr, basis = item_pointer(record, "fees", index)
    doc_ids = matching_doc_ids(path_index, f"/fees/{index}", src_ptr)
    has_cond = bool(info or fee_meta.get("discounts") or doc_ids)

    fact: Dict[str, Any] = {
        "kind": "fee",
        "canonicalKey": f"fee.{ftype.lower()}",
        "sourceType": ftype,
        "label": label,
        "labelStatus": label_status,
        "valueType": value_type,
        "fee": fee_meta,
        "conditionStatus": "conditional" if has_cond else "none",
        "evidenceState": "conditional" if has_cond else ("observed" if value_type != "none" else "unknown"),
        "provenance": {"sourcePointer": src_ptr, "sourcePathBasis": basis},
    }
    if value is not None:
        fact["value"] = value
    if val_range is not None:
        fact["range"] = val_range
    if unit is not None:
        fact["unit"] = unit
    if cadence is not None:
        fact["cadence"] = cadence
    if info:
        fact["condition"] = info
    if doc_ids:
        fact["documentIds"] = doc_ids
    return fact


def _feature_fact(
    item: Mapping[str, Any],
    record: Mapping[str, Any],
    index: int,
    path_index: Mapping[str, List[str]],
) -> Dict[str, Any]:
    ftype = clean_text(item.get("featureType")).upper() or "OTHER"
    add_val = item.get("additionalValue")
    info = clean_text(item.get("additionalInfo"))
    label, label_status = resolve_label(ftype, FEATURE_LABELS, additional_value=add_val)
    src_ptr, basis = item_pointer(record, "features", index)
    doc_ids = matching_doc_ids(path_index, f"/features/{index}", src_ptr)

    value_type = "boolean"
    value: Any = True
    val_range: Optional[Dict[str, Any]] = None
    unit: Optional[str] = None
    enum_values: Optional[List[str]] = None
    presence_only = True

    add_str = clean_text(add_val)
    if ftype == "OTHER":
        concise_info = concise_title(info, max_len=120)
        if concise_info:
            value_type, value, presence_only = "text", concise_info, False
        elif add_str and concise_title(add_str, max_len=80) != label:
            value_type, value, presence_only = "text", add_str[:160], False
        else:
            value_type, value, presence_only = "none", None, False
    elif ftype in FEATURE_ENUM_CODES:
        combined = f"{add_str} {info}".strip()
        tokens = []
        for pat, tok in FEATURE_ENUM_TOKENS:
            if pat.search(combined) and tok not in tokens:
                tokens.append(tok)
        if tokens:
            value_type = "enum"
            enum_values = tokens
            value = tokens[0] if len(tokens) == 1 else None
            unit = "enum"
            presence_only = False
    elif ftype == "FUNDS_AVAILABLE_AFTER":
        if (cad := normalize_cadence(add_str)) is not None:
            value_type, value, unit, presence_only = "duration", cad, "duration", False
    elif ftype == "CASHBACK_OFFER":
        combined = f"{add_str} {info}".strip()
        m_rng = CASHBACK_RANGE_RE.search(combined)
        if m_rng:
            lo, hi = money_decimal(m_rng.group(1).replace(",", "")), money_decimal(m_rng.group(2).replace(",", ""))
            if lo and hi:
                value_type, value, unit, presence_only = "range", None, "AUD", False
                val_range = {"min": lo, "minInclusive": True, "max": hi, "maxInclusive": True}
        elif (m_one := CASHBACK_SINGLE_RE.search(combined)):
            amt = money_decimal(m_one.group(1).replace(",", ""))
            if amt:
                value_type, value, unit, presence_only = "money", amt, "AUD", False
    elif present(add_val) and (cad := normalize_cadence(add_str)) is not None:
        value_type, value, unit, presence_only = "duration", cad, "duration", False
    elif present(add_val) and (num := trim_decimal(add_str)) is not None:
        value_type, value, unit, presence_only = "decimal", num, "count", False

    has_cond = bool(info or doc_ids)
    fact: Dict[str, Any] = {
        "kind": "feature",
        "canonicalKey": f"feature.{ftype.lower()}",
        "sourceType": ftype,
        "label": label,
        "labelStatus": label_status,
        "valueType": value_type,
        "conditionStatus": "conditional" if has_cond else "none",
        "evidenceState": "unknown" if ftype == "OTHER" and not info and value is None else ("conditional" if has_cond else "observed"),
        "provenance": {"sourcePointer": src_ptr, "sourcePathBasis": basis},
    }
    if value is not None:
        fact["value"] = value
    if val_range is not None:
        fact["range"] = val_range
    if unit is not None:
        fact["unit"] = unit
    if enum_values is not None:
        fact["enumValues"] = enum_values
        fact["enumCombinator"] = "any"
    if presence_only:
        fact["presenceOnly"] = True
    if info and value != info:
        fact["condition"] = info
    if doc_ids:
        fact["documentIds"] = doc_ids
    return fact


def _eligibility_fact(
    item: Mapping[str, Any],
    record: Mapping[str, Any],
    index: int,
    path_index: Mapping[str, List[str]],
    applicant_count: int,
) -> Dict[str, Any]:
    etype = clean_text(item.get("eligibilityType")).upper() or "OTHER"
    add_val = item.get("additionalValue")
    info = clean_text(item.get("additionalInfo"))
    label, label_status = resolve_label(etype, ELIGIBILITY_LABELS, additional_value=add_val)
    src_ptr, basis = item_pointer(record, "eligibility", index)
    doc_ids = matching_doc_ids(path_index, f"/eligibility/{index}", src_ptr)

    value_type = "boolean"
    value: Any = True
    unit: Optional[str] = None
    enum_values: Optional[List[str]] = None
    enum_combinator: Optional[str] = None
    presence_only = False
    applicant_role: Optional[str] = None
    group_id: Optional[str] = None

    add_str = clean_text(add_val)
    if etype in APPLICANT_ELIGIBILITY_TYPES:
        presence_only = True
        applicant_role = "alternative" if applicant_count >= 2 else "mandatory"
        if applicant_count >= 2:
            group_id = "applicant-cohort"
    elif etype in ("RESIDENCY_STATUS", "RESIDENCY"):
        combined = f"{add_str} {info}".strip()
        tokens = [tok for pat, tok in RESIDENCY_TOKENS if pat.search(combined)]
        if tokens:
            deduped = list(dict.fromkeys(tokens))
            value_type, unit, enum_values = "enum", "enum", deduped
            enum_combinator = "all" if re.search(r"\band\b", combined, re.I) and "or" not in combined.lower() else "any"
            value = deduped[0] if len(deduped) == 1 else "_OR_".join(deduped)
        else:
            value_type, value = ("text", add_str[:160]) if add_str else ("none", None)
    elif etype in ("MIN_AGE", "MAX_AGE"):
        num = trim_decimal(add_str)
        if num is not None:
            value_type, value, unit = "decimal", num, "years"
        else:
            value_type, value = "none", None
    elif etype in MONEY_ELIGIBILITY:
        amt = money_decimal(add_str)
        if amt is not None:
            value_type, value, unit = "money", amt, "AUD"
        else:
            value_type, value = "none", None
    elif etype == "OTHER":
        concise_info = concise_title(info, max_len=120)
        value_type, value = ("text", concise_info) if concise_info else ("none", None)
    else:
        presence_only = not present(add_val)
        if present(add_val):
            value_type, value = "text", add_str[:160]

    has_cond = bool(info or doc_ids)
    fact: Dict[str, Any] = {
        "kind": "eligibility",
        "canonicalKey": f"eligibility.{etype.lower()}",
        "sourceType": etype,
        "label": label,
        "labelStatus": label_status,
        "valueType": value_type,
        "conditionStatus": "conditional" if has_cond else "none",
        "evidenceState": "conditional" if has_cond else "observed",
        "provenance": {"sourcePointer": src_ptr, "sourcePathBasis": basis},
    }
    if group_id:
        fact["groupId"] = group_id
    if applicant_role:
        fact["applicantRole"] = applicant_role
    if presence_only:
        fact["presenceOnly"] = True
    if value is not None:
        fact["value"] = value
    if unit is not None:
        fact["unit"] = unit
    if enum_values is not None:
        fact["enumValues"] = enum_values
        fact["enumCombinator"] = enum_combinator or "any"
    if info and value != info:
        fact["condition"] = info
    if doc_ids:
        fact["documentIds"] = doc_ids
    return fact


def _constraint_fact(
    item: Mapping[str, Any],
    record: Mapping[str, Any],
    index: int,
    path_index: Mapping[str, List[str]],
) -> Dict[str, Any]:
    ctype = clean_text(item.get("constraintType")).upper() or "OTHER"
    add_val = item.get("additionalValue")
    info = clean_text(item.get("additionalInfo"))
    label, label_status = resolve_label(ctype, CONSTRAINT_LABELS, additional_value=add_val)
    src_ptr, basis = item_pointer(record, "constraints", index)
    doc_ids = matching_doc_ids(path_index, f"/constraints/{index}", src_ptr)

    value_type = "none"
    value: Any = None
    unit: Optional[str] = None
    add_str = clean_text(add_val)

    if ctype in ("MIN_LVR", "MAX_LVR"):
        pct = lvr_percent(add_str)
        if pct is not None:
            value_type, value, unit = "decimal", pct, "percent"
    elif ctype in MONEY_CONSTRAINTS:
        amt = money_decimal(add_str)
        if amt is not None:
            value_type, value, unit = "money", amt, "AUD"
    elif ctype in ("MIN_TERM", "MAX_TERM"):
        if (cad := normalize_cadence(add_str)) is not None:
            value_type, value, unit = "duration", cad, "duration"
        elif (num := trim_decimal(add_str)) is not None:
            value_type, value, unit = "decimal", num, "months"
    elif ctype == "OTHER":
        concise_info = concise_title(info, max_len=120)
        if concise_info:
            value_type, value = "text", concise_info
    elif present(add_val):
        if (cad := normalize_cadence(add_str)) is not None:
            value_type, value, unit = "duration", cad, "duration"
        elif (num := trim_decimal(add_str)) is not None:
            value_type, value, unit = "decimal", num, "count"
        else:
            value_type, value = "text", add_str[:160]

    has_cond = bool(info or doc_ids)
    fact: Dict[str, Any] = {
        "kind": "constraint",
        "canonicalKey": f"constraint.{ctype.lower()}",
        "sourceType": ctype,
        "label": label,
        "labelStatus": label_status,
        "valueType": value_type,
        "conditionStatus": "conditional" if has_cond else "none",
        "evidenceState": "conditional" if has_cond else ("observed" if value is not None else "unknown"),
        "provenance": {"sourcePointer": src_ptr, "sourcePathBasis": basis},
    }
    if value is not None:
        fact["value"] = value
    if unit is not None:
        fact["unit"] = unit
    if info and value != info:
        fact["condition"] = info
    if doc_ids:
        fact["documentIds"] = doc_ids
    return fact


def _dedupe_and_assign_ids(facts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_sig: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for fact in facts:
        sig_payload = {
            k: v
            for k, v in fact.items()
            if k not in ("id", "provenance", "documentIds", "occurrenceCount", "scope")
        }
        if "scope" in fact:
            sig_payload["scope_family"] = fact["scope"].get("rateFamily")
        sig = json.dumps(sig_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        existing = by_sig.get(sig)
        if existing is None:
            entry = dict(fact)
            entry["_count"] = 1
            by_sig[sig] = entry
            order.append(sig)
        else:
            existing["_count"] += 1
            if fact.get("documentIds"):
                merged_docs = list(dict.fromkeys([*(existing.get("documentIds") or []), *fact["documentIds"]]))
                existing["documentIds"] = merged_docs
            if fact.get("scope") and existing.get("scope"):
                merged_idx = sorted(
                    set([*(existing["scope"].get("rateIndices") or []), *(fact["scope"].get("rateIndices") or [])])
                )
                existing["scope"]["rateIndices"] = merged_idx

    seen_ids: Dict[str, int] = {}
    result: List[Dict[str, Any]] = []
    for sig in order:
        entry = by_sig[sig]
        count = entry.pop("_count", 1)
        if count >= 2:
            entry["occurrenceCount"] = count
        base_id = f"{entry['kind']}-{hashlib.sha256(sig.encode('utf-8')).hexdigest()[:10]}"
        seq = seen_ids.get(base_id, 0) + 1
        seen_ids[base_id] = seq
        entry["id"] = base_id if seq == 1 else f"{base_id}-{seq}"
        result.append(entry)
    return result


def build_standardized_detail(
    product: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    legacy_entry: Mapping[str, Any],
    account_class_hint: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the canonical `StandardizedProductDetail` object for one product."""
    product_key = str(product.get("product_key") or "")
    provider = clean_text(record.get("brand") or product.get("provider"))
    product_id = clean_text(record.get("productId") or product.get("product_id"))
    category = clean_text(record.get("productCategory") or product.get("category"))
    dataset = clean_text(product.get("dataset"))
    name = clean_text(record.get("name") or record.get("productName") or product.get("product_name"))
    description = clean_text(product.get("description") or record.get("description"))

    access, account_class = classify_product_access(
        record,
        dataset=dataset,
        product_name=name,
        category=category,
        description=description,
        account_class_hint=account_class_hint,
    )
    links = build_standardized_links(record)
    docs, path_index = normalize_documents(legacy_entry.get("sourceDocuments"))

    raw_fees = record.get("fees") if isinstance(record.get("fees"), list) else []
    raw_features = record.get("features") if isinstance(record.get("features"), list) else []
    raw_elig = record.get("eligibility") if isinstance(record.get("eligibility"), list) else []
    raw_cons = record.get("constraints") if isinstance(record.get("constraints"), list) else []

    applicant_types = {
        clean_text(e.get("eligibilityType")).upper()
        for e in raw_elig
        if isinstance(e, Mapping) and clean_text(e.get("eligibilityType")).upper() in APPLICANT_ELIGIBILITY_TYPES
    }

    facts: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_fees):
        if isinstance(item, Mapping):
            facts.append(_fee_fact(item, record, idx, path_index))
    for idx, item in enumerate(raw_features):
        if isinstance(item, Mapping):
            facts.append(_feature_fact(item, record, idx, path_index))
    for idx, item in enumerate(raw_elig):
        if isinstance(item, Mapping):
            facts.append(_eligibility_fact(item, record, idx, path_index, len(applicant_types)))
    for idx, item in enumerate(raw_cons):
        if isinstance(item, Mapping):
            facts.append(_constraint_fact(item, record, idx, path_index))

    rate_conditions = legacy_entry.get("rateConditions")
    facts.extend(build_condition_facts(rate_conditions, record, dataset))
    deduped_facts = _dedupe_and_assign_ids(facts)

    conservative_features = [
        f["canonicalKey"].split(".", 1)[1].upper()
        for f in feature_facts(record, product_key, description)
        if f.get("value") is True and f.get("evidenceState") == "observed" and "." in str(f.get("canonicalKey") or "")
    ]
    elig_keys = sorted(
        {
            f["sourceType"]
            for f in deduped_facts
            if f["kind"] == "eligibility" and f.get("sourceType") and f["sourceType"] != "OTHER"
        }
    )
    cons_keys = sorted(
        {
            f["sourceType"]
            for f in deduped_facts
            if f["kind"] == "constraint" and f.get("sourceType") and f["sourceType"] != "OTHER"
        }
    )

    identity: Dict[str, Any] = {
        "provider": provider,
        "productId": product_id,
        "productCategory": category,
        "name": name,
        "accountClass": account_class,
    }
    if dataset in ("Mortgage", "Savings", "TD"):
        identity["dataset"] = dataset
    last_updated = clean_text(product.get("last_updated") or record.get("lastUpdated"))
    if last_updated:
        identity["lastUpdated"] = last_updated
    if isinstance(record.get("isTailored"), bool):
        identity["isTailored"] = record["isTailored"]
    if description:
        identity["description"] = description

    out: Dict[str, Any] = {
        "schemaVersion": 2,
        "productKey": product_key,
        "identity": identity,
        "access": access,
        "links": links,
        "documents": docs,
        "facts": deduped_facts,
        "filterFacets": {
            "featureKeys": sorted(set(conservative_features)),
            "eligibilityKeys": elig_keys,
            "constraintKeys": cons_keys,
        },
    }
    if isinstance(rate_conditions, Mapping) and isinstance(rate_conditions.get("sourceSha256"), str):
        out["sourceProvenance"] = {"sourceSha256": rate_conditions["sourceSha256"]}
    return out


def attach_standardized_details(
    products: List[Dict[str, Any]],
    details_map: Dict[str, Dict[str, Any]],
    *,
    unspecified_lvr_products: Iterable[str] = (),
) -> Dict[str, Dict[str, Any]]:
    """Attach `standardized` to every product in `details_map` without altering legacy fields."""
    unsp_set = set(unspecified_lvr_products)
    for product in products:
        key = product.get("product_key")
        if not key or key not in details_map:
            continue
        raw = product.get("details_json") or "{}"
        try:
            record = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (ValueError, TypeError):
            record = {}
        if not isinstance(record, Mapping):
            record = {}
        hint = "non_standard" if key in unsp_set else None
        details_map[key]["standardized"] = build_standardized_detail(
            product,
            record,
            legacy_entry=details_map[key],
            account_class_hint=hint,
        )
    return details_map


def _normalized_rate_structure(row: Mapping[str, Any], section: str) -> Optional[str]:
    if section == "Mortgage":
        raw = clean_text(row.get("ribbon_rate_structure") or row.get("rate_type")).lower()
        return raw or None
    if section == "Savings":
        raw = clean_text(row.get("ribbon_deposit_kind") or row.get("rate_type")).lower()
        return "introductory" if raw == "intro" else (raw or None)
    raw = clean_text(row.get("ribbon_rate_structure") or row.get("rate_type")).lower()
    return raw or None


def enrich_standardized_core_rows(
    compact_rows: List[Dict[str, Any]],
    details_products: Mapping[str, Mapping[str, Any]],
    section: str,
) -> None:
    """Enrich `core` RateRows with compact canonical fields in-place."""
    for row in compact_rows:
        pkey = str(row.get("product_key") or "")
        std = (details_products.get(pkey) or {}).get("standardized")
        if isinstance(std, Mapping):
            access = std.get("access") or {}
            identity = std.get("identity") or {}
            links = std.get("links") or {}
            row["broadly_available"] = bool(access.get("broadlyAvailable"))
            row["has_lender_website"] = bool(links.get("productPageUrl"))
            if identity.get("accountClass") == "non_standard":
                row["account_class"] = "non_standard"
        struct = _normalized_rate_structure(row, section)
        if struct:
            row["rate_structure"] = struct
        if section == "Mortgage":
            bounds = parse_lvr_tier_bounds(row.get("lvr_tier"))
            if bounds:
                row.update(bounds)


def apply_detail_standardization(
    products: List[Dict[str, Any]],
    details_products: Dict[str, Dict[str, Any]],
    sections: Mapping[str, Mapping[str, Any]],
) -> None:
    """Infer unspecified-LVR mortgage hints, attach `standardized`, and enrich `core` rows."""
    mortgage_lvrs: Dict[str, List[str]] = {}
    non_standard_keys: set[str] = set()
    for sec, sec_obj in sections.items():
        for row in sec_obj.get("rates") or ():
            pkey = str(row.get("product_key") or "")
            if not pkey:
                continue
            if row.get("account_class") == "non_standard":
                non_standard_keys.add(pkey)
            if sec == "Mortgage":
                mortgage_lvrs.setdefault(pkey, []).append(str(row.get("lvr_tier") or "lvr_unspecified"))
    for pkey, tiers in mortgage_lvrs.items():
        if tiers and all(t in ("", "lvr_unspecified") for t in tiers):
            non_standard_keys.add(pkey)

    attach_standardized_details(
        products,
        details_products,
        unspecified_lvr_products=non_standard_keys,
    )
    for sec, sec_obj in sections.items():
        enrich_standardized_core_rows(sec_obj.get("rates") or [], details_products, sec)
