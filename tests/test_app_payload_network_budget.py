from pathlib import Path

import pytest

from app_payload_network_budget import (
    CORE_MAX_BYTES,
    DETAILS_MAX_BYTES,
    validate_payload_network_budget,
    validate_v2_network_budget,
)


def _manifest(core: int = 240_000, details: int = 3_250_000) -> dict:
    return {
        "files": {
            "core": {"name": "core.gz", "bytes": core},
            "details": {"name": "details.gz", "bytes": details},
            "search_index": {"name": "search.gz", "bytes": 800_000},
        }
    }


def test_reports_slow_network_time_for_each_user_journey() -> None:
    report = validate_payload_network_budget(_manifest(), manifest_bytes=3_000)
    assert report["journeys"]["critical_core"]["seconds"]["1_mbps"] == 1.92
    assert report["journeys"]["current_standard_home"]["seconds"]["1_mbps"] == 27.92
    assert report["journeys"]["deep_search"]["seconds"]["0.5_mbps"] == 68.64


@pytest.mark.parametrize(
    ("key", "size", "message"),
    (("core", CORE_MAX_BYTES + 1, "core bytes"), ("details", DETAILS_MAX_BYTES + 1, "details bytes")),
)
def test_rejects_payload_growth_past_compressed_byte_budget(key: str, size: int, message: str) -> None:
    manifest = _manifest()
    manifest["files"][key]["bytes"] = size
    with pytest.raises(ValueError, match=message):
        validate_payload_network_budget(manifest, manifest_bytes=3_000)


def test_complete_real_history_cannot_be_put_on_legacy_startup_path() -> None:
    # Measured Sept26 core with all 134 published dates, both history schemas.
    # Companion sizes come from the same selected immutable public manifest.
    sizes = {"core": 2_718_749, "details": 2_821_488, "search_index": 671_293,
             "history_banks": 6_504, "bank_history": 20_594,
             "bank_spread_history": 17_169, "rba_calendar": 343}
    from release_transport import OVERHEAD
    manifest = {"files": {key: {"bytes": size + OVERHEAD} for key, size in sizes.items()}}
    with pytest.raises(ValueError, match="core bytes"):
        validate_payload_network_budget(manifest, manifest_bytes=4_000)
    assert CORE_MAX_BYTES == 1024 * 1024


def test_total_budget_still_rejects_growth_even_when_each_asset_fits() -> None:
    manifest = _manifest(CORE_MAX_BYTES, DETAILS_MAX_BYTES)
    manifest["files"].update({f"optional_{i}": {"bytes": 1024 * 1024} for i in range(7)})
    with pytest.raises(ValueError, match="total bytes"):
        validate_payload_network_budget(manifest, manifest_bytes=3_000)


def test_requires_declared_bytes_to_match_local_release_assets(tmp_path: Path) -> None:
    manifest = _manifest(core=4, details=5)
    (tmp_path / "core.gz").write_bytes(b"core")
    (tmp_path / "details.gz").write_bytes(b"wrong!")
    (tmp_path / "search.gz").write_bytes(b"search")
    with pytest.raises(ValueError, match="details local bytes"):
        validate_payload_network_budget(manifest, manifest_bytes=2_000, asset_root=tmp_path)


def test_v2_history_is_on_demand_but_still_has_a_transfer_time_budget() -> None:
    report = validate_v2_network_budget(
        {"files": {"product_history": {"name": "history.gz", "bytes": 125_000}}},
        manifest_bytes=1_200,
    )
    assert report["capabilities"]["product_history"]["seconds"]["1_mbps"] == 1.0


def test_measured_expanded_current_assets_fit_without_changing_other_limits():
    from app_payload_network_budget import ROLLING_TOTAL_MAX_BYTES, SEARCH_INDEX_MAX_BYTES, OTHER_ASSET_MAX_BYTES, V2_TOTAL_MAX_BYTES
    manifest = _manifest(core=611125, details=5102102)
    manifest["files"]["search_index"]["bytes"] = 808444
    report = validate_payload_network_budget(manifest, manifest_bytes=6000)
    assert report["journeys"]["current_standard_home"]["bytes"] == 5713227
    assert CORE_MAX_BYTES == 1024**2 and DETAILS_MAX_BYTES == 12 * 1024**2
    assert ROLLING_TOTAL_MAX_BYTES == 16 * 1024**2
    assert (SEARCH_INDEX_MAX_BYTES, OTHER_ASSET_MAX_BYTES, V2_TOTAL_MAX_BYTES) == (2 * 1024**2, 1024**2, 9 * 1024**2)


# Guarded canary gh-47437635487-1 on 6b07e514… / run_date 2026-12-05 wrote
# details-2026-12-05-68b9d5a2a5ac.json.gz at this exact compressed size while
# dual-packing legacy fields + standardized schemaVersion 2. The previous
# 8 MiB details ceiling rejected it with payload details bytes … exceed 8388608.
MEASURED_DUAL_SCHEMA_DETAILS_GZ_BYTES = 9_513_543
MEASURED_DUAL_SCHEMA_CORE_GZ_BYTES = 888_596
MEASURED_DUAL_SCHEMA_SEARCH_GZ_BYTES = 909_954


def test_measured_dual_schema_canary_details_fit_under_raised_budget() -> None:
    """Real canary wire sizes from /srv/ar-local/quality-operation-gh-47437635487-1."""
    assert MEASURED_DUAL_SCHEMA_DETAILS_GZ_BYTES > 8 * 1024**2
    assert MEASURED_DUAL_SCHEMA_DETAILS_GZ_BYTES <= DETAILS_MAX_BYTES
    manifest = {
        "files": {
            "core": {"name": "core-2026-12-05-a8d8536af56e.json.gz",
                     "bytes": MEASURED_DUAL_SCHEMA_CORE_GZ_BYTES},
            "details": {"name": "details-2026-12-05-68b9d5a2a5ac.json.gz",
                        "bytes": MEASURED_DUAL_SCHEMA_DETAILS_GZ_BYTES},
            "search_index": {"name": "search-index-2026-12-05-db285de9fc9b.json.gz",
                             "bytes": MEASURED_DUAL_SCHEMA_SEARCH_GZ_BYTES},
        }
    }
    report = validate_payload_network_budget(manifest, manifest_bytes=4_000)
    assert report["asset_bytes"]["details"] == MEASURED_DUAL_SCHEMA_DETAILS_GZ_BYTES
    assert report["journeys"]["current_standard_home"]["bytes"] == (
        MEASURED_DUAL_SCHEMA_CORE_GZ_BYTES + MEASURED_DUAL_SCHEMA_DETAILS_GZ_BYTES
    )


def test_measured_dual_schema_canary_details_still_rejected_above_ceiling() -> None:
    manifest = _manifest(details=DETAILS_MAX_BYTES + 1)
    with pytest.raises(ValueError, match="details bytes"):
        validate_payload_network_budget(manifest, manifest_bytes=3_000)


def test_real_cdr_fixtures_dual_pack_legacy_and_standardized_under_raised_budget(tmp_path: Path) -> None:
    """Real CDR product-detail fixtures must keep legacy fields + standardized and pack under the ceiling."""
    import gzip
    import json

    from app_payload_detail_standardize import attach_standardized_details
    from app_payload_details import build_details

    fixtures = Path(__file__).resolve().parent / "fixtures"
    rows = []
    for rel, dataset in (
        ("amp-rate-scope-real-20260519.json", "Mortgage"),
        ("macquarie-income-real-20260519.json", "Mortgage"),
        ("alex-direct-td-real-20261128.json", "TD"),
        ("cdr-canary-2026-09-07/Police Bank-null-detail.json", "Mortgage"),
        ("cdr-canary-2026-09-07/Bank of Melbourne-null-detail.json", "Mortgage"),
        ("cdr-canary-2026-09-07/Border Bank-null-detail.json", "Savings"),
    ):
        path = fixtures / rel
        assert path.is_file(), rel
        payload = json.loads(path.read_bytes())
        record = payload["data"] if isinstance(payload.get("data"), dict) else payload
        assert isinstance(record, dict) and record.get("brand") and record.get("productId")
        brand = record["brand"]
        name = record.get("name") or record.get("productName") or "product"
        product_id = record["productId"]
        category = record.get("productCategory") or "OTHER"
        key = f"{brand}|{product_id}|{category}|{name}"
        rows.append({
            "product_key": key,
            "dataset": dataset,
            "description": record.get("description"),
            "last_updated": record.get("lastUpdated"),
            "details_json": json.dumps(record, ensure_ascii=False, separators=(",", ":")),
        })
    assert len(rows) >= 4
    details_map = build_details(rows)
    attach_standardized_details(rows, details_map)
    for pk, entry in details_map.items():
        assert "fees" in entry and "links" in entry, pk
        assert isinstance(entry.get("standardized"), dict), pk
        assert entry["standardized"].get("schemaVersion") == 2
        assert entry["standardized"].get("productKey") == pk
    body = {
        "schema_version": 1,
        "detail_schema_version": 2,
        "run_date": "2026-12-05",
        "products": details_map,
    }
    gz = gzip.compress(json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    details_path = tmp_path / "details-real-fixtures.json.gz"
    details_path.write_bytes(gz)
    assert len(gz) <= DETAILS_MAX_BYTES
    manifest = {
        "files": {
            "core": {"name": "core.gz", "bytes": 240_000},
            "details": {"name": details_path.name, "bytes": len(gz)},
        }
    }
    (tmp_path / "core.gz").write_bytes(b"x" * 240_000)
    report = validate_payload_network_budget(
        manifest, manifest_bytes=2_000, asset_root=tmp_path,
    )
    assert report["asset_bytes"]["details"] == len(gz)
