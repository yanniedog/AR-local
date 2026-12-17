"""Mobile payload assets: search index + pre-aggregated history."""
from __future__ import annotations
import re
import sys
from datetime import date as _date  # aliased: a `for date in dates` loop below shadows the name
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import bank_behaviour
import rba_decisions
from app_payload_contracts import ALL_PRODUCTS_COHORT
from app_payload_wire_order import grouped_products
from app_payload_tier_identity import comparable, product_reference, project_history_rate, reused_occurrences, tier_signature

VALID_SECTIONS = ("Mortgage", "Savings", "TD")
_WS = re.compile(r"\s+")

def _norm(text: str) -> str:
    return _WS.sub(" ", str(text or "").strip().lower())

def _items(items: Any) -> List[str]:
    if not isinstance(items, list): return []
    out: List[str] = []
    for item in items:
        if not isinstance(item, dict): continue
        for key in ("label", "name", "value", "info"):
            raw = item.get(key)
            if raw not in (None, ""): out.append(str(raw))
    return out

def _fact_terms(items: Any) -> List[str]:
    """Index only vetted compact fact fields; never evidence paths/raw JSON/URLs."""
    if not isinstance(items, list):
        return []
    out: List[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        search_terms = item.get("searchTerms")
        if not isinstance(search_terms, list):
            search_terms = []
        for raw in search_terms:
            if isinstance(raw, str) and not raw.lower().startswith(("http://", "https://")):
                out.append(raw)
        value = item.get("value")
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and not str(value).lower().startswith(("http://", "https://")):
            out.append(str(value))
        condition = item.get("condition")
        if isinstance(condition, str) and not condition.lower().startswith(("http://", "https://")):
            out.append(condition)
    return out

def _standardized_terms(standardized: Any) -> List[str]:
    if not isinstance(standardized, dict):
        return []
    out: List[str] = []
    access = standardized.get("access")
    if isinstance(access, dict):
        for cat in access.get("categories") or ():
            if isinstance(cat, str) and cat.strip():
                out.append(cat.strip())
    for fact in standardized.get("facts") or ():
        if not isinstance(fact, dict):
            continue
        label = fact.get("label")
        if isinstance(label, str) and label.strip() and not label.lower().startswith(("http://", "https://")):
            out.append(label.strip())
        for enum_val in fact.get("enumValues") or ():
            if isinstance(enum_val, str) and enum_val.strip():
                out.append(enum_val.strip().replace("_", " "))
        for term in fact.get("searchTerms") or ():
            if isinstance(term, str) and term.strip() and not term.lower().startswith(("http://", "https://")):
                out.append(term.strip())
    return out


def build_search_index(core_rows, details_map, *, run_date: str, schema_version: int = 1):
    meta: Dict[str, Dict[str, str]] = {}
    for row in core_rows:
        key = str(row.get("product_key") or "")
        if not key or key in meta: continue
        meta[key] = {"provider": str(row.get("provider") or ""), "product_name": str(row.get("product_name") or "")}
    products = {}
    for key in sorted(set(meta) | set(details_map)):
        chunks = []
        m = meta.get(key, {})
        if m.get("provider"): chunks.append(m["provider"])
        if m.get("product_name"): chunks.append(m["product_name"])
        detail = details_map.get(key)
        if detail:
            if detail.get("description"): chunks.append(str(detail["description"]))
            for field in ("fees", "features", "eligibility", "constraints"):
                chunks.extend(_items(detail.get(field)))
            chunks.extend(_fact_terms(detail.get("facts")))
            chunks.extend(_standardized_terms(detail.get("standardized")))
        chunks.append(key)
        products[key] = _norm(" ".join(chunks))
    return {"schema_version": schema_version, "run_date": run_date,
            "products": grouped_products(products, details_map)}

def _runs_root(exports_dir: Path):
    """Locate the runs root above an export directory.

    A day's exports live either at ``runs/<date>/_exports`` or, once that day has
    been revised, at ``runs/<date>/_revisions/<stamp>/_exports``. Matching only the
    first shape returns None for a revised day, which silently skips the sibling
    scan below and collapses the history window to the single date held inside the
    current export — so walk the ancestors rather than assume a fixed depth.
    """
    resolved = exports_dir.resolve()
    if resolved.name != "_exports":
        return None
    for ancestor in resolved.parents:
        if ancestor.name == "runs":
            return ancestor
    return None

def _banks_for_date(root: Path, run_date: str):
    """Return a day's ``banks.json`` under either the plain or revised layout."""
    day = root / run_date
    direct = day / "_exports" / "dashboard-cache" / run_date / "banks.json"
    if direct.is_file():
        return direct
    revisions = day / "_revisions"
    if revisions.is_dir():
        # Newest stamp wins, so a revised day contributes its latest observation.
        for stamp in sorted((p for p in revisions.iterdir() if p.is_dir()), reverse=True):
            candidate = stamp / "_exports" / "dashboard-cache" / run_date / "banks.json"
            if candidate.is_file():
                return candidate
    return None

def _banks(exports_dir: Path, run_date: str):
    direct = exports_dir / "dashboard-cache" / run_date / "banks.json"
    if direct.is_file(): return direct
    root = _runs_root(exports_dir)
    return _banks_for_date(root, run_date) if root else None

def _history_dates(exports_dir: Path, run_date: str) -> List[str]:
    dates = set()
    direct = exports_dir / "dashboard-cache"
    if direct.is_dir():
        dates.update(
            child.name
            for child in direct.iterdir()
            if child.is_dir() and child.name <= run_date and (child / "banks.json").is_file()
        )
    root = _runs_root(exports_dir)
    if root:
        dates.update(
            child.name
            for child in root.iterdir()
            if child.is_dir()
            and child.name <= run_date
            and _banks_for_date(root, child.name) is not None
        )
    return sorted(dates)

# A matched product's best advertised rate must move at least this much (5 bps,
# rates are fractions) before it counts toward a provider rate-move event.
MOVE_THRESHOLD = 0.0005
# Newest events kept in the bank-history asset (providers move rarely; this is years).
MAX_EVENTS = 800
_SERIES_ROUND = 6


def _median(ordered: List[float]) -> float:
    count = len(ordered)
    mid = count // 2
    return ordered[mid] if count % 2 else (ordered[mid - 1] + ordered[mid]) / 2

def _history_point(rows, section, normalized_rate_value):
    keys = [product_reference(row) for row in rows]
    percent_style = {
        key for key, row in zip(keys, rows) if key and float(row.get("rate") or 0) > 1
    }
    values = [
        normalized
        for key, row in zip(keys, rows)
        if (normalized := normalized_rate_value(row.get("rate"), section, key in percent_style)) is not None
    ]
    if not values:
        return None
    ordered = sorted(values)
    return {
        "min": ordered[0],
        "max": ordered[-1],
        "mean": sum(ordered) / len(ordered),
        "median": _median(ordered),
        "count": len(ordered),
    }


def _winning_tier(group, section, repeated):
    """A product-level best can only move if the same unique offer won on both days."""
    best = min if section == "Mortgage" else max
    value, winner = best(group, key=lambda pair: pair[0])
    selected = project_history_rate(winner, section)
    if not comparable(selected, repeated) or sum(rate == value for rate, _ in group) != 1:
        return None
    signature = tier_signature(selected)
    for _, row in group:
        if row is not winner and tier_signature(project_history_rate(row, section)) == signature:
            return None
    return signature, value


def _section_day(rows, section, normalized_rate_value):
    """Keep all observed summaries, but compare only uniquely identifiable winners."""
    repeated = reused_occurrences(rows)
    products = {}
    keys = [product_reference(row) for row in rows]
    percent_style = set()
    for key, row in zip(keys, rows):
        if key:
            try:
                if float(row.get("rate") or 0) > 1:
                    percent_style.add(key)
            except (TypeError, ValueError):
                pass
    providers: Dict[str, Dict[str, Any]] = {}
    for key, row in zip(keys, rows):
        value = normalized_rate_value(row.get("rate"), section, key in percent_style)
        if value is None:
            continue
        provider = str(row.get("provider") or "Unknown")
        bucket = providers.setdefault(provider, {"values": [], "best_by_product": {}})
        bucket["values"].append(value)
        if key:
            products.setdefault((provider, key), []).append((value, row))
    for (provider, _), group in products.items():
        winner = _winning_tier(group, section, repeated)
        if winner is not None:
            signature, value = winner
            providers[provider]["best_by_product"][signature] = value
    return providers


def _provider_events(date, section, prev_best, providers):
    """Rate-move events vs the previous day: matched product best-rate deltas >= 5 bps."""
    events = []
    for provider in sorted(providers):
        prev = prev_best.get(provider)
        if not prev:
            continue
        cur = providers[provider]["best_by_product"]
        matched = [key for key in cur if key in prev]
        movers = [
            delta for key in matched if abs(delta := cur[key] - prev[key]) >= MOVE_THRESHOLD
        ]
        if not movers:
            continue
        ups = sum(1 for delta in movers if delta > 0)
        direction = "hike" if ups == len(movers) else "cut" if ups == 0 else "mixed"
        events.append({
            "date": date,
            "provider": provider,
            "section": section,
            "dir": direction,
            "moved": len(movers),
            "total": len(matched),
            "avg_bps": round(sum(movers) / len(movers) * 10000, 1),
        })
    return events


def build_history_assets(
    exports_dir,
    *,
    run_date,
    load_json,
    section_filter,
    normalized_rate_value,
    schema_version=1,
    rba_calendar=None,
    observations=None,
):
    """Single pass over the daily banks.json snapshots producing BOTH mobile history assets:

    1. ``history_banks`` — per-section daily aggregate ribbon points (existing asset).
    2. ``bank_history`` — per-provider daily median/best/count series per section, plus
       precomputed provider rate-move events (the historical-series "bank behavior" moat).
    """
    dates = _history_dates(exports_dir, run_date)
    if len(dates) < 2:
        # Provider rate-move events come from diffing consecutive days, so a
        # single-date window yields zero events by construction and the app shows
        # "no rate changes" for every section. That is indistinguishable from a
        # genuinely quiet day unless it is said out loud.
        print(
            "[app_payload] history window collapsed "
            f"run_date={run_date} dates={len(dates)} "
            f"exports={exports_dir} runs_root={_runs_root(exports_dir)} "
            "reason=no_prior_day_to_diff (bank rate-move events will be empty)",
            file=sys.stderr,
        )
    points_by_section = {section: [] for section in VALID_SECTIONS}
    # day_stats[i][section][provider] -> (median, best, count), positionally aligned to dates.
    day_stats: List[Dict[str, Dict[str, Tuple[float, float, int]]]] = []
    events: List[Dict[str, Any]] = []
    prev_best: Dict[str, Dict[str, Dict[str, float]]] = {section: {} for section in VALID_SECTIONS}

    def default_observations():
        for day in dates:
            path = _banks(exports_dir, day)
            yield day, [] if path is None else [
                row for row in (load_json(path).get("rates") or []) if isinstance(row, dict)]

    for index, (date, rates) in enumerate(default_observations() if observations is None else observations):
        if index >= len(dates) or date != dates[index]:
            raise ValueError("History observations differ from the declared dates")
        if index and (_date.fromisoformat(date) - _date.fromisoformat(dates[index - 1])).days != 1:
            prev_best = {section: {} for section in VALID_SECTIONS}
        stats_for_day: Dict[str, Dict[str, Tuple[float, float, int]]] = {}
        if rates:
            for section in VALID_SECTIONS:
                rows = [
                    row
                    for row in rates
                    if row.get("dataset") == section and section_filter(section, row)
                ]
                point = _history_point(rows, section, normalized_rate_value)
                if point:
                    points_by_section[section].append({"date": date, **point})
                providers = _section_day(rows, section, normalized_rate_value)
                if not providers:
                    prev_best[section] = {}
                    continue
                lower_is_best = section == "Mortgage"
                section_stats: Dict[str, Tuple[float, float, int]] = {}
                for provider, bucket in providers.items():
                    values = sorted(bucket["values"])
                    best = values[0] if lower_is_best else values[-1]
                    section_stats[provider] = (_median(values), best, len(values))
                stats_for_day[section] = section_stats
                events.extend(_provider_events(date, section, prev_best[section], providers))
                prev_best[section] = {
                    provider: bucket["best_by_product"] for provider, bucket in providers.items()
                }
        else:
            # An unresolved observation cannot establish a rate-move endpoint.
            prev_best = {section: {} for section in VALID_SECTIONS}
        day_stats.append(stats_for_day)

    if len(day_stats) != len(dates):
        raise ValueError("History observations are incomplete")

    sections = {
        section: {"points": points}
        for section, points in points_by_section.items()
        if points
    }
    history_banks = {
        "schema_version": schema_version,
        "run_date": run_date,
        "run_dates": dates,
        "cohort": dict(ALL_PRODUCTS_COHORT),
        "sections": sections,
    }

    banks: Dict[str, Dict[str, Dict[str, List[Any]]]] = {}
    for section in VALID_SECTIONS:
        providers_seen = sorted({p for day in day_stats for p in day.get(section, {})})
        for provider in providers_seen:
            series = banks.setdefault(provider, {}).setdefault(
                section, {"median": [], "best": [], "count": []}
            )
            for day in day_stats:
                stat = day.get(section, {}).get(provider)
                if stat is None:
                    series["median"].append(None)
                    series["best"].append(None)
                    series["count"].append(None)
                else:
                    median, best, count = stat
                    series["median"].append(round(median, _SERIES_ROUND))
                    series["best"].append(round(best, _SERIES_ROUND))
                    series["count"].append(count)
    # Pass-through "bank behaviour": join the move-events (full list, not the
    # truncated asset slice) to the recorded RBA calendar. Same single pass — no
    # extra ledger scan. The calendar is fetched once (not per section), and joins
    # are bounded to the ledger window: a decision predating the first retained run
    # can't have its true first response observed, so it is excluded (Codex). Pure
    # logic + honesty/confidence model live in bank_behaviour.
    rba_calendar = rba_calendar if rba_calendar is not None else rba_decisions.decisions()
    ledger_start = _date.fromisoformat(dates[0]) if dates else None
    behaviour = {
        section: bank_behaviour.pass_through_summary(
            events, rba_calendar, section=section, since=ledger_start
        )
        for section in VALID_SECTIONS
    }
    bank_history = {
        "schema_version": schema_version,
        "run_date": run_date,
        "run_dates": dates,
        "cohort": dict(ALL_PRODUCTS_COHORT),
        "banks": banks,
        "events": events[-MAX_EVENTS:],
        "behaviour": behaviour,
    }
    return history_banks, bank_history


def build_history_banks(exports_dir, *, run_date, load_json, section_filter, normalized_rate_value, schema_version=1):
    history_banks, _ = build_history_assets(
        exports_dir,
        run_date=run_date,
        load_json=load_json,
        section_filter=section_filter,
        normalized_rate_value=normalized_rate_value,
        schema_version=schema_version,
    )
    return history_banks
