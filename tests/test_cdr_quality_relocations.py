"""Use compact field extracts from 15 and 16 December retained pricing records."""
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
    return dict(**audit_rows(rows, []), key=day, run_date=day)


def _compare(old, new):
    earlier = _day(old, "2026-12-15")
    return previous_day_attribution({earlier["run_date"]: [earlier]}, _day(new, "2026-12-16"))


def test_relocations_preserve_raw_coverage_and_out_of_scope_is_not_a_withdrawal():
    old, new = zip(*EXTRACT["pairs"])
    result = _compare([_product(p) for p in (*old, EXTRACT["excluded"])], [_product(p) for p in new])
    assert len(result["relocated"]) == 37
    assert {r["sha256"] for r in result["relocated"]} == {r["sha"] for r in old}
    assert len(result["out_of_scope"]) == 1
    assert result["out_of_scope"][0]["category"] == "BUY_NOW_PAY_LATER"
    assert not result["unconfirmed"]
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
    assert not result["relocated"] and len(result["unconfirmed"]) == 1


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
