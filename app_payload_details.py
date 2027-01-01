"""Per-product detail extraction for the mobile-app payload."""
from __future__ import annotations

import json
from typing import Any, Dict, List

from app_payload_common import compact
from app_payload_offer_evidence import offer_fields
from app_payload_feature_facts import feature_facts, source_documents
from app_payload_criteria import criteria_facts
from cdr_clean_export import official_product_links
from cdr_savings_conditions import winner_rate_disclosures
from cdr_rate_conditions import MAX_ENVELOPE_BYTES, validate_rate_conditions


def _rate_conditions(product: Dict[str, Any]) -> Dict[str, Any] | None:
    raw = product.get('rate_conditions_json')
    if raw is None:
        return None  # Legacy exports cannot acquire source identity after the fact.
    if not isinstance(raw, str) or len(raw.encode('utf-8')) > MAX_ENVELOPE_BYTES:
        raise ValueError('rate_conditions_envelope_byte_bound')
    value = json.loads(raw)
    validate_rate_conditions(value)
    return value

def _detail_items(record: Dict[str, Any], key: str, type_key: str) -> List[Dict[str, Any]]:
    items = record.get(key)
    if not isinstance(items, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        out.append(
            compact(
                {
                    "label": item.get(type_key) or item.get("name"),
                    "name": item.get("name"),
                    "value": (item.get("additionalValue") if _present(item.get("additionalValue"))
                              else item.get("amount")),
                    "info": item.get("additionalInfo"),
                }
            )
        )
    return out


def _present(value: Any) -> bool:
    if isinstance(value, str) and value.strip().lower() in {"", "null", "none"}:
        return False
    return value is not None and value != [] and value != {}


def _fee_amount_status(item: Dict[str, Any]) -> str:
    """Describe how a CDR fee is priced without treating variable $0 as free.

    Both the older Banking schema (top-level ``amount``/rate fields) and the
    newer fee-method union are present in retained real runs.  In particular,
    several banks publish ``feeType=VARIABLE, amount=0.00`` as a placeholder.
    That is an unpublished amount, not a zero-dollar fee.
    """
    method = str(item.get("feeMethodUType") or "").strip().lower()
    fee_type = str(item.get("feeType") or "").strip().upper()
    if method == "variable" or fee_type == "VARIABLE":
        return "variable"
    if method == "ratebased" or any(
        _present(item.get(key)) for key in ("balanceRate", "transactionRate", "accruedRate")
    ):
        return "rate"
    fixed = item.get("fixedAmount")
    if method == "fixedamount" or _present(item.get("amount")) or (
        isinstance(fixed, dict) and _present(fixed.get("amount"))
    ):
        return "fixed"
    return "unpublished"


def _legacy_fee_value(item: Dict[str, Any], amount_status: str) -> Any:
    """Keep old app clients useful while richer fee fields roll out."""
    if _present(item.get("additionalValue")):
        return item.get("additionalValue")
    if amount_status == "variable":
        # A source placeholder such as 0.00 must never be presented as "free".
        return None
    if _present(item.get("amount")):
        return item.get("amount")
    fixed = item.get("fixedAmount")
    if isinstance(fixed, dict) and _present(fixed.get("amount")):
        return fixed.get("amount")
    return None


def _fee_items(record: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return the complete structured fee evidence needed by mobile clients.

    Do not collapse the CDR fee-method union to a single display string.  The
    structured amount, rate, cadence, cap, range and discount fields are used
    for transparent display and switching-cost calculations.
    """
    items = record.get("fees")
    if not isinstance(items, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        amount_status = _fee_amount_status(item)
        out.append(
            compact(
                {
                    "label": item.get("feeType") or item.get("name"),
                    "name": item.get("name"),
                    "value": _legacy_fee_value(item, amount_status),
                    "info": item.get("additionalInfo"),
                    "amountStatus": amount_status,
                    "amount": item.get("amount"),
                    "currency": item.get("currency"),
                    "additionalValue": item.get("additionalValue"),
                    "balanceRate": item.get("balanceRate"),
                    "transactionRate": item.get("transactionRate"),
                    "accruedRate": item.get("accruedRate"),
                    "accrualFrequency": item.get("accrualFrequency"),
                    "feeCap": item.get("feeCap"),
                    "feeCapPeriod": item.get("feeCapPeriod"),
                    "feeMethodUType": item.get("feeMethodUType"),
                    "fixedAmount": item.get("fixedAmount"),
                    "variable": item.get("variable"),
                    "rateBased": item.get("rateBased"),
                    "discounts": item.get("discounts"),
                }
            )
        )
    return out


def _detail_links(record: Dict[str, Any]) -> Dict[str, str]:
    """Authoritative lender document URIs from CDR additionalInformation.

    These are the single best source of accurate, complete, up-to-date spec
    detail (overview / eligibility / fees / terms), so the app can link straight
    to the lender's own pages — especially the eligibility page, which carries
    staff/occupation/membership criteria that the structured eligibility array
    frequently omits.
    """
    info = official_product_links(record)
    return compact(
        {
            "overview": info.get("overviewUri"),
            "eligibility": info.get("eligibilityUri"),
            "fees": info.get("feesAndPricingUri"),
            "terms": info.get("termsUri"),
            "bundle": info.get("bundleUri"),
        }
    )


def _display_identity(product, record):
    """Exact supplied display labels; missing metadata never becomes a classification."""
    result = {}
    for key, value, bound in (('name', record.get('name') or record.get('productName'), 256),
                              ('provider', record.get('brand'), 256),
                              ('productCategory', record.get('productCategory'), 80)):
        if isinstance(value, str) and value.strip() and len(value) <= bound:
            result[key] = value
    return result or None


def build_details(products: List[Dict[str, Any]], *, include_source_documents: bool = True,
                  include_criteria: bool = False, exports=None, offer_source=None) -> Dict[str, Dict[str, Any]]:
    if offer_source is not None:
        from app_payload_offer_journal import require_offer_source
        offer_source = require_offer_source(offer_source)
    details: Dict[str, Dict[str, Any]] = {}
    for product in products:
        key = product.get("product_key")
        if not key:
            continue
        raw = product.get("details_json") or "{}"
        try:
            record = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (ValueError, TypeError):
            record = {}
        if not isinstance(record, dict):
            record = {}
        conditions = _rate_conditions(product)
        entry = compact(
            {
                "displayIdentity": _display_identity(product, record),
                "description": product.get("description") or record.get("description"),
                "last_updated": product.get("last_updated"),
                "fees": _fee_items(record),
                "features": _detail_items(record, "features", "featureType") + (
                    winner_rate_disclosures(record) if product.get("dataset") == "Savings" else []
                ),
                "facts": feature_facts(record, key, product.get("description")) + (
                    criteria_facts(record, key) if include_criteria else []),
                "eligibility": _detail_items(record, "eligibility", "eligibilityType"),
                "constraints": _detail_items(record, "constraints", "constraintType"),
                "rateConditions": conditions,
                **offer_fields(product, conditions, exports, **({"offer_source": offer_source} if offer_source is not None else {})),
                "links": _detail_links(record),
                # Preserve scoped citations; the existing packaging budget
                # rejects oversized payloads instead of truncating evidence.
                "sourceDocuments": source_documents(record) if include_source_documents else None,
            }
        )
        if key in details and any("offerEvidence" in row or "offerEvidenceStatus" in row for row in (details[key], entry)):
            raise ValueError("duplicate product key with offer evidence")
        details[key] = entry
    return details
