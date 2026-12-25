"""Apply retained restrictions to standard history and additive charges to derived prices.

Original rows and source details remain immutable. Today's restrictions are
never projected backwards onto a different day's missing or different detail.
"""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re

from cdr_clean_export import append_bank_details, bank_product_key, clean_value, normalized_rate_text, text
from cdr_deposit_band_expand import published_rate_slots, source_rate_position
from cdr_taxonomy import classify_bank_rate_row
from app_payload_retained_term import legacy_months_match, payment_change, penalty_source
from cdr_deposit_disclosures import WITHDRAWAL_PENALTY_DISPOSITION
from cdr_savings_conditions import winner_rate_evidence
from cdr_lending_disclosures import is_lending_loading
from cdr_rate_normalize import rate_divisor, unverified_lending_comparison

POLICY = "retained-winner-restrictions-and-lending-loadings-v3"
_IDENTITY = ("provider", "product_id", "category", "dataset")
_TEXT = ("rate_family", "rate_type", "application_type", "application_frequency",
         "repayment_type", "loan_purpose", "term")
_NUMBERS = ("rate", "comparison_rate", "balance_min", "balance_max")
_INVALID = object()


def identity(row):
    return "\x1f".join(str(row.get(field) or "").strip() for field in _IDENTITY)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode()).hexdigest()


def _number(value):
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else _INVALID
    except InvalidOperation:
        return _INVALID


def _matches(row, candidate):
    # Price alone cannot distinguish a restricted and an ordinary sibling.
    for field in _NUMBERS:
        left, right = _number(row.get(field)), _number(candidate.get(field))
        if left is _INVALID or right is _INVALID or left != right:
            return False
    # Older SQLite exports omit this column. When retained, even an explicit
    # blank must agree; an absent column cannot disambiguate competing tiers.
    if ('calculation_frequency' in row
            and str(row.get('calculation_frequency') or '') != str(candidate.get('calculation_frequency') or '')):
        return False
    return all(str(row.get(field) or "") == str(candidate.get(field) or "") for field in _TEXT)


def _source(product):
    raw = product.get("details_json")
    try:
        details = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return None
    product_id = product.get("product_id")
    if (not isinstance(product_id, str) or not product_id.strip()
            or not isinstance(details, Mapping) or details.get("productId") != product_id
            or not isinstance(details.get("depositRates"), list) or not details["depositRates"]
            or any(not isinstance(item, Mapping) for item in details["depositRates"])):
        return None
    return details


def _product_sources(products):
    grouped = {}
    for product in products:
        if isinstance(product, Mapping) and product.get("dataset") == "Savings":
            grouped.setdefault(str(product.get("product_key") or ""), []).append(product)
    result = {}
    for key, group in grouped.items():
        details_by_product = [_source(product) for product in group]
        # Provenance paths and JSON formatting do not change retained source
        # meaning. Conflicting identity, name or detail still cannot donate proof.
        if (any(details is None for details in details_by_product)
                or len({(identity(product), str(product.get('product_name') or ''), digest(details))
                        for product, details in zip(group, details_by_product)}) != 1):
            continue
        product, details = group[0], details_by_product[0]
        restricted = {
            published_index
            for published_index, _source_index, _item, cleaned
            in published_rate_slots(details["depositRates"], "deposit", clean_value)
            if winner_rate_evidence(cleaned)
        }
        dataset = {field: [] for field in ("rates", "fees", "features", "eligibility", "constraints")}
        append_bank_details(dataset, product, details)
        result[key] = (product, details, restricted, dataset["rates"])
    return result


def _matching_candidates(row, candidates):
    index = row.get("rate_index")
    if index not in (None, ""):
        # A retained published position is usable only with matching exported fields.
        # Falling back to source_rate_index would hide a corrupted published ordinal.
        try:
            if isinstance(index, bool) or str(int(index)) != str(index):
                return []
            candidates = [item for item in candidates if item["rate_index"] == int(index)]
        except (ValueError, TypeError, OverflowError):
            return []
    elif (source := source_rate_position(row)) is not None:
        candidates = [item for item in candidates if source_rate_position(item) == source]
    return [item for item in candidates if _matches(row, item)]


def _unknown(unknown, product_identity, note, row, reason, details=None):
    issue = unknown.setdefault(product_identity, {**note, "reason": reason, "unresolved_rows": []})
    evidence = {"row_sha256": digest(row), "reason": reason}
    if details is not None:
        evidence["details_sha256"] = digest(details)
    issue.setdefault("unresolved_rows", []).append(evidence)


class _DisclosureDepthError(ValueError):
    """A retained mortgage record cannot be safely inspected."""


def _check_depth(record):
    # Bound recursive cleaning, equality and JSON hashing, including records
    # supplied already decoded. Keep one iterator per level, regardless of width.
    stack = [iter(record.values())]
    while stack:
        for value in stack[-1]:
            if isinstance(value, (dict, list)):
                if len(stack) >= 64:
                    raise _DisclosureDepthError("Excessive retained lending disclosure depth")
                stack.append(iter(value.values() if isinstance(value, dict) else value))
                break
        else:
            stack.pop()


def _record(raw):
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except RecursionError as exc:
        raise _DisclosureDepthError("Excessive retained lending disclosure depth") from exc
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, Mapping):
        return {}
    _check_depth(parsed)
    return parsed


def _affected_lending_indices(entries):
    indexed = [(i, item) for i, item in enumerate(entries, 1) if isinstance(item, Mapping)]
    affected = {i for i, item in indexed if is_lending_loading(item)}
    suspect = {i for i, item in indexed if unverified_lending_comparison(item.get("comparisonRate"), 1)}
    if suspect and rate_divisor([item for _, item in indexed], "lending") == 1:
        affected.update(suspect)
    return affected


def _lending_detail(product):
    detail = _record(product.get("details_json"))
    raw_capture = product.get("public_pricing_source_json")
    sources = [detail]
    if raw_capture:
        record = _record(raw_capture).get("record")
        sources.append(record if isinstance(record, Mapping) else _record(record))
    marked = []
    valid = True
    for source in sources:
        rates = source.get("lendingRates")
        entries = rates if isinstance(rates, list) else []
        marked.append(_affected_lending_indices(entries))
        if (not entries or any(not isinstance(item, Mapping) for item in entries)
                or not product.get("product_id")
                or text(source.get("productId") or source.get("id")) != product["product_id"]
                or text(source.get("productCategory") or source.get("category")) != product.get("category")):
            valid = False
    affected = set().union(*marked)
    if not valid:
        return None, affected
    if affected and len(sources) > 1:
        # The cleaned detail can omit unrelated fields such as provider links.
        # Both retained representations must identify the same affected entries.
        valid = (marked[0] == marked[1]
                 and detail["lendingRates"] == clean_value(sources[1]["lendingRates"]))
    return detail if valid else None, affected


def _lending_sources(products, restricted_products):
    groups = {}
    for product in products:
        if isinstance(product, Mapping) and product.get("dataset") == "Mortgage":
            groups.setdefault(str(product.get("product_key") or ""), []).append(product)
    result = {}
    for key, group in groups.items():
        try:
            details = [_lending_detail(product) for product in group]
        except _DisclosureDepthError:
            # Never infer an ordinary price from a disclosure we could not inspect.
            restricted_products.update(identity(product) for product in group)
            result[key] = (None, None, True, [])
            continue
        affected = set().union(*(marked for _, marked in details))
        if affected:
            restricted_products.update(identity(p) for p in group)
            # A conflict must quarantine the row identity too, even if only
            # the conflicting observation contains the additive clause.
            result[key] = (None, None, affected, [])
        if not key or any(record is None for record, _ in details):
            continue
        first = group[0]
        detail = details[0][0]
        if any(identity(p) != identity(first) or p.get("product_name") != first.get("product_name")
               or record != detail for p, (record, _) in zip(group[1:], details[1:])):
            continue
        # Do not retain or recompile entire mortgage books for ordinary days.
        if not affected:
            result[key] = (identity(first), None, set(), [])
            continue
        dataset = {field: [] for field in ("rates", "fees", "features", "eligibility", "constraints")}
        append_bank_details(dataset, first, detail)
        result[key] = (identity(first), detail, affected, dataset["rates"])
    return result


def _legacy_lending_candidate(candidate, row, detail, marked):
    index = candidate["rate_index"]
    if index not in marked:
        return candidate
    original = detail["lendingRates"][index - 1]
    if is_lending_loading(original):
        # Charges have no payable price. The old amount is verified separately.
        return {**candidate, "rate": row["rate"]}
    if row.get("comparison_rate") in (None, ""):
        return candidate
    # Reproduce only the old export for the identity check. A different
    # comparison, rate or set of terms cannot use this mapping.
    value = original["comparisonRate"]
    return {**candidate, "comparison_rate": normalized_rate_text(value, 1, "lending")}


def _lending_projection(row, source, note, changes, unknown, restricted_products, seen, *, standard_only=True):
    ident = identity(row) if str(row.get("product_id") or "").strip() else "key:" + note["product_key"]
    if ((standard_only and row.get("account_class") != "standard") or row.get("rate_type") == "DISCOUNT"
            or row.get("rate") in (None, "")):
        return row
    if not source or source[0] != ident:
        if source and source[2]:
            restricted_products.add(ident)
        # Missing historical detail is common. Retain one issue per
        # product-day instead of accumulating a full receipt for every tier.
        issue = unknown.setdefault(ident, {**note, "reason": "retained_lending_detail_unavailable_or_ambiguous"})
        issue["unresolved_count"] = issue.get("unresolved_count", 0) + 1
        return row
    _, detail, marked, candidates = source
    if not marked:
        return row
    compatible = [_legacy_lending_candidate(candidate, row, detail, marked) for candidate in candidates]
    matches = _matching_candidates(row, compatible)
    if len(matches) != 1 or (ident, matches[0]["rate_index"]) in seen:
        _unknown(unknown, ident, note, row, "retained_lending_mapping_unresolved", detail)
        return row
    ordinal = matches[0]["rate_index"]
    seen.add((ident, ordinal))
    if ordinal not in marked:
        return row
    original = detail["lendingRates"][ordinal - 1]
    if not is_lending_loading(original):
        if row.get("comparison_rate") in (None, ""):
            return row
        changes.append({**note, "action": "withhold_unverified_comparison", "row_sha256": digest(row),
                        "details_sha256": digest(detail),
                        "source_rates": [{"index": ordinal, "sha256": digest(original)}]})
        return {**row, "comparison_rate": ""}
    # Accept only the charge as reported or the specific former tenfold
    # normalization. An arbitrary price cannot borrow a loading's ordinal.
    fraction = _number(detail["lendingRates"][ordinal - 1]["rate"])
    if _number(row.get("rate")) not in (fraction, fraction * 10):
        _unknown(unknown, ident, note, row, "retained_lending_amount_unresolved", detail)
        return row
    changes.append({**note, "action": "exclude_lending_loading", "row_sha256": digest(row),
                    "details_sha256": digest(detail),
                    "source_rates": [{"index": ordinal, "sha256": digest(detail["lendingRates"][ordinal - 1])}]})
    return {**row, "rate": "", "comparison_rate": "", "public_rate_disposition": "adjustment"}


class RetainedLending:
    """Keep only affected source products while streaming one selected day."""

    def __init__(self):
        self.products = []
        self.ordinary = set()
        self.size = 0

    def consume(self, product):
        if not isinstance(product, Mapping) or product.get("dataset") != "Mortgage":
            return
        key = str(product.get("product_key") or "")
        _, affected = _lending_detail(product)
        if affected:
            self.size += len(json.dumps(product, ensure_ascii=False).encode())
            self.products.append(product)
        else:
            self.ordinary.add(key)
        if self.size > 8 * 1024**2 or len(self.ordinary) + len(self.products) > 20000:
            raise ValueError("Retained lending evidence exceeds projection budget")

    def apply(self, rates):
        if not self.products:
            return rates
        restricted, changes, unknown, seen = set(), [], {}, set()
        sources = _lending_sources(self.products, restricted)
        if "" in sources or not sources.keys().isdisjoint(self.ordinary):
            raise ValueError("Ambiguous retained lending product")
        result = []
        for row in rates:
            key = str(row.get("product_key") or "")
            if row.get("dataset") == "Mortgage" and (key in sources or identity(row) in restricted):
                row = _lending_projection(row, sources.get(key), {"product_key": key},
                                          changes, unknown, restricted, seen, standard_only=False)
            result.append(row)
        if unknown:
            raise ValueError("Unresolved retained lending offer mapping")
        return result


class RetainedPayments:
    """Reuse the ingest classifier on the selected day’s retained TD disclosures."""

    def __init__(self):
        self.sources = {}
        self.size = 0

    def consume(self, product):
        if not isinstance(product, Mapping) or product.get("dataset") != "TD":
            return
        key = product.get("product_key")
        if not isinstance(key, str) or not key:
            return
        if key in self.sources:
            raise ValueError("Duplicate retained deposit product")
        if len(self.sources) >= 20000:
            raise ValueError("Retained payment product count exceeds projection budget")
        # Archive rows without a captured pricing record have no verified donor.
        fields = ("provider", "product_id", "category", "product_name", "product_key", "dataset",
                  "run_date", "description", "details_json", "public_pricing_source_json")
        source = {name: product.get(name) for name in fields}
        if not source["public_pricing_source_json"]:
            self.sources[key] = None
            return
        self.size += sum(len(x.encode()) if isinstance(x, str) else len(json.dumps(x))
                         for x in source.values())
        if self.size > 24 * 1024**2:
            raise ValueError("Retained payment evidence exceeds projection budget")
        self.sources[key] = source

    @staticmethod
    def _proof(product):
        capture = _record(product["public_pricing_source_json"])
        sha = capture.get("sourceSha256")
        source = capture.get("record")
        if (type(capture.get("schemaVersion")) is not int or capture["schemaVersion"] != 1
                or capture.get("pointer") != "/data"
                or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha)
                or not isinstance(source, Mapping)):
            return None
        detail = _record(product["details_json"])
        rates = source.get("depositRates")
        if (not isinstance(rates, list) or not rates or any(not isinstance(r, Mapping) for r in rates)
                or not all(isinstance(product.get(field), str) and product[field]
                           for field in ("provider", "product_id", "product_name", "category"))
                or bank_product_key(product) != product["product_key"]
                or any(d.get("productId") != product["product_id"]
                       or text(d.get("name")) != product["product_name"]
                       or d.get("productCategory") != product["category"] for d in (detail, source))
                or not isinstance(detail.get("depositRates"), list)
                or len(detail["depositRates"]) != len(rates)
                or any(not isinstance(a, Mapping) or not a or a != clean_value(b)
                       for a, b in zip(detail["depositRates"], rates))
                or (product["description"] and text(product["description"]) != text(detail.get("description")))):
            return None
        return detail, sha

    def apply(self, rows, *, changes=None, day=None):
        if not self.sources:
            return rows
        selected = {}
        for position, row in enumerate(rows):
            if (not isinstance(row, Mapping) or row.get("dataset") != "TD"
                    or row.get("rate_family") != "deposit" or row.get("rate_index") in (None, "")):
                continue
            key = row.get("product_key")
            if self.sources.get(key):
                selected.setdefault(key, []).append(position)
        result = list(rows)
        for key, positions in selected.items():
            product = self.sources[key]
            try:
                proof = self._proof(product)
            except _DisclosureDepthError:
                # No safe payment proof. Keep this product's original observations.
                continue
            if proof is None:
                continue
            detail, sha = proof
            candidates = {name: [] for name in ("rates", "fees", "features", "eligibility", "constraints")}
            base = {k: v for k, v in product.items() if k not in ("details_json", "public_pricing_source_json")}
            base["description"] = product["description"] or detail.get("description") or ""
            append_bank_details(candidates, base, detail)
            by_index = {item["rate_index"]: item for item in candidates["rates"]}
            seen = set()
            for place in positions:
                row = rows[place]
                updated = self._project(row, product, candidates["rates"], detail, seen, day)
                if updated is row:
                    continue
                result[place] = updated
                if changes is not None:
                    source_ordinal = source_rate_position(by_index[int(row["rate_index"])])
                    changes.append({**payment_change(row, updated, day, sha, digest(row)),
                                    "source_pointer": f"/data/depositRates/{source_ordinal - 1}"})
        return result

    @staticmethod
    def _project(row, product, candidates, detail, seen, day):
        ordinal = row["rate_index"]
        if isinstance(ordinal, bool) or not re.fullmatch("[1-9][0-9]{0,6}", str(ordinal)):
            raise ValueError("Invalid retained deposit position")
        if int(ordinal) in seen:
            raise ValueError("Duplicate retained deposit position")
        seen.add(int(ordinal))
        published = [item for item in candidates if item.get("rate_index") == int(ordinal)]
        if len(published) != 1:
            raise ValueError("Invalid retained deposit position")
        target = published[0]
        source_ordinal = source_rate_position(target)
        if source_ordinal is None or source_ordinal > len(detail["depositRates"]):
            raise ValueError("Invalid retained deposit position")
        raw_source = row.get("source_rate_index")
        if (raw_source not in (None, "")
                and (isinstance(raw_source, bool) or source_rate_position(row) != source_ordinal
                     or str(source_ordinal) != str(raw_source))):
            raise ValueError("Unresolved retained deposit payment mapping")
        item = detail["depositRates"][source_ordinal - 1]
        unchanged = (row.get("interest_payment") == target["interest_payment"]
                     and row.get("term_months") == target.get("term_months")
                     and row.get("rate") == target["rate"])
        already_excluded = (
            unchanged
            and target.get("public_rate_disposition") == WITHDRAWAL_PENALTY_DISPOSITION
            and row.get("public_rate_disposition") == WITHDRAWAL_PENALTY_DISPOSITION
        )
        penalty = False if unchanged else penalty_source(row, target, detail, source_ordinal - 1)
        original = {**target, "rate": "0"} if penalty else target
        taxonomy_ok = (row.get("taxonomy_path") == target["taxonomy_path"]
                       if already_excluded
                       else (bool(row.get("interest_payment"))
                             and row.get("taxonomy_path") == classify_bank_rate_row("TD", row, row)))
        if (identity(row) != identity(product) or row.get("product_name") != product["product_name"]
                or len({v for v in (day, product["run_date"], row.get("run_date")) if v}) > 1
                or not _matches(row, original)
                or ("account_class" in row
                    and str(row.get("account_class") or "") != str(target.get("account_class") or ""))
                or (row.get("term_months") != target.get("term_months") and not legacy_months_match(row, item))
                or (row.get("currency") and row["currency"] != item.get("currency"))
                or not taxonomy_ok):
            raise ValueError("Unresolved retained deposit payment mapping")
        if unchanged:
            return row
        fields = ("interest_payment", "term_months", "taxonomy_path")
        if penalty:
            fields += ("rate", "public_rate_disposition", "ribbon_normalized", "ribbon_rate_structure",
                       "ribbon_deposit_kind", "feature_set")
        return {**row, **{field: target[field] for field in fields}}


class RetainedPrices:
    """One projection shared by the current core, streaming history and the financial gate."""

    def __init__(self):
        self.lending = RetainedLending()
        self.payments = RetainedPayments()

    def consume(self, product):
        self.lending.consume(product)
        self.payments.consume(product)

    def apply(self, rates, *, changes=None, day=None):
        return self.payments.apply(self.lending.apply(rates), changes=changes, day=day)


def payable_rows(products, rates, *, changes=None):
    """Derive prices for v1 and quality reconciliation without changing the source."""
    projection = RetainedPrices()
    for product in products:
        projection.consume(product)
    return projection.apply(rates, changes=changes)


def project_standard_history_rows(banks, run_date):
    """Return projection copies plus evidence; unknown affected days stay gaps."""
    sources = _product_sources(banks.get("products") or [])
    # Source restriction evidence survives an incomplete flattened-rate export.
    restricted_products = {identity(product) for product, _details, restricted, _rates in sources.values()
                           if restricted}
    lending = _lending_sources(banks.get("products") or [], restricted_products)
    seen = set()
    rates, changes, unknown = [], [], {}
    for row in banks.get("rates") or []:
        if not isinstance(row, Mapping):
            continue
        if row.get("dataset") == "Mortgage":
            key = str(row.get("product_key") or "")
            rates.append(_lending_projection(row, lending.get(key), {"date": run_date, "product_key": key},
                                             changes, unknown, restricted_products, seen))
            continue
        rates.append(row)
        if row.get("dataset") != "Savings":
            continue
        key, product_identity = str(row.get("product_key") or ""), identity(row)
        source = sources.get(key)
        note = {"date": run_date, "product_key": key}
        if not source or identity(source[0]) != product_identity:
            if row.get("account_class") == "standard":
                _unknown(unknown, product_identity, note, row, "retained_detail_unavailable_or_ambiguous")
            continue
        product, details, restricted, candidates = source
        if row.get("account_class") != "standard":
            continue  # Existing exclusions are never upgraded to ordinary.
        matches = _matching_candidates(row, candidates)
        flags = {candidate["rate_index"] in restricted for candidate in matches}
        if not matches or len(flags) != 1:
            _unknown(unknown, product_identity, note, row, "retained_rate_mapping_unresolved", details)
            continue
        if flags == {True}:
            rates[-1] = {**row, "account_class": "non_standard"}
            changes.append({**note, "action": "exclude_winner_rate", "from_class": "standard",
                "to_class": "non_standard", "row_sha256": digest(row), "details_sha256": digest(details),
                "source_rates": [{"index": candidate.get("source_rate_index", candidate["rate_index"]),
                                  "sha256": digest(details["depositRates"][
                                      candidate.get("source_rate_index", candidate["rate_index"]) - 1])}
                                 for candidate in matches]})
    # V2 selects a best rate per product, so cadence and term labels have
    # no bearing on it. Check the original disclosures for standalone zeros
    # before they can become a product's apparent payable price.
    zero_products = {r.get("product_key") for r in rates if r.get("dataset") == "TD"
                     and r.get("rate") == "0" and not r.get("term")}
    if zero_products:
        payments = RetainedPayments()
        for product in banks.get("products") or []:
            if isinstance(product, Mapping) and product.get("product_key") in zero_products:
                payments.consume(product)
        corrected = []
        rates = payments.apply(rates, changes=corrected, day=run_date)
        changes.extend(corrected)
    return rates, {"changes": changes, "unknown": unknown, "restricted_products": restricted_products}
