"""Regression: preserve a verified historical Qantas brand's artwork."""
import hashlib
import json
from pathlib import Path

from app_payload_brands import build_brands, load_provider_logos
from app_payload_logo_acquisition import logo_key

ROOT = Path(__file__).resolve().parents[1]


def test_legacy_qantas_home_loans_artwork_uses_matching_cdr_endpoint():
    scope = json.loads((ROOT / "tests/fixtures/selection-scope-real-20260913.json").read_text())
    legacy, = [row for row in scope["new_status"]["provider_states"]
               if row["brand_name"] == "Qantas Money Home Loans"]
    assert legacy["identity_status"] == "derived_legacy"
    for fixture in (
        "tests/fixtures/cdr-official-single-page-2026-11-04/register.json",
        "tests/fixtures/public_rates/cdr-register-20261014.json",
    ):
        register = json.loads((ROOT / fixture).read_text())
        official, = [r for r in register["data"]
                     if r.get("productBaseUri", "") + "/cds-au/v1/banking/products"
                     == legacy["endpoint_url"]]
        assert official["brandName"] == "Qantas Money Basic/Offset Home Loans"
        assert official["dataHolderBrandId"] == "c1d2e9be-61c0-f011-aa43-00224814aa8a"
    root = ROOT / "dashboard/assets/provider-logos"
    catalog = json.loads((root / "sources.json").read_text())
    key = logo_key(official["brandName"])
    entry, = [row for row in catalog["brands"] if row["key"] == key]
    assert entry["register_id"] == official["dataHolderBrandId"]
    assert entry["source_url"] == official["logoUri"]
    assert hashlib.sha256((root / entry["file"]).read_bytes()).hexdigest() == entry["sha256"]
    names = [legacy["brand_name"], official["brandName"],
             "Qantas Money Atlas Home Loans", "Qantas Money Credit Cards"]
    brands = build_brands(names, {}, load_provider_logos(ROOT / "dashboard"))
    assert brands[names[0]]["logo_source"] == "artwork"
    assert brands[names[0]]["logo"] == brands[names[1]]["logo"]
    assert brands[names[0]]["logo"] != brands[names[2]]["logo"]
    assert brands[names[0]]["logo"] != brands[names[3]]["logo"]
