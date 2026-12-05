"""Fit the critical core under its transfer cap without silent moat loss.

`exact_rate_moves` is product differentiation. Under byte pressure the trim order
is:

1. Demote embedded artwork logos to monograms.
2. Only if still over the hard cap, omit `exact_rate_moves` and return an
   explicit report so the publisher can surface a manifest flag — never a silent
   strip.

Artwork demotion is preferred over raising the download forever; the hard core
cap itself lives in ``app_payload_network_budget.CORE_MAX_BYTES``.
"""

from __future__ import annotations

import gzip
import json
from typing import Any, Mapping, MutableMapping

from app_payload_provider_avatar import provider_avatar

# Soft target: published core with moves retained should stay well under this
# fraction of CORE_MAX_BYTES on ordinary publish days (synthesis P0.4).
CORE_UTILIZATION_TARGET = 0.80


def gzip_core(obj: Any) -> bytes:
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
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


def _demote_artwork(
    core: MutableMapping[str, Any],
    *,
    available_bytes: int,
) -> tuple[dict[str, Any], bytes, int]:
    """Replace artwork logos with monograms until the wire fits or none remain."""
    brands_src = core.get("brands")
    if not isinstance(brands_src, Mapping):
        wire = gzip_core(core)
        return dict(core), wire, 0

    artwork = _artwork_names(brands_src)
    if not artwork:
        wire = gzip_core(core)
        return dict(core), wire, 0

    brands = dict(brands_src)
    compact_core = {**core, "brands": brands}
    demoted = 0
    start, batch = 0, max(1, len(artwork) // 16)
    wire = gzip_core(compact_core)
    while start < len(artwork) and len(wire) > available_bytes:
        end = min(start + batch, len(artwork))
        for name in artwork[start:end]:
            brand = brands[name]
            brands[name] = {
                **brand,
                "logo": provider_avatar(str(brand.get("short") or "?"), str(brand.get("color") or "#0b1220")),
                "logo_source": "monogram",
            }
            demoted += 1
        wire = gzip_core(compact_core)
        start, batch = end, batch * 2
    if demoted:
        print(
            f"[app_payload] core byte budget replaced {demoted} artwork entries with monograms",
            flush=True,
        )
    return compact_core, wire, demoted


def _report_for(
    working: Mapping[str, Any],
    wire: bytes,
    *,
    available_bytes: int,
    artwork_demoted: int,
    exact_rate_moves_omitted: bool,
) -> dict[str, Any]:
    target_bytes = int(available_bytes * CORE_UTILIZATION_TARGET)
    return {
        "exact_rate_moves_retained": "exact_rate_moves" in working,
        "exact_rate_moves_omitted": exact_rate_moves_omitted,
        "artwork_demoted": artwork_demoted,
        "core_bytes": len(wire),
        "core_max_bytes": available_bytes,
        "core_utilization": round(len(wire) / available_bytes, 4),
        "utilization_target_bytes": target_bytes,
        "within_utilization_target": len(wire) <= target_bytes,
    }


def fit_core_to_budget(
    core: Mapping[str, Any],
    available_bytes: int,
) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    """Return ``(core, wire, report)`` that respects ``available_bytes``.

    Trim order:

    1. If over the soft utilization target (~80%), demote artwork toward that
       target while keeping ``exact_rate_moves``.
    2. If still over the hard cap, demote any remaining artwork.
    3. Only then omit ``exact_rate_moves``, and report it so the publisher can
       set an explicit manifest flag — never a silent strip.
    """
    if not isinstance(available_bytes, int) or isinstance(available_bytes, bool) or available_bytes <= 0:
        raise ValueError("core budget must be a positive integer")

    working = dict(core)
    wire = gzip_core(working)
    demoted = 0
    target_bytes = int(available_bytes * CORE_UTILIZATION_TARGET)

    if len(wire) > target_bytes:
        working, wire, demoted = _demote_artwork(working, available_bytes=target_bytes)

    if len(wire) > available_bytes:
        more_core, more_wire, more_demoted = _demote_artwork(working, available_bytes=available_bytes)
        working, wire = more_core, more_wire
        demoted += more_demoted

    omitted = False
    if len(wire) > available_bytes and "exact_rate_moves" in working:
        # Last resort only — caller must publish this on the manifest.
        working = {key: value for key, value in working.items() if key != "exact_rate_moves"}
        wire = gzip_core(working)
        omitted = True
        print(
            "[app_payload] core byte budget omitted exact_rate_moves after artwork demotion; "
            "manifest must flag core_budget.exact_rate_moves=omitted",
            flush=True,
        )

    return working, wire, _report_for(
        working,
        wire,
        available_bytes=available_bytes,
        artwork_demoted=demoted,
        exact_rate_moves_omitted=omitted,
    )


def core_budget_manifest_entry(report: Mapping[str, Any]) -> dict[str, Any]:
    """Stable manifest field for consumers and publish-day health checks."""
    omitted = bool(report.get("exact_rate_moves_omitted"))
    return {
        "exact_rate_moves": "omitted" if omitted else "retained",
        "artwork_demoted": int(report.get("artwork_demoted") or 0),
        "core_bytes": int(report["core_bytes"]),
        "core_max_bytes": int(report["core_max_bytes"]),
        "core_utilization": report["core_utilization"],
        "utilization_target": CORE_UTILIZATION_TARGET,
        "within_utilization_target": bool(report.get("within_utilization_target")),
    }
