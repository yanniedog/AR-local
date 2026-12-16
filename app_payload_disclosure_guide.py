"""Additive, dated provider evidence. Never edit source facts or rate scopes."""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

from app_payload_bonus_measurements import withdrawal_limits

SOURCES = json.loads(Path(__file__).with_name('disclosure_sources.json').read_bytes())
BRANDS = json.loads(Path(__file__).with_name("disclosure_provider_pins.json").read_bytes())


def current(day, sources=SOURCES):
    try:
        return (date.fromisoformat(sources["reviewed"]) <= date.fromisoformat(day)
                <= date.fromisoformat(sources["reviewBy"]))
    except (TypeError, ValueError):
        return False


def _identity(key, detail):
    standard = detail.get("standardized") or {}
    identity = standard.get("identity") or {}
    parts = key.split("|", 3)
    if (len(parts) != 4 or not all(parts) or standard.get("schemaVersion") != 2
            or standard.get("productKey") != key or identity.get("isTailored") is not False
            or parts[1:] != [identity.get(f) for f in ("productId", "productCategory", "name")]):
        return None
    return identity.get("dataset")


def _matches_brand(key, detail, brands):
    # A register name and CDR brand can differ. Permit only a reviewed
    # mapping, never fuzzy matching or a conflicting retained provider.
    bank = key.partition("|")[0]
    brand = detail["standardized"]["identity"].get("provider")
    display = detail.get("displayIdentity", {})
    return (isinstance(display, dict) and isinstance(brand, str) and brand in (bank, brands.get(bank))
            and display.get("provider", brand) == brand)


def _product_clues(description, *, original):
    # Never promote a marketing fragment (some providers cut off in the
    # middle of a clause) to a tier requirement. Preserve its original path.
    from app_payload_decision_facts import _text, disclosure_hints
    text = _text(description)
    limits = withdrawal_limits(text, original=original)
    if not limits and not re.search(r'\b(?:bonus|reward|interest|deposit\w*)\b', text):
        return None
    amounts, signals = disclosure_hints({text}, original=original)
    if amounts or signals:
        clues = {"source": "description", "signals": signals, "depositCents": amounts}
        if limits:
            clues["withdrawalLimits"] = limits
        return clues
    return None


def savings_occurrences(sections):
    # Include every published Savings row. A sibling sharing an index can be
    # a non-bonus rate and therefore absent from the decision inventory.
    return Counter((row.get("product_key"), row.get("rate_index"))
                   for row in sections.get("Savings", {}).get("rates", []))


def _tier_clues(key, detail, bonus, occurrences, *, original):
    """Keep every tier and source ordinal separate from the rate-level hints."""
    from app_payload_decision_facts import _text, disclosure_hints, scoped_measurements
    indices = {b["rateIndex"] for b in bonus}
    groups = {}
    for n, entry in enumerate((detail.get("rateConditions") or {}).get("entries", [])):
        rate, pointer = entry.get("rateIndex"), entry.get("tierSourcePointer")
        if (entry.get("rateFamily") != "deposit" or type(rate) is not int or rate < 1
                or rate not in indices or occurrences[key, rate] != 1
                or not isinstance(pointer, str) or not _text(entry.get("text"))
                or not re.fullmatch(r"(?:/data)?/depositRates/(?:0|[1-9][0-9]*)/tiers/(?:0|[1-9][0-9]*)", pointer)
                or entry.get("rateSourcePointer") != pointer.partition("/tiers/")[0]
                or not str(entry.get("sourcePointer")).startswith(pointer + "/")):
            continue
        groups.setdefault((rate, pointer), {})[n] = _text(entry["text"])
    for (rate, pointer), texts in groups.items():
        amounts, signals = disclosure_hints(set(texts.values()), original=original)
        observations = {} if original else scoped_measurements(texts.items())
        yield {"rateIndex": rate, "tierSourcePointer": pointer, "sources": list(texts),
               "depositCents": amounts, "signals": signals, **observations}


def guide(key, detail, inventory, day, occurrences, *, original_catalog=None):
    """Product-wide facts with independent links and dates. No tier inference."""
    section = _identity(key, detail)
    if section not in {"Mortgage", "TD", "Savings"}:
        return None
    original = original_catalog is not None
    sources = original_catalog["sources"] if original else SOURCES
    brands = original_catalog["brands"] if original else BRANDS
    result = {}
    bonus = inventory["bonus"] if section == "Savings" else []
    clues = _product_clues(detail.get("description"), original=original) if bonus else None
    if clues:
        result["context"] = clues
    if bonus and (tiers := list(_tier_clues(key, detail, bonus, occurrences, original=original))):
        result["tiers"] = tiers
    library = sources["libraries"].get(key.split("|", 1)[0], {})
    url = library.get("all") or library.get("Mortgage" if section == "Mortgage" else "deposit")
    gaps = [k for k in ("terms", "pricing", "fees") if inventory["coverage"][k] == "missing"]
    rule = sources["rules"].get(key) if bonus else None
    if current(day, sources) and (url or rule) and _matches_brand(key, detail, brands):
        if url and gaps:
            result["providerReference"] = url
        if (rule and date.fromisoformat(day) >= date.fromisoformat(rule.get("reviewed", sources["reviewed"]))
                and (detail.get("links") or {}).get("overview") == rule["overview"]):
            result["productRule"] = rule.copy()
            amounts = {n for b in bonus for n in b["depositCents"]}
            if clues:
                amounts.update(clues["depositCents"])
            if "deposit" in rule:
                amounts.add(rule["deposit"])
            limits = (clues or {}).get("withdrawalLimits", [])
            if (len(amounts) > 1 or any(b["state"] == "conflict" for b in bonus)
                    or len(limits) > 1 or ("withdrawals" in rule and any(n != rule["withdrawals"] for n in limits))):
                result["conflict"] = True
        if "providerReference" in result or "productRule" in result:
            result.update(reviewed=sources["reviewed"], reviewBy=sources["reviewBy"])
    return {"version": 1, **result} if result else None


def extension_drift(products, field, expected):
    """Require exact field presence and JSON types, including true versus 1."""
    return [k for k, p in products.items() if (field in p) != (k in expected)
            or json.dumps(p.get(field), sort_keys=True) != json.dumps(expected.get(k), sort_keys=True)]


def reconcile_guides(day, products, inventories, sections):
    occurrences = savings_occurrences(sections)
    expected, backlog = {}, []
    disagreements, unparsed = [], []
    residuals = Counter()
    parent_rates = 0
    references = review_rows = missing_rows = conflicts = tier_groups = 0
    for key, facts in inventories.items():
        value = guide(key, products[key], facts, day, occurrences) or {}
        if value:
            expected[key] = value
        references += bool(value.get("providerReference"))
        conflicts += bool(value.get("conflict"))
        tier_groups += len(value.get("tiers", []))
        gaps = [k for k, state in facts["coverage"].items() if state == "missing"]
        unresolved = [b["rateIndex"] for b in facts["bonus"] if b["state"] != "review"]
        for group in [*facts["bonus"], *value.get("tiers", [])]:
            layer = group.get("rateOnly", group)
            kinds = Counter(m["kind"] for m in layer.get("measurements", []))
            scope = {"product": key, "rateIndex": group["rateIndex"]}
            if "rateOnly" in group:
                scope["rateOnly"] = True
                parent_rates += 1
            if "tierSourcePointer" in group:
                scope["tierSourcePointer"] = group["tierSourcePointer"]
            if different := sorted(k for k, n in kinds.items() if n > 1):
                disagreements.append({**scope, "kinds": different})
            if unknown := layer.get("unparsedSources"):
                reasons = layer.get("unparsedReasons", ["review"] * len(unknown))
                residuals.update(reasons)
                unparsed.append({**scope, "sources": unknown, "reasons": reasons})
        missing = sum(b["state"] == "missing" for b in facts["bonus"])
        missing_rows += missing
        covered = bool(value.get("productRule") and not value.get("conflict"))
        review_rows += missing if covered else 0
        if gaps or unresolved or value.get("conflict"):
            backlog.append({"product": key, "missing": gaps, "unresolvedBonusRows": unresolved,
                            "providerReference": bool(value.get("providerReference")),
                            "productRule": covered, "conflict": bool(value.get("conflict"))})
    published = sum("decisionGuide" in p for p in products.values())
    # This is the current generation's projection. The publication audit
    # independently selects the older contract when a measured edition
    # has not yet been published.
    has_guides = published or any("decisionFacts" in p for p in products.values())
    drift = extension_drift(products, "decisionGuide", expected) if has_guides else []
    stats = {"providerReferences": references, "productRules": sum("productRule" in v for v in expected.values()),
             "missingBonusRowsWithProductRule": review_rows,
             "missingBonusRowsWithoutProductRule": missing_rows - review_rows,
             "publishedGuides": published, "guideConflicts": conflicts, "guideDrift": len(drift),
             "tierEvidenceGroups": tier_groups,
             "unresolvedParentRates": parent_rates, "unparsedSourceReasons": dict(sorted(residuals.items())),
             "measurementDisagreements": len(disagreements), "unparsedScopes": len(unparsed),
             "reviewCurrent": current(day)}
    gaps = Counter(row["product"].partition("|")[0] for row in backlog)
    return stats, {"guides": expected, "guideDrift": drift, "backlog": backlog,
                   "measurementDisagreements": disagreements, "unparsedScopes": unparsed,
                   "productsWithGapsByProvider": dict(gaps.most_common())}
