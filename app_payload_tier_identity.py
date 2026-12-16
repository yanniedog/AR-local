"""The v1 catalogue strips derived facts, but retains all financial descriptors."""
import json
import re
from pathlib import Path

_PATH = Path(__file__).resolve().parent / "contracts/rate-tier-identity-v1.json"
_SPEC = json.loads(_PATH.read_text(encoding="utf-8"))
if _SPEC["version"] != 1:
    raise ValueError("Unsupported rate-tier identity version")
OBSERVATIONS = frozenset(_SPEC["observationFields"])
_INTERVAL = re.compile(_SPEC["lvrInterval"])
_LVR_FIELDS = ("lvr_min", "lvr_min_inclusive", "lvr_max", "lvr_max_inclusive")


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


def _derived_balance(row):
    if "balance_scope_evidence" not in row:
        return True
    evidence = row["balance_scope_evidence"]
    cdr = evidence.get("cdr") if isinstance(evidence, dict) else None
    return (isinstance(cdr, dict) and row.get("balance_min") is not None and row.get("balance_max") is not None
            and cdr.get("minimum") == str(row["balance_min"]) and cdr.get("maximum") == str(row["balance_max"])
            and cdr.get("minimumKind") == "inclusive"
            and cdr.get("maximumKind") == ("unknown" if cdr["maximum"] == "0" else "inclusive"))


def tier_identity(row):
    result = {k: v for k, v in row.items() if k not in OBSERVATIONS}
    if "rate_structure" in row:
        source = str(row.get("ribbon_rate_structure") or row.get("ribbon_deposit_kind") or
                     row.get("rate_type") or "").strip().lower()
        if not source or str(row["rate_structure"]).strip().lower() != ("introductory" if source == "intro" else source):
            result["rate_structure"] = row["rate_structure"]
    if not _derived_lvr(row):
        result.update({k: row[k] for k in _LVR_FIELDS if k in row})
    if not _derived_balance(row):
        result["balance_scope_evidence"] = row["balance_scope_evidence"]
    return result
