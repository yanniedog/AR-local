"""Report observed product membership and rate rows for each covered section."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from cdr_quality_accounting import SECTIONS


def _membership(source):
    by_section = {section: defaultdict(set) for section in SECTIONS}
    for product in source["products"].values():
        section, provider = product.get("dataset"), product.get("provider")
        if section in by_section and provider and product.get("product_id"):
            by_section[section][provider].add(product["product_id"])
    return by_section


def _source_summary(source, membership):
    rates = source["accounting"].get("sections", {})
    return {
        "source": source["key"],
        "generation_id": source["generation_id"],
        "observation_state": source["observation_state"],
        "sections": {
            section: {
                "observed_products": sum(map(len, membership[section].values())),
                "observed_providers": len(membership[section]),
                "source_rate_rows": rates.get(section, {}).get("source_rates"),
                "eligible_rate_rows": rates.get(section, {}).get("published_rates"),
            }
            for section in SECTIONS
        },
    }


def _section_gaps(previous, current, current_providers, *, dataset: str):
    from cdr_withdrawn_id_ledger import annotate_gaps

    gaps = []
    for provider, prior_ids in sorted(previous.items()):
        current_ids = current.get(provider, set())
        absent = sorted(prior_ids - current_ids)
        if not absent:
            continue
        classified = annotate_gaps([
            {"provider": provider, "product_id": product_id, "dataset": dataset}
            for product_id in absent
        ])
        gaps.append({
            "provider": provider,
            "previous_products": len(prior_ids),
            "current_products": len(current_ids),
            "prior_products_absent": len(absent),
            "absent_product_ids": absent,
            "expected_ledger_absent": classified["expectedCount"],
            "unexplained_absent": classified["unexplainedCount"],
            "ledger_classification": {
                "expected": [
                    {"productId": row["productId"], "disposition": row["disposition"]}
                    for row in classified["expected"]
                ],
                "unexplained": [
                    {"productId": row["productId"], "disposition": row["disposition"]}
                    for row in classified["unexplained"]
                ],
            },
            "section_absent": not current_ids,
            "provider_observed_other_sections": provider in current_providers,
        })
    return gaps


def _compare_sections(previous, current):
    return {
        section: _section_gaps(previous[section], current[section], {
            provider for other in SECTIONS if other != section for provider in current[other]
        }, dataset=section)
        for section in SECTIONS
    }


def unexplained_membership_gaps(section_coverage: dict) -> bool:
    """True when any adjacent-day membership gap is not an expected ledger withdrawal."""
    for comparison in section_coverage.get("comparisons") or []:
        for gaps in (comparison.get("membership_gaps") or {}).values():
            for gap in gaps or []:
                if int(gap.get("unexplained_absent", gap.get("prior_products_absent") or 0)) > 0:
                    return True
    return False


def _rate_comparisons(previous, current, previous_counts, current_counts):
    comparisons = {}
    for section in SECTIONS:
        comparison = {}
        for field in ("source_rate_rows", "eligible_rate_rows"):
            before, after = previous_counts[section][field], current_counts[section][field]
            comparable = type(before) is int and type(after) is int
            comparison[field + "_delta"] = after - before if comparable else None
        old_digest = previous.get("published_rate_digests", {}).get(section)
        new_digest = current.get("published_rate_digests", {}).get(section)
        comparison["eligible_rate_fingerprint_changed"] = old_digest != new_digest if old_digest and new_digest else None
        comparisons[section] = comparison
    return comparisons


def section_coverage_context(by_date, current):
    """Keep adjacent-day observations separate; absence alone cannot establish retirement."""
    if not current or current.get("binding", {}).get("contract_bound") is not True:
        return {"status": "UNKNOWN", "reason": "current_source_unverified", "current": None,
                "previous_day": None, "comparisons": [], "unverified_previous_sources": []}
    membership = _membership(current)
    current_summary = _source_summary(current, membership)
    prior_date = (date.fromisoformat(current["run_date"]) - timedelta(days=1)).isoformat()
    comparisons, unverified = [], []
    for prior in by_date.get(prior_date, ()):
        if prior.get("binding", {}).get("contract_bound") is not True:
            unverified.append(prior["key"])
            continue
        prior_membership = _membership(prior)
        comparison = _source_summary(prior, prior_membership)
        comparison["membership_gaps"] = _compare_sections(prior_membership, membership)
        comparison["rate_comparisons"] = _rate_comparisons(
            prior, current, comparison["sections"], current_summary["sections"],
        )
        comparisons.append(comparison)
    return {
        "status": "COMPARED" if comparisons else "UNKNOWN",
        "reason": None if comparisons else "previous_calendar_day_source_unverified",
        "current": current_summary,
        "previous_day": prior_date,
        "comparisons": comparisons,
        "unverified_previous_sources": unverified,
    }
