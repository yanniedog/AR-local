"""Shared vocabulary constants and pure normalization helpers for standardized product details."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from typing import Any, List, Mapping, Optional, Tuple

from app_payload_criteria import decimal_text

STANDARDIZED_CORE_FIELDS = frozenset({
    "broadly_available", "has_lender_website", "rate_structure",
    "lvr_min", "lvr_min_inclusive", "lvr_max", "lvr_max_inclusive",
})

WS = re.compile(r"\s+")
CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
URL_RE = re.compile(r"(?:https?://|www\.|://)", re.I)
ISO_DURATION_RE = re.compile(r"^P(?:[0-9.]+[YMWD])+(?:T(?:[0-9.]+[HMS])+)?$", re.I)
NUMERIC_ONLY_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?%?$")

FEE_LABELS = {
    "PERIODIC": "Ongoing fee",
    "VARIATION": "Variation fee",
    "EXIT": "Exit fee",
    "UPFRONT": "Upfront fee",
    "EVENT": "Event fee",
    "TRANSACTION": "Transaction fee",
    "WITHDRAWAL": "Withdrawal fee",
    "DEPOSIT": "Deposit fee",
    "PAYMENT": "Payment fee",
    "PURCHASE": "Purchase fee",
    "VARIABLE": "Variable fee",
    "OTHER": "Other fee",
    "ANNUAL": "Annual fee",
    "ANNUAL_FEE": "Annual fee",
    "CASH_ADVANCE": "Cash advance fee",
    "DISHONOUR": "Dishonour fee",
    "LATE_PAYMENT": "Late payment fee",
    "ENQUIRY": "Enquiry fee",
    "REPLACEMENT": "Replacement fee",
    "UPFRONT_PER_PLAN": "Upfront per plan fee",
}

FEATURE_LABELS = {
    "OFFSET": "Offset account",
    "REDRAW": "Redraw facility",
    "EXTRA_REPAYMENTS": "Extra repayments",
    "DIGITAL_BANKING": "Digital banking",
    "DIGITAL_WALLET": "Digital wallet",
    "NPP_PAYID": "PayID / Osko",
    "NPP_ENABLED": "NPP / Osko enabled",
    "CARD_ACCESS": "Card access",
    "ADDITIONAL_CARDS": "Additional cards",
    "UNLIMITED_TXNS": "Unlimited transactions",
    "FREE_TXNS": "Free transactions",
    "FREE_TXNS_ALLOWANCE": "Free transactions allowance",
    "BILL_PAYMENT": "Bill payments",
    "NOTIFICATIONS": "Notifications",
    "GUARANTOR": "Guarantor",
    "OVERDRAFT": "Overdraft",
    "FRAUD_PROTECTION": "Fraud protection",
    "RELATIONSHIP_MANAGEMENT": "Relationship management",
    "FUNDS_AVAILABLE_AFTER": "Withdrawal notice period",
    "CASHBACK_OFFER": "Cashback offer",
    "INTEREST_FREE": "Interest-free period",
    "INTEREST_FREE_TRANSFERS": "Interest-free transfers",
    "COMPLEMENTARY_PRODUCT_DISCOUNTS": "Complementary product discounts",
    "LOYALTY_PROGRAM": "Loyalty program",
    "INSURANCE": "Insurance",
    "BALANCE_TRANSFERS": "Balance transfers",
    "BONUS_REWARDS": "Bonus rewards",
    "SWEEP_ACCOUNT": "Sweep account",
    "SUB_ACCOUNT": "Sub-accounts",
    "OTHER": "Other feature",
}

ELIGIBILITY_LABELS = {
    "MIN_AGE": "Minimum age",
    "MAX_AGE": "Maximum age",
    "MIN_INCOME": "Minimum income",
    "MAX_INCOME": "Maximum income",
    "MIN_TURNOVER": "Minimum turnover",
    "RESIDENCY_STATUS": "Residency status",
    "RESIDENCY": "Residency status",
    "NATURAL_PERSON": "Individual applicant",
    "BUSINESS": "Business applicant",
    "SOLE_TRADER": "Sole trader applicant",
    "COMPANY": "Company applicant",
    "PARTNERSHIP": "Partnership applicant",
    "TRUST": "Trust applicant",
    "SMSF": "SMSF applicant",
    "STAFF": "Staff member",
    "STUDENT": "Student",
    "PENSION_RECIPIENT": "Pension recipient",
    "EMPLOYMENT_STATUS": "Employment status",
    "OTHER": "Other criterion",
}

CONSTRAINT_LABELS = {
    "MIN_BALANCE": "Minimum balance",
    "MAX_BALANCE": "Maximum balance",
    "MINIMUM_BALANCE": "Minimum balance",
    "MAXIMUM_BALANCE": "Maximum balance",
    "OPENING_BALANCE": "Opening balance",
    "MIN_LIMIT": "Minimum loan amount",
    "MAX_LIMIT": "Maximum loan amount",
    "MIN_AMOUNT": "Minimum amount",
    "MAX_AMOUNT": "Maximum amount",
    "MINIMUM_AMOUNT": "Minimum amount",
    "MAXIMUM_AMOUNT": "Maximum amount",
    "MIN_LVR": "Minimum LVR",
    "MAX_LVR": "Maximum LVR",
    "MIN_TERM": "Minimum term",
    "MAX_TERM": "Maximum term",
    "OTHER": "Other constraint",
}

CADENCE_MAP = {
    "month": "P1M",
    "monthly": "P1M",
    "per month": "P1M",
    "year": "P1Y",
    "yearly": "P1Y",
    "annual": "P1Y",
    "annually": "P1Y",
    "per year": "P1Y",
    "per annum": "P1Y",
    "week": "P1W",
    "weekly": "P1W",
    "per week": "P1W",
    "fortnight": "P2W",
    "fortnightly": "P2W",
    "quarter": "P3M",
    "quarterly": "P3M",
    "day": "P1D",
    "daily": "P1D",
    "per day": "P1D",
    "half year": "P6M",
    "half-yearly": "P6M",
    "semi-annual": "P6M",
    "biannual": "P6M",
}

APPLICANT_ELIGIBILITY_TYPES = frozenset(
    {"NATURAL_PERSON", "BUSINESS", "SOLE_TRADER", "COMPANY", "PARTNERSHIP", "TRUST", "SMSF"}
)
MONEY_CONSTRAINTS = frozenset(
    {
        "MIN_BALANCE", "MAX_BALANCE", "MINIMUM_BALANCE", "MAXIMUM_BALANCE",
        "OPENING_BALANCE", "MIN_LIMIT", "MAX_LIMIT", "MIN_AMOUNT", "MAX_AMOUNT",
        "MINIMUM_AMOUNT", "MAXIMUM_AMOUNT",
    }
)
MONEY_ELIGIBILITY = frozenset({"MIN_INCOME", "MAX_INCOME", "MIN_TURNOVER"})
FEATURE_ENUM_CODES = frozenset(
    {"CARD_ACCESS", "BILL_PAYMENT", "DIGITAL_BANKING", "DIGITAL_WALLET", "NPP_PAYID", "NPP_ENABLED"}
)
FEATURE_ENUM_TOKENS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bvisa\s+debit\b", re.I), "VISA_DEBIT"),
    (re.compile(r"\bdebit\s+mastercard|\bmastercard\s+debit\b", re.I), "MASTERCARD_DEBIT"),
    (re.compile(r"\bvisa\b", re.I), "VISA"),
    (re.compile(r"\bmastercard\b", re.I), "MASTERCARD"),
    (re.compile(r"\beftpos\b", re.I), "EFTPOS"),
    (re.compile(r"\bapple\s*pay\b", re.I), "APPLE_PAY"),
    (re.compile(r"\bgoogle\s*pay\b", re.I), "GOOGLE_PAY"),
    (re.compile(r"\bsamsung\s*pay\b", re.I), "SAMSUNG_PAY"),
    (re.compile(r"\bgarmin\s*pay\b", re.I), "GARMIN_PAY"),
    (re.compile(r"\bbpay\b", re.I), "BPAY"),
    (re.compile(r"\bosko\b", re.I), "OSKO"),
    (re.compile(r"\bpay\s*id\b", re.I), "PAYID"),
    (re.compile(r"\bmobile\s+app\b", re.I), "MOBILE_APP"),
    (re.compile(r"\b(?:online|internet)\s+banking\b", re.I), "ONLINE_BANKING"),
)
RESIDENCY_TOKENS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:au(?:stralian)?\s+)?citizens?\b", re.I), "AU_CITIZEN"),
    (re.compile(r"\b(?:permanent|premanent)\s+residen(?:t|ts|cy)\b", re.I), "AU_PERMANENT_RESIDENT"),
    (re.compile(r"\b(?:australian|au)\s+tax\s+residen(?:t|ts|cy)\b", re.I), "AU_TAX_RESIDENT"),
    (re.compile(r"\b(?:australian|au)\s+residen(?:t|ts|cy)\b|\bresiding\s+in\s+australia\b", re.I), "AU_RESIDENT"),
    (re.compile(r"\b(?:new\s+zealand|nz)\s+citizens?\b", re.I), "NZ_CITIZEN"),
    (re.compile(r"\bvisa\s+holders?\b", re.I), "ELIGIBLE_VISA_HOLDER"),
)
CASHBACK_RANGE_RE = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)\s*(?:to|-|–)\s*\$\s*([\d,]+(?:\.\d+)?)", re.I)
CASHBACK_SINGLE_RE = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)", re.I)


def present(value: Any) -> bool:
    if isinstance(value, str) and value.strip().lower() in {"", "null", "none"}:
        return False
    return value is not None and value != [] and value != {}


def clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return WS.sub(" ", CTRL.sub(" ", value)).strip()


def concise_title(value: Any, max_len: int = 120) -> Optional[str]:
    text = clean_text(value)
    if not text or len(text) > max_len or URL_RE.search(text):
        return None
    if NUMERIC_ONLY_RE.fullmatch(text) or ISO_DURATION_RE.fullmatch(text):
        return None
    if len(text.split()) > 12 or re.search(r"[.!?;]\s|[.!?]$", text):
        return None
    return text


def trim_decimal(raw: Any) -> Optional[str]:
    text = decimal_text(raw)
    if text is None:
        return None
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def money_decimal(raw: Any) -> Optional[str]:
    if not present(raw):
        return None
    text = decimal_text(raw)
    if text is None:
        return None
    try:
        num = Decimal(text)
    except InvalidOperation:
        return None
    if not num.is_finite():
        return None
    raw_str = str(raw).strip()
    if re.fullmatch(r"-?\d+\.\d{2}", raw_str):
        return raw_str
    return trim_decimal(num)


def lvr_percent(raw: Any) -> Optional[str]:
    if not present(raw):
        return None
    text = decimal_text(str(raw).strip().rstrip("%").strip())
    if text is None:
        return None
    try:
        num = Decimal(text)
    except InvalidOperation:
        return None
    if not num.is_finite() or num < 0 or num > Decimal("100"):
        return None
    if Decimal("0") < num <= Decimal("1"):
        num *= Decimal("100")
    out = format(num.normalize(), "f")
    if "." in out:
        out = out.rstrip("0").rstrip(".")
    return out or "0"


def normalize_cadence(raw: Any) -> Optional[str]:
    if not present(raw):
        return None
    text = clean_text(str(raw))
    if not text:
        return None
    if ISO_DURATION_RE.fullmatch(text):
        return text.upper()
    return CADENCE_MAP.get(text.lower())


def item_pointer(record: Mapping[str, Any], section: str, index: int) -> Tuple[str, str]:
    cleaned_path = f"/{section}/{index}"
    paths = record.get("_sourcePaths")
    raw = paths.get(cleaned_path) if isinstance(paths, Mapping) else None
    if isinstance(raw, str) and raw.startswith("/"):
        return raw, "raw-cdr"
    return cleaned_path, "cleaned-cdr"


def matching_doc_ids(
    path_index: Mapping[str, List[str]], cleaned_path: str, source_pointer: str
) -> List[str]:
    matched: List[str] = []
    for key, ids in path_index.items():
        if key == source_pointer or key.startswith(source_pointer + "/") or key.startswith(cleaned_path + "/"):
            for doc_id in ids:
                if doc_id not in matched:
                    matched.append(doc_id)
    return matched


def resolve_label(
    code: str,
    label_map: Mapping[str, str],
    raw_name: Any = None,
    additional_value: Any = None,
) -> Tuple[str, str]:
    concise_name = concise_title(raw_name, max_len=120)
    if concise_name:
        return concise_name, "reviewed"
    if code == "OTHER":
        title = concise_title(additional_value, max_len=80)
        if title:
            return title, "reviewed"
        return label_map.get("OTHER", "Other"), "generic"
    mapped = label_map.get(code)
    if mapped:
        return mapped, "reviewed"
    fallback = concise_title(code.replace("_", " ").title(), max_len=80)
    if fallback:
        return fallback, "unreviewed"
    return "Other item", "unreviewed"
