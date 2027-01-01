"""Build and package mobile-app payload artifacts from CDR exports."""
from __future__ import annotations

import gzip
import json
import math
import os
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, ContextManager, Dict, Iterable, List, Mapping, Optional, Tuple

import app_payload_mobile
import app_payload_bank_rates
import app_payload_bank_spread
import payload_crypto
import rba_decisions
import rba_official
from cdr_ribbon_normalize import aggregate_ribbon, normalized_rate_value as _normalized_rate_value
from cdr_clean_export import app_coverage_aliases, coverage_summary
from cdr_export_contract import contract_validation_cache

from app_payload_contracts import validate_coverage

from app_payload_brands import (
    build_brands,
    load_provider_logos,
    load_brand_shortcodes,
    load_rba_holds,
    load_rba_series,
)
from app_payload_tier_identity import project_core_rate
from app_payload_common import (
    APP_MIN_VERSION,
    BASE_DIR,
    DEFAULT_REPO,
    DEFAULT_TAG,
    SCHEMA_VERSION,
    VALID_SECTIONS,
    _RUN_DATE_RE,
    _app_payload,
    _is_blank,
    dated_tag,
    is_rolling_tag,
    section_filter,
    utc_now_iso,
    _load_json,
)
from app_payload_details import build_details
from app_payload_decision_facts import MEASUREMENT_VERSION, attach_decision_facts
from app_payload_detail_standardize import apply_detail_standardization
from app_payload_publish import publish_payload
from app_payload_packaging import asset as _asset, finish_manifest

def _find_banks_json(exports_dir: Path, run_date: str) -> Path:
    # Require the banks.json that matches latest.json's run_date. Never substitute a
    # different date's file — that would publish older rates under a newer run_date.
    candidate = exports_dir / "dashboard-cache" / run_date / "banks.json"
    if not candidate.exists():
        raise FileNotFoundError(
            f"banks.json for run_date {run_date} not found at {candidate}; "
            "refusing to package a different run's data"
        )
    return candidate


def _ingest_schedule() -> Dict[str, Any]:
    try:
        import ar_local_ingest_schedule as sched  # local module

        now = datetime.now(timezone.utc)
        return {
            "label": sched.DAILY_INGEST_SCHEDULE_LABEL,
            "next_due_utc": sched.next_daily_due_utc(now).isoformat().replace("+00:00", "Z"),
        }
    except Exception:  # pragma: no cover - schedule is informational only
        return {"label": "Daily"}


def _gzip_bytes(obj: Any) -> bytes:
    from app_payload_core_budget import gzip_core

    # mtime=0 keeps output stable across runs for the same input.
    return gzip_core(obj)


def _core_with_logo_budget(core, available_bytes):
    """Back-compat wrapper: prefer ``fit_core_to_budget`` for the trim report."""
    from app_payload_core_budget import fit_core_to_budget

    fitted, wire, _report = fit_core_to_budget(core, available_bytes)
    return fitted, wire


# --------------------------------------------------------------------------- #
# Ongoing/base-rate join (rate-honesty: what a bonus/intro headline reverts to)
# --------------------------------------------------------------------------- #
# A savings/TD product publishes its conditional headline (bonus / introductory)
# and its unconditional ongoing tier as SEPARATE rows of the same product_key.
# The app shows "Bonus 5.00%" but a typical customer earns the ongoing tier once
# the conditions lapse, so we attach that published base tier's rate as
# ``ongoing_rate``. We copy the bank's own base-tier figure verbatim — never
# arithmetic on the bonus — so the disclosure can't itself become misleading.
def _ongoing_num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _row_conditional_kind(row: Dict[str, Any], section: str) -> str:
    if section == "Savings":
        kind = str(row.get("ribbon_deposit_kind") or "").lower().strip()
    elif section == "TD":
        kind = str(row.get("ribbon_rate_structure") or "").lower().strip()
    else:
        return ""
    if kind == "bonus":
        return "bonus"
    if kind in ("introductory", "intro"):
        return "intro"
    return ""


def _row_is_base(row: Dict[str, Any], section: str) -> bool:
    field = "ribbon_deposit_kind" if section == "Savings" else "ribbon_rate_structure"
    return str(row.get(field) or "").lower().strip() == "base"


def _select_base_sibling(
    target: Dict[str, Any], candidates: List[Dict[str, Any]], section: str
) -> Optional[Dict[str, Any]]:
    pool = candidates
    if section == "TD":
        term = _ongoing_num(target.get("term_months"))
        if term is not None:
            pool = [c for c in pool if _ongoing_num(c.get("term_months")) == term]
            # Never disclose a different term's base rate as this offer's ongoing
            # rate (a 6-month base is not the reversion rate of a 12-month TD).
            if not pool:
                return None
    if len(pool) == 1:
        return pool[0]
    bmin = _ongoing_num(target.get("balance_min"))
    if bmin is not None:
        exact = [c for c in pool if _ongoing_num(c.get("balance_min")) == bmin]
        if exact:
            return exact[0]
        bmax = _ongoing_num(target.get("balance_max"))
        hi = bmax if bmax is not None else math.inf
        overlapping = []
        for c in pool:
            c_min = _ongoing_num(c.get("balance_min")) or 0.0
            c_max_raw = _ongoing_num(c.get("balance_max"))
            c_max = c_max_raw if c_max_raw is not None else math.inf
            # Parse balance_max once so an unparseable string can't raise TypeError.
            if c_min <= hi and bmin <= c_max:
                overlapping.append(c)
        if overlapping:
            return overlapping[0]
    return pool[0]


def attach_ongoing_rates(
    section_rows: List[Dict[str, Any]],
    compact_rows: List[Dict[str, Any]],
    section: str,
) -> None:
    """Set ``ongoing_rate`` on each bonus/intro row (in-place on ``compact_rows``)."""
    if section not in ("Savings", "TD"):
        return
    bases: Dict[str, List[Dict[str, Any]]] = {}
    for row in section_rows:
        if _row_is_base(row, section):
            bases.setdefault(str(row.get("product_key") or ""), []).append(row)
    if not bases:
        return
    for raw, comp in zip(section_rows, compact_rows):
        if not _row_conditional_kind(raw, section):
            continue
        candidates = bases.get(str(raw.get("product_key") or ""))
        if not candidates:
            continue
        base = _select_base_sibling(raw, candidates, section)
        ongoing = base.get("rate") if base else None
        if ongoing not in (None, ""):
            comp["ongoing_rate"] = ongoing


@dataclass(frozen=True)
class _EncodedDetails:
    """Only for packages without downstream product-level readers."""
    wire: bytes
    browse: bool


def build_payload(
    exports_dir: Path,
    out_dir: Path,
    *,
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_TAG,
    dashboard_dir: Path = BASE_DIR / "dashboard",
    logo_state_dir: Optional[Path] = None,
    contract_coverage: Optional[Mapping[str, Any]] = None,
    source_observation: Optional[Mapping[str, Any]] = None,
    terms_root: Optional[Path] = None,
    executable_root: Optional[Path] = None,
    executable_v2_root: Optional[Path] = None,
    executable_v3_root: Optional[Path] = None,
    executable_v4_root: Optional[Path] = None,
    public_rates_root: Optional[Path] = None,
    public_rates_receipt: Optional[Path] = None,
    offer_source=None,
) -> Dict[str, Any]:
    """Build manifest + core + details into ``out_dir``; return the manifest dict."""
    if executable_v4_root is not None:
        from cdr_terms.executable_v4_contract import require_publication_ready
        require_publication_ready()
    # The rolling build produces search and aggregate history for both aliases.
    # Every core, including a standalone dated core, embeds exact-tier history.
    data = _compute_payload(
        exports_dir,
        dashboard_dir=dashboard_dir,
        logo_state_dir=logo_state_dir,
        include_history=is_rolling_tag(tag),
        contract_coverage=contract_coverage,
        public_rates_enabled=public_rates_root is not None,
        encode_details=all(root is None for root in (
            terms_root, executable_root, executable_v2_root, executable_v3_root, executable_v4_root)),
        **({"offer_source": offer_source} if offer_source is not None else {}),
    )
    if source_observation:
        data['source_observation'] = dict(source_observation)
    _attach_terms(data, terms_root)
    data['executable_root'] = executable_root
    data['executable_v2_root'] = executable_v2_root
    data['executable_v3_root'] = executable_v3_root
    data['executable_v4_root'] = executable_v4_root
    data['public_rates_root'] = public_rates_root
    data['public_rates_receipt'] = public_rates_receipt
    return _package_payload(data, out_dir, repo=repo, tag=tag)


def _attach_terms(data, terms_root):
    if terms_root is not None:
        from app_payload_terms import load_published_terms
        data['terms'] = load_published_terms(
            terms_root, source_observation=data.get('source_observation'),
            run_date=data['run_date'], product_keys=data['details']['products'])


def _apply_contract_provider_counts(
    coverage: Dict[str, Any], contract_coverage: Mapping[str, Any]
) -> None:
    """Make the ingest's audited provider accounting the one the app is told.

    ``coverage_summary`` re-derives provider health from the exported rows:
    ``providers_failed`` is "has a failure record and produced no rows".
    ``cdr_finalization`` derives it from the per-provider attempt state machine in
    ``ingest-status.json``. Those are different questions, and they disagree — the
    live 2026-08-17 payload advertised 2 failed providers for a run whose contract
    had to report 0 for publication to be allowed at all. The contract is the
    audited, ledger-bound side and the side that gates publication, so it wins;
    row-derived totals (products, rates, failure records, brands) stay as they are,
    because those genuinely describe the export.
    """
    counts = coverage.get("counts")
    if not isinstance(counts, dict):
        return
    try:
        attempted = int(contract_coverage["providers_attempted"])
        partial = int(contract_coverage["providers_partial"])
        failed = int(contract_coverage["providers_failed"])
        registered = int(contract_coverage["providers_registered"])
    except (KeyError, TypeError, ValueError):
        return
    counts["providers_registered"] = registered
    counts["providers_attempted"] = attempted
    counts["providers_partial"] = partial
    counts["providers_failed"] = failed
    # "Succeeded" in the app's sense has always meant "yielded usable data", which
    # includes a partially-observed provider — so it is attempted minus failed,
    # not the contract's stricter providers_complete.
    counts["providers_succeeded"] = max(0, attempted - failed)
    counts["provider_counts_source"] = "export_contract_v2"
    # app_coverage_aliases only setdefaults these, and clean_export may already
    # have written the row-derived values at export time.
    coverage["providers_attempted"] = counts["providers_attempted"]
    coverage["providers_succeeded"] = counts["providers_succeeded"]


def _stable_payload_coverage(
    banks: Dict[str, Any],
    latest: Dict[str, Any],
    run_date: str,
    contract_coverage: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    existing = banks.get("coverage")
    if isinstance(existing, dict):
        coverage = deepcopy(existing)
    else:
        coverage = coverage_summary(banks, run_date)
        coverage["failure_provenance_complete"] = False
        counts_hint = latest.get("banks_counts") or {}
        try:
            coverage["counts"]["failure_records"] = int(counts_hint.get("failures") or 0)
        except (TypeError, ValueError):
            pass
    if contract_coverage:
        _apply_contract_provider_counts(coverage, contract_coverage)
        for key in ("nonblocking_authentication", "publication_policy", "observation_state",
                    "provider_population_unverified", "provider_observations"):
            if key in contract_coverage:
                if key == "provider_population_unverified":
                    from app_payload_retained_policy import public_population_findings
                    coverage[key] = public_population_findings(contract_coverage[key])
                else:
                    coverage[key] = deepcopy(contract_coverage[key])
        if "provider_participation_ceased" in contract_coverage:
            from app_payload_participation import public_participation_cessations
            coverage["provider_participation_ceased"] = public_participation_cessations(
                contract_coverage["provider_participation_ceased"])
    # Keep rebuild wall-clock metadata out of the content-hashed core. Coverage
    # is dated by its stable source observation (`observed_on`).
    coverage.pop("source_generated_at", None)
    coverage = app_coverage_aliases(coverage)
    validate_coverage(coverage)
    return coverage


@contract_validation_cache()
def _compute_payload(
    exports_dir: Path,
    *,
    dashboard_dir: Path = BASE_DIR / "dashboard",
    include_history: bool = True,
    logo_state_dir: Optional[Path] = None,
    contract_coverage: Optional[Mapping[str, Any]] = None,
    public_rates_enabled: bool = False,
    archive_snapshot: bool = False,
    encode_details: bool = False,
    offer_source=None,
) -> Dict[str, Any]:
    """Parse the run's exports into the (tag-independent) payload data.

    Parsing the multi-MB current banks.json is always needed (core/details). The
    Exact-tier history belongs to every core. The separate search index and
    aggregate history assets are computed only when ``include_history`` is set.
    """
    latest = _load_json(exports_dir / "dashboard-cache" / "latest.json")
    run_date = str(latest.get("run_date") or "")
    if not run_date:
        raise ValueError("latest.json has no run_date")
    from app_payload_bank_rate_source import require_selected_current_export
    selected_contract = None if archive_snapshot else require_selected_current_export(exports_dir, run_date)
    if offer_source is not None:
        from app_payload_offer_journal import require_offer_source
        offer_source = require_offer_source(offer_source)
        if archive_snapshot or selected_contract is None:
            raise ValueError("selected offer source cannot be used for archival or legacy payload")
        offer_source.recheck(exports_dir, selected_contract, run_date)
    from app_payload_banks_stream import read_banks
    banks_path = _find_banks_json(exports_dir, run_date)
    expected = None
    if selected_contract is not None:
        name = banks_path.relative_to(exports_dir).as_posix()
        records = [item for item in selected_contract["artifacts"] if item["path"] == name]
        if len(records) != 1:
            raise ValueError("Current banks source is absent from selected contract")
        expected = records[0]
    banks, _, _ = read_banks(banks_path, expected=expected)
    rates: List[Dict[str, Any]] = banks.get("rates") or []
    products: List[Dict[str, Any]] = banks.get("products") or []
    from app_payload_history_projection import payable_rows
    rates = payable_rows(products, rates)
    from cdr_public_rates_legacy import annotate_legacy_rates
    if public_rates_enabled:
        annotate_legacy_rates(products, rates)
    coverage = _stable_payload_coverage(
        banks, latest, run_date, contract_coverage=contract_coverage
    )
    from cdr_quality_accounting import payload_accounting

    coverage["payload_accounting"] = payload_accounting(products, rates, public_rates_enabled=public_rates_enabled)
    # Preserve legacy counts while explicitly separating observed products from
    # attempt-state success; the two populations are not interchangeable.
    coverage["counts"]["providers_with_products"] = coverage["payload_accounting"]["providers_with_products"]
    coverage["counts"]["providers_with_published_rates"] = coverage["payload_accounting"]["providers_with_published_rates"]
    if contract_coverage and "providers_complete" in contract_coverage:
        coverage["counts"]["providers_complete"] = contract_coverage["providers_complete"]

    sections: Dict[str, Any] = {}
    providers_seen = {str(row["provider"]) for row in products if row.get("provider")}
    providers_seen.update(
        str(row["brand_name"]) for row in coverage.get("provider_observations", ())
        if row.get("brand_name")
    )
    for section in VALID_SECTIONS:
        section_rows = [r for r in rates if r.get("dataset") == section and section_filter(section, r, require_absolute=public_rates_enabled)]
        for r in section_rows:
            providers_seen.add(str(r.get("provider") or ""))
        compact_rows = [project_core_rate(r, section) for r in section_rows]
        if section == 'Savings':
            from cdr_tcu_balance_scope import mark_missing_evidence
            for row in compact_rows:
                mark_missing_evidence(row)
        attach_ongoing_rates(section_rows, compact_rows, section)
        sections[section] = {
            "rates": compact_rows,
            "ribbon": aggregate_ribbon(section_rows, section),
        }

    if offer_source is None:
        details_products = build_details(products, exports=exports_dir)
    else:
        from app_payload_offer_journal import build_selected_details
        details_products = build_selected_details(products, exports_dir, offer_source)
        offer_source.recheck(exports_dir, selected_contract, run_date)
    apply_detail_standardization(products, details_products, sections)
    attach_decision_facts(details_products, sections, run_date)
    if not archive_snapshot:
        from app_payload_decision_facts import disclosure_counts
        inventory = disclosure_counts(p["decisionFacts"] for p in details_products.values())
        print(f"[app_payload] disclosure inventory {run_date}: {json.dumps(inventory, sort_keys=True)}", flush=True)

    if archive_snapshot:
        # Retention is bound only to this verified source, including unselected
        # partial generations. Do not consult mutable RBA/logo inputs, fetch the
        # network, write source caches, or scan other dates' history here.
        return {
            "core": {"schema_version": SCHEMA_VERSION, "run_date": run_date,
                     "sections": sections, "coverage": coverage},
            "details": {"schema_version": SCHEMA_VERSION, "detail_schema_version": 2,
                        "decision_measurement_version": MEASUREMENT_VERSION,
                        "run_date": run_date, "products": details_products},
            "run_date": run_date,
            "counts": latest.get("banks_counts") or banks.get("counts") or {},
            "search_index": None, "history_banks": None, "bank_history": None,
        }

    rba_calendar = rba_decisions.calendar_payload()
    fetch_official = os.environ.get(
        "AR_LOCAL_RBA_OFFICIAL_FETCH",
        os.environ.get("AR_LOCAL_APP_PAYLOAD", ""),
    ).strip().lower() in ("1", "true", "yes", "on")
    if fetch_official:
        rba_calendar = rba_official.load_calendar(rba_calendar)
    rba_decision_models = [
        rba_decisions.Decision(
            date.fromisoformat(decision["date"]),
            date.fromisoformat(decision["effective"]) if decision.get("effective") else None,
            int(Decimal(str(decision["rate"])) * 100),
            int(decision["delta_bps"]),
        )
        for decision in rba_calendar["decisions"]
    ]

    rba_series = load_rba_series(dashboard_dir)
    series_by_date = {str(item.get("date") or ""): item for item in rba_series}
    rba_holds = set(load_rba_holds(dashboard_dir))
    for decision in rba_calendar["decisions"]:
        if decision["outcome"] == "hold":
            rba_holds.add(decision["date"])
        elif _decision_is_effective(decision, run_date):
            series_by_date[decision["effective"]] = {
                "date": decision["effective"],
                "rate": decision["rate"],
            }

    core = {
        "schema_version": SCHEMA_VERSION,
        "run_date": run_date,
        "sections": sections,
        "rba": sorted(series_by_date.values(), key=lambda item: item["date"]),
        "rba_holds": sorted(rba_holds),
        "coverage": coverage,
    }
    details = {
        "schema_version": SCHEMA_VERSION,
        "detail_schema_version": 2,
        "decision_measurement_version": MEASUREMENT_VERSION,
        "run_date": run_date,
        "products": details_products,
    }

    search_index = None
    history_banks = None
    bank_history = None
    bank_spread_history = None
    if include_history:
        all_core_rows: List[Dict[str, Any]] = []
        for section in VALID_SECTIONS:
            all_core_rows.extend(core["sections"][section]["rates"])
        search_index = app_payload_mobile.build_search_index(
            all_core_rows, details["products"], run_date=run_date, schema_version=SCHEMA_VERSION
        )
    # Search was the last reader of the product graph on the standard path.
    # Keep only the exact wire bytes while aggregating history and running Node.
    counts = latest.get("banks_counts") or banks.get("counts") or {}
    del products, banks, rates, section_rows
    if encode_details:
        from app_payload_core_budget import gzip_core
        from app_payload_browse import MAX_DETAILS_DECODED
        details = _EncodedDetails(gzip_core(details, max_decoded=MAX_DETAILS_DECODED),
                                  details.get("detail_schema_version") == 2)
        del details_products
    if include_history:
        spread = app_payload_bank_spread.BankSpreadHistory(
            app_payload_mobile._history_dates(exports_dir, run_date),
            run_date=run_date, schema_version=SCHEMA_VERSION,
        )
        history_banks, bank_history = app_payload_mobile.build_history_assets(
            exports_dir,
            run_date=run_date,
            load_json=_load_json,
            section_filter=section_filter,
            normalized_rate_value=_normalized_rate_value,
            schema_version=SCHEMA_VERSION,
            rba_calendar=rba_decision_models,
            observations=spread.observations(
                app_payload_bank_rates.bank_rate_history_rows(core, exports_dir)),
        )
        bank_spread_history = spread.finish()
    else:
        app_payload_bank_rates.embed_bank_rate_history(core, exports_dir)
    from app_payload_logo_acquisition import resolve_provider_logos

    logos = load_provider_logos(dashboard_dir)
    logos.update(resolve_provider_logos(providers_seen, logos, logo_state_dir))
    catalogue = core.get("bank_rate_history_catalogue") or {}
    providers_seen.update(
        tier["row"]["provider"]
        for section in catalogue.get("sections", {}).values()
        for tier in section
        if tier["row"].get("provider")
    )
    core["brands"] = build_brands(
        providers_seen, load_brand_shortcodes(dashboard_dir), logos
    )
    monograms = [name for name, brand in core["brands"].items() if brand["logo_source"] == "monogram"]
    if monograms:
        print(f"[app_payload] provider artwork missing run_date={run_date}: {json.dumps(monograms)}", flush=True)

    return {
        "core": core,
        "details": details,
        "run_date": run_date,
        "counts": counts,
        "search_index": search_index,
        "history_banks": history_banks,
        "bank_history": bank_history,
        "bank_spread_history": bank_spread_history,
        "rba_calendar": rba_calendar,
    }


def _decision_is_effective(decision: Dict[str, Any], run_date: str) -> bool:
    """Whether a change belongs in the prevailing core series for this run."""
    effective = str(decision.get("effective") or "")[:10]
    as_of = str(run_date or "")[:10]
    return bool(effective and as_of and effective <= as_of)


def _package_payload(
    data: Dict[str, Any],
    out_dir: Path,
    *,
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_TAG,
) -> Dict[str, Any]:
    """Gzip + write the manifest for one tag's release from precomputed payload data."""
    if payload_crypto.resolve_key_from_env() is not None:
        raise ValueError("Prepared app delivery requires unencrypted domain assets; disable legacy inner ARE1 packaging")
    return _package(
        data["core"],
        data["details"],
        data["run_date"],
        out_dir,
        repo=repo,
        tag=tag,
        counts=data["counts"],
        search_index=data["search_index"],
        history_banks=data["history_banks"],
        bank_history=data["bank_history"],
        bank_spread_history=data.get("bank_spread_history"),
        rba_calendar=data.get("rba_calendar"),
        source_observation=data.get("source_observation"),
        terms=data.get('terms'),
        executable_root=data.get('executable_root'),
        executable_v2_root=data.get('executable_v2_root'),
        executable_v3_root=data.get('executable_v3_root'),
        executable_v4_root=data.get('executable_v4_root'),
        public_rates_root=data.get('public_rates_root'),
        public_rates_receipt=data.get('public_rates_receipt'),
        # The release uploader applies ARE2; Cloudflare authenticates and opens
        # that transport before the app receives these exact gzip domain bytes.
    )


def _package(
    core: Dict[str, Any],
    details: Dict[str, Any] | _EncodedDetails,
    run_date: str,
    out_dir: Path,
    *,
    repo: str,
    tag: str,
    counts: Dict[str, Any],
    search_index: Optional[Dict[str, Any]] = None,
    history_banks: Optional[Dict[str, Any]] = None,
    bank_history: Optional[Dict[str, Any]] = None,
    bank_spread_history: Optional[Dict[str, Any]] = None,
    rba_calendar: Optional[Dict[str, Any]] = None,
    enc_key: Optional[bytes] = None,
    direct_delivery: bool = False,
    source_observation: Optional[Mapping[str, Any]] = None,
    terms: Optional[Mapping[str, Any]] = None,
    executable_root: Optional[Path] = None,
    executable_v2_root: Optional[Path] = None,
    executable_v3_root: Optional[Path] = None,
    executable_v4_root: Optional[Path] = None,
    public_rates_root: Optional[Path] = None,
    public_rates_receipt: Optional[Path] = None,
) -> Dict[str, Any]:
    """Gzip core/details (+ optional search/history), write manifest into out_dir."""
    if direct_delivery and enc_key:
        raise ValueError("Direct GitHub delivery cannot contain inner encrypted assets")
    release_base = f"https://github.com/{repo}/releases/download/{tag}"
    from app_payload_bank_history_asset import ASSET_KIND, NAMESPACE, critical_core, encode_envelope
    catalogue = core.get(NAMESPACE)
    from app_payload_core_budget import core_budget_manifest_entry, fit_core_to_budget, gzip_core
    from app_payload_browse import MAX_CORE_DECODED, MAX_DETAILS_DECODED
    from app_payload_network_budget import CORE_MAX_BYTES
    from payload_crypto import ASSET_ENC_OVERHEAD

    # Fit before touching out_dir so a refuse-on-omit failure cannot leave a
    # half-written tree or look like a successful replacement of a prior publish.
    core, core_wire, core_budget_report = fit_core_to_budget(
        critical_core(core),
        CORE_MAX_BYTES,
        transfer_overhead=ASSET_ENC_OVERHEAD if enc_key else 0,
        max_decoded=MAX_CORE_DECODED,
    )
    if isinstance(details, _EncodedDetails):
        if any(root is not None for root in (executable_root, executable_v2_root, executable_v3_root, executable_v4_root)):
            raise ValueError("Executable packaging requires original product details")
        details_wire, browse = details.wire, details.browse
    else:
        details_wire = gzip_core(details, max_decoded=MAX_DETAILS_DECODED)
        browse = details.get("detail_schema_version") == 2
    out_dir.mkdir(parents=True, exist_ok=True)
    files: Dict[str, Any] = {
        "core": _asset(out_dir, "core", run_date, core_wire, release_base, enc_key),
        "details": _asset(out_dir, "details", run_date, details_wire, release_base, enc_key),
    }
    if is_rolling_tag(tag) and search_index and search_index.get("products"):
        files["search_index"] = _asset(
            out_dir, "search-index", run_date, _gzip_bytes(search_index), release_base, enc_key
        )
    if is_rolling_tag(tag) and history_banks and history_banks.get("sections"):
        files["history_banks"] = _asset(
            out_dir, "history-banks", run_date, _gzip_bytes(history_banks), release_base, enc_key
        )
    if is_rolling_tag(tag) and bank_history and bank_history.get("banks"):
        files["bank_history"] = _asset(
            out_dir, "bank-history", run_date, _gzip_bytes(bank_history), release_base, enc_key
        )
    if is_rolling_tag(tag) and bank_spread_history and bank_spread_history.get("banks"):
        files["bank_spread_history"] = _asset(
            out_dir, "bank-spread-history", run_date,
            _gzip_bytes(bank_spread_history), release_base, enc_key,
        )
    if is_rolling_tag(tag) and rba_calendar is not None:
        files["rba_calendar"] = _asset(
            out_dir, "rba-calendar", run_date, _gzip_bytes(rba_calendar), release_base, enc_key
        )
    if terms:
        if enc_key:
            raise ValueError('Terms shards require a consumer-compatible unencrypted evidence channel')
        from app_payload_terms import package_terms
        files.update(package_terms(terms, run_date=run_date, write_asset=lambda kind, value:
            _asset(out_dir, kind, run_date, _gzip_bytes(value), release_base)))
    if executable_root is not None:
        if enc_key:
            raise ValueError('Executable templates require an unencrypted verified evidence channel')
        from app_payload_executable import load_published_executable, package_executable
        snapshot = load_published_executable(executable_root, source_observation=source_observation,
            run_date=run_date, core_asset_sha256=files['core']['sha256'], product_keys=details.get('products', {}))
        files.update(package_executable(snapshot, core=core, core_asset_sha256=files['core']['sha256'],
            run_date=run_date, write_asset=lambda kind, value:
                _asset(out_dir, kind, run_date, _gzip_bytes(value), release_base)))
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "run_date": run_date,
        "generated_at": utc_now_iso(),
        "app_min_version": APP_MIN_VERSION,
        "repo": repo,
        "tag": tag,
        "counts": counts,
        "schedule": _ingest_schedule(),
        "core_budget": core_budget_manifest_entry(core_budget_report),
        "files": files,
    }
    if direct_delivery:
        manifest["delivery"] = {"mode": "github-public-v1"}
    if catalogue is not None:
        history_wire = encode_envelope(catalogue, run_date=run_date, core_sha256=files['core']['sha256'])
        manifest[NAMESPACE] = {"schema_version": 1, "file": _asset(
            out_dir, ASSET_KIND, run_date, history_wire, release_base, enc_key)}
    if source_observation:
        manifest["source_observation"] = dict(source_observation)
    if public_rates_root is not None:
        if enc_key:
            raise ValueError('Public rate catalogue requires an unencrypted verified evidence channel')
        from app_payload_public_rates import load_candidate, package_catalogue
        candidate = load_candidate(public_rates_root, source_observation=source_observation, run_date=run_date)
        manifest['public_rate_catalogue'] = package_catalogue(candidate, out_dir=out_dir, release_base=release_base,
            core_sha256=files['core']['sha256'], details_sha256=files['details']['sha256'], publication_receipt=public_rates_receipt)
    if executable_v2_root is not None:
        if enc_key:
            raise ValueError('Eligibility v2 requires an unencrypted verified channel')
        from app_payload_executable_v2 import load_published_executable_v2, package_executable_v2
        snapshot = load_published_executable_v2(executable_v2_root, source_observation=source_observation,
            run_date=run_date, core_asset_sha256=files['core']['sha256'], details_asset_sha256=files['details']['sha256'],
            product_keys=details.get('products', {}))
        manifest['executable_v2'] = package_executable_v2(snapshot, core=core, details=details,
            core_asset_sha256=files['core']['sha256'], details_asset_sha256=files['details']['sha256'], run_date=run_date,
            write_asset=lambda kind, value: _asset(out_dir, kind, run_date, _gzip_bytes(value), release_base))
    if executable_v3_root is not None:
        if enc_key:raise ValueError('Monetary v3 requires an unencrypted verified channel')
        from app_payload_executable_v3 import load_published_executable_v3,package_executable_v3
        snapshot=load_published_executable_v3(executable_v3_root,source_observation=source_observation,
            run_date=run_date,core_asset_sha256=files['core']['sha256'],details_asset_sha256=files['details']['sha256'],product_keys=details.get('products',{}))
        namespace=package_executable_v3(snapshot,core=core,details=details,core_asset_sha256=files['core']['sha256'],
            details_asset_sha256=files['details']['sha256'],run_date=run_date,
            write_asset=lambda kind,value:_asset(out_dir,kind,run_date,_gzip_bytes(value),release_base))
        if namespace is not None:manifest['executable_v3']=namespace
    if executable_v4_root is not None:
        if enc_key:raise ValueError('Activity v4 requires an unencrypted verified channel')
        from app_payload_executable_v4 import load_published_executable_v4,package_executable_v4
        snapshot=load_published_executable_v4(executable_v4_root,source_observation=source_observation,
            run_date=run_date,core_asset_sha256=files['core']['sha256'],details_asset_sha256=files['details']['sha256'],product_keys=details.get('products',{}))
        namespace=package_executable_v4(snapshot,core=core,details=details,core_asset_sha256=files['core']['sha256'],
            details_asset_sha256=files['details']['sha256'],run_date=run_date,
            write_asset=lambda kind,value:_asset(out_dir,kind,run_date,_gzip_bytes(value),release_base))
        if namespace is not None:manifest['executable_v4']=namespace
    if enc_key:
        manifest["enc"] = {"alg": payload_crypto.ALG, "key_id": payload_crypto.key_id(enc_key)}
    if catalogue is not None:
        from app_payload_bank_history_ready_asset import add_ready_asset
        from app_payload_bank_history_packed_asset import add_packed_asset
        add_ready_asset(manifest, catalogue, out_dir, release_base, enc_key, _asset)
        add_packed_asset(manifest, catalogue, out_dir, release_base, enc_key, _asset)
    return finish_manifest(
        manifest, out_dir, core_wire, details_wire,
        include_browse=browse and not enc_key,
    )


def iter_valid_export_dates(
    runs_root: Path,
    *,
    from_date: str = "",
    to_date: str = "",
) -> Iterable[Tuple[str, Path]]:
    """Yield ``(run_date, exports_dir)`` for valid exports in the optional date range."""
    from ar_local_pi_runtime import export_manifest_is_valid, load_exports_manifest

    runs_root = runs_root.expanduser().resolve()
    if not runs_root.is_dir():
        return iter(())
    for child in sorted(runs_root.iterdir()):
        if not child.is_dir() or not _RUN_DATE_RE.match(child.name):
            continue
        run_date = child.name
        if from_date and run_date < from_date:
            continue
        if to_date and run_date > to_date:
            continue
        exports = child / "_exports"
        manifest = load_exports_manifest(exports)
        if manifest is not None and export_manifest_is_valid(manifest):
            yield run_date, exports



def build_and_publish(
    exports_dir: Path,
    *,
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_TAG,
    out_dir: Optional[Path] = None,
) -> Tuple[Dict[str, Any], bool]:
    """Build + publish to a single release tag (legacy / CI helper)."""
    out_dir = out_dir or (exports_dir / "app-payload")
    runs_root = app_payload_mobile._runs_root(exports_dir)
    logo_state_dir = runs_root.parent / "state" if runs_root else out_dir
    manifest = build_payload(exports_dir, out_dir, repo=repo, tag=tag, logo_state_dir=logo_state_dir)
    published = publish_payload(out_dir, repo=repo, tag=tag)
    return manifest, published


def build_and_publish_dual(
    exports_dir: Path,
    *,
    repo: str = DEFAULT_REPO,
    out_dir: Optional[Path] = None,
    update_latest: bool = True,
    state_dir: Optional[Path] = None,
    contract_coverage: Optional[Mapping[str, Any]] = None,
    source_observation: Optional[Mapping[str, Any]] = None,
    terms_root: Optional[Path] = None,
    executable_root: Optional[Path] = None,
    executable_v2_root: Optional[Path] = None,
    executable_v3_root: Optional[Path] = None,
    executable_v4_root: Optional[Path] = None,
    public_rates_root: Optional[Path] = None,
    public_rates_receipt: Optional[Path] = None,
    pre_promotion_guard: Callable[[], None] | None = None,
    pre_promotion_fence: Callable[[], ContextManager] | None = None,
    optional_evidence: Any = None,
    revision_store: Any = None,
    offer_source=None,
) -> Tuple[Dict[str, Any], bool, bool]:
    """Build + publish immutable dated snapshot and rolling latest (when allowed).

    Returns ``(manifest, published_dated, published_latest)``. The dated release uses
    ``app-payload-<run_date>``; rolling ``app-payload-latest`` is updated only when
    ``run_date`` is not older than the live rolling manifest (unless ``--force`` on
    the latest publish path — not exposed here; backfill handles end-of-run refresh).
    """
    from pi_code_first_publication_hold import require_publication_allowed
    require_publication_allowed()
    if executable_v4_root is not None:
        from cdr_terms.executable_v4_contract import require_publication_ready
        require_publication_ready()
    # Decide whether the rolling latest will actually be (re)published BEFORE the
    # expensive compute (one live-manifest check, reused below): if a newer release
    # is already live (e.g. a backfill), the rolling build is skipped — and so is
    # the rolling-only history/search scan.
    latest = _load_json(exports_dir / "dashboard-cache" / "latest.json")
    run_date = str(latest.get("run_date") or "")
    if not run_date:
        raise ValueError("latest.json has no run_date")

    need_latest = False
    live_run_date = ""
    if update_latest:
        status, live = _app_payload("_live_manifest_status")(repo, DEFAULT_TAG)
        live_run_date = str((live or {}).get("run_date") or "") if status == "present" else ""
        need_latest = not (live_run_date and live_run_date > run_date)

    # Compute the (tag-independent) payload data ONCE, then package both releases.
    # History/search are rolling-only, so only compute them when the rolling latest
    # will be built. Previously each release rebuilt from scratch every run.
    from app_payload_revisions import publish_revision_bundle, revision_mode_enabled

    revisions = revision_mode_enabled()
    if terms_root is not None and not revisions:
        raise ValueError('Terms publication requires immutable revisions and a shipped consumer')
    if (executable_root is not None or executable_v2_root is not None or executable_v3_root is not None or executable_v4_root is not None) and not revisions:
        raise ValueError('Executable publication requires immutable revisions and a shipped consumer')
    if public_rates_root is not None and not revisions:
        raise ValueError('Public rate publication requires immutable revisions and a shipped consumer')
    if revisions and state_dir is None:
        raise ValueError("revision publication requires persistent state_dir")
    resumed = None
    if optional_evidence is not None:
        if not revisions:
            raise ValueError('Optional evidence requires immutable revision publication')
        resumed = optional_evidence.resume()  # Exact pending pin, BEFORE any recomputation.
        original_guard = pre_promotion_guard
        def guard():
            if original_guard: original_guard()
            optional_evidence.check()
        pre_promotion_guard = guard
    verified = None
    # A selected financial observation does not identify separately evolving
    # terms, pricing, executable snapshots or evidence. Rebuild those revisions.
    has_additions = any(value is not None for value in (
        terms_root, executable_root, executable_v2_root, executable_v3_root, executable_v4_root,
        public_rates_root, public_rates_receipt, optional_evidence,
    ))
    if revisions and not has_additions and state_dir is not None:
        from app_payload_revisions import verified_retry_source
        verified = verified_retry_source(
            run_date, exports_dir=exports_dir, state_dir=state_dir / "revision-history",
            repo=repo, store=revision_store, observation=source_observation,
        )
    if resumed is None and verified is None:
        data = _app_payload("_compute_payload")(
            exports_dir,
            include_history=need_latest or revisions,
            logo_state_dir=state_dir,
            contract_coverage=contract_coverage,
            public_rates_enabled=public_rates_root is not None,
            encode_details=all(root is None for root in (
                terms_root, executable_root, executable_v2_root, executable_v3_root, executable_v4_root)),
            **({"offer_source": offer_source} if offer_source is not None else {}),
        )
        if source_observation:
            data["source_observation"] = dict(source_observation)


        _attach_terms(data, terms_root)
        data['executable_root'] = executable_root
        data['executable_v2_root'] = executable_v2_root
        data['executable_v3_root'] = executable_v3_root
        data['executable_v4_root'] = executable_v4_root
        data['public_rates_root'] = public_rates_root
        data['public_rates_receipt'] = public_rates_receipt

    if revisions:
        if verified is not None:
            # A verified existing immutable edition is not an initial offer
            # augmentation opportunity. Preserve stock aliases; retry cannot
            # recreate the short-lived original capture authority.
            if offer_source is not None:
                from app_payload_offer_journal import require_offer_source
                require_offer_source(offer_source).recheck(exports_dir, day=run_date)
            from app_payload_revisions import publish_verified_aliases
            return publish_verified_aliases(
                verified, repo=repo, run_date=run_date, need_latest=need_latest,
                update_latest=update_latest, pre_promotion_guard=pre_promotion_guard,
                pre_promotion_fence=pre_promotion_fence,
            )
        # The caller holds the production lock through archive verification,
        # selected-head promotion and both compatibility aliases.
        full_dir = state_dir / "v1-latest"
        if resumed is None:
            _package_payload(data, full_dir, repo=repo, tag=DEFAULT_TAG)
            if optional_evidence is not None:
                full_dir, _ = optional_evidence.freeze(full_dir)
        else:
            full_dir, _ = resumed
        guard_kwargs = ({'pre_promotion_guard': pre_promotion_guard, 'pre_promotion_fence': pre_promotion_fence}
                        if pre_promotion_guard is not None or pre_promotion_fence is not None else {})
        if optional_evidence is not None and optional_evidence.expected_predecessor is not None:
            guard_kwargs['expected_predecessor'] = optional_evidence.expected_predecessor
        revision = publish_revision_bundle(full_dir, state_dir=state_dir / "revision-history",
                                           repo=repo, enabled=True, **guard_kwargs)
        guard_kwargs.pop('expected_predecessor', None)  # Only the revision transaction owns this CAS.
        if pre_promotion_guard:
            pre_promotion_guard()
        published_dated = publish_payload(revision.archive_dir, repo=repo, tag=dated_tag(run_date), **guard_kwargs)
        if update_latest and not need_latest:
            # Historical promotion changes index ciphertext. Keep the operational
            # receipt bound to it without regressing the current rolling alias.
            from publication_status import refresh_current
            refresh_current(repo, expected_dated=revision.manifest)
        if not published_dated:
            raise RuntimeError("dated compatibility alias not verified")
        if pre_promotion_guard and need_latest:
            pre_promotion_guard()
        published_latest = publish_payload(revision.archive_dir, repo=repo, tag=DEFAULT_TAG, **guard_kwargs) if need_latest else False
        return revision.manifest, published_dated, published_latest

    dated = dated_tag(run_date)
    out_dated = out_dir or (
        state_dir / "v1-dated" if state_dir is not None else exports_dir / "app-payload"
    )
    manifest = _package_payload(data, out_dated, repo=repo, tag=dated)
    try:
        published_dated = publish_payload(out_dated, repo=repo, tag=dated)
    except Exception as exc:  # noqa: BLE001 - rolling latest must still run
        published_dated = False
        print(
            f"[app_payload] dated publish failed run_date={run_date} tag={dated} error={exc!r}"
        )
    else:
        print(
            f"[app_payload] dated publish finished run_date={run_date} tag={dated} "
            f"published={published_dated}"
        )

    published_latest = False
    if update_latest:
        if need_latest:
            out_latest = (
                state_dir / "v1-latest"
                if state_dir is not None
                else exports_dir / "app-payload-latest"
            )
            _package_payload(data, out_latest, repo=repo, tag=DEFAULT_TAG)
            published_latest = publish_payload(out_latest, repo=repo, tag=DEFAULT_TAG)
            print(
                f"[app_payload] rolling latest publish finished run_date={run_date} "
                f"tag={DEFAULT_TAG} published={published_latest}"
            )
        else:
            print(
                f"[app_payload] rolling latest skipped run_date={run_date} "
                f"(live run_date={live_run_date} is newer)"
            )
    return manifest, published_dated, published_latest


def core_section_summary(out_dir: Path) -> Dict[str, str]:
    """Read back the built core for a one-line per-section summary (CLI nicety)."""
    manifest = _load_json(out_dir / "manifest.json")
    core_path = out_dir / manifest["files"]["core"]["name"]
    core = json.loads(gzip.decompress(core_path.read_bytes()).decode("utf-8"))
    summary: Dict[str, str] = {}
    for section, data in core.get("sections", {}).items():
        rng = data.get("ribbon", {}).get("range", {})
        lo = rng.get("min")
        hi = rng.get("max")
        lo_s = f"{lo * 100:.2f}%" if isinstance(lo, (int, float)) else "-"
        hi_s = f"{hi * 100:.2f}%" if isinstance(hi, (int, float)) else "-"
        summary[section] = f"{len(data.get('rates', []))} rates, range {lo_s}..{hi_s}"
    return summary
