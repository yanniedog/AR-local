"""Regression for the retained historical MOVE Bank provider identity."""
import hashlib
import json
from pathlib import Path

from app_payload_brands import build_brands, load_provider_logos
from app_payload_logo_acquisition import logo_key

ROOT = Path(__file__).resolve().parents[1]


def test_legacy_move_bank_uses_existing_same_institution_artwork():
    history = json.loads((ROOT / "tests/fixtures/canonical_domain_real_observations.json").read_text(encoding="utf-8"))
    legacy = history["observations"]["move_bank_ambiguous_rates"]
    assert legacy["provider"] == "MOVE Bank"
    scope = json.loads((ROOT / "tests/fixtures/selection-scope-real-20260913.json").read_text())
    provider, = [r for r in scope["new_status"]["provider_states"] if r["brand_name"] == "MoveBank"]
    for fixture in (
        "tests/fixtures/cdr-official-single-page-2026-11-04/register.json",
        "tests/fixtures/public_rates/cdr-register-20261014.json",
    ):
        register = json.loads((ROOT / fixture).read_text())
        official, = [r for r in register["data"] if r.get("dataHolderBrandId") == "89d458be-14ae-eb11-a822-000d3a884a20"]
        assert official["brandName"] == "MoveBank"
        assert official["abn"] == "91087651090"
        assert official["acn"] == "087651090"
        assert official["productBaseUri"] + "/cds-au/v1/banking/products" == provider["endpoint_url"]
    root = ROOT / "dashboard/assets/provider-logos"
    catalog = json.loads((root / "sources.json").read_text())
    assert catalog["aliases"][logo_key(legacy["provider"])] == logo_key(official["brandName"])
    entry, = [r for r in catalog["brands"] if r["key"] == logo_key(official["brandName"])]
    assert entry["register_id"] == official["dataHolderBrandId"]
    assert entry["source_url"] == official["logoUri"]
    assert hashlib.sha256((root / entry["file"]).read_bytes()).hexdigest() == entry["sha256"]
    names = [legacy["provider"], official["brandName"]]
    brands = build_brands(names, {}, load_provider_logos(ROOT / "dashboard"))
    assert brands[names[0]]["logo_source"] == "artwork"
    assert brands[names[0]]["logo"] == brands[names[1]]["logo"]
