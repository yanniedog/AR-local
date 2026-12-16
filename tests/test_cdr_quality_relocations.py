"""Use compact field extracts from 15 and 16 December retained pricing records."""
import hashlib
import json
from pathlib import Path

import pytest

from cdr_quality_accounting import audit_rows, product_rows_digest
from cdr_quality_relocations import capture_reference, previous_day_attribution

EXTRACT = json.loads((Path(__file__).parent / "fixtures" / "provider-relocations-20261216.json").read_bytes())


def _product(item):
    capture = dict(schemaVersion=1, providerId=item["holder"], sourceUrl=item["url"], sourceSha256=item["sha"],
                   record=dict(productId=item["originalId"], productCategory=item["category"]))
    row = {k: item[k] for k in ("provider", "dataset", "product_id", "category")}
    return dict(**row, public_pricing_source_json=json.dumps(capture), product_key=item["url"])


def _day(rows, day):
    return dict(**audit_rows(rows, []), key=day, run_date=day, binding={"contract_bound": True})


def _compare(old, new):
    earlier = _day(old, "2026-12-15")
    return previous_day_attribution({earlier["run_date"]: [earlier]}, _day(new, "2026-12-16"))


def _identity(item):
    raw = json.dumps([item["dataset"], item["provider"], item["product_id"]],
                     ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def test_relocations_preserve_each_mapping_and_prior_category_never_excuses_an_absence():
    old, new = zip(*EXTRACT["pairs"])
    result = _compare([_product(p) for p in (*old, EXTRACT["excluded"])], [_product(p) for p in new])
    assert len(result["relocated"]) == 37
    assert {(r["previous_identity"], r["current_identity"], r["previous_provider"], r["current_provider"],
             r["product_id"], r["dataset"], r["holder"], r["current_holder"], r["sha256"])
            for r in result["relocated"]} == {
        (_identity(x), _identity(y), x["provider"], y["provider"], x["product_id"], x["dataset"],
         x["holder"], y["holder"], x["sha"]) for x, y in EXTRACT["pairs"]}
    plenti = EXTRACT["excluded"]
    assert "out_of_scope" not in result
    assert result["unconfirmed"] == [_identity(plenti)]
    assert result["previous_category_evidence"] == [{
        "identity": _identity(plenti), "category": "BUY_NOW_PAY_LATER", "holder": plenti["holder"],
        "endpoint_sha256": hashlib.sha256(plenti["url"].encode()).hexdigest(), "sha256": plenti["sha"]}]
    assert "https:" not in json.dumps(result)


@pytest.mark.parametrize("change", ["sha", "provider_id", "url", "originalId", "duplicate", "strong", "missing"])
def test_incomplete_ambiguous_or_different_references_never_prove_continuity(change):
    x, y = EXTRACT["pairs"][0]
    alt = EXTRACT["pairs"][-1][1]
    start = [_product(x)]
    end = [_product(y)]
    if change in ("sha", "url", "originalId"):
        end = [_product({**y, change: alt[change]})]
    elif change == "provider_id":
        end = [_product(dict(y, holder=x["holder"]))]
    elif change == "strong":
        end = [_product(dict(y, holder=y["holder"].replace("provider-fallback:", "provider:")))]
    elif change == "duplicate":
        end.append(dict(end[0], provider=alt["provider"]))
    else:
        end[0].pop("public_pricing_source_json")
    result = _compare(start, end)
    assert not result["relocated"] and result["unconfirmed"] == [_identity(x)]
    assert not result["previous_category_evidence"]


def test_ambiguous_inputs_and_nonadjacent_dates_do_not_form_a_pair():
    x, y = map(_product, EXTRACT["pairs"][0])
    assert _compare([x, x], [y])["status"] == "duplicate_product_identity"
    earlier, later = _day([x], "2026-12-15"), _day([y], "2026-12-16")
    assert previous_day_attribution({"2026-12-15": [earlier, earlier]}, later)["status"] == "ambiguous_previous_generation"
    assert previous_day_attribution({"2026-12-14": [earlier]}, later)["status"] == "no_adjacent_observation"


def test_reference_is_bound_to_sqlite_and_export_comparison():
    original = _product(EXTRACT["pairs"][0][0])
    assert capture_reference(original)
    changed = dict(original, public_pricing_source_json="{}")
    assert not capture_reference(changed)
    assert product_rows_digest([original]) != product_rows_digest([changed])


def test_raw_capture_changes_are_visible_even_when_references_are_identical():
    original = _product(EXTRACT["pairs"][0][0])
    invalid = [dict(original, public_pricing_source_json=value) for value in ("{}", "{", "null")]
    assert all(not capture_reference(row) for row in invalid)
    assert len({product_rows_digest([row]) for row in invalid}) == len(invalid)
    edited = dict(original, public_pricing_source_json=original["public_pricing_source_json"] + " ")
    assert capture_reference(original) == capture_reference(edited)
    assert product_rows_digest([original]) != product_rows_digest([edited])


def test_absent_legacy_field_matches_sqlite_writer_default_only():
    row = _product(EXTRACT["pairs"][0][0])
    row.pop("public_pricing_source_json")
    original = product_rows_digest([row])
    assert original == product_rows_digest([dict(row, public_pricing_source_json="")])
    assert original != product_rows_digest([dict(row, public_pricing_source_json=None)])
    assert original != product_rows_digest([dict(row, public_pricing_source_json="{}")])


@pytest.mark.parametrize("binding", [None, {}, {"contract_bound": False}, {"contract_bound": 1}])
def test_each_source_must_have_verified_contract_binding(binding):
    x, y = map(_product, EXTRACT["pairs"][0])
    old, new = _day([x], "2026-12-15"), _day([y], "2026-12-16")
    previous = {old["run_date"]: [old]}
    assert previous_day_attribution(previous, dict(new, binding=binding)) == {"status": "current_source_unverified"}
    previous[old["run_date"]] = [dict(old, binding=binding)]
    assert previous_day_attribution(previous, new) == {"status": "previous_source_unverified"}


def test_competing_or_unselected_current_generations_never_prove_relocations():
    x, y = map(_product, EXTRACT["pairs"][0])
    old, new = _day([x], "2026-12-15"), _day([y], "2026-12-16")
    other = dict(new, key=new["key"] + "-revision")
    days = {old["run_date"]: [old], new["run_date"]: [new]}
    assert len(previous_day_attribution(days, new)["relocated"]) == 1
    days[new["run_date"]] = [new, other]
    assert previous_day_attribution(days, new) == {"status": "ambiguous_current_generation"}
    days[new["run_date"]] = [other]
    assert previous_day_attribution(days, new) == {"status": "current_selection_mismatch"}
