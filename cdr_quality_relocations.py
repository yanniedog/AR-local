"""Attribute path churn to an exact CDR capture, never to a similar name or price."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import date
from urllib.parse import quote, urlsplit

from cdr_contracts import DATASETS, PROVIDER_UID_RE
from cdr_product_classification import OUT_OF_SCOPE_CATEGORIES


def capture_reference(product: dict) -> dict:
    """A missing, malformed or unrelated capture cannot explain an absence."""
    try:
        source = json.loads(product.get("public_pricing_source_json") or "null")
    except (TypeError, ValueError):
        return {}
    if not isinstance(source, dict) or type(source.get("schemaVersion")) is not int or source["schemaVersion"] != 1:
        return {}
    record = source.get("record")
    pid, category = product.get("product_id"), product.get("category")
    digest, holder, url = (source.get(k) for k in ("sourceSha256", "providerId", "sourceUrl"))
    if (not isinstance(record, dict) or product.get("dataset") not in DATASETS
            or not isinstance(pid, str) or not pid.strip() or pid != record.get("productId")
            or not isinstance(category, str) or not category.strip() or category != record.get("productCategory")
            or not isinstance(holder, str) or not PROVIDER_UID_RE.fullmatch(holder)
            or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)
            or not isinstance(url, str) or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url)):
        return {}
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.query or parsed.fragment or parsed.port not in (None, 443)
                or not parsed.path.endswith("/banking/products/" + quote(pid, safe=""))):
            return {}
    except ValueError:
        return {}
    return {"capture": {"sha256": digest, "endpoint_sha256": hashlib.sha256(url.encode()).hexdigest(),
                        "holder": holder, "category": category}}


def _key(product):
    source = product.get("capture")
    if not source:
        return None
    return product["dataset"], product["product_id"], source["category"], source["endpoint_sha256"]


def _eligible_pair(before, after):
    # Only fallback labels can move here. Distinct register IDs need independent evidence.
    a, b = before["capture"], after["capture"]
    return (before["provider"] and after["provider"] and before["provider"] != after["provider"]
            and a["sha256"] == b["sha256"] and a["holder"] != b["holder"]
            and all(ref["holder"].startswith("provider-fallback:v1:") for ref in (a, b)))


def attribute_absences(previous: dict, current: dict) -> dict:
    """Add evidence without removing a single member from the raw coverage ledger."""
    before, after = previous["products"], current["products"]
    result = {"previous": previous["key"], "current": current["key"], "relocated": [],
              "previous_category_evidence": [], "unconfirmed": []}
    counts = [Counter(_key(p) for p in rows.values()) for rows in (before, after)]
    added = {_key(after[k]): k for k in after.keys() - before.keys()}
    for old in sorted(before.keys() - after.keys()):
        product = before[old]
        key = _key(product)
        new = added.get(key)
        # History has only the earlier detail. A scope exclusion requires a
        # fresh, complete current index and the registered provider binding
        # checked by cdr_observation_scope.verified_scope_exclusions.
        if key and product["capture"]["category"] in OUT_OF_SCOPE_CATEGORIES:
            result["previous_category_evidence"].append({"identity": old, **product["capture"]})
            result["unconfirmed"].append(old)
        elif (key and new and all(c[key] == 1 for c in counts)
              and _eligible_pair(product, after[new])):
            result["relocated"].append({"previous_identity": old, "current_identity": new,
                                        "previous_provider": product["provider"],
                                        "current_provider": after[new]["provider"],
                                        "product_id": product["product_id"], "dataset": product["dataset"],
                                        "current_holder": after[new]["capture"]["holder"],
                                        **product["capture"]})
        else:
            result["unconfirmed"].append(old)
    return result


def _bound(row):
    binding = row.get("binding")
    return isinstance(binding, dict) and binding.get("contract_bound") is True


def previous_day_attribution(by_date, current):
    """Compare only unique, contract-bound observations on two adjacent dates."""
    if not current:
        return {"status": "no_selection"}
    if not _bound(current):
        return {"status": "current_source_unverified"}
    selected = by_date.get(current["run_date"], [current])
    if len(selected) != 1:
        return {"status": "ambiguous_current_generation"}
    if selected[0] != current:
        return {"status": "current_selection_mismatch"}
    earlier = [day for day in by_date if day < current["run_date"]]
    if not earlier or (date.fromisoformat(current["run_date"]) - date.fromisoformat(max(earlier))).days != 1:
        return {"status": "no_adjacent_observation"}
    candidates = by_date[max(earlier)]
    if len(candidates) != 1:
        return {"status": "ambiguous_previous_generation"}
    if not _bound(candidates[0]) or candidates[0].get("run_date") != max(earlier):
        return {"status": "previous_source_unverified"}
    if any(day.get("ambiguous_capture_identities") for day in (candidates[0], current)):
        return {"status": "duplicate_product_identity"}
    return {"status": "compared", **attribute_absences(candidates[0], current)}
