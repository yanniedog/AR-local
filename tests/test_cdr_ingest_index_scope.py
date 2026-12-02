"""Real MoveBank product conflict with controlled negative cases."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import cdr_ingest_index_scope as scope
import cdr_ingest_lib as lib
import cdr_ingest_support as support
from cdr_raw_attempt_journal import RawAttemptJournal

FIXTURES = Path(__file__).parent / "fixtures" / "cdr-movebank-scope-2026-12-03"
ID = "14ec1ebc-5bca-448d-86ab-e0f541db0b64"
CATEGORY = "CRED_AND_CHRG_CARDS"


def _body(name):
    raw = (FIXTURES / f"{name}.json").read_bytes()
    expected = {
        "index": "f24950b076b23c9c490a0b3aa316b137a9719b187de94722ebea15583459482a",
        "detail": "468d1b88329a63cb6e070aac3122cc00db60c87661de9c2a5dbb9029ebbe3d7e",
    }
    assert hashlib.sha256(raw).hexdigest() == expected[name]
    return raw


@pytest.mark.parametrize(
    "case", ["verified", "mixed_index", "unknown_index", "wrong_detail_category", "wrong_detail_id", "near_midnight"],
)
def test_only_independently_excluded_movebank_conflict_has_scope_proof(tmp_path, monkeypatch, case):
    class CaptureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            if case == "near_midnight":
                return cls(2026, 12, 3, 23, 59, 59, tzinfo=tz)
            return cls(2026, 12, 3, 10, tzinfo=tz)

    monkeypatch.setattr(scope, "datetime", CaptureClock)
    index_body, detail_body = _body("index"), _body("detail")
    index_record = json.loads(index_body)
    endpoint = index_record["links"]["self"]
    products = index_record["data"]["products"]
    repeats = [row for row in products if row["productId"] == ID]
    assert len(repeats) == 2 and {r["productCategory"] for r in repeats} == {CATEGORY}
    assert repeats[0]["lastUpdated"] != repeats[1]["lastUpdated"]

    if case in {"mixed_index", "unknown_index"}:
        # A third presentation must invalidate even an earlier matching pair.
        extra = dict(repeats[1])
        if case == "mixed_index":
            extra["productCategory"] = "TERM_DEPOSITS"
        else:
            extra.pop("productCategory")
        products.append(extra)
        index_record["meta"]["totalRecords"] += 1
        index_body = json.dumps(index_record).encode("utf-8")
    if case in {"wrong_detail_category", "wrong_detail_id"}:
        detail_record = json.loads(detail_body)
        updates = ({"productCategory": "RESIDENTIAL_MORTGAGES"} if case == "wrong_detail_category"
                   else {"productId": products[0]["productId"]})
        assert products[0]["productId"] != ID
        detail_record["data"].update(updates)
        detail_body = json.dumps(detail_record).encode("utf-8")

    requests = []

    def exchange(url, headers, **_):
        is_detail = url.endswith("/" + ID)
        requests.append("scope_detail" if is_detail else "index")
        body = detail_body if is_detail else index_body
        return SimpleNamespace(
            status=200, headers={"x-v": "7" if is_detail else "5"}, body=body,
            wire_bytes=len(body), inflated_bytes=len(body), wire_sha256=hashlib.sha256(body).hexdigest(),
            peer_ip=None, redirects=(),
        )

    def usual_detail(work, *_, **__):
        requests.append(work.pid)
        return lib._DetailOutcome(True, True)

    monkeypatch.setattr(support, "request_https", exchange)
    monkeypatch.setattr(lib, "_fetch_bank_detail", usual_detail)
    journal = RawAttemptJournal(tmp_path / "attempts", "move-bank")
    lib.ingest_brand(
        {"endpoint_url": endpoint, "brand_name": "MoveBank"}, date_root=tmp_path,
        resume=False, sleep_ms=0, timeout=5, max_retries=0, max_pages=None, max_products=None,
        fetch_unknown_detail=False, bank_dir_name="MoveBank", detail_workers=1,
        log=lambda _: None, attempt_journal=journal,
    )

    folder = tmp_path / "_holders" / "MoveBank" / "_products-index"
    assert (folder / "page-0001.json").read_bytes() == index_body
    diagnostic = json.loads((folder / "diagnostics.json").read_bytes())
    brand = {"endpoint_url": endpoint, "brand_name": "MoveBank"}
    status = lib._persist_ingest_status(
        banks_root=tmp_path, run_root=tmp_path, snapshot=support.RegisterSnapshot(True, True, [], [brand], 1),
        bank_work=[(brand, "MoveBank")], attempt_journal=journal,
    )
    assert status["index_diagnostics"]["MoveBank"] == diagnostic
    assert status["provider_states"][0]["state"] == "partial"
    failures = [json.loads(line) for line in (tmp_path / "failures.jsonl").read_bytes().splitlines()]
    assert diagnostic["conflicting_duplicate_records"] == len(failures)
    assert {row["status"] for row in failures} == {"conflicting_product_identity"}
    assert {row["product_id"] for row in failures} == {ID}
    assert ID not in requests
    ordinary_products = {"Investor IO With Offset Mortgage", "Bonus Saver", "Term Deposit"}
    assert ordinary_products <= {row["name"] for row in products if row["productId"] in requests}

    if case in {"mixed_index", "unknown_index", "near_midnight"}:
        assert "scope_detail" not in requests
    else:
        assert requests[-1] == "scope_detail"
    if case == "verified":
        events = [json.loads(path.read_bytes()) for path in journal.events.glob("*.json")]
        hashes_by_phase = {event["context"]["phase"]: event["response"]["body_sha256"] for event in events}
        assert diagnostic["verified_out_of_scope_conflicts"] == [{
            "product_id": ID, "category": CATEGORY,
            "index_body_sha256s": [hashes_by_phase["products_index"]],
            "detail_body_sha256": hashes_by_phase["classification_detail"],
        }]
    else:
        assert "verified_out_of_scope_conflicts" not in diagnostic
