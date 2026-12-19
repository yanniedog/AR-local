"""Source-addressable coverage and savings signals. Never a qualification policy.

Keep original disclosure occurrences and conflicting values. Numeric hints are
review data only. In particular, neither 'deposit' nor 'external' proves that
repeated transfers qualify. No network, clock, previous editions or AI inputs.
"""
from __future__ import annotations

import html
import re
import unicodedata
from collections import Counter, defaultdict
from urllib.parse import urlsplit

from app_payload_bonus_measurements import measurements, waived

MEASUREMENT_VERSION = 1

# Match amounts only next to a deposit verb. A tier cap, balance, fee or
# interest percentage elsewhere in the clause must not become a deposit.
_MONEY = r"(?:aud\s*)?\$\s*(\d{1,3}(?:,\d{3})+|\d{1,9})(?:\.(\d{1,2}))?(?![\w%]|[.,]\d|\s*(?:k|m|million)\b)"
_ORIGINAL_DEPOSIT = [
    # "miniumum" is published verbatim in MOMENTUM SAVER. Match the
    # observed phrase only, without fuzzy matching unrelated money values.
    re.compile(r"\bdeposit(?:s|ed|ing)?\s+(?:(?:of|at least|totalling|a (?:minimum|miniumum) of|minimum)\s+){0,3}" + _MONEY),
    re.compile(_MONEY + r"\s+(?:or more\s+)?(?:(?:is|has to be|must be)\s+)?deposit(?:s|ed)?\b"),
]
_DEPOSIT = [
    # A credit target is neither a single transfer nor a balance threshold.
    re.compile(r"^minimum " + _MONEY + r" in deposits \(credits\) to the account during the calendar month\.?$"),
    *_ORIGINAL_DEPOSIT,
]
_SIGNALS = {
    "external": r"\b(?:external|another bank|other financial institution|non[- ]\w+.{0,32}\b(?:account|bank))\b",
    "growth": r"\b(?:grow(?:th|s|ing)?|increas(?:e|es|ed|ing)|higher than|net deposits?)\b",
    "withdrawals": r"\b(?:withdraw\w*|debit balances?|no debits?|no transfers? out)\b",
    "salary": r"\b(?:salary|wages?|payroll|pension)\b",
    "newFunds": r"\b(?:new (?:funds|money)|fresh funds|new to (?:the )?bank)\b",
    "linked": r"\b(?:linked|everyday|transaction account|spendme|go account)\b",
    "purchases": r"\b(?:purchases?|transactions?(?! accounts?\b)|card payments?|direct debits?|bpay)\b",
    "restricted": r"\b(?:exclud\w*|except|not eligible|do(?:es)? not count|must remain|lock(?:ed)?|notice)\b",
}
_ORIGINAL_SIGNALS = {**_SIGNALS, "purchases": r"\b(?:purchases?|transactions?|card payments?|direct debits?|bpay)\b"}
# Financial actions require a scoped fee name. CDR categories such as
# TRANSACTION, PERIODIC and UPFRONT include many unrelated services.
_ACCOUNT_FEES = {
    "open": r"\b(?:account (?:opening|establishment|setup|set up)|opening (?:an? )?account|opening fee)\b",
    "move": r"\b(?:transfers?|rtgs|osko|payid|npp payment|direct entry payments?)\b",
    "switch": r"\bswitch(?:ing)?(?:fee)?\b",
    "close": r"\b(?:account (?:closing|closure|termination|exit)|clos(?:e|ing) (?:an? )?account|closure fee)\b",
    "keep": r"\b(?:account (?:keeping|maintenance|management|service)|(?:annual|monthly) (?:account|service|package) fees?)\b",
}
_LOAN_FEES = {
    "open": r"\b(?:establishment|origination|application fee)\b",
    "switch": r"\b(?:refinanc\w*|portability|loan conversion)\b",
    "close": r"\b(?:discharge|break costs?|early termination|exit fee)\b",
}
_UNRELATED_SERVICE = re.compile(
    r"\b(?:fx|foreign|overseas|international|currency|swift|tele(?:graphic|gpraphic)?|tt|cheques?|cards?|visa|"
    r"atm|eftpos|sweep|overdraft|overdrawn|trace|dishonou?r\w*|disput\w*|rejected|failed|reversal|"
    r"recall|cancellation|investigation|registrations?|statements?|insurance|replacement|"
    r"further advance|split loan|application form|subsidiary account)\b")


def _text(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", html.unescape(value)).casefold().split())


def _web(value):
    if not isinstance(value, str) or any(ch.isspace() for ch in value):
        return False
    try:
        url = urlsplit(value)
        return bool(url.scheme == "https" and url.hostname and not url.username and not url.password)
    except ValueError:
        return False


def _fee_groups(fee, sections):
    # Normalize separators only for matching. Keep the original names,
    # qualifiers, category, fee methods and pointers in the underlying data.
    name = re.sub(r"[\W_]+", " ", _text(fee.get("name"))).strip()
    if not name or _UNRELATED_SERVICE.search(name):
        return []
    loan = sections == {"Mortgage"}
    if not loan and re.search(r"\b(?:loans?|mortgage|mtg|redraw|refinanc\w*)\b", name):
        return []
    groups = [k for k, pattern in _ACCOUNT_FEES.items() if re.search(pattern, name)]
    if loan:
        groups.extend(k for k, pattern in _LOAN_FEES.items() if k not in groups and re.search(pattern, name))
    if sections == {"TD"} and re.search(r"\b(?:break(?:ing)?|early (?:termination|withdrawal|redemption))\b", name):
        if "close" not in groups:
            groups.append("close")
    return groups


def _fee_index(detail, sections):
    groups = defaultdict(list)
    for index, fee in enumerate(detail.get("fees") or []):
        matched = _fee_groups(fee, sections)
        for group in matched or ["other"]:
            groups[group].append(index)
        if (fee.get("amountStatus") != "fixed" or fee.get("discounts") or fee.get("info")
                or fee.get("currency") != "AUD" or len(matched) != 1):
            groups["review"].append(index)
    return dict(groups)


def _coverage(detail):
    """'observed' means that data exists, never that all obligations are known."""
    standard = detail.get("standardized") or {}
    documents = standard.get("documents") or []
    links = detail.get("links") or {}
    coverage = {}
    for field in ("eligibility", "constraints", "fees", "features"):
        entries = detail.get(field) or []
        coverage[field] = "observed" if any(e for e in entries if isinstance(e, dict)) else "missing"
    for field, relation in (("terms", "terms"), ("pricing", "fees")):
        if _web(links.get(relation)):
            coverage[field] = "linked"
        elif _web((standard.get("links") or {}).get(relation)) or any(
                d.get("relation") == relation and _web(d.get("url")) for d in documents):
            coverage[field] = "document"
        else:
            coverage[field] = "missing"
    conditions = (detail.get("rateConditions") or {}).get("entries") or []
    coverage["conditions"] = "observed" if conditions else "missing"
    return coverage


def _deposit_amounts(text, *, original=False):
    patterns = _ORIGINAL_DEPOSIT if original else _DEPOSIT
    return {int(m[1].replace(",", "")) * 100 + int((m[2] or "").ljust(2, "0"))
            for pattern in patterns for m in pattern.finditer(text) if original or not waived(m)}


def disclosure_hints(texts, *, original=False):
    amounts = sorted({n for text in texts for n in _deposit_amounts(text, original=original)})
    patterns = _ORIGINAL_SIGNALS if original else _SIGNALS
    signals = [key for key, pattern in patterns.items() if any(re.search(pattern, t) for t in texts)]
    return amounts, signals


def _residual_reason(text):
    # These references are still unmeasured. A short term or label by
    # itself is not a missing condition. New wording must stay visible.
    if re.fullmatch(r"p[1-9]\d{0,2}[dmy]", text):
        return "periodCode"
    if text in {"bonus variable rate", "bonus", "bonus interest", "everyday bonus rate",
                "bonus tiers", "bonus rate", "dnister benefit contribution"}:
        return "label"
    if text in {"0.00", "in addition to interest paid by us.",
                "bonus interest - conditions must be met for bonus interest to be paid."}:
        return "unspecified"
    if text == "eligible deposit and visa transactions are described on our web site.":
        return "website"
    if re.fullmatch(r"longer than [1-9]\d{0,2} days", text):
        return "durationWithoutSubject"
    return "review"


def scoped_measurements(sources):
    """An amount or measurement on one source cannot fill a sibling source."""
    clues = measurements(sources)
    known = {ref for clue in clues for ref in clue["sources"]}
    remaining = [(ref, _residual_reason(text)) for ref, text in sources if text and ref not in known
                 and not _deposit_amounts(text)]
    result = {"measurements": clues}
    if remaining:
        result["unparsedSources"] = [ref for ref, _ in remaining]
        result["unparsedReasons"] = [reason for _, reason in remaining]
    return result


def _bonus(row, detail, duplicate, *, original=False):
    # Even an apparently identical tier must not borrow a sibling's clause.
    index = row.get("rate_index")
    source_index = row.get("source_rate_index", index)
    scoped = type(index) is int and index > 0 and type(source_index) is int and source_index > 0 and not duplicate
    entries = (detail.get("rateConditions") or {}).get("entries") or []
    related = [(n, e) for n, e in enumerate(entries)
               if scoped and e.get("rateFamily") == "deposit" and (original or type(e.get("rateIndex")) is int)
               and e.get("rateIndex") == source_index]
    unresolved = not scoped or any(e.get("tierSourcePointer") for _, e in related)
    sources = [("term", _text(row.get("term")))]
    sources.extend((n, _text(e.get("text"))) for n, e in related if not e.get("tierSourcePointer"))
    texts = {s for _, s in sources if s}
    amounts, signals = disclosure_hints(texts, original=original)
    observations = {}
    if not original:
        observations = scoped_measurements(sources) if not unresolved else {"measurements": []}
    # A tier makes effective eligibility uncertain. Preserve the parent
    # rate separately for comparison. No inference across duplicate indices.
    if not original and scoped and unresolved and texts:
        observations["rateOnly"] = scoped_measurements(sources)
    amounts = sorted(set(amounts) | {m["value"] for m in observations.get("measurements", [])
                                    if m["kind"] == "spendMeCents"})
    state = ("unscoped" if unresolved else "conflict" if len(amounts) > 1 else
             "missing" if not texts else "review")
    return {"rateIndex": index if type(index) is int else None, "state": state,
            "sources": [ref for ref, s in sources if s], "depositCents": amounts,
            "signals": signals, **observations}


def decision_inventory(products, sections, *, original=False):
    """One result per detail, one bonus assessment per published bonus row."""
    savings = defaultdict(list)
    families = defaultdict(set)
    for section, book in sections.items():
        for row in book.get("rates", []):
            key = row.get("product_key")
            families[key].add(section)
            if section == "Savings":
                savings[key].append(row)
    for key, detail in products.items():
        rows = savings.get(key, [])
        occurrences = Counter(r.get("rate_index") for r in rows)
        bonus = [_bonus(row, detail, occurrences[row.get("rate_index")] != 1, original=original) for row in rows
                 if _text(row.get("rate_type")) == "bonus" or _text(row.get("ribbon_deposit_kind")) == "bonus"]
        coverage = _coverage(detail)
        if coverage["conditions"] == "missing" and any(b["sources"] for b in bonus):
            coverage["conditions"] = "row"
        facts = {"version": 1, "coverage": coverage, "feeRefs": _fee_index(detail, families[key]), "bonus": bonus}
        if not original:
            facts["measurementVersion"] = MEASUREMENT_VERSION
        yield key, facts


def attach_decision_facts(products, sections, day=None):
    from app_payload_disclosure_guide import guide, savings_occurrences

    occurrences = savings_occurrences(sections)
    for key, inventory in decision_inventory(products, sections):
        products[key]["decisionFacts"] = inventory
        products[key].pop("decisionGuide", None)
        if evidence := guide(key, products[key], inventory, day, occurrences):
            inventory["guideVersion"] = 1
            products[key]["decisionGuide"] = evidence


def disclosure_counts(inventories):
    gaps, statuses = Counter(), Counter()
    measurements_by_kind = Counter()
    measured = unparsed = 0
    total = mentions = 0
    for facts in inventories:
        total += 1
        gaps.update(k for k, state in facts["coverage"].items() if state == "missing")
        for bonus in facts["bonus"]:
            statuses[bonus["state"]] += 1
            mentions += bool(bonus["depositCents"])
            kinds = {m["kind"] for m in bonus.get("measurements", [])}
            measurements_by_kind.update(sorted(kinds))
            measured += bool(kinds)
            unparsed += bonus["state"] == "review" and bool(bonus.get("unparsedSources"))
    return {"products": total, "missingFields": gaps, "bonusRows": sum(statuses.values()),
            "bonusStatus": statuses, "depositMentions": mentions, "measuredBonusRows": measured,
            "unparsedReviewRows": unparsed, "rowsByMeasurement": measurements_by_kind}
