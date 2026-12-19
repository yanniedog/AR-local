"""Check old term facets against their original inputs before correcting a projection."""
import math
import re

from cdr_deposit_disclosures import WITHDRAWAL_PENALTY_DISPOSITION, is_withdrawal_penalty_disclosure


def _old_months(value):
    # The pre-1193 ribbon used whole durations, nearest-even days / 30,
    # then a text or numeric fallback. Only use it to recognize stored rows.
    text = str(value or "").strip().upper()
    iso = re.fullmatch(r"P(\d{1,8})([DMYW])", text)
    if iso:
        n = int(iso[1])
        return {"D": round(n / 30), "M": n, "Y": n * 12, "W": round(n * 7 / 30)}[iso[2]]
    for pattern, scale in ((r"(?<!\d)(\d+)\s*(?:MONTH|MTH|MO)", 1),
                           (r"(?<!\d)(\d+)\s*DAY", 0), (r"(?<!\d)(\d+)\s*YEAR", 12)):
        match = re.search(pattern, text)
        if match:
            if len(match[1]) > 8:
                raise ValueError("Unresolved retained deposit term")
            n = int(match[1])
            return n * scale if scale else round(n / 30)
    try:
        n = float(text)
    except ValueError:
        return None
    return n if math.isfinite(n) and 0 < n <= 1200 else None


def legacy_months_match(row, item):
    """Require the exact old derived value. Never supply the fallback to a reader."""
    old = (_old_months(item.get("additionalValue")) or _old_months(row.get("term"))
           or _old_months(item.get("name")) or _old_months(row.get("product_name")))
    if old is None or old < 1:
        old = 12
    return 1 <= old <= 1200 and str(row.get("term_months")) == f"{old:g}"


def penalty_source(row, target, detail, index):
    """Only the reviewed notice can explain a stored zero disappearing."""
    if target.get("public_rate_disposition") != WITHDRAWAL_PENALTY_DISPOSITION:
        return False
    if (not is_withdrawal_penalty_disclosure(detail, detail["depositRates"][index])
            or target.get("rate") != "" or row.get("rate") != "0"
            or row.get("public_rate_disposition") != "absolute"
            or row.get("interest_payment") != "at_maturity"):
        raise ValueError("Unresolved retained deposit penalty")
    return True


def payment_change(row, projected, day, sha, row_hash):
    action = "reconcile_deposit_payment"
    terms = {}
    if projected.get("term_months") != row.get("term_months"):
        action = "reconcile_deposit_term"
        terms = {"from_term_months": row.get("term_months"), "to_term_months": projected["term_months"]}
    if projected.get("public_rate_disposition") == WITHDRAWAL_PENALTY_DISPOSITION:
        action = "exclude_withdrawal_penalty"
    return {"action": action, "date": day, "product_key": row["product_key"],
            "source_sha256": sha, "row_sha256": row_hash,
            "source_pointer": f"/data/depositRates/{int(row['rate_index']) - 1}",
            "from_payment": row["interest_payment"], "to_payment": projected["interest_payment"], **terms}
