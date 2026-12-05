"""Enforce and report mobile payload transfer budgets.

Budgets apply to compressed/encrypted release bytes, which are the bytes a
phone actually downloads.  They deliberately fail payload packaging without
affecting the already-finalized daily ingest (Pi publication is non-fatal).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
from app_payload_optional_assets import iter_payload_assets

KIB = 1024
MIB = 1024 * KIB

MANIFEST_MAX_BYTES = 64 * KIB
# Historical catalogues are a deferred optional capability, never critical core.
# Expanded banking/non-bank capture measured 611,125 B core and 5,102,102 B
# details (2026-11-14, legacy projection only). Schema-v2 dual packing keeps
# every legacy product field and attaches `standardized` (PR #1242); the
# 2026-12-05 guarded canary details asset measured 9,513,543 B gzip
# (`quality-operation-gh-47437635487-1`, commit 6b07e514…), while the same
# catalogue's legacy-only projection stayed ~5.15 MiB. 8 MiB was therefore
# undersized for the locked dual-schema rollout on real CDR shape. 12 MiB
# keeps a finite mobile ceiling with headroom; ROLLING_TOTAL stays 16 MiB so
# core+details+search for that observation (~11.3 MiB) still fit.
#
# Core hard cap stays 1 MiB (AR-app startup-core contract). Logo-heavy editions
# measured 988,171 B (~94%) on 2026-12-05; the old trim order silently stripped
# `exact_rate_moves` before demoting artwork. Soft utilization target 80% and
# logo-first demotion live in `app_payload_core_budget.py`; omit moves only as
# last resort with an explicit manifest `core_budget` flag (synthesis P0.4).
CORE_MAX_BYTES = 1 * MIB
DETAILS_MAX_BYTES = 12 * MIB
SEARCH_INDEX_MAX_BYTES = 2 * MIB
OTHER_ASSET_MAX_BYTES = 1 * MIB
ROLLING_TOTAL_MAX_BYTES = 16 * MIB
V2_PRODUCT_HISTORY_MAX_BYTES = 8 * MIB
V2_ECONOMIC_OUTLOOK_MAX_BYTES = 1 * MIB
V2_TOTAL_MAX_BYTES = 9 * MIB
TRANSFER_SPEEDS_MBPS = (0.5, 1.0, 5.0, 20.0)


def transfer_seconds(byte_count: int, mbps: float) -> float:
    if isinstance(byte_count, bool) or not isinstance(byte_count, int) or byte_count < 0:
        raise ValueError("payload bytes must be a non-negative integer")
    if mbps <= 0:
        raise ValueError("transfer speed must be positive")
    return byte_count * 8 / (mbps * 1_000_000)


def _declared_bytes(key: str, entry: Any) -> int:
    if not isinstance(entry, Mapping):
        raise ValueError(f"payload file {key!r} is not an object")
    value = entry.get("bytes")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"payload file {key!r} bytes must be a positive integer")
    return value


def _asset_cap(key: str) -> int:
    if key == "core":
        return CORE_MAX_BYTES
    if key == "details":
        return DETAILS_MAX_BYTES
    if key == "search_index":
        return SEARCH_INDEX_MAX_BYTES
    if key == "public_rate_catalogue_index":
        from app_payload_public_rates import INDEX_COMPRESSED
        return INDEX_COMPRESSED
    if key.startswith("public_rate_catalogue_shard_"):
        from app_payload_public_rates import SHARD_COMPRESSED
        return SHARD_COMPRESSED
    if key == "bank_rate_history_ready":
        from app_payload_bank_history_ready_asset import ASSET_MAX_BYTES
        return ASSET_MAX_BYTES
    if key in ("bank_rate_history_catalogue", "bank_rate_history_catalogue_packed"):
        from app_payload_bank_history_asset import OUTER_GZIP_MAX_BYTES
        return OUTER_GZIP_MAX_BYTES
    return OTHER_ASSET_MAX_BYTES


def validate_payload_network_budget(
    manifest: Mapping[str, Any],
    *,
    manifest_bytes: int,
    asset_root: Path | None = None,
) -> dict[str, Any]:
    if manifest_bytes <= 0 or manifest_bytes > MANIFEST_MAX_BYTES:
        raise ValueError(
            f"payload manifest bytes {manifest_bytes} exceed {MANIFEST_MAX_BYTES}"
        )
    files = manifest.get("files")
    if not isinstance(files, Mapping) or "core" not in files or "details" not in files:
        raise ValueError("payload manifest must declare core and details files")

    sizes: dict[str, int] = {}
    for key, entry in iter_payload_assets(manifest):
        size = _declared_bytes(str(key), entry)
        cap = _asset_cap(str(key))
        if size > cap:
            raise ValueError(f"payload {key} bytes {size} exceed {cap}")
        if asset_root is not None:
            name = str(entry.get("name") or "")
            path = asset_root / name
            if not name or not path.is_file() or path.stat().st_size != size:
                raise ValueError(f"payload {key} local bytes do not match the manifest")
        sizes[str(key)] = size

    total = sum(sizes.values())
    if total > ROLLING_TOTAL_MAX_BYTES:
        raise ValueError(f"payload total bytes {total} exceed {ROLLING_TOTAL_MAX_BYTES}")

    critical = sizes["core"]
    current_home = critical + sizes["details"]
    deep_search = current_home + sizes.get("search_index", 0)
    journeys = {
        "critical_core": critical,
        "current_standard_home": current_home,
        "deep_search": deep_search,
        "deferred_bank_history": sizes.get("bank_rate_history_catalogue", 0),
        "deferred_bank_history_packed": sizes.get("bank_rate_history_catalogue_packed", 0),
        "deferred_bank_history_ready": sizes.get("bank_rate_history_ready", 0),
        "deferred_public_rate_catalogue": sum(value for key, value in sizes.items() if key.startswith("public_rate_catalogue_")),
        "all_declared_assets": total,
    }
    return {
        "schema_version": 1,
        "asset_bytes": sizes,
        "journeys": {
            name: {
                "bytes": byte_count,
                "seconds": {
                    f"{speed:g}_mbps": round(transfer_seconds(byte_count, speed), 3)
                    for speed in TRANSFER_SPEEDS_MBPS
                },
            }
            for name, byte_count in journeys.items()
        },
    }


def validate_v2_network_budget(
    manifest: Mapping[str, Any],
    *,
    manifest_bytes: int,
    asset_root: Path | None = None,
) -> dict[str, Any]:
    if manifest_bytes <= 0 or manifest_bytes > MANIFEST_MAX_BYTES:
        raise ValueError("manifest-v2 exceeds the network budget")
    files = manifest.get("files")
    if not isinstance(files, Mapping) or not files:
        raise ValueError("manifest-v2 must declare at least one capability")
    caps = {
        "product_history": V2_PRODUCT_HISTORY_MAX_BYTES,
        "economic_outlook": V2_ECONOMIC_OUTLOOK_MAX_BYTES,
    }
    sizes: dict[str, int] = {}
    for key, entry in files.items():
        key = str(key)
        if key not in caps:
            raise ValueError(f"manifest-v2 capability {key!r} has no network budget")
        size = _declared_bytes(key, entry)
        if size > caps[key]:
            raise ValueError(f"payload {key} bytes {size} exceed {caps[key]}")
        if asset_root is not None:
            path = asset_root / str(entry.get("name") or "")
            if not path.is_file() or path.stat().st_size != size:
                raise ValueError(f"payload {key} local bytes do not match the manifest")
        sizes[key] = size
    total = sum(sizes.values())
    if total > V2_TOTAL_MAX_BYTES:
        raise ValueError(f"payload v2 total bytes {total} exceed {V2_TOTAL_MAX_BYTES}")
    return {
        "schema_version": 1,
        "capabilities": {
            key: {
                "bytes": size,
                "seconds": {
                    f"{speed:g}_mbps": round(transfer_seconds(size, speed), 3)
                    for speed in TRANSFER_SPEEDS_MBPS
                },
            }
            for key, size in sizes.items()
        },
        "total_bytes": total,
    }
