"""Edition-bound independent balance evidence for reviewed TCU savings tiers."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from html.parser import HTMLParser
import re
import json
from pathlib import Path
from zoneinfo import ZoneInfo

INDEX = "https://tcu.com.au/interest-fees-and-charges/"
BASE = "https://tcu.com.au/wp-content/uploads/"
DOCUMENTS = {
    "personal": (
        BASE + "2025/10/Savings-and-Investment-accounts-IFC-v26-011125.pdf",
        "9b8019b09b8ef50ea46a4057b28b0430dfc73346b38053e4546eaff4197dd5e2",
    ),
    "business": (
        BASE + "2026/05/Business-Account-IFC-11-1703.pdf",
        "c81d1618752f1837b9a176152b74e56de77e61365ab6f949fdc0c8e27e944d8a",
    ),
}
# Page 2 of each brochure. Business upper endpoints are printed in whole dollars.
BUSINESS = [
    ("0", "19999", "0.01"),
    ("20000", "49999", "0.25"),
    ("50000", "99999", "0.50"),
    ("100000", "249999", "1.00"),
    ("250000", "499999", "2.00"),
    ("500000", None, "2.25"),
]
EVERYDAY = [("0", "999.99", "0.01"), ("1000", None, "2.00")]
ACCOUNTS = {
    "TCU001": ("S1 Everyday Account", "personal", "PER_TIER", EVERYDAY),
    "TCU002": ("S2 Budget Account", "personal", "PER_TIER", EVERYDAY),
    "TCU003": (
        "S3 Christmas Club Account",
        "personal",
        "WHOLE_BALANCE",
        [("0", "999.99", "1.00"), ("1000", None, "2.25")],
    ),
    "TCU004": (
        "S4 Family/Clan/Group Account",
        "personal",
        "WHOLE_BALANCE",
        [("0", "9999.99", "0.01"), ("10000", None, "2.25")],
    ),
    "TCU006": ("S6 Student Account", "personal", "PER_TIER", EVERYDAY),
    "TCU009": ("S9 Child account", "personal", "PER_TIER", EVERYDAY),
    "TCU0024": ("S24 Business Transaction Account", "business", "WHOLE_BALANCE", BUSINESS),
    "TCU0028": ("S28 Benevolent Account", "business", "WHOLE_BALANCE", BUSINESS),
}


class PdfLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = set()

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href") or ""
        if tag == "a" and ".pdf" in href.casefold():
            self.urls.add(href)


def capture_disclosures(
    run_date, journal, *, timeout=8, now=None, request=None, date_zone="Australia/Hobart"
):
    """Use the normal HTTPS client and raw attempt journal once per current-day capture."""
    from cdr_ingest_support import http_request

    now = now or (lambda: datetime.now(timezone.utc))
    request = request or http_request

    def today():
        return now().astimezone(ZoneInfo(date_zone)).date().isoformat()

    if today() != run_date:
        return
    context = {"phase": "retail_balance_disclosure", "provider": "Traditional Credit Union"}

    def get(url, accept):
        return request(
            url,
            {"Accept": accept},
            timeout=min(timeout, 8),
            attempt_journal=journal,
            attempt_key="tcu-disclosure|" + url,
            attempt_context=context,
        )

    index = get(INDEX, "text/html")
    if index.status != 200 or not index.body_sha256:
        return
    if not current_links(index.text):
        return
    for url, _ in DOCUMENTS.values():
        get(url, "application/pdf")


def capture_for_status(run_date, journal, *, timeout, date_zone):
    from cdr_raw_attempt_journal import AttemptJournalError

    try:
        capture_disclosures(run_date, journal, timeout=timeout, date_zone=date_zone)
    except (OSError, AttemptJournalError) as error:
        # The main journal must still independently verify before finalization.
        return type(error).__name__
    return None


def current_links(text):
    links = PdfLinks()
    try:
        links.feed(text)
        links.close()
    except (AssertionError, ValueError):
        return False
    expected = {url for url, _ in DOCUMENTS.values()} | {
        BASE + "2021/10/Loan-Interest-Fees-and-charges-Version-2-05102021.pdf"
    }
    return links.urls == expected


CDR_BASE = "https://prd.tcu.com.au/cds-au/v1/banking/products/"
EFFECTIVE_FROM = {"personal": "2025-11-01", "business": "2026-03-17"}


def receipt_urls():
    return {INDEX, *(url for url, _ in DOCUMENTS.values()), *(CDR_BASE + pid for pid in ACCOUNTS)}


def edition_disclosures(root, summary, *, day=None):
    """Read only the current edition's hash-bound journal receipts and retained index."""
    if not isinstance(summary, dict) or summary.get("verified") is not True:
        return {}
    if summary.get("disclosure_error"):
        return {}
    day = day or root.name
    zone = summary.get("edition_time_zone", "Australia/Hobart")
    if zone not in {"Australia/Hobart", "UTC"}:
        return {}
    receipts = summary.get("resource_receipts") or {}
    if not receipts:
        return {}
    session = summary.get("session_id")
    if not isinstance(receipts, dict) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", str(session or "")
    ):
        return {}
    journal = Path("_raw-attempt-journals-v1") / session
    if summary.get("path_resolution") == "relative_to_finalized_export_root":
        from cdr_attempt_evidence_promotion import (
            verify_promoted_attempt_evidence,
            AttemptEvidencePromotionError,
        )

        try:
            verified = verify_promoted_attempt_evidence(root, summary, expected_session_id=session)
        except (OSError, ValueError, AttemptEvidencePromotionError):
            return {}
        journal = verified.root.relative_to(root.absolute())
        receipts = verified.summary(recover=False, receipt_urls=receipt_urls())["resource_receipts"]
    elif summary.get("path") != journal.as_posix():
        return {}

    def digest(url):
        receipt = receipts.get(url)
        if not isinstance(receipt, dict) or receipt.get("status") != 200:
            return None
        try:
            observed = datetime.fromisoformat(receipt["completed_at"].replace("Z", "+00:00"))
            if not observed.tzinfo or observed.astimezone(ZoneInfo(zone)).date().isoformat() != day:
                return None
        except (AttributeError, KeyError, TypeError, ValueError):
            return None
        sha = receipt.get("body_sha256")
        return sha if isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha) else None

    products = {
        pid: {"sha256": sha, "observedAt": receipts[CDR_BASE + pid]["completed_at"]}
        for pid in ACCOUNTS
        if (sha := digest(CDR_BASE + pid))
    }
    capture = {"schemaVersion": 1, "observedOn": day, "products": products, "documents": {}}
    index_sha = digest(INDEX)
    if not index_sha:
        return capture
    bodies = root / journal / "bodies"

    def retained(sha):
        path = bodies / (sha + ".body")
        if not path.is_file() or path.stat().st_size > 8 * 1024**2:
            return None
        data = path.read_bytes()
        return data if sha256(data).hexdigest() == sha else None

    index_bytes = retained(index_sha)
    if not index_bytes or not current_links(index_bytes.decode("utf-8", errors="replace")):
        return capture
    capture["indexSha256"] = index_sha
    for kind, (url, sha) in DOCUMENTS.items():
        if digest(url) == sha and retained(sha):
            capture["documents"][kind] = sha
    return capture


def disclosures_for_run(root, journal):
    direct = edition_disclosures(root, journal)
    if (
        not isinstance(journal, dict)
        or not journal.get("resource_receipts")
        or journal.get("disclosure_error")
        or set(direct.get("documents", {})) == set(DOCUMENTS)
    ):
        return direct
    promoted = root / "_exports" / "ingest-status.json"
    try:
        if not promoted.is_file() or promoted.stat().st_size > 32 * 1024**2:
            return direct
        status = json.loads(promoted.read_bytes())
    except (ValueError, OSError):
        return direct
    sealed = status.get("raw_attempt_journal") if isinstance(status, dict) else None
    if (
        isinstance(sealed, dict)
        and sealed.get("path_resolution") == "relative_to_finalized_export_root"
        and sealed.get("head_digest") == journal.get("head_digest")
        and sealed.get("session_id") == journal.get("session_id")
    ):
        recovered = edition_disclosures(promoted.parent, sealed, day=root.name)
        if set(recovered.get("documents", {})) > set(direct.get("documents", {})):
            return recovered
    return direct


def decimal_value(value):
    if not re.fullmatch(r"(?:\d+(?:\.\d+)?|\.\d+)", str(value)):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def amount_text(value):
    return None if value is None else format(value.normalize(), "f")


def verified_document(capture, day, kind):
    url, digest = DOCUMENTS[kind]
    if (
        not isinstance(capture, dict)
        or capture.get("schemaVersion") != 1
        or capture.get("observedOn") != day
        or day < EFFECTIVE_FROM[kind]
    ):
        return None
    index_sha = capture.get("indexSha256")
    if (
        not isinstance(index_sha, str)
        or not re.fullmatch(r"[0-9a-f]{64}", index_sha)
        or not isinstance(capture.get("documents"), dict)
        or capture["documents"].get(kind) != digest
    ):
        return None
    return {
        "url": url,
        "sha256": digest,
        "page": 2,
        "observedOn": day,
        "effectiveFrom": EFFECTIVE_FROM[kind],
        "indexUrl": INDEX,
        "indexSha256": index_sha,
    }


def endpoint_status(value, kind, printed, retail_kind, precision):
    if kind == "unknown":
        return "unverified"
    if kind == "open" or retail_kind == "open":
        return "verified" if kind == retail_kind else "conflict"
    if kind == "exclusive":
        if precision == "whole_dollar" and printed < value <= printed + 1:
            return "unverified"
        value -= Decimal("0.01")  # AUD cent immediately below an exclusive upper endpoint.
    if value == printed:
        return "verified"
    if precision == "whole_dollar" and printed < value < printed + 1:
        return "unverified"
    return "conflict"


def effective_at(record, observed_at):
    """Test the bank's exact effective instants, including intra-day changes."""

    def instant(text):
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if not value.tzinfo:
            raise ValueError("CDR effective date-time requires a timezone")
        return value

    try:
        observed = instant(observed_at)
        return (not record.get("effectiveFrom") or instant(record["effectiveFrom"]) <= observed) and (
            not record.get("effectiveTo") or observed <= instant(record["effectiveTo"])
        )
    except (ValueError, TypeError, AttributeError):
        return False


def reviewed_audience(record):
    # These named accounts are explicitly audience-specific in the same brochures.
    # This verification describes the balance endpoints only, never membership eligibility.
    if record.get("isTailored") is not True:
        return record.get("isTailored") in (None, False)
    rules = record.get("eligibility")
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        return False
    audience = [
        (rule.get("eligibilityType"), rule.get("additionalValue"), rule.get("additionalInfo"))
        for rule in rules
    ]
    expected = {
        "TCU0028": [("OTHER", None, "Benevolent Organisations")],
        "TCU006": [
            ("MAX_AGE", "18", "When the student turns 19 the account will default to a S1 Everyday account"),
            ("MIN_AGE", "13", None),
        ],
        "TCU009": [
            ("MAX_AGE", "12", "When the child turns 13 the account will default to a S6 Student account")
        ],
    }
    permitted = expected.get(record.get("productId"), [])
    return bool(permitted) and len(permitted) == len(audience) and all(item in audience for item in permitted)


def comparable_tier(entry, method):
    """Unknown future tier/application qualifiers cannot inherit a reviewed scope."""
    if entry.get("depositRateType") != "VARIABLE" or set(entry) - {
        "depositRateType",
        "rate",
        "applicationFrequency",
        "calculationFrequency",
        "tiers",
    }:
        return None
    tiers = entry.get("tiers")
    if not isinstance(tiers, list) or len(tiers) != 1 or not isinstance(tiers[0], dict):
        return None
    tier = tiers[0]
    if (
        tier.get("unitOfMeasure") != "DOLLAR"
        or tier.get("rateApplicationMethod") != method
        or set(tier) - {"name", "unitOfMeasure", "minimumValue", "maximumValue", "rateApplicationMethod"}
    ):
        return None
    return tier


def unknown_ranges(raw, method):
    ranges = []
    for entry in raw if isinstance(raw, list) else [None]:
        if isinstance(entry, dict) and comparable_tier(entry, method) is not None:
            continue
        tiers = entry.get("tiers") if isinstance(entry, dict) else None
        for tier in tiers if isinstance(tiers, list) and tiers else [None]:
            if not isinstance(tier, dict) or tier.get("unitOfMeasure") != "DOLLAR":
                ranges.append((None, None))
                continue
            lo, hi = decimal_value(tier.get("minimumValue")), decimal_value(tier.get("maximumValue"))
            ranges.append((lo, hi if lo is not None and hi is not None and hi >= lo else None))
    return ranges


def source_bounds(entry, floors, unknown, prefix, raw_pos, source_url, digest, day, observed):
    tiers = entry.get("tiers") or []
    single = (
        isinstance(tiers, list)
        and len(tiers) == 1
        and isinstance(tiers[0], dict)
        and tiers[0].get("unitOfMeasure") == "DOLLAR"
    )
    tier = tiers[0] if single else {}
    floor, cap = decimal_value(tier.get("minimumValue")), decimal_value(tier.get("maximumValue"))
    min_kind = "inclusive" if floor is not None else "unknown"
    upper = cap if cap is not None and floor is not None and cap >= floor else None
    overlaps = any(
        (upper is None or lo is None or lo <= upper) and (floor is None or hi is None or floor <= hi)
        for lo, hi in unknown
    )
    if overlaps:
        max_kind = "unknown"
    elif single and "maximumValue" not in tier:
        max_kind = "open"
    elif cap is None or floor is None or cap < floor:
        max_kind = "unknown"
    elif any(value is not None and floor < value < cap for value in floors):
        max_kind = "unknown"
    elif cap > floor and cap in floors:
        max_kind = "exclusive"
    else:
        max_kind = "inclusive"
    cdr = {
        "minimum": amount_text(floor),
        "maximum": amount_text(cap),
        "minimumKind": min_kind,
        "maximumKind": max_kind,
        "sourceSha256": digest,
        "sourcePointer": f"{prefix}/depositRates/{raw_pos}/tiers/0" if single else None,
        **({"observedOn": day} if observed else {}),
    }
    if source_url:
        cdr["url"] = source_url
    return cdr, floor, cap


def attach_retail(proof, cdr, row, entry, entries, account, document, floor, cap):
    rate, quoted = decimal_value(row.get("rate")), decimal_value(entry.get("rate"))
    bands = [band for band in account[3] if rate is not None and decimal_value(band[2]) == rate * 100]
    duplicates = sum(1 for _, item in entries if decimal_value(item.get("rate")) == quoted)
    if rate is None or quoted not in (rate, rate * 100) or len(bands) != 1 or duplicates != 1:
        return
    low, high, percent = bands[0]
    precision = "whole_dollar" if account[1] == "business" else "cent"
    top = "open" if high is None else "inclusive"
    proof["retail"] = {
        **document,
        "minimum": low,
        "maximum": high,
        "minimumKind": "inclusive",
        "maximumKind": top,
        "precision": precision,
        "quotedPercent": percent,
    }
    proof["minimumStatus"] = endpoint_status(
        floor, cdr["minimumKind"], decimal_value(low), "inclusive", "cent"
    )
    proof["maximumStatus"] = endpoint_status(cap, cdr["maximumKind"], decimal_value(high), top, precision)
    statuses = (proof["minimumStatus"], proof["maximumStatus"])
    proof["status"] = (
        "conflict" if "conflict" in statuses else "unverified" if "unverified" in statuses else "verified"
    )


def annotate_rates(rows, base, record, source, source_url, day, capture):
    """Append evidence only to the matching producer-owned account and source tier."""
    account = ACCOUNTS.get(base.get("product_id"))
    if (
        not account
        or base.get("provider") != "Traditional Credit Union"
        or base.get("dataset") != "Savings"
        or base.get("category") != "TRANS_AND_SAVINGS_ACCOUNTS"
    ):
        return
    raw = record.get("depositRates")
    entries = (
        [(i, entry) for i, entry in enumerate(raw) if isinstance(entry, dict)]
        if isinstance(raw, list)
        else []
    )
    prefix = "/data" if isinstance(json.loads(source).get("data"), dict) else ""
    digest = sha256(source).hexdigest()
    document = verified_document(capture, day, account[1])
    floors = {
        decimal_value(tier.get("minimumValue"))
        for _, entry in entries
        if (tier := comparable_tier(entry, account[2])) is not None
    }
    receipt = capture.get("products", {}).get(base["product_id"], {}) if capture else {}
    observed = receipt.get("sha256") == digest
    current = observed and effective_at(record, receipt["observedAt"])
    comparable = [comparable_tier(entry, account[2]) for _, entry in entries]
    unknown = unknown_ranges(raw, account[2])
    product_verified = (
        current
        and document
        and base.get("product_name") == account[0]
        and reviewed_audience(record)
        and record.get("productId") == base["product_id"]
        and record.get("currency") in (None, "AUD")
        and source_url == CDR_BASE + base["product_id"]
    )
    for row in rows:
        from cdr_deposit_band_expand import source_rate_position
        position = source_rate_position(row)
        pos = position - 1 if position else -1
        if pos < 0 or pos >= len(entries) or row.get("rate_family") != "deposit":
            continue
        raw_pos, entry = entries[pos]
        cdr, floor, cap = source_bounds(
            entry, floors, unknown, prefix, raw_pos, source_url, digest, day, observed
        )
        proof = {
            "schemaVersion": 1,
            "status": "unverified",
            "minimumStatus": "unverified",
            "maximumStatus": "unverified",
            "cdr": cdr,
        }
        row["balance_scope_evidence"] = proof
        if (
            product_verified
            and comparable[pos] is not None
            and floor is not None
            and decimal_value(row.get("balance_min")) == floor
            and decimal_value(row.get("balance_max")) == cap
        ):
            attach_retail(proof, cdr, row, entry, entries, account, document, floor, cap)


def mark_missing_evidence(row):
    """A legacy retained export cannot prove independent terms for this edition."""
    account = ACCOUNTS.get(row.get("product_id"))
    if (
        "balance_scope_evidence" in row
        or not account
        or row.get("provider") != "Traditional Credit Union"
        or row.get("category") != "TRANS_AND_SAVINGS_ACCOUNTS"
    ):
        return
    row["balance_scope_evidence"] = {
        "schemaVersion": 1,
        "status": "unverified",
        "minimumStatus": "unverified",
        "maximumStatus": "unverified",
        "cdr": {
            "minimum": amount_text(decimal_value(row.get("balance_min"))),
            "maximum": amount_text(decimal_value(row.get("balance_max"))),
            "minimumKind": "unknown",
            "maximumKind": "unknown",
            "sourceSha256": None,
        },
    }
