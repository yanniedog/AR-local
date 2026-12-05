"""Durable withdrawn / accounted-terminal product ID ledger for catalogue audits.

Known source withdrawals (BankVic mortgages, Bank Australia Christmas/Pension,
Defence TD ``240``) and accounted terminal detail failures (CommFCU inactive,
Bank of Sydney schema) must not be counted as unexplained catalogue bugs.

Aligns with issue #1244 classifications documented by PRs #1248 / #1249.
Does not invent CDR bodies or restore withdrawn products.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent
LEDGER_PATH = REPO_ROOT / "contracts" / "catalogue" / "withdrawn-product-ids-v1.json"

DISPOSITION_SOURCE_WITHDRAWAL = "source_withdrawal"
DISPOSITION_ACCOUNTED_TERMINAL = "accounted_terminal_upstream"
KNOWN_DISPOSITIONS = frozenset({
    DISPOSITION_SOURCE_WITHDRAWAL,
    DISPOSITION_ACCOUNTED_TERMINAL,
})
DATASETS = frozenset({"Mortgage", "Savings", "TD"})


class LedgerError(ValueError):
    """Ledger file is missing, malformed, or violates the contract."""


def ledger_path() -> Path:
    return LEDGER_PATH


@lru_cache(maxsize=1)
def load_ledger(path: Optional[str] = None) -> dict[str, Any]:
    """Load and validate the withdrawn-ID ledger from disk."""
    target = Path(path) if path else LEDGER_PATH
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise LedgerError(f"withdrawn-id ledger unreadable: {target}") from exc
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise LedgerError(f"withdrawn-id ledger is not valid JSON: {target}") from exc
    return validate_ledger(value)


def reload_ledger(path: Optional[str] = None) -> dict[str, Any]:
    """Drop the process cache and reload (tests / ops refresh)."""
    load_ledger.cache_clear()
    return load_ledger(path)


def _require_list(value: Any, field: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise LedgerError(f"{field} must be an array when present")
    return value


def _is_int_schema_version(value: Any) -> bool:
    # JSON true becomes Python True; True == 1, so exclude bool explicitly.
    return isinstance(value, int) and not isinstance(value, bool)


def validate_ledger(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise LedgerError("ledger root must be an object")
    version = value.get("schemaVersion")
    if not _is_int_schema_version(version) or version != 1:
        raise LedgerError("ledger schemaVersion must be integer 1")
    if value.get("schemaId") != "ar-local-withdrawn-product-ids-v1":
        raise LedgerError("ledger schemaId mismatch")
    _require_list(value.get("notes"), "notes")
    _require_list(value.get("sourcePrs"), "sourcePrs")
    entries = value.get("entries")
    if not isinstance(entries, list) or not entries:
        raise LedgerError("ledger entries must be a non-empty array")
    seen: set[tuple[str, str, str]] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise LedgerError(f"entries[{index}] must be an object")
        provider = str(entry.get("providerDir") or "").strip()
        product_id = str(entry.get("productId") or "").strip()
        dataset = str(entry.get("dataset") or "").strip()
        disposition = str(entry.get("disposition") or "").strip()
        if not provider or not product_id:
            raise LedgerError(f"entries[{index}] requires providerDir and productId")
        if dataset not in DATASETS:
            raise LedgerError(f"entries[{index}] dataset must be Mortgage|Savings|TD")
        if disposition not in KNOWN_DISPOSITIONS:
            raise LedgerError(f"entries[{index}] unknown disposition {disposition!r}")
        _require_list(entry.get("refs"), f"entries[{index}].refs")
        if disposition == DISPOSITION_ACCOUNTED_TERMINAL:
            category = entry.get("failureCategory")
            if not isinstance(category, str) or not category.strip():
                raise LedgerError(
                    f"entries[{index}] accounted_terminal_upstream requires failureCategory"
                )
        key = (provider, dataset, product_id)
        if key in seen:
            raise LedgerError(
                f"duplicate ledger key {provider!r}/{dataset!r}/{product_id!r}"
            )
        seen.add(key)
    return value


def iter_entries(ledger: Optional[Mapping[str, Any]] = None) -> list[dict[str, Any]]:
    doc = dict(ledger) if ledger is not None else load_ledger()
    return [dict(row) for row in doc.get("entries", []) if isinstance(row, dict)]


def entry_key(
    provider_dir: str,
    product_id: str,
    dataset: Optional[str] = None,
) -> tuple[str, str, str]:
    return (
        str(provider_dir or "").strip(),
        str(dataset or "").strip(),
        str(product_id or "").strip(),
    )


def lookup_entry(
    provider_dir: str,
    product_id: str,
    *,
    dataset: Optional[str] = None,
    ledger: Optional[Mapping[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    provider = str(provider_dir or "").strip()
    pid = str(product_id or "").strip()
    want_dataset = str(dataset or "").strip() or None
    matches: list[dict[str, Any]] = []
    for row in iter_entries(ledger):
        if str(row.get("providerDir") or "").strip() != provider:
            continue
        if str(row.get("productId") or "").strip() != pid:
            continue
        if want_dataset is not None and str(row.get("dataset") or "").strip() != want_dataset:
            continue
        matches.append(row)
    if not matches:
        return None
    if want_dataset is None and len(matches) > 1:
        # Ambiguous cross-dataset reuse without a dataset hint — refuse to guess.
        return None
    return matches[0]


def is_expected_missing(
    provider_dir: str,
    product_id: str,
    *,
    dataset: Optional[str] = None,
    ledger: Optional[Mapping[str, Any]] = None,
) -> bool:
    """True when a missing catalogue ID is an expected source withdrawal."""
    row = lookup_entry(provider_dir, product_id, dataset=dataset, ledger=ledger)
    return bool(row and row.get("disposition") == DISPOSITION_SOURCE_WITHDRAWAL)


def is_accounted_terminal_id(
    provider_dir: str,
    product_id: str,
    *,
    dataset: Optional[str] = None,
    ledger: Optional[Mapping[str, Any]] = None,
) -> bool:
    row = lookup_entry(provider_dir, product_id, dataset=dataset, ledger=ledger)
    return bool(row and row.get("disposition") == DISPOSITION_ACCOUNTED_TERMINAL)


def classify_catalogue_gap(
    provider_dir: str,
    product_id: str,
    *,
    dataset: Optional[str] = None,
    observed_failure_category: Optional[str] = None,
    ledger: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Classify one missing/error product for daily audit consumption."""
    provider = str(provider_dir or "").strip()
    pid = str(product_id or "").strip()
    row = lookup_entry(provider, pid, dataset=dataset, ledger=ledger)
    if row is None:
        return {
            "providerDir": provider,
            "productId": pid,
            "dataset": dataset,
            "expected": False,
            "disposition": "unexplained_catalogue_gap",
            "auditLabel": "bug_candidate",
        }
    disposition = str(row["disposition"])
    recorded_category = row.get("failureCategory")
    observed = (
        str(observed_failure_category).strip()
        if observed_failure_category is not None and str(observed_failure_category).strip()
        else None
    )
    if (
        disposition == DISPOSITION_ACCOUNTED_TERMINAL
        and observed is not None
        and isinstance(recorded_category, str)
        and observed != recorded_category
    ):
        return {
            "providerDir": row["providerDir"],
            "productId": row["productId"],
            "dataset": row.get("dataset"),
            "productName": row.get("productName"),
            "expected": False,
            "disposition": "failure_category_mismatch",
            "failureCategory": recorded_category,
            "observedFailureCategory": observed,
            "evidence": row.get("evidence"),
            "refs": list(row.get("refs") or []),
            "auditLabel": "bug_candidate",
        }
    return {
        "providerDir": row["providerDir"],
        "productId": row["productId"],
        "dataset": row.get("dataset"),
        "productName": row.get("productName"),
        "expected": True,
        "disposition": disposition,
        "failureCategory": recorded_category,
        "observedFailureCategory": observed,
        "evidence": row.get("evidence"),
        "refs": list(row.get("refs") or []),
        "auditLabel": (
            "expected_withdrawal"
            if disposition == DISPOSITION_SOURCE_WITHDRAWAL
            else "expected_accounted_terminal"
        ),
    }


def _gap_provider(gap: Mapping[str, Any], provider_key: str) -> str:
    for key in (
        provider_key,
        "providerDir",
        "provider_dir",
        "provider",
        "bank",
        "bank_dir_name",
    ):
        value = gap.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _gap_product(gap: Mapping[str, Any], product_key: str) -> str:
    for key in (product_key, "productId", "product_id", "pid"):
        value = gap.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def annotate_gaps(
    gaps: Iterable[Mapping[str, Any]],
    *,
    ledger: Optional[Mapping[str, Any]] = None,
    provider_key: str = "providerDir",
    product_key: str = "productId",
) -> dict[str, Any]:
    """Split a gap list into expected vs unexplained for ops/daily audit."""
    expected: list[dict[str, Any]] = []
    unexplained: list[dict[str, Any]] = []
    for gap in gaps:
        provider = _gap_provider(gap, provider_key)
        product_id = _gap_product(gap, product_key)
        dataset = gap.get("dataset") or gap.get("section") or None
        observed = (
            gap.get("failureCategory")
            or gap.get("failure_category")
            or gap.get("observedFailureCategory")
        )
        classified = classify_catalogue_gap(
            provider,
            product_id,
            dataset=str(dataset) if dataset else None,
            observed_failure_category=str(observed) if observed is not None else None,
            ledger=ledger,
        )
        classified["input"] = dict(gap)
        if classified["expected"]:
            expected.append(classified)
        else:
            unexplained.append(classified)
    return {
        "schemaVersion": 1,
        "expectedCount": len(expected),
        "unexplainedCount": len(unexplained),
        "expected": expected,
        "unexplained": unexplained,
    }


def expected_source_withdrawal_keys(
    *,
    ledger: Optional[Mapping[str, Any]] = None,
) -> frozenset[tuple[str, str]]:
    """Provider/product pairs for source withdrawals (selection unexplained filter)."""
    return frozenset(
        (str(row["providerDir"]), str(row["productId"]))
        for row in iter_entries(ledger)
        if row.get("disposition") == DISPOSITION_SOURCE_WITHDRAWAL
    )


def summary_counts(ledger: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    rows = iter_entries(ledger)
    by_disposition: dict[str, int] = {}
    by_provider: dict[str, int] = {}
    by_dataset: dict[str, int] = {}
    for row in rows:
        disposition = str(row.get("disposition") or "unknown")
        provider = str(row.get("providerDir") or "unknown")
        dataset = str(row.get("dataset") or "unknown")
        by_disposition[disposition] = by_disposition.get(disposition, 0) + 1
        by_provider[provider] = by_provider.get(provider, 0) + 1
        by_dataset[dataset] = by_dataset.get(dataset, 0) + 1
    return {
        "total": len(rows),
        "byDisposition": by_disposition,
        "byProvider": by_provider,
        "byDataset": by_dataset,
    }


def health_payload(*, ledger: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Status document for ``/api/catalogue/health`` and ingest/ops consumers."""
    try:
        doc = validate_ledger(ledger) if ledger is not None else load_ledger()
        counts = summary_counts(doc)
        entries = iter_entries(doc)
        return {
            "ok": True,
            "service": "catalogue",
            "api_base_path": "/api/catalogue",
            "served_by": "ar-local",
            "schemaId": doc.get("schemaId"),
            "schemaVersion": doc.get("schemaVersion"),
            "asOf": doc.get("asOf"),
            "sourceIssue": doc.get("sourceIssue"),
            "sourcePrs": list(doc.get("sourcePrs") or []),
            "notes": list(doc.get("notes") or []),
            "counts": counts,
            "entries": entries,
            "ledgerPath": "contracts/catalogue/withdrawn-product-ids-v1.json",
        }
    except LedgerError as exc:
        return {
            "ok": False,
            "service": "catalogue",
            "api_base_path": "/api/catalogue",
            "served_by": "ar-local",
            "error": str(exc),
        }


def health_payload_bytes(*, ledger: Optional[Mapping[str, Any]] = None) -> tuple[bytes, str]:
    body = json.dumps(
        health_payload(ledger=ledger),
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return body, "application/json; charset=utf-8"


def product_ids_for(
    provider_dir: str,
    *,
    dispositions: Optional[Sequence[str]] = None,
    dataset: Optional[str] = None,
    ledger: Optional[Mapping[str, Any]] = None,
) -> frozenset[str]:
    allowed = frozenset(dispositions) if dispositions is not None else KNOWN_DISPOSITIONS
    out: set[str] = set()
    for row in iter_entries(ledger):
        if row.get("providerDir") != provider_dir:
            continue
        if dataset is not None and row.get("dataset") != dataset:
            continue
        if row.get("disposition") not in allowed:
            continue
        out.add(str(row["productId"]))
    return frozenset(out)
