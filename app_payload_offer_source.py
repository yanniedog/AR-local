"""Read retained offer bytes only from the selected observation, including after restore."""
from __future__ import annotations

import hashlib
import json
import stat
from decimal import Decimal
from pathlib import Path

from cdr_clean_export import text
from cdr_domain.public_pricing import canonical_bytes
from cdr_public_rates_cdr import capture_pricing_source

MAX_SOURCE = 32 * 1024**2


def retained_bytes(exports: Path | None, product: dict, *, offer_source=None) -> bytes | bytearray | None:
    # Never open a provider/export-supplied absolute path. Restored snapshots
    # commonly have a different prefix, and archived exports can lack raw data.
    if exports is None or exports.name != "_exports" or not product.get("source_file"):
        return None
    from cdr_quality_sources import contained, read_source_bytes

    parts = str(product["source_file"]).replace("\\", "/").split("/")
    # Both retained layouts are in use. A provider can have a single
    # product directory or a product name followed by its identity.
    candidates = [parts[-n:] for n in (5, 6) if len(parts) >= n and parts[-n] == "banks"
                  and parts[1-n] in {"Mortgage", "Savings", "TD"}
                  and parts[2-n] == product.get("provider")]
    if (len(candidates) != 1 or parts[-1] != "product-detail.json"
            or any(part in ("", ".", "..") or ":" in part or "\x00" in part for part in candidates[0])):
        raise ValueError("invalid retained offer source path")
    path = contained(exports.parent, "/".join(candidates[0]))
    try:
        info = path.lstat()
    except FileNotFoundError:
        return offer_source.retained_body(product) if offer_source is not None else None
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SOURCE:
        raise ValueError("invalid retained offer source file")
    raw = read_source_bytes(path, MAX_SOURCE)
    if len(raw) != info.st_size:
        raise ValueError("retained offer source size changed")
    return raw


def _record(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate retained offer source key")
        result[name] = value
    return result


def verified_record(product, capture, source):
    if len(source) > MAX_SOURCE or hashlib.sha256(source).hexdigest() != capture["sourceSha256"]:
        raise ValueError("offer evidence differs from retained source hash")
    envelope = json.loads(source, parse_float=Decimal, object_pairs_hook=_record)
    record = envelope.get("data", envelope)
    root = "/data" if "data" in envelope else ""
    if (not isinstance(record, dict) or root != capture["pointer"]
            or text(record.get("productId") or record.get("id")) != (product.get("product_id") or "")):
        raise ValueError("offer evidence differs from retained source identity")

    # The capture is an index, never the rate authority. Verify its projection
    # too. Pre-decimal exports can have rounded numeric bounds. Accept only
    # their exact legacy projection and still emit from the original tokens.
    expected = json.loads(capture_pricing_source(source))["record"]
    supplied = canonical_bytes(capture["record"])
    if supplied != canonical_bytes(expected):
        legacy = json.loads(source)
        original = legacy.get("data", legacy)
        if supplied != canonical_bytes({key: original[key] for key in expected}):
            raise ValueError("offer evidence differs from retained source record")
    return record
