"""TCU source scope, edition binding and actual v1 asset projection."""

import gzip
import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime

import pytest

from app_payload_build import build_payload
from cdr_clean_export import parse_banks_run
from cdr_outputs import write_dashboard_cache
import cdr_tcu_balance_scope as tcu

FIXTURES = Path(__file__).parent / "fixtures/tcu-savings-2026-12-03"
FIXTURE = FIXTURES / "TCU004.json"
DAY = "2026-12-03"
NOW = DAY + "T02:00:00+00:00"
LOAN = tcu.BASE + "2021/10/Loan-Interest-Fees-and-charges-Version-2-05102021.pdf"


def example(tmp_path, monkeypatch, *, converge=False, missing=False, stale=False):
    run = tmp_path / DAY
    journal = Path("_raw-attempt-journals-v1/session")
    bodies = run / journal / "bodies"
    bodies.mkdir(parents=True)
    receipts = {}

    def store(url, data):
        digest = sha256(data).hexdigest()
        (bodies / (digest + ".body")).write_bytes(data)
        receipts[url] = {"status": 200, "body_sha256": digest, "completed_at": NOW}
        return digest

    url = tcu.DOCUMENTS["personal"][0]
    # Only this transport control substitutes bytes. Production accepts the reviewed PDF digest.
    monkeypatch.setitem(tcu.DOCUMENTS, "personal", (url, store(url, b"approved personal control")))
    links = [url, tcu.DOCUMENTS["business"][0], LOAN]
    store(tcu.INDEX, "".join(f'<a href="{link}"></a>' for link in links).encode())
    if stale:
        receipts[tcu.INDEX]["completed_at"] = "2026-12-01T01:00:00Z"
    if missing:
        receipts.pop(url)
    data = FIXTURE.read_bytes()
    if converge:
        record = json.loads(data)
        low, high = [r["tiers"][0] for r in record["data"]["depositRates"]]
        low.update(minimumValue=0, maximumValue=10000)
        high.update(minimumValue=10000)
        del high["maximumValue"]
        data = json.dumps(record).encode()
    store(tcu.CDR_BASE + "TCU004", data)
    holder = run / "banks/_holders/Traditional Credit Union"
    holder.mkdir(parents=True)
    (holder / "_register-brand.json").write_text(json.dumps({"endpoint_url": tcu.CDR_BASE.rstrip("/")}))
    directory = run / "banks/Savings/Traditional Credit Union/TCU004"
    directory.mkdir(parents=True)
    (directory / "product-detail.json").write_bytes(data)
    summary = {
        "verified": True,
        "session_id": "session",
        "path": journal.as_posix(),
        "resource_receipts": receipts,
    }
    (run / "banks/ingest-status.json").write_text(json.dumps({"raw_attempt_journal": summary}))
    return run


@pytest.mark.parametrize("converge", [False, True])
def test_retained_cdr_to_v1_assets(tmp_path, monkeypatch, converge):
    run = example(tmp_path, monkeypatch, converge=converge)
    banks = parse_banks_run(run)
    write_dashboard_cache(run / "_exports", DAY, banks)
    monkeypatch.setenv("AR_LOCAL_RBA_OFFICIAL_FETCH", "0")
    output = run / "payload"
    manifest = build_payload(run / "_exports", output, tag="app-payload-" + DAY)

    def asset(key):
        return json.loads(gzip.decompress((output / manifest["files"][key]["name"]).read_bytes()))

    core = asset("core")
    rows = core["sections"]["Savings"]["rates"]
    from app_payload_bank_rates import embed_bank_rate_history
    embed_bank_rate_history(core, run / "_exports")
    history = core["bank_rate_history"]
    spans = history["sections"]["Savings"]
    for row, tier in zip(rows, history["row_tiers"]["Savings"], strict=True):
        assert spans[tier] == [[0, 1, [float(row["rate"]) * 100]]]

    assert len(rows) == 2 and rows[0]["product_key"] in asset("details")["products"]
    low, high = (row["balance_scope_evidence"] for row in sorted(rows, key=lambda r: r["rate_index"]))
    assert low["retail"]["maximum"] == "9999.99" and high["retail"]["minimum"] == "10000"
    assert low["retail"]["effectiveFrom"] == "2025-11-01"
    if converge:
        assert low["status"] == high["status"] == "verified"
        assert low["cdr"]["maximumKind"] == "exclusive"
        assert high["cdr"]["maximumKind"] == "open"
    else:
        assert low["status"] == high["status"] == "conflict"
        assert low["maximumStatus"] == high["minimumStatus"] == "conflict"
        assert high["cdr"]["maximum"] == "0" and high["maximumStatus"] == "unverified"


@pytest.mark.parametrize("fault", ["missing", "stale", "corrupt", "foreign", "unobserved"])
def test_incomplete_independent_evidence_stays_unknown(tmp_path, monkeypatch, fault):
    run = example(tmp_path, monkeypatch, missing=fault == "missing", stale=fault == "stale")
    if fault == "corrupt":
        body = next(run.glob("_raw*/session/bodies/" + tcu.DOCUMENTS["personal"][1] + ".body"))
        body.write_bytes(b"other")
    if fault == "foreign":
        next(run.glob("banks/_holders/*/_register-brand.json")).write_text(
            '{"endpoint_url":"https://another.example"}'
        )
    if fault == "unobserved":
        next(run.glob("banks/Savings/*/*/product-detail.json")).write_bytes(FIXTURE.read_bytes() + b" ")
    evidence = [r["balance_scope_evidence"] for r in parse_banks_run(run)["rates"]]
    assert all(r["status"] == "unverified" and "retail" not in r for r in evidence)


def test_precision_and_missing_cap():
    D = tcu.decimal_value
    assert tcu.endpoint_status(D("1000"), "exclusive", D("999"), "inclusive", "whole_dollar") == "unverified"
    assert (
        tcu.endpoint_status(D("999.99"), "inclusive", D("999"), "inclusive", "whole_dollar") == "unverified"
    )
    assert tcu.endpoint_status(None, "unknown", None, "open", "cent") == "unverified"


def test_capture_uses_approved_bank_links_only_and_skips_historical_runs():
    calls = []
    links = [url for url, _ in tcu.DOCUMENTS.values()] + [LOAN]

    def request(url, headers, **kwargs):
        calls.append(url)
        return SimpleNamespace(
            status=200, body_sha256="a" * 64, text="".join(f'<a href="{v}"/>' for v in links)
        )

    now = lambda: datetime.fromisoformat(NOW)
    tcu.capture_disclosures("2000-01-01", None, now=now, request=request)
    assert calls == []
    tcu.capture_disclosures(DAY, None, now=now, request=request)
    assert calls == [tcu.INDEX, *links[:-1]]
    calls.clear()
    links.append("https://tcu.com.au/other.pdf")
    tcu.capture_disclosures(DAY, None, now=now, request=request)
    assert calls == [tcu.INDEX]


def test_all_retained_account_schedules_preserve_eligibility_and_each_quote(tmp_path, monkeypatch):
    run = example(tmp_path, monkeypatch)
    status_path = run / "banks/ingest-status.json"
    status = json.loads(status_path.read_bytes())
    summary = status["raw_attempt_journal"]
    receipts = summary["resource_receipts"]
    business_url = tcu.DOCUMENTS["business"][0]
    content = b"business document transport control"
    digest = sha256(content).hexdigest()
    monkeypatch.setitem(tcu.DOCUMENTS, "business", (business_url, digest))
    (run / summary["path"] / "bodies" / (digest + ".body")).write_bytes(content)
    receipts[business_url] = {"status": 200, "body_sha256": digest, "completed_at": NOW}
    for path in FIXTURES.glob("*.json"):
        content = path.read_bytes()
        key = path.stem
        leaf = run / "banks/Savings/Traditional Credit Union" / key
        leaf.mkdir(parents=True, exist_ok=True)
        (leaf / "product-detail.json").write_bytes(content)
        receipts[tcu.CDR_BASE + key] = {
            "status": 200,
            "body_sha256": sha256(content).hexdigest(),
            "completed_at": NOW,
        }
    status_path.write_text(json.dumps(status))
    banks = parse_banks_run(run)
    proof = [row["balance_scope_evidence"] for row in banks["rates"]]
    assert len(proof) == 24 and all("retail" in row for row in proof)
    assert sum(row["status"] == "conflict" for row in proof) == 9
    assert sum(row["status"] == "unverified" for row in proof) == 15
    student = json.loads((FIXTURES / "TCU006.json").read_bytes())["data"]
    assert tcu.reviewed_audience(student)
    student["eligibility"][0]["additionalValue"] = "17"
    assert not tcu.reviewed_audience(student)
