"""Replay unmodified public CDR responses from the 18 December 2026 observation.

Manifest SHA-256 5bf2bcadf835162775b14b264f26ccf397d8a4310edc2de6c7b76a4f79f0c81a.
The two Savings responses have no prize condition. The separate Bankwest
history regression covers real prize restrictions on the observed rates.
"""
from collections import Counter
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from app_payload_build import build_payload
from app_payload_history_projection import payable_rows, project_standard_history_rows
from app_payload_tier_identity import project_history_rate, tier_signature
from cdr_clean_export import parse_banks_run
from cdr_deposit_band_expand import _band_bounds, expandable_band_variants, source_rate_position
from cdr_outputs import rebuild_run_db, write_dashboard_cache

FIXTURES = Path(__file__).parent / "fixtures"
HASHES = {
    "eur_fccy_account": "69f35fe0903ac383085a9444897e5d1546c4594749bf674d41d4da078c86f56c",
    "gbp_fccy_account": "b313e5a0b92961fdee55821095e43d4ca60ddaede74af7cb6059c53f5f364fa4",
    "eur_term_deposit": "7a70bf3f128b63a9dcac316de091dd8542b742b865af87c3ff15ec01d089d8b8",
    "business_saver": "56d1d371a07ff6af5a5cd2ee4f549f2cf51d3d073bf455940985270c6596644f",
    "boq_smart_saver": "3a00a06b942f008b929ad3769bf0d1132a50880abbd4b135ad6640f54b95e547",
}


def response(name):
    data = (FIXTURES / "public_rates/bands-20261218" / (name + ".json")).read_bytes()
    assert hashlib.sha256(data).hexdigest() == HASHES[name]
    return data


def test_per_tier_and_overlapping_conditions_are_not_separate_whole_balance_quotes():
    steps = json.loads(response("business_saver"))["data"]["depositRates"][1]
    assert {t["rateApplicationMethod"] for t in steps["tiers"]} == {"PER_TIER"}
    assert expandable_band_variants(steps) is None
    overlap = json.loads(response("boq_smart_saver"))["data"]["depositRates"][1]
    left, right = overlap["tiers"]
    assert left["minimumValue"] == right["minimumValue"]
    assert left["maximumValue"] == right["maximumValue"]
    assert expandable_band_variants(overlap) is None


def test_zero_ceiling_is_not_unbounded():
    data = (FIXTURES / "tcu-savings-2026-12-03/TCU004.json").read_bytes()
    assert hashlib.sha256(data).hexdigest() == "48ccf128791c5ce4b4db27d89e5f34f9bd9efc84a42db4553765d9e3aaea8f44"
    tier = json.loads(data)["data"]["depositRates"][1]["tiers"][0]
    assert tier["maximumValue"] == 0 < tier["minimumValue"]
    assert _band_bounds(tier) is None


@pytest.mark.parametrize("invalid", [True, False, "01", -1, 0, 1.5, "1.0", None])
def test_reject_noncanonical_array_positions(invalid):
    assert source_rate_position({"source_rate_index": invalid}) is None


def _expected(record):
    # Read source order directly. The second TD term lists the high band first.
    entries = record["depositRates"]
    extra = len(entries)
    for index, entry in enumerate(entries, 1):
        for place, band in enumerate(entry["tiers"]):
            if place:
                extra += 1
            yield (extra if place else index, index, band["minimumValue"], band.get("maximumValue", ""),
                   entry.get("additionalValue", ""), "0" if entry["rate"] == "0.00" else entry["rate"])


def _identity(row):
    return (row["rate_index"], source_rate_position(row), row["balance_min"],
            row.get("balance_max", ""), row.get("term", ""), row["rate"])


def _asset(output, manifest, name):
    info = manifest["files"][name]
    data = (output / info["name"]).read_bytes()
    assert len(data) == info["bytes"] and hashlib.sha256(data).hexdigest() == info["sha256"]
    return json.loads(gzip.decompress(data))


def _check_delivery(run, section, banks, expected, monkeypatch):
    monkeypatch.setenv("AR_LOCAL_RBA_OFFICIAL_FETCH", "0")
    output, exports = run / "payload", run / "_exports"
    write_dashboard_cache(exports, run.name, banks)
    manifest = build_payload(exports, output, tag="app-payload-" + run.name)
    core = _asset(output, manifest, "core")
    details = _asset(output, manifest, "details")
    rows = core["sections"][section]["rates"]
    assert sorted(map(_identity, rows)) == expected
    assert len({tier_signature(row) for row in rows}) == len(expected)
    for row in rows:
        historical = project_history_rate(row, section)
        assert "source_rate_index" not in historical
        assert tier_signature(row) == tier_signature(historical)
    assert all(("source_rate_index" in row) == (row["rate_index"] != source_rate_position(row))
               for row in rows)
    evidence = details["products"][rows[0]["product_key"]]["offerEvidence"]
    assert evidence["sourceSha256"] == HASHES[rows[0]["product_id"]]
    assert evidence["schemaVersion"] == 2 and evidence["path"] == "/data/depositRates"
    assert [item[0] for item in evidence["entries"]] == list(range(evidence["count"]))
    assert {entry[0] + 1: entry[2] for entry in evidence["entries"]} == Counter(r[1] for r in expected)
    for position, _, count, tiers in evidence["entries"]:
        assert [tier[0] for tier in tiers] == list(range(count))
        bounds = [(tier[2], tier[3] if tier[1] & 2 else "") for tier in tiers]
        assert bounds == [(r[2], r[3]) for r in expected if r[1] == position + 1]


@pytest.mark.parametrize("name,section,count", [
    ("eur_fccy_account", "Savings", 6), ("gbp_fccy_account", "Savings", 6),
    ("eur_term_deposit", "TD", 4),
])
def test_original_sydney_bands_reach_sqlite_history_and_delivery(name, section, count, tmp_path, monkeypatch):
    source = response(name)
    record = json.loads(source)["data"]
    run = tmp_path / "2026-12-18"
    path = run / "banks" / section / record["brand"] / name / "product-detail.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(source)
    banks = parse_banks_run(run)
    expected = sorted(_expected(record))
    assert len(expected) == count and sorted(map(_identity, banks["rates"])) == expected
    if section == "Savings":
        assert all(r["account_class"] == "non_standard" and r["rate"] == "0" for r in banks["rates"])
    assert payable_rows(banks["products"], banks["rates"]) == banks["rates"]
    history, audit = project_standard_history_rows(banks, run.name)
    assert history == banks["rates"] and not audit["unknown"] and not audit["changes"]
    db = run / "local-cdr.sqlite"
    rebuild_run_db(db, run.name, banks)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        stored = conn.execute("SELECT balance_min, balance_max, term, rate FROM bank_rates")
        assert sorted(stored) == sorted(r[2:] for r in expected)
    _check_delivery(run, section, banks, expected, monkeypatch)
    assert path.read_bytes() == source
