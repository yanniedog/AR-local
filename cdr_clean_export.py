"""Clean real CDR run JSON into compact sector datasets for local analysis."""

from __future__ import annotations

import json
import hashlib
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional
from urllib.parse import urlsplit

from app_payload_contracts import is_date_time
from cdr_lending_disclosures import is_lending_loading
from cdr_deposit_bounds import decode_product_detail
from cdr_deposit_disclosures import WITHDRAWAL_PENALTY_DISPOSITION, is_withdrawal_penalty_disclosure
from cdr_ribbon_normalize import extract_product_lvr_constraints, ribbon_columns_for_bank_rate_row
from cdr_product_facts import clean_fact_rows
from cdr_replay_rows import ReplayRows
from cdr_rate_normalize import normalized_rate_value, rate_divisor, unverified_lending_comparison
from cdr_product_classification import has_notice_saver_evidence, has_savings_term_deposit_evidence
from cdr_terms.discovery import discover_references
from cdr_rate_conditions import encoded as encode_rate_conditions, extract_rate_conditions
NOISE_KEYS = {
    "links",
    "meta",
    "additionalinfouri",
    "applicationuri",
    "eligibilityuri",
    "feesuri",
    "overviewuri",
    "termsuri",
    "websiteuri",
}

URL_KEY_RE = re.compile(r"(uri|url|href|link)$", re.I)
URL_TEXT_RE = re.compile(r"https?://\S+", re.I)
SPACE_RE = re.compile(r"\s+")
OFFICIAL_PRODUCT_LINK_FIELDS = (
    "overviewUri",
    "eligibilityUri",
    "feesAndPricingUri",
    "termsUri",
    "bundleUri",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def inner_record(payload: Any) -> Dict[str, Any]:
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload if isinstance(payload, dict) else {}


def text(value: Any) -> str:
    if value is None:
        return ""
    without_urls = URL_TEXT_RE.sub("", str(value))
    return SPACE_RE.sub(" ", without_urls).strip()


def clean_value(value: Any) -> Any:
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, raw in value.items():
            lowered = str(key).lower()
            if lowered in NOISE_KEYS or URL_KEY_RE.search(str(key)):
                continue
            cleaned = clean_value(raw)
            if cleaned not in ("", None, [], {}):
                out[str(key)] = cleaned
        return out
    if isinstance(value, list):
        return [x for x in (clean_value(v) for v in value) if x not in ("", None, [], {})]
    if isinstance(value, str):
        return text(value)
    return value


def as_items(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [x for x in value if isinstance(x, dict)]


def number_text(value: Any) -> str:
    raw = text(value)
    if not raw:
        return ""
    try:
        return f"{float(raw):.6g}"
    except ValueError:
        return raw


def rate_text(value: Any, divisor: float = 1.0) -> str:
    raw = number_text(value)
    if not raw:
        return ""
    try:
        number = float(raw)
    except ValueError:
        return raw
    if divisor != 1:
        number = number / divisor
    elif number > 1:
        number = number / 100
    return f"{number:.6g}"


def normalized_rate_text(value: Any, divisor: float, family: str) -> str:
    number = normalized_rate_value(value, divisor, family)
    return f"{number:.6g}" if number is not None else number_text(value)


def _official_https_url(value: Any) -> str:
    """Return a source-supplied public HTTPS URL, excluding credentials/fragments."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 2048:
        return ""
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return ""
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return ""
    return raw.split("#", 1)[0]


def official_product_links(record: Mapping[str, Any]) -> Dict[str, str]:
    """Allowlisted lender links from CDR ``additionalInformation`` metadata."""
    info = record.get("additionalInformation")
    if not isinstance(info, Mapping):
        return {}
    return {
        field: url
        for field in OFFICIAL_PRODUCT_LINK_FIELDS
        if (url := _official_https_url(info.get(field)))
    }


def detail_json(record: Mapping[str, Any]) -> str:
    from cdr_source_paths import source_paths

    cleaned = clean_value(dict(record))
    # Raw document pointers must not be matched to an index after empty source
    # entries were removed. Existing immutable exports without this map retain
    # unknown pointer provenance; only newly cleaned records gain this evidence.
    cleaned['_sourcePaths'] = source_paths(dict(record))
    links = official_product_links(record)
    if links:
        # Generic cleaning intentionally removes arbitrary URLs. Restore only the
        # CDR-defined lender metadata fields that the app can identify and label.
        cleaned["additionalInformation"] = links
    references = [reference.as_dict() for reference in discover_references(record)]
    if references:
        # Capture from the raw source: restoring only the five display links
        # loses fee/tier-local additionalInfoUri and supplementary documents.
        cleaned["sourceDocuments"] = references
    return json.dumps(cleaned, ensure_ascii=False, sort_keys=True)


def _failure_rollup(failures: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[tuple[str, str, str], int] = {}
    for item in failures:
        provider = text(item.get("bank")) or "Unknown"
        phase = text(item.get("phase")) or "unknown"
        status = text(item.get("status")) or "unknown"
        key = (provider, phase, status)
        grouped[key] = grouped.get(key, 0) + 1
    return [
        {"provider": provider, "phase": phase, "status": status, "count": count}
        for (provider, phase, status), count in sorted(grouped.items())
    ]


def app_coverage_aliases(coverage: Mapping[str, Any]) -> Dict[str, Any]:
    """Add the legacy app-facing names without replacing the canonical contract."""
    result = dict(coverage)
    observed_on = text(result.get("observed_on"))
    counts = result.get("counts") if isinstance(result.get("counts"), Mapping) else {}
    provider_failures = (
        result.get("provider_failures")
        if isinstance(result.get("provider_failures"), list)
        else []
    )
    succeeded = counts.get("providers_succeeded")
    succeeded = int(counts.get("brands_observed") or 0) if succeeded is None else int(succeeded)
    attempted = counts.get("providers_attempted")
    attempted = (succeeded + int(counts.get("providers_failed") or 0)) if attempted is None else int(attempted)
    observed_at = ""
    if observed_on:
        observed_at = (
            datetime.strptime(observed_on, "%Y-%m-%d")
            .replace(tzinfo=timezone(timedelta(hours=10)))
            .astimezone(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )
    # Keep an existing alias only when it already meets the published schema; a legacy
    # null/boolean/malformed value is replaced by the derived one (or dropped).
    if not is_date_time(result.get("observed_at")):
        result.pop("observed_at", None)
        if observed_at:
            result["observed_at"] = observed_at
    for field, derived in (("providers_succeeded", succeeded), ("providers_attempted", attempted)):
        current = result.get(field)
        if isinstance(current, bool) or not isinstance(current, int) or current < 0:
            result[field] = derived
    result.setdefault("failures", list(provider_failures))
    return result


def coverage_summary(banks: Mapping[str, Any], run_date: str) -> Dict[str, Any]:
    """Privacy-safe measured coverage and failure provenance for app clients."""
    rates = [row for row in banks.get("rates", []) if isinstance(row, Mapping)]
    products = [row for row in banks.get("products", []) if isinstance(row, Mapping)]
    failures = [row for row in banks.get("failures", []) if isinstance(row, Mapping)]
    observed = {text(row.get("provider")) for row in [*rates, *products]} - {""}
    failed = {text(row.get("bank")) for row in failures} - {""}
    prd_unavailable = banks.get('prd_unavailable', [])
    unavailable_dirs = {text(row['provider_dir']).casefold() for row in prd_unavailable}
    attempted = {
        text(provider) for provider in banks.get("holder_attempts", []) if text(provider)
    } | observed | failed
    # The revision describes the cumulative observation, including retained
    # holders whose successful empty result produced neither rows nor failures.
    attempted.update((banks.get("same_day_attempts") or {}).get("retained_holders", []))
    # A resumed capture may retain earlier raw details/failures. Those bytes
    # remain useful evidence, but do not turn register-proven absence into a
    # fresh request or success for this unavailable provider.
    attempted = {name for name in attempted if name.casefold() not in unavailable_dirs}
    failed = {name for name in failed if name.casefold() not in unavailable_dirs}
    succeeded = attempted - (failed - observed)
    sections: Dict[str, Any] = {}
    for section in ("Mortgage", "Savings", "TD"):
        section_rates = [row for row in rates if row.get("dataset") == section]
        sections[section] = {
            "rates": len(section_rates),
            "products": len({text(row.get("product_key")) for row in section_rates} - {""}),
            "providers": len({text(row.get("provider")) for row in section_rates} - {""}),
            "standard_rates": sum(row.get("account_class") == "standard" for row in section_rates),
            "non_standard_rates": sum(
                row.get("account_class") == "non_standard" for row in section_rates
            ),
            "unclassified_rates": sum(
                row.get("account_class") not in ("standard", "non_standard")
                for row in section_rates
            ),
        }
    return app_coverage_aliases({
        "schema_version": 1,
        "observed_on": run_date,
        "source": "consumer_data_right_export",
        "failure_provenance_complete": True,
        "counts": {
            "brands_observed": len(observed),
            "products": len(products),
            "rates": len(rates),
            "failure_records": len(failures),
            "providers_failed": len(failed - observed),
            "providers_partial": len(failed & observed),
            "providers_attempted": len(attempted),
            "providers_succeeded": len(succeeded),
            "providers_registered": len(attempted) + len(prd_unavailable),
            "providers_prd_unavailable": len(prd_unavailable),
        },
        "sections": sections,
        # Deliberately excludes endpoint URLs and response snippets.
        "provider_failures": _failure_rollup(failures),
        "provider_prd_unavailable": prd_unavailable,
    })


def bank_product_key(row: Mapping[str, str]) -> str:
    parts = [
        row.get("provider", ""),
        row.get("product_id", ""),
        row.get("category", ""),
        row.get("product_name", ""),
    ]
    return "|".join(parts)


def bank_base_row(path: Path, banks_root: Path, rec: Mapping[str, Any]) -> Dict[str, str]:
    rel = path.relative_to(banks_root)
    parts = rel.parts
    dataset = parts[0] if len(parts) > 0 else ""
    # Derive the display section from explicit contract evidence while retaining
    # the provider's conflicting category and original raw-detail location.
    if dataset == "Savings" and has_savings_term_deposit_evidence(rec):
        dataset = "TD"
    elif dataset == "TD" and has_notice_saver_evidence(rec):
        dataset = "Savings"
    provider = parts[1] if len(parts) > 1 else text(rec.get("brandName") or rec.get("brand"))
    name = text(rec.get("name") or rec.get("productName") or (parts[2] if len(parts) > 2 else ""))
    row = {
        "sector": "banks",
        "dataset": dataset,
        "provider": provider,
        "brand": text(rec.get("brand")),
        "brand_name": text(rec.get("brandName")),
        "product_id": text(rec.get("productId") or rec.get("id")),
        "product_name": name,
        "category": text(rec.get("productCategory") or rec.get("category")),
        "last_updated": text(rec.get("lastUpdated")),
        "effective_from": text(rec.get("effectiveFrom")),
        "effective_to": text(rec.get("effectiveTo")),
        "is_tailored": text(rec.get("isTailored")),
        "description": text(rec.get("description")),
        "source_file": str(path),
    }
    row["product_key"] = bank_product_key(row)
    return row


def bank_detail_item_value(sheet: str, item: Mapping[str, Any]) -> Any:
    """Choose a useful flat-export value while details_json stays lossless."""
    def present(raw: Any) -> bool:
        return raw is not None and not (
            isinstance(raw, str) and raw.strip().lower() in {"", "null"}
        )

    value = item.get("additionalValue")
    if present(value) or sheet != "fees":
        return value
    method = text(item.get("feeMethodUType")).lower()
    fee_type = text(item.get("feeType")).upper()
    variable = item.get("variable")
    if method == "variable" or fee_type == "VARIABLE":
        if isinstance(variable, Mapping):
            minimum = variable.get("feeMinimum")
            maximum = variable.get("feeMaximum")
            low = text(minimum) if present(minimum) else ""
            high = text(maximum) if present(maximum) else ""
            if low or high:
                return f"{low}..{high}"
        return "VARIABLE"
    amount = item.get("amount")
    if present(amount):
        return amount
    fixed_amount = item.get("fixedAmount")
    if isinstance(fixed_amount, Mapping) and present(fixed_amount.get("amount")):
        return fixed_amount.get("amount")
    rate_based = item.get("rateBased")
    if isinstance(rate_based, Mapping) and present(rate_based.get("rate")):
        return rate_based.get("rate")
    for key in ("balanceRate", "transactionRate", "accruedRate"):
        if present(item.get(key)):
            return item.get(key)
    return None


def append_bank_details(
    dataset: Dict[str, List[Dict[str, Any]]],
    base: Mapping[str, str],
    rec: Mapping[str, Any],
    *, source_sha256: str = "",
) -> None:
    wanted = {"Mortgage": {"lending"}, "Savings": {"deposit"}, "TD": {"deposit"}}.get(base.get("dataset", ""), {"deposit", "lending"})
    product_lvr_constraints: List[Dict[str, Any]] = []
    if base.get("dataset") == "Mortgage":
        product_lvr_constraints = [clean_value(x) for x in extract_product_lvr_constraints(rec)]
    for family, key in (("deposit", "depositRates"), ("lending", "lendingRates")):
        if family not in wanted:
            continue
        items = as_items(rec.get(key))
        divisor = rate_divisor(items, family)
        from cdr_deposit_band_expand import published_rate_slots
        for idx, source_index, item, cleaned in published_rate_slots(items, family, clean_value):
            rate_row = {
                **base,
                "rate_family": family,
                "rate_index": idx,
                "rate": normalized_rate_text(item.get("rate"), divisor, family),
                "comparison_rate": ("" if family == "lending" and
                                    unverified_lending_comparison(item.get("comparisonRate"), divisor)
                                    else normalized_rate_text(item.get("comparisonRate"), divisor, family)),
                "rate_type": text(item.get("depositRateType") or item.get("lendingRateType")),
                "application_type": text(item.get("applicationType")),
                "application_frequency": text(item.get("applicationFrequency")),
                "calculation_frequency": text(item.get("calculationFrequency")),
                "repayment_type": text(item.get("repaymentType")),
                "loan_purpose": text(item.get("loanPurpose")),
                "term": text(item.get("additionalValue")),
                "details_json": "{}",
            }
            # Keep existing core rows byte-compatible. Only appended siblings need
            # a second ordinal to identify the bank's original rate.
            if source_index != idx:
                rate_row["source_rate_index"] = source_index
            from cdr_public_rates_legacy import legacy_disposition
            if family == "lending" and is_lending_loading(item):
                # Keep the original ordinal and source facts for audits. A blank
                # price also excludes this row from readers of legacy exports.
                rate_row.update(rate="", comparison_rate="", public_rate_disposition="adjustment")
            elif family == "deposit" and is_withdrawal_penalty_disclosure(rec, item):
                rate_row["rate"] = ""
                rate_row["public_rate_disposition"] = WITHDRAWAL_PENALTY_DISPOSITION
            else:
                rate_row["public_rate_disposition"] = legacy_disposition(item, family, rate_row["rate"])
            ribbons = ribbon_columns_for_bank_rate_row(
                base.get("dataset") or "",
                family,
                rate_row,
                cleaned,
                product_lvr_constraints=product_lvr_constraints if family == "lending" else None,
                product_eligibility=as_items(rec.get("eligibility")),
                pnb15_exact_quarterly=(
                    source_sha256 == "7c40eb79046a815c29c80385e58ee3c48bdcb2a37133baba1da9ef5b038d251d"
                    and base.get("dataset") == "TD" and family == "deposit"
                    and base.get("product_key") == "P&N Bank|15|TERM_DEPOSITS|TD 36-60 Mth (Qrt Int)"
                    and base.get("brand") == "PNB"
                    and idx == source_index == 1 and len(items) == 1
                    and hashlib.sha256(json.dumps(rec, sort_keys=True, separators=(",", ":"),
                                                  ensure_ascii=False).encode("utf-8")).hexdigest()
                        == "f1c81d2a4285dfc14c901505d5483a432b49b6152b536c5d6b316e440e839bc7"
                ),
            )
            rate_row.update(ribbons)
            dataset["rates"].append(rate_row)

    for sheet, key, label_key in (
        ("fees", "fees", "feeType"),
        ("features", "features", "featureType"),
        ("eligibility", "eligibility", "eligibilityType"),
        ("constraints", "constraints", "constraintType"),
    ):
        for idx, item in enumerate(as_items(rec.get(key)), 1):
            cleaned = clean_value(item)
            item_value = bank_detail_item_value(sheet, item)
            dataset[sheet].append(
                {
                    **base,
                    "item_index": idx,
                    "item_type": text(item.get(label_key)),
                    "name": text(item.get("name") or item.get("additionalValue")),
                    "value": text(item_value),
                    "details_json": json.dumps(cleaned, ensure_ascii=False, sort_keys=True),
                }
            )


def _load_institution_dim() -> Dict[str, Any]:
    path = Path(__file__).resolve().parent / "au_institutions_dim.json"
    if not path.is_file():
        raise FileNotFoundError(f"missing institution dimension file: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid institution dimension file: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"institution dimension file must be a JSON object: {path}")
    return data


def load_provider_dimensions(banks_root: Path) -> List[Dict[str, str]]:
    """Build compact per-holder institution metadata from _register-brand.json."""
    holders_root = banks_root / "_holders"
    if not holders_root.is_dir():
        return []
    dim = _load_institution_dim()
    by_abn = dim.get("by_abn") if isinstance(dim.get("by_abn"), Mapping) else {}
    by_industry = (
        dim.get("default_entity_type_by_industry")
        if isinstance(dim.get("default_entity_type_by_industry"), Mapping)
        else {}
    )
    rows: List[Dict[str, str]] = []
    for holder_dir in sorted(holders_root.iterdir()):
        if not holder_dir.is_dir():
            continue
        meta_path = holder_dir / "_register-brand.json"
        if not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"corrupt holder metadata: {meta_path}") from exc
        if not isinstance(meta, Mapping):
            raise ValueError(f"corrupt holder metadata: {meta_path}")
        raw_inds = meta.get("industries")
        industries = sorted({str(x).strip().lower() for x in raw_inds if str(x).strip()}) if isinstance(raw_inds, list) else []
        abn = text(meta.get("abn"))
        entry = by_abn.get(abn) if abn and isinstance(by_abn.get(abn), Mapping) else {}
        entity_type = text(entry.get("entity_type"))
        if not entity_type:
            matched_types = {text(by_industry[ind]) for ind in industries if ind in by_industry and text(by_industry[ind])}
            if len(matched_types) == 1:
                entity_type = next(iter(matched_types))
            elif len(matched_types) > 1:
                entity_type = "HYBRID"
        rows.append({
            "provider": holder_dir.name,
            "brand_id": text(meta.get("brand_id") or meta.get("registration_id")),
            "brand_name": text(meta.get("brand_name")),
            "abn": abn,
            "industries_json": json.dumps(industries, ensure_ascii=False),
            "asx_ticker": text(entry.get("asx_ticker")),
            "entity_type": entity_type,
        })
    return rows


def _pnb15_prospective_allowed(run_root: Path, *, live_daily: bool = False) -> bool:
    # Only a current-day live collector may opt in, after the reviewed Jan 1 edition.
    # Historical exports and ordinary CLI callers retain the original normalization.
    return (live_daily and run_root.name >= "2027-01-02"
            and run_root.name == datetime.now().strftime("%Y-%m-%d"))


def parse_banks_run(run_root: Path, *, facts_sink=None, pnb15_live_daily: bool = False) -> Dict[str, Any]:
    pnb15_prospective = _pnb15_prospective_allowed(run_root, live_daily=pnb15_live_daily)
    banks_root = run_root / "banks"
    dataset: Dict[str, Any] = {
        "generated_at": utc_now(),
        "run_date": run_root.name,
        "sector": "banks",
        "products": [],
        "rates": [],
        "fees": [],
        "features": [],
        "eligibility": [],
        "constraints": [],
        "providers": [],
        "product_facts": [] if facts_sink is None else facts_sink,
        "failures": read_failures(banks_root),
        "holder_attempts": [],
        "prd_unavailable": [],
    }
    if not banks_root.exists():
        return dataset
    dataset["providers"] = load_provider_dimensions(banks_root)
    holders_root = banks_root / "_holders"
    if holders_root.exists():
        dataset["holder_attempts"] = [path.name for path in sorted(holders_root.iterdir()) if path.is_dir()]
    status = {}
    status_path = banks_root / "ingest-status.json"
    if status_path.is_file():
        if status_path.stat().st_size > 32 * 1024**2:
            raise ValueError("ingest status exceeds export metadata bound")
        status = json.loads(status_path.read_bytes())
        unavailable = [row for row in status.get('provider_states', [])
                       if row.get('state') == 'not_attempted' and row.get('prd_availability') == 'UNAVAILABLE']
        if status.get('providers_prd_unavailable') or any(
                row.get('prd_availability') == 'UNAVAILABLE' for row in status.get('provider_states', [])):
            from cdr_provider_participation_evidence import current_register
            current_register(run_root, status, run_root.name, allow_filtered=True, ingest_root=True)
        names = {row['provider_dir'] for row in unavailable}
        dataset['holder_attempts'] = [name for name in dataset['holder_attempts'] if name not in names]
        # A resume or rerun can leave holder directories from an earlier invocation.
        # When this ingest's status lists its providers, count only those it attempted;
        # providers with rows or failures are still counted by coverage_summary.
        states = [row for row in status.get('provider_states', []) if row.get('provider_dir')]
        if states:
            attempted_dirs = {row['provider_dir'] for row in states if row.get('state') != 'not_attempted'}
            dataset['holder_attempts'] = [name for name in dataset['holder_attempts'] if name in attempted_dirs]
        dataset['prd_unavailable'] = [
            {key: row[key] for key in ('provider_uid', 'provider_dir', 'brand_name', 'population_known', 'prd_availability')}
            for row in unavailable]
        final_pass = (status.get('same_day_reuse') or {}).get('final_gap_pass')
        if final_pass is not None:
            contacts = final_pass['providers_contacted']
            eligible = set(dataset['holder_attempts'])
            if (not isinstance(contacts, list) or not all(isinstance(name, str) for name in contacts)
                    or len(set(contacts)) != len(contacts) or not eligible.issuperset(contacts)
                    or final_pass.get('providers_attempted', len(contacts)) != len(contacts)):
                raise ValueError('inconsistent final gap pass provider attempts')
            dataset['same_day_attempts'] = {'retained_holders': sorted(eligible.difference(contacts))}
            dataset['holder_attempts'] = sorted(contacts)
    from cdr_tcu_balance_scope import disclosures_for_run
    disclosures = disclosures_for_run(run_root, status.get("raw_attempt_journal"))
    for path in sorted(banks_root.rglob("product-detail.json")):
        source = path.read_bytes()
        rec = inner_record(decode_product_detail(source))
        base = bank_base_row(path, banks_root, rec)
        product = {**base, "details_json": detail_json(rec)}
        from cdr_public_rates_source_capture import pricing_capture_for_path
        product['public_pricing_source_json'] = pricing_capture_for_path(source, path, banks_root, base)
        conditions = extract_rate_conditions(source, base.get('dataset', ''))
        if conditions:
            # A separate producer-owned field cannot be supplied by a CDR key.
            # Capture original pointers before clean_value compacts source arrays.
            product['rate_conditions_json'] = encode_rate_conditions(conditions).decode('utf-8')
        dataset["products"].append(product)
        first_rate = len(dataset["rates"])
        append_bank_details(dataset, base, rec, source_sha256=(hashlib.sha256(source).hexdigest()
            if pnb15_prospective and base.get("product_key") == "P&N Bank|15|TERM_DEPOSITS|TD 36-60 Mth (Qrt Int)" else ""))
        if base["provider"] == "Traditional Credit Union" and base["dataset"] == "Savings":
            from cdr_tcu_balance_scope import annotate_rates
            pricing_source = json.loads(product['public_pricing_source_json'])
            annotate_rates(dataset["rates"][first_rate:], base, rec, source, pricing_source.get('sourceUrl'),
                           run_root.name, disclosures)
        dataset["product_facts"].extend(clean_fact_rows(rec, base))
    return dataset


def read_failures(root: Path) -> List[Dict[str, Any]]:
    path = root / "failures.jsonl"
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            row = {"raw": line}
        out.append(clean_value(row))
    return out


def summary_counts(dataset: Mapping[str, Any]) -> Dict[str, int]:
    return {
        key: len(value)
        for key, value in dataset.items()
        if isinstance(value, (list, ReplayRows))
    }
