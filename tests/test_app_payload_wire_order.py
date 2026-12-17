"""Regression tests for wire packing without changes to offer identity."""

import copy
import gzip
import json

import pytest

from app_payload_core_budget import gzip_core
from app_payload_mobile import build_search_index
from app_payload_wire_order import grouped_products


def test_detail_object_reordering_never_changes_original_pointers_or_row_order():
    identity = {"provider": "same", "productCategory": "TD"}
    common = {"displayIdentity": identity, "offerEvidence": {"entries": [2, 0, 1]}}
    details = {
        "b": dict(common, facts=[{"id": "2"}, {"id": "1"}]),
        "a": dict(common, fees=[{}, {}, {}]),
        "d": common,
        "c": dict(common, constraints=[]),
    }
    doc = {"products": details}
    original = copy.deepcopy(doc)
    wire = gzip_core(doc)
    assert list(json.loads(gzip.decompress(wire))["products"]) == ["c", "d", "b", "a"]
    assert json.loads(gzip.decompress(wire)) == original
    assert list(doc["products"]) == list(original["products"]) and doc == original
    assert gzip_core({"products": dict(reversed(details.items()))}) == wire
    limit = len(gzip.decompress(wire))
    assert gzip_core(doc, max_decoded=limit) == wire
    with pytest.raises(ValueError, match="Decoded mobile payload"):
        gzip_core(doc, max_decoded=limit - 1)


def test_search_preserves_key_lookup_and_products_without_details():
    identity = {"provider": "same", "productCategory": "TD"}
    entries = {"a": {"displayIdentity": identity, "description": "longer text"},
               "b": {"displayIdentity": identity, "description": "short"},
               "c": {"displayIdentity": {"provider": None, "productCategory": []}}}
    index = build_search_index([{"product_key": "d", "provider": "only"}],
                               entries, run_date="2026-12-17")
    assert list(index["products"]) == ["c", "d", "b", "a"]
    assert index["products"] == {"a": "longer text a", "b": "short b", "c": "c", "d": "only d"}
    assert grouped_products({"x": "text"}, {"x": None}) == {"x": "text"}


@pytest.mark.parametrize("payload", [{"products": []}, {"products": {"b": {}, "a": {}}}])
def test_legacy_encodings_are_byte_stable(payload):
    plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    assert gzip_core(payload) == gzip.compress(plain, compresslevel=9, mtime=0)
