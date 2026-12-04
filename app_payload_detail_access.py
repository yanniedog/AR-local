"""Pre-computed access classification, lender links, and source document normalization."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

from cdr_clean_export import official_product_links
from app_payload_detail_vocab import RESIDENCY_TOKENS
from cdr_taxonomy import classify_account_standardness

ACCESS_CATEGORIES = (
    "staff",
    "student",
    "pension",
    "member",
    "channel",
    "business",
    "youth",
    "occupation",
    "relationship",
    "residency",
    "restricted_other",
)

_CANONICAL_CATEGORY = {
    "membership": "member",
    "package": "relationship",
    "geographic": "residency",
    "first-home": "restricted_other",
}
_BASELINE_RESIDENCY = frozenset({"AU_RESIDENT", "AU_TAX_RESIDENT", "AU_PERMANENT_RESIDENT"})

_WS = re.compile(r"\s+")
_EXCLUDED_EXT_RE = re.compile(r"\.(?:pdf|json|xml|csv|xlsx?|docx?|zip)(?:$|[?#])", re.I)
_API_HOST_RE = re.compile(r"(?:^|\.)(?:apis?|cdr|open-?banking|opendata)\.|/cds-au/", re.I)
_LANDING_PATHS = frozenset({"", "/", "/home", "/index", "/index.html", "/personal", "/en", "/en-au"})
_PAGE_FRAGMENT_RE = re.compile(r"(?:^|[&#])page=(\d+)(?:$|[&#])", re.I)

_NEGATION_PREFIX_RE = re.compile(
    r"(?:not\s+(?:available|eligible|open|offered|applicable|for)|unavailable\s+to|"
    r"excluding|except\s+(?:for\s+)?|does\s+not\s+(?:apply|include)|must\s+not\s+be)\s*$",
    re.I,
)
_OPTIONAL_PREFIX_RE = re.compile(
    r"(?:also\s+available|available\s+to\s+individuals\s+and|or\s+for)\s*$", re.I
)
_OPEN_MEMBERSHIP_RE = re.compile(
    r"do\s+not\s+have\s+to\s+be\s+a\s+member|"
    r"anyone\s+(?:can|may|is\s+welcome\s+to)\s+(?:join|become|apply)|"
    r"member(?:ship)?\s+is\s+open\s+to|open\s+to\s+(?:all|everyone|anyone|the\s+(?:general\s+)?public)",
    re.I,
)
_FALSE_POSITIVE_RE = re.compile(
    r"staff[- ]assisted|employer[- ]sponsored\s+visa|ordinary\s+employment|"
    r"payg\s+employee|not\s+through\s+a\s+referrer",
    re.I,
)

_CATEGORY_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("staff", re.compile(r"\b(?:staff\s+(?:only|home\s+loan|member)|(?:employees|team\s+members)\s+of\s+(?:the\s+)?[a-z]|eligible\s+employer)\b", re.I)),
    ("occupation", re.compile(r"\b(?:police\s+officers?|border\s+officers?|serving\s+.*?(?:officers?|personnel)|adf\s+members?|defence\s+(?:force|service)|veterans?|dhoas|medical\s+practitioner|medico|healthcare\s+professional|emergency\s+services?)\b", re.I)),
    ("membership", re.compile(r"\b(?:members?\s+only|existing\s+(?:shareholders?|union\s+members?)|union\s+members?|must\s+be\s+a\s+member)\b", re.I)),
    ("business", re.compile(r"\b(?:business\s+(?:only|customers?|account|loan|transaction|saver)|commercial\s+(?:only|borrowers?)|sole\s+traders?\s+only|abn\s+required|smsf\s+only)\b", re.I)),
    ("student", re.compile(r"\b(?:full[- ]time\s+students?|tertiary\s+students?|university\s+students?|apprentices?)\b", re.I)),
    ("first-home", re.compile(r"\b(?:first\s+home\s+(?:buyer|buyers|owners?|loan\s+scheme)|fhbg|first\s+home\s+guarantee)\b", re.I)),
    ("youth", re.compile(r"\b(?:under\s+(?:18|21|25|30|35)|youth\s+(?:saver|account)|kids?\s+account|children\s+(?:under|aged))\b", re.I)),
    ("pension", re.compile(r"\b(?:pensioners?|age\s+pension|seniors?\s+(?:card|account)|retirees?|superannuation\s+pension)\b", re.I)),
    ("geographic", re.compile(r"\b(?:residents?\s+of\s+(?:nsw|vic|qld|wa|sa|tas|act|nt|regional)|only\s+available\s+in\s+(?:nsw|vic|qld|wa|sa|tas))\b", re.I)),
    ("package", re.compile(r"\b(?:wealth\s+package|advantage\s+package|package\s+customers?\s+only|requires?\s+.*?\bpackage\b)\b", re.I)),
    ("channel", re.compile(r"\b(?:invite[- ]only|by\s+invitation|accredited\s+invite\s+only|broker[- ]only|direct\s+channel\s+only|only\s+available\s+when\s+applying\s+directly|existing\s+(?:home\s+loan\s+)?customers?\s+only)\b", re.I)),
)

_ELIGIBILITY_TYPE_CATEGORY = {
    "STAFF": "staff",
    "STUDENT": "student",
    "PENSION_RECIPIENT": "pension",
}
_BUSINESS_ELIGIBILITY_TYPES = frozenset(
    {"BUSINESS", "SOLE_TRADER", "COMPANY", "PARTNERSHIP", "TRUST", "SMSF"}
)
_OPEN_APPLICANT_TYPES = frozenset({"NATURAL_PERSON", "RESIDENCY_STATUS", "MIN_AGE", "MAX_AGE"})


def _clean_line(value: Any) -> str:
    return _WS.sub(" ", str(value or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")).strip()


def _has_active_match(text: str, pattern: re.Pattern[str]) -> bool:
    sanitized = _FALSE_POSITIVE_RE.sub(" ", text)
    for match in pattern.finditer(sanitized):
        prefix = sanitized[max(0, match.start() - 48) : match.start()]
        if _NEGATION_PREFIX_RE.search(prefix) or _OPTIONAL_PREFIX_RE.search(prefix):
            continue
        return True
    return False


def _scan_text_categories(text: str) -> List[str]:
    if not text:
        return []
    found: List[str] = []
    for category, pattern in _CATEGORY_PATTERNS:
        if category == "membership" and _OPEN_MEMBERSHIP_RE.search(text):
            continue
        if _has_active_match(text, pattern):
            found.append(_CANONICAL_CATEGORY.get(category, category))
    return found


def _residency_restricts(text: str) -> bool:
    """True only when stated residency excludes ordinary Australian residents."""
    tokens = {tok for pat, tok in RESIDENCY_TOKENS if _has_active_match(text, pat)}
    return bool(tokens) and not (tokens & _BASELINE_RESIDENCY)


def _structured_eligibility_categories(items: List[Mapping[str, Any]]) -> Tuple[List[str], bool]:
    categories: List[str] = []
    confirmed = False
    types = {str(item.get("eligibilityType") or "").strip().upper() for item in items}
    has_natural = "NATURAL_PERSON" in types
    residency_text: List[str] = []

    for item in items:
        etype = str(item.get("eligibilityType") or "").strip().upper()
        val = str(item.get("additionalValue") or "").strip()
        info = _clean_line(item.get("additionalInfo"))
        if etype in _ELIGIBILITY_TYPE_CATEGORY:
            categories.append(_ELIGIBILITY_TYPE_CATEGORY[etype])
            confirmed = True
        elif etype in _BUSINESS_ELIGIBILITY_TYPES and not has_natural:
            categories.append("business")
            confirmed = True
        elif etype in ("RESIDENCY_STATUS", "RESIDENCY"):
            residency_text.append(f"{val} {info}")
        elif etype == "MAX_AGE":
            try:
                if float(val) <= 35:
                    categories.append("youth")
                    confirmed = True
            except ValueError:
                pass
        elif etype == "MIN_AGE":
            try:
                if float(val) >= 55:
                    categories.append("pension")
                    confirmed = True
            except ValueError:
                pass
        for cat in _scan_text_categories(f"{val} {info}".strip()):
            categories.append(cat)
            confirmed = True
    if residency_text and _residency_restricts(" ; ".join(residency_text)):
        categories.append("residency")
        confirmed = True
    return categories, confirmed


def classify_product_access(
    record: Mapping[str, Any],
    *,
    dataset: str = "",
    product_name: str = "",
    category: str = "",
    description: str = "",
    account_class_hint: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """Return `(access_dict, account_class)` for a CDR product record."""
    name = _clean_line(product_name or record.get("name") or record.get("productName"))
    cat = str(category or record.get("productCategory") or "")
    desc = _clean_line(description or record.get("description"))
    elig_raw = record.get("eligibility")
    elig_items = [item for item in elig_raw if isinstance(item, Mapping)] if isinstance(elig_raw, list) else []

    structured_cats, structured_confirmed = _structured_eligibility_categories(elig_items)
    name_cats = _scan_text_categories(name)
    desc_cats = _scan_text_categories(desc)

    ordered: List[str] = []
    for cat_key in (*structured_cats, *name_cats, *desc_cats):
        if cat_key in ACCESS_CATEGORIES and cat_key not in ordered:
            ordered.append(cat_key)

    base_class = classify_account_standardness(
        name, category=cat, dataset=dataset or None, eligibility=elig_items
    )
    if account_class_hint == "non_standard":
        account_class = "non_standard"
    elif base_class == "non_standard":
        account_class = "non_standard"
    else:
        account_class = "standard"

    if ordered:
        status = "restricted" if (structured_confirmed or bool(name_cats)) else "verify"
        verify = status == "verify" or (not structured_confirmed and bool(desc_cats))
    elif account_class == "non_standard":
        status = "verify"
        verify = True
    else:
        status = "open"
        verify = False

    access = {
        "status": status,
        "categories": ordered,
        "verify": verify,
        "structuredConfirmed": structured_confirmed,
        "broadlyAvailable": status == "open" and account_class == "standard",
    }
    return access, account_class


def is_valid_https_url(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    stripped = url.strip()
    if not stripped or len(stripped) > 2048:
        return False
    parsed = urlparse(stripped)
    return parsed.scheme == "https" and bool(parsed.netloc)


def is_lender_product_page_url(url: Any) -> bool:
    """True when URL is an HTTPS product webpage (not root landing, PDF, or API)."""
    if not is_valid_https_url(url):
        return False
    stripped = str(url).strip()
    parsed = urlparse(stripped)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").rstrip("/").lower()
    if _EXCLUDED_EXT_RE.search(parsed.path or "") or _API_HOST_RE.search(stripped):
        return False
    if host.startswith(("api.", "apis.", "cdr.", "openbanking.")):
        return False
    if (path or "/") in _LANDING_PATHS:
        return False
    return True


def build_standardized_links(record: Mapping[str, Any]) -> Dict[str, str]:
    info = official_product_links(record)
    mapping = {
        "overview": info.get("overviewUri"),
        "eligibility": info.get("eligibilityUri"),
        "fees": info.get("feesAndPricingUri"),
        "terms": info.get("termsUri"),
        "bundle": info.get("bundleUri"),
    }
    out: Dict[str, str] = {}
    for key, val in mapping.items():
        if is_valid_https_url(val):
            out[key] = str(val).strip()
    for candidate_key in ("overview", "eligibility", "fees", "terms", "bundle"):
        candidate = out.get(candidate_key)
        if candidate and is_lender_product_page_url(candidate):
            out["productPageUrl"] = candidate
            break
    return out


def _extract_page_number(*candidates: Any) -> Optional[int]:
    for cand in candidates:
        if not isinstance(cand, str) or "#" not in cand:
            continue
        match = _PAGE_FRAGMENT_RE.search(cand.partition("#")[2])
        if match:
            page = int(match.group(1))
            if page >= 1:
                return page
    return None


def _doc_id(doc: Mapping[str, Any]) -> str:
    seed = json.dumps(
        [doc.get("url"), doc.get("finalUrl"), doc.get("contentSha256"), doc.get("page")],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def normalize_documents(
    source_docs: Optional[List[Mapping[str, Any]]],
) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]]]:
    """Deduplicate source documents into sorted entries and build a path -> id index."""
    if not source_docs:
        return [], {}
    grouped: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    path_index: Dict[str, List[str]] = {}

    for raw in source_docs:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("url"), str):
            continue
        page = _extract_page_number(raw.get("sourceUrl"), raw.get("url"))
        key = (
            raw.get("url"),
            raw.get("finalUrl") or "",
            raw.get("contentSha256") or "",
            page or 0,
        )
        entry = grouped.get(key)
        if entry is None:
            entry = {
                "url": raw["url"],
                "specificity": str(raw.get("specificity") or "product"),
                "relevance": str(raw.get("relevance") or "general"),
                "verification": str(raw.get("verification") or "unverified"),
            }
            if isinstance(raw.get("finalUrl"), str) and raw["finalUrl"].strip():
                entry["finalUrl"] = raw["finalUrl"].strip()
            if isinstance(raw.get("contentSha256"), str) and raw["contentSha256"].strip():
                entry["contentSha256"] = raw["contentSha256"].strip()
            if page is not None:
                entry["page"] = page
            if isinstance(raw.get("relation"), str) and raw["relation"].strip():
                entry["relation"] = raw["relation"].strip()
            if isinstance(raw.get("label"), str) and raw["label"].strip():
                entry["label"] = _clean_line(raw["label"])[:120]
            entry["citations"] = []
            entry["id"] = _doc_id(entry)
            grouped[key] = entry

        source_path = raw.get("sourcePath")
        if isinstance(source_path, str) and source_path.strip():
            citation: Dict[str, Any] = {
                "sourcePath": source_path.strip(),
                "relation": str(raw.get("relation") or entry.get("relation") or "reference"),
            }
            if isinstance(raw.get("label"), str) and raw["label"].strip():
                citation["label"] = _clean_line(raw["label"])[:120]
            if isinstance(raw.get("sourceUrl"), str) and raw["sourceUrl"].strip():
                citation["sourceUrl"] = raw["sourceUrl"].strip()
            if citation not in entry["citations"]:
                entry["citations"].append(citation)
            bucket = path_index.setdefault(citation["sourcePath"], [])
            if entry["id"] not in bucket:
                bucket.append(entry["id"])

    docs = sorted(
        grouped.values(),
        key=lambda d: (d["url"], d.get("page") or 0, d["id"]),
    )
    for doc in docs:
        if not doc["citations"]:
            doc.pop("citations", None)
    return docs, path_index
