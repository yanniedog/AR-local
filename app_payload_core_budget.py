"""Fit the critical core under its transfer cap without silent moat loss.

`exact_rate_moves` is product differentiation. Under byte pressure the trim order
is:

1. Demote embedded artwork logos to monograms (only when the replacement shrinks
   compressed size).
2. If still over the hard transfer cap, **refuse** by default. An explicit
   ``require_exact_rate_moves=False`` path may omit moves and return a report so
   tests/diagnostics can assert the disposition — never a silent strip.

Artwork demotion is preferred over raising the download forever; the hard core
cap itself lives in ``app_payload_network_budget.CORE_MAX_BYTES``. Callers that
encrypt assets must pass the ARE1 envelope overhead so fitting uses transferred
bytes.
"""

from __future__ import annotations

import gzip
import json
import zlib
from typing import Any, Mapping, MutableMapping

from app_payload_provider_avatar import provider_avatar
from app_payload_wire_order import grouped_products

# Soft target: published core with moves retained should stay well under this
# fraction of CORE_MAX_BYTES on ordinary publish days (synthesis P0.4).
CORE_UTILIZATION_TARGET = 0.80


def gzip_core(obj: Any, *, max_decoded: int | None = None) -> bytes:
    # Use the same encoder for early and late detail packaging. Legacy
    # documents and search indexes can have list-shaped products.
    products = obj.get("products") if isinstance(obj, Mapping) else None
    has_evidence = isinstance(products, Mapping) and any(
        isinstance(item, Mapping) and "offerEvidence" in item for item in products.values()
    )
    if has_evidence:
        obj = {**obj, "products": grouped_products(products, products)}
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if max_decoded is not None and len(raw) > max_decoded:
        raise ValueError(f"Decoded mobile payload bytes {len(raw)} exceed {max_decoded}")
    if has_evidence:
        # Short matches across high-entropy hashes and long disclosure text
        # inflated the combined edition. Filter those matches and use smaller
        # deflate blocks, keeping the same single-member gzip contract.
        writer = zlib.compressobj(level=9, wbits=31, memLevel=6, strategy=zlib.Z_FILTERED)
        return writer.compress(raw) + writer.flush()
    return gzip.compress(raw, compresslevel=9, mtime=0)


def _artwork_names(brands: Mapping[str, Any]) -> list[str]:
    return sorted(
        (
            name
            for name, brand in brands.items()
            if isinstance(brand, Mapping) and brand.get("logo_source") == "artwork"
        ),
        key=lambda name: (-len(str(brands[name].get("logo") or "")), name),
    )


def _monogram_brand(brand: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **brand,
        "logo": provider_avatar(
            str(brand.get("short") or "?"),
            str(brand.get("color") or "#0b1220"),
        ),
        "logo_source": "monogram",
    }


def _demote_artwork(
    core: MutableMapping[str, Any],
    *,
    available_bytes: int,
    max_decoded: int | None,
) -> tuple[dict[str, Any], bytes, int]:
    """Replace artwork with monograms only when the gzip wire shrinks."""
    brands_src = core.get("brands")
    if not isinstance(brands_src, Mapping):
        wire = gzip_core(core, max_decoded=max_decoded)
        return dict(core), wire, 0

    artwork = _artwork_names(brands_src)
    if not artwork:
        wire = gzip_core(core, max_decoded=max_decoded)
        return dict(core), wire, 0

    brands = dict(brands_src)
    compact_core = {**core, "brands": brands}
    demoted = 0
    start, batch = 0, max(1, len(artwork) // 16)
    wire = gzip_core(compact_core, max_decoded=max_decoded)
    while start < len(artwork) and len(wire) > available_bytes:
        end = min(start + batch, len(artwork))
        names = artwork[start:end]
        snapshot = {name: brands[name] for name in names}
        for name in names:
            brands[name] = _monogram_brand(brands[name])
        candidate = gzip_core(compact_core, max_decoded=max_decoded)
        if len(candidate) < len(wire):
            wire = candidate
            demoted += len(names)
            start, batch = end, batch * 2
            continue
        for name, brand in snapshot.items():
            brands[name] = brand
        for name in names:
            if len(wire) <= available_bytes:
                break
            previous = brands[name]
            brands[name] = _monogram_brand(previous)
            candidate = gzip_core(compact_core, max_decoded=max_decoded)
            if len(candidate) < len(wire):
                wire = candidate
                demoted += 1
            else:
                brands[name] = previous
        start, batch = end, max(1, batch // 2)
    if demoted:
        print(
            f"[app_payload] core byte budget replaced {demoted} artwork entries with monograms",
            flush=True,
        )
    return compact_core, wire, demoted


def _moves_disposition(*, had_moves: bool, omitted: bool, retained: bool) -> str:
    if omitted:
        return "omitted"
    if retained:
        return "retained"
    if had_moves:
        return "omitted"
    return "absent"


def _report_for(
    working: Mapping[str, Any],
    wire: bytes,
    *,
    available_bytes: int,
    transfer_overhead: int,
    artwork_demoted: int,
    exact_rate_moves_omitted: bool,
    had_moves: bool,
) -> dict[str, Any]:
    transferred = len(wire) + transfer_overhead
    target_bytes = int(available_bytes * CORE_UTILIZATION_TARGET)
    retained = "exact_rate_moves" in working
    disposition = _moves_disposition(
        had_moves=had_moves, omitted=exact_rate_moves_omitted, retained=retained
    )
    return {
        "exact_rate_moves_retained": retained,
        "exact_rate_moves_omitted": exact_rate_moves_omitted,
        "exact_rate_moves_disposition": disposition,
        "exact_rate_moves_present_in_input": had_moves,
        "artwork_demoted": artwork_demoted,
        "gzip_bytes": len(wire),
        "transfer_overhead": transfer_overhead,
        "core_bytes": transferred,
        "core_max_bytes": available_bytes,
        "core_utilization": round(transferred / available_bytes, 4),
        "utilization_target_bytes": target_bytes,
        "within_utilization_target": transferred <= target_bytes,
    }


def fit_core_to_budget(
    core: Mapping[str, Any],
    available_bytes: int,
    *,
    transfer_overhead: int = 0,
    require_exact_rate_moves: bool = True,
    max_decoded: int | None = None,
) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    """Return ``(core, wire, report)`` that respects transferred ``available_bytes``.

    ``transfer_overhead`` is added to gzip wire size for budget math (ARE1 envelope
    when packaging encrypted assets). Trim order:

    1. If over the soft utilization target (~80%), demote artwork toward that
       target while keeping ``exact_rate_moves`` (skip replacements that grow).
    2. If still over the hard transfer cap, demote any remaining artwork.
    3. If still over budget with moves present: raise when
       ``require_exact_rate_moves`` (default, publish path); otherwise omit moves
       and report ``omitted`` for diagnostics — never a silent strip.
    """
    if not isinstance(available_bytes, int) or isinstance(available_bytes, bool) or available_bytes <= 0:
        raise ValueError("core budget must be a positive integer")
    if (
        not isinstance(transfer_overhead, int)
        or isinstance(transfer_overhead, bool)
        or transfer_overhead < 0
    ):
        raise ValueError("transfer overhead must be a non-negative integer")
    if type(require_exact_rate_moves) is not bool:
        raise ValueError("require_exact_rate_moves must be a bool")
    payload_budget = available_bytes - transfer_overhead
    if payload_budget <= 0:
        raise ValueError("transfer overhead leaves no room for core gzip bytes")

    had_moves = "exact_rate_moves" in core
    working = dict(core)
    wire = gzip_core(working, max_decoded=max_decoded)
    demoted = 0
    target_payload = max(1, int(available_bytes * CORE_UTILIZATION_TARGET) - transfer_overhead)

    if len(wire) > target_payload:
        working, wire, demoted = _demote_artwork(
            working, available_bytes=target_payload, max_decoded=max_decoded
        )

    if len(wire) > payload_budget:
        more_core, more_wire, more_demoted = _demote_artwork(
            working, available_bytes=payload_budget, max_decoded=max_decoded
        )
        working, wire = more_core, more_wire
        demoted += more_demoted

    omitted = False
    if len(wire) > payload_budget and "exact_rate_moves" in working:
        if require_exact_rate_moves:
            raise ValueError(
                "core byte budget would omit exact_rate_moves after artwork demotion; "
                "refuse publish (externalize logos or raise CORE_MAX_BYTES)"
            )
        # Diagnostic / explicit opt-out only — caller must surface core_budget.
        working = {key: value for key, value in working.items()
                   if key not in ("exact_rate_moves", "exact_rate_move_encoding")}
        wire = gzip_core(working, max_decoded=max_decoded)
        omitted = True
        print(
            "[app_payload] core byte budget omitted exact_rate_moves after artwork demotion; "
            "manifest must flag core_budget.exact_rate_moves=omitted",
            flush=True,
        )

    if len(wire) > payload_budget:
        raise ValueError(
            f"core gzip bytes {len(wire)} (+{transfer_overhead} transfer overhead) "
            f"still exceed payload budget {payload_budget} after artwork demotion"
            + (" and exact_rate_moves omission" if omitted else "")
        )

    return working, wire, _report_for(
        working,
        wire,
        available_bytes=available_bytes,
        transfer_overhead=transfer_overhead,
        artwork_demoted=demoted,
        exact_rate_moves_omitted=omitted,
        had_moves=had_moves,
    )


def core_budget_manifest_entry(report: Mapping[str, Any]) -> dict[str, Any]:
    """Stable manifest field for consumers and publish-day health checks."""
    disposition = str(
        report.get("exact_rate_moves_disposition")
        or _moves_disposition(
            had_moves=bool(report.get("exact_rate_moves_present_in_input")),
            omitted=bool(report.get("exact_rate_moves_omitted")),
            retained=bool(report.get("exact_rate_moves_retained")),
        )
    )
    return {
        "exact_rate_moves": disposition,
        "artwork_demoted": int(report.get("artwork_demoted") or 0),
        "core_bytes": int(report["core_bytes"]),
        "gzip_bytes": int(report.get("gzip_bytes") or report["core_bytes"]),
        "transfer_overhead": int(report.get("transfer_overhead") or 0),
        "core_max_bytes": int(report["core_max_bytes"]),
        # The app hashes the entire manifest using safe integer JSON numbers.
        # Keep ratios in the private report and bind the exact byte threshold.
        "utilization_target_bytes": int(report["utilization_target_bytes"]),
        "within_utilization_target": bool(report.get("within_utilization_target")),
    }
