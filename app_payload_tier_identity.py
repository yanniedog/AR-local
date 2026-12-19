"""The v1 catalogue strips derived facts, but retains all financial descriptors."""
import json
import re
from pathlib import Path

from app_payload_common import CORE_RATE_FIELDS, compact

_PATH = Path(__file__).resolve().parent / "contracts/rate-tier-identity-v1.json"
_SPEC = json.loads(_PATH.read_text(encoding="utf-8"))
if _SPEC["version"] != 1:
    raise ValueError("Unsupported rate-tier identity version")
# source_rate_index is a current-core matching receipt. The frozen v1 history
# compiler admits only the reviewed observation vocabulary, so strip it here.
OBSERVATIONS = frozenset((*_SPEC["observationFields"], "source_rate_index"))
# Extend the frozen v1 projection without changing the reviewed fee source.
TIER_RATE_FIELDS = tuple(dict.fromkeys((*CORE_RATE_FIELDS, *_SPEC["descriptorFields"])))
_SAVINGS_FIELDS = (*TIER_RATE_FIELDS, "balance_scope_evidence")
_INTERVAL = re.compile(_SPEC["lvrInterval"])
_LVR_FIELDS = ("lvr_min", "lvr_min_inclusive", "lvr_max", "lvr_max_inclusive")


def project_core_rate(row, section):
    """Use identical financial dimensions in the current and historical projections."""
    fields = _SAVINGS_FIELDS if section == "Savings" else TIER_RATE_FIELDS
    return compact({k: row.get(k) for k in fields})


def project_history_rate(row, section):
    """Mirror the current-core evidence gate on retained and provider observations."""
    projected = project_core_rate(row, section)
    projected.pop("source_rate_index", None)
    if section == "Savings":
        from cdr_tcu_balance_scope import mark_missing_evidence
        mark_missing_evidence(projected)
    return projected


def _derived_lvr(row):
    if all(key not in row for key in _LVR_FIELDS):
        return True
    match = _INTERVAL.fullmatch(str(row.get("lvr_tier") or "").strip())
    if not match:
        return False
    op, first, second = match.groups()
    if (not op and not second) or (op == "=" and second):
        return False
    lower = 0 if op == "=" else float(first)
    upper = float(first) if op == "=" else float(second) if second else None
    if isinstance(row.get("lvr_min"), bool) or isinstance(row.get("lvr_max"), bool):
        return False
    return (row.get("lvr_min") == lower and row.get("lvr_min_inclusive") is (op in ("=", ">="))
            and (("lvr_max" not in row and "lvr_max_inclusive" not in row) if upper is None
                 else row.get("lvr_max") == upper and row.get("lvr_max_inclusive") is True))


def scalar_scope(row):
    """The reviewed history wire cannot encode nested endpoint semantics."""
    if "balance_scope_evidence" not in row:
        return True
    evidence = row["balance_scope_evidence"]
    cdr = evidence.get("cdr") if isinstance(evidence, dict) else None
    return (isinstance(cdr, dict) and row.get("balance_min") is not None and row.get("balance_max") is not None
            and cdr.get("minimum") == str(row["balance_min"]) and cdr.get("maximum") == str(row["balance_max"])
            and cdr.get("minimumKind") == "inclusive"
            and cdr.get("maximumKind") == ("unknown" if cdr["maximum"] == "0" else "inclusive"))


def product_reference(row):
    """Use the same key for provider grouping and duplicate position checks."""
    return str(row.get("product_key") or row.get("product_id") or "")


def reused_occurrences(rows):
    """Position is edition-local. A reused position cannot establish a move."""
    seen, repeated = set(), set()
    for row in rows:
        key = (product_reference(row), row.get("rate_index"))
        if not key[0] or type(key[1]) is not int:
            continue
        if key in seen:
            repeated.add(key)
        seen.add(key)
    return repeated


def comparable(row, repeated):
    product, index = product_reference(row), row.get("rate_index")
    if index is not None and (type(index) is not int or index < 1):
        return False
    return scalar_scope(row) and (not repeated or (product, index) not in repeated)


def tier_identity(row):
    result = {k: v for k, v in row.items() if k not in OBSERVATIONS}
    if "rate_structure" in row:
        source = str(row.get("ribbon_rate_structure") or row.get("ribbon_deposit_kind") or
                     row.get("rate_type") or "").strip().lower()
        if not source or str(row["rate_structure"]).strip().lower() != ("introductory" if source == "intro" else source):
            result["rate_structure"] = row["rate_structure"]
    if not _derived_lvr(row):
        result.update({k: row[k] for k in _LVR_FIELDS if k in row})
    if not scalar_scope(row):
        result["balance_scope_evidence"] = row["balance_scope_evidence"]
    return result


def tier_signature(row):
    return json.dumps(tier_identity(row),
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))
