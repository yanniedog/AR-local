"""Quality regressions use retained real public CDR evidence and structural faults."""
from __future__ import annotations

import copy
import gzip
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from app_payload_common import section_filter
from cdr_product_classification import infer_cdr_dataset
from cdr_quality_accounting import audit_rows, payload_accounting, rate_rows_digest
from cdr_quality_history import history_context
from cdr_quality_logs import audit_logs
from cdr_quality_public import _catalogue_membership, audit_public
from cdr_quality_sources import AuditIndex, contained, inventory, read_database
from pi_daily_sync import _same_payload_revision, parse_args

EVIDENCE = Path(__file__).parents[1] / "docs/evidence/backup-observation-20260911/publication"
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def public():
    core = json.loads(gzip.decompress((EVIDENCE / "v1-core.json.gz").read_bytes()))
    manifest = json.loads((EVIDENCE / "manifest.json").read_bytes())
    return core, manifest


def source_rows(core):
    # The core omits transport dataset/family columns. Reattach its declared
    # section and shipping family to test the newly explicit category guard.
    return [{**row, "dataset": section, "rate_family": "lending" if section == "Mortgage" else "deposit"}
            for section, data in core["sections"].items() for row in data["rates"]]


def test_real_business_products_do_not_enter_residential_or_deposit_sections(public):
    rows = source_rows(public[0])
    excluded = [row for row in rows if not section_filter(row["dataset"], row)]
    assert len(excluded) == 27
    assert {r["category"] for r in excluded} == {"BUSINESS_LOANS", "OVERDRAFTS", "PERS_LOANS"}
    for row in excluded:
        assert infer_cdr_dataset({"productCategory": row["category"], "name": row["product_name"]}) is None
    accounting = payload_accounting([], rows)
    assert accounting["exclusions"] == {"out_of_section_category": 27}
    assert accounting["source_rates"] == accounting["published_rates"] + accounting["excluded_rates"]


def test_rate_gap_evidence_distinguishes_excluded_rows_from_uncaptured_rates(public):
    rows = source_rows(public[0])
    row = next(row for row in rows if row["category"] == "BUSINESS_LOANS")
    key = row["product_key"]
    result = audit_rows([{"product_key": key}, {"product_key": "uncaptured"}], [row])
    assert result["excluded_rate_evidence"] == [{
        "row": 0, "dataset": row["dataset"], "provider": row["provider"],
        "product_key": key, "rate_index": row.get("rate_index"), "reason": "out_of_section_category",
    }]
    by_key = {item["product_key"]: item for item in result["products_without_published_rate_evidence"]}
    assert by_key[key]["status"] == "captured_rates_excluded"
    assert by_key["uncaptured"]["status"] == "no_captured_rate_rows"


def test_source_audit_cache_rejects_pre_evidence_results(tmp_path):
    index = AuditIndex(tmp_path / "audit.sqlite")
    identity = {"key": "source", "run_date": "2026-11-17", "fingerprint": "fingerprint"}
    try:
        index.put(identity)
        assert index.get("source", "fingerprint") is None
        fresh = {**audit_rows([], []), **identity}
        index.put(fresh)
        assert index.get("source", "fingerprint") == fresh
        index.db.execute("UPDATE audits SET version=5")
        assert index.get("source", "fingerprint") is None
    finally:
        index.close()


def test_financial_digest_detects_same_count_rate_replacement(public):
    rows = public[0]["sections"]["Mortgage"]["rates"][:2]
    changed = copy.deepcopy(rows)
    changed[0]["rate"] = rows[1]["rate"] if rows[0]["rate"] != rows[1]["rate"] else "0"
    assert rate_rows_digest(rows) != rate_rows_digest(changed)
    assert rate_rows_digest(rows) == rate_rows_digest(list(reversed(rows)))


def retained_negative_rates():
    evidence = json.loads((FIXTURES / "cdr_negative_rates_real_2026.json").read_text())
    return [{**row, "rate_family": "deposit"} for source in evidence["observations"]
            for row in source["records"]]


def test_real_negative_fx_rates_remain_valid_and_unchanged():
    rows = retained_negative_rates()
    before = copy.deepcopy(rows)
    result = audit_rows([], rows)
    assert {row["rate"] for row in rows} == {"-0.00375", "-0.00075"}
    assert result["invalid_rate_rows"] == []
    assert result["accounting"]["published_rates"] == len(rows)
    assert rows == before


@pytest.mark.parametrize("value", ["-1.234567", "-0.056", "23.456"])
def test_cdr_ratestring_standard_examples_are_valid(value):
    row = {**retained_negative_rates()[0], "rate": value}
    assert audit_rows([], [row])["invalid_rate_rows"] == []


@pytest.mark.parametrize("value", ["not-a-rate", "NaN", "Infinity", "-Infinity"])
def test_malformed_and_nonfinite_rates_still_fail(value):
    row = {**retained_negative_rates()[0], "rate": value}
    assert audit_rows([], [row])["invalid_rate_rows"] == [0]


def real_product():
    record = json.loads((FIXTURES / "canonical_domain_real_observations.json").read_text())["observations"]["bank_of_melbourne_before_rename"]
    raw = record["record"]
    return {"run_date": record["observed_at"][:10], "dataset": record["dataset"], "provider": record["provider"],
            "product_id": raw["productId"], "product_key": f"{record['provider']}|{raw['productId']}",
            "product_name": raw["name"], "details_json": json.dumps(raw), "source_file": record["source_path"]}


def test_history_ignores_capture_date_but_preserves_changed_product_details():
    product = real_product()
    earlier = audit_rows([product], [])
    later_product = {**product, "run_date": "2026-05-26", "source_file": "retained-later-copy"}
    later = audit_rows([later_product], [])
    assert earlier["products"] == later["products"]
    for result, day, key in ((earlier, "2026-05-25", "primary"), (later, "2026-05-26", "revision")):
        result.update(run_date=day, key=key, status={"by_provider": {}}, generation_id=key)
    context = history_context([earlier, later], later)
    assert context["observation_count"] == 2
    assert context["unique_products_ever"] == 1
    assert not context["products_absent_from_selected"]
    assert not context["same_day_revision_comparisons"][0]["changed_in_selected"]


def _westpac_source(public, day, generation, omitted=(), *, bound=True):
    rates = [r for r in source_rows(public[0]) if r["provider"] == "Westpac" and r["dataset"] not in omitted]
    products = {
        r["product_key"]: {k: r[k] for k in ("dataset", "provider", "product_id", "product_key")}
        for r in rates
    }
    result = audit_rows(list(products.values()), rates)
    return {**result, "run_date": day, "key": generation, "generation_id": generation,
            "binding": {"contract_bound": bound}, "status": {}, "observation_state": "partial"}


@pytest.mark.parametrize("missing_section", ["Mortgage", "Savings", "TD"])
def test_section_membership_reports_provider_still_present_elsewhere(public, missing_section):
    captured = _westpac_source(public, "2026-09-11", "primary")
    current = _westpac_source(public, "2026-09-12", "selected", (missing_section,))
    report = history_context([captured, current], current)["section_coverage"]
    comparison, = report["comparisons"]
    assert report["status"] == "COMPARED"
    assert comparison["generation_id"] == "primary"
    for section, coverage in report["current"]["sections"].items():
        if section == missing_section:
            assert coverage == {"observed_products": 0, "observed_providers": 0,
                                "source_rate_rows": 0, "eligible_rate_rows": 0}
            prior_count = comparison["sections"][section]["observed_products"]
            assert prior_count > 0
            gap, = comparison["membership_gaps"][section]
            assert gap["provider"] == "Westpac"
            assert gap["previous_products"] == prior_count
            assert gap["current_products"] == 0
            assert gap["prior_products_absent"] == prior_count
            assert gap["section_absent"] is True
            assert gap["provider_observed_other_sections"] is True
            assert gap["unexplained_absent"] == prior_count
            assert gap["expected_ledger_absent"] == 0
            assert len(gap["absent_product_ids"]) == prior_count
        else:
            assert coverage["observed_products"] > 0
            assert coverage["source_rate_rows"] > 0
            assert comparison["membership_gaps"][section] == []


def test_section_membership_reports_partial_td_product_loss(public):
    prior = _westpac_source(public, "2026-09-11", "primary")
    current = _westpac_source(public, "2026-09-12", "selected")
    one_td = next(key for key, item in current["products"].items() if item["dataset"] == "TD")
    del current["products"][one_td]  # Simulate one lost membership in the retained source.
    report = history_context([prior, current], current)["section_coverage"]
    gap, = report["comparisons"][0]["membership_gaps"]["TD"]
    assert gap["prior_products_absent"] == 1
    assert gap["current_products"] == gap["previous_products"] - 1
    assert gap["current_products"] > 0
    assert not gap["section_absent"]


@pytest.mark.parametrize("section", ["Mortgage", "Savings", "TD"])
def test_section_rate_comparison_detects_changes_without_product_membership_loss(public, section):
    prior = _westpac_source(public, "2026-09-11", "primary")
    current = _westpac_source(public, "2026-09-12", "selected")
    current["published_rate_digests"][section] = "a" * 64
    comparison = history_context([prior, current], current)["section_coverage"]["comparisons"][0]
    assert not comparison["membership_gaps"][section]
    assert comparison["rate_comparisons"][section] == {
        "source_rate_rows_delta": 0, "eligible_rate_rows_delta": 0, "eligible_rate_fingerprint_changed": True,
    }
    current["accounting"]["sections"][section]["published_rates"] -= 1
    comparison = history_context([prior, current], current)["section_coverage"]["comparisons"][0]
    assert comparison["rate_comparisons"][section]["eligible_rate_rows_delta"] == -1
    del current["accounting"]["sections"][section]["published_rates"]
    comparison = history_context([prior, current], current)["section_coverage"]["comparisons"][0]
    assert comparison["rate_comparisons"][section]["eligible_rate_rows_delta"] is None


def test_section_membership_keeps_verified_sources_separate_and_missing_days_unknown(public):
    primary = _westpac_source(public, "2026-09-11", "primary")
    revision = _westpac_source(public, "2026-09-11", "revision", ("TD",))
    legacy = _westpac_source(public, "2026-09-11", "legacy", bound=False)
    current = _westpac_source(public, "2026-09-12", "selected", ("TD",))
    report = history_context([primary, legacy, revision, current], current)["section_coverage"]
    assert report["unverified_previous_sources"] == ["legacy"]
    first, second = report["comparisons"]
    assert first["generation_id"] == "primary" and first["membership_gaps"]["TD"]
    assert second["generation_id"] == "revision" and not second["membership_gaps"]["TD"]
    later = {**current, "run_date": "2026-09-14"}
    missing = history_context([primary, legacy, revision, current, later], later)["section_coverage"]
    assert missing["status"] == "UNKNOWN"
    assert missing["previous_day"] == "2026-09-13"
    assert missing["comparisons"] == []
    assert missing["current"]["sections"]["TD"]["observed_products"] == 0


def test_read_database_is_read_only_and_recovers_retained_wal_in_private_copy(tmp_path):
    product = real_product()
    day = product["run_date"]
    db_path = tmp_path / "local-cdr.sqlite"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE runs (run_date TEXT)")
        db.execute("INSERT INTO runs VALUES (?)", (day,))
        db.execute("CREATE TABLE bank_products (" + ",".join(f"{key} TEXT" for key in product) + ")")
        db.execute("INSERT INTO bank_products VALUES (" + ",".join("?" for _ in product) + ")", list(product.values()))
        db.execute("CREATE TABLE bank_rates (run_date TEXT)")
    before = hashlib.sha256(db_path.read_bytes()).hexdigest()
    products, rates, check = read_database(tmp_path, day)
    assert products == [product] and rates == [] and check["integrity"] == "PASS"
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before
    with sqlite3.connect(db_path) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE audit_probe (value TEXT)")
        writer.commit()
        wal = tmp_path / "local-cdr.sqlite-wal"
        source_bytes = {p.name: p.read_bytes() for p in (db_path, wal)}
        copied_products, _, copied_check = read_database(tmp_path, day)
        assert copied_products == [product]
        assert copied_check["journal_mode"] == "private_copy_recovery"
        assert source_bytes == {p.name: p.read_bytes() for p in (db_path, wal)}


def test_inventory_includes_failed_and_archived_generations(tmp_path):
    expected = {"runs/2026-05-25/_exports", "runs/2026-05-25/_revisions/retry/_exports",
                "runs/2026-05-25/_failed_attempts/failure/exports/_exports", "runs-archive/2026-05-24/_exports"}
    for name in expected:
        (tmp_path / name).mkdir(parents=True)
    sources, errors = inventory(tmp_path)
    assert not errors
    assert {source["key"] for source in sources} == expected
    with pytest.raises(ValueError):
        contained(tmp_path, "../other")


def test_full_log_scan_caches_and_detects_deletion_and_truncated_json(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    raw = (FIXTURES / "cdr_failures_real_2026-09-07.json").read_bytes()
    path = logs / "historical.log"
    path.write_bytes(raw)
    bad = logs / "interrupted.jsonl"
    bad.write_text('{"status":')
    index = AuditIndex(tmp_path / "audit/index.sqlite")
    try:
        first = audit_logs(tmp_path, index)
        second = audit_logs(tmp_path, index)
        assert first["cached_files"] == 0 and second["cached_files"] == 2
        assert next(r for r in first["files"] if r["path"].endswith("interrupted.jsonl"))["invalid_jsonl_lines"] == 1
        path.unlink()
        assert audit_logs(tmp_path, index)["errors"][0]["code"] == "PREVIOUSLY_AUDITED_LOG_MISSING"
    finally:
        index.close()


@pytest.mark.parametrize("optional", [False, True])
def test_public_audit_detects_real_out_of_section_rows(public, tmp_path, optional):
    core, original = public
    manifest = copy.deepcopy(original)
    history = None
    if optional:
        from app_payload_bank_catalogue import HistoricalCatalogue, UNKNOWN
        from app_payload_bank_history_asset import encode_envelope
        from app_payload_build import _asset
        catalogue = HistoricalCatalogue([core["run_date"]])
        catalogue.observe(core["run_date"], {key: value["rates"] for key, value in core["sections"].items()},
            lambda row, section: UNKNOWN, {"kind": "published_core",
                "manifest_sha256": hashlib.sha256((EVIDENCE / "manifest.json").read_bytes()).hexdigest(),
                "core_sha256": manifest["files"]["core"]["sha256"],
                "details_sha256": manifest["files"]["details"]["sha256"]})
        history = encode_envelope(catalogue.finish(), run_date=core["run_date"],
                                  core_sha256=manifest["files"]["core"]["sha256"])
        manifest["bank_rate_history_catalogue"] = {"schema_version": 1, "file": _asset(tmp_path,
            "bank-rate-history-catalogue", core["run_date"], history,
            f"https://github.com/{manifest['repo']}/releases/download/{manifest['tag']}")}
    class Store:
        def read(self, tag, name):
            if name == "manifest.json": return json.dumps(manifest).encode()
            return (EVIDENCE / name).read_bytes()

        def read_url(self, url, limit=None):
            if optional and url == manifest["bank_rate_history_catalogue"]["file"]["url"]:
                return history
            key = next(k for k, v in manifest["files"].items() if v["url"] == url)
            return (EVIDENCE / f"v1-{key}.json.gz").read_bytes()

    details = json.loads(gzip.decompress((EVIDENCE / "v1-details.json.gz").read_bytes()))
    current = audit_rows([{"product_key": key} for key in details["products"]], source_rows(core))
    current.update(run_date=core["run_date"], contract_digest=None)
    report = audit_public(current, store=Store())
    assert report["status"] == "FAIL"
    assert {i["section"] for i in report["issues"]} == {"Mortgage", "TD"}
    assert set(report["catalogue_membership"]) == {"details", "search_index"}
    assert all(row["products"] == len(details["products"]) for row in report["catalogue_membership"].values())
    assert len(report["assets_verified"]) == (8 if optional else 7)
    if optional:
        expected = manifest["bank_rate_history_catalogue"]["file"]
        assert report["assets_verified"]["bank_rate_history_catalogue"] == {
            key: expected[key] for key in ("sha256", "bytes")}


def test_quality_recapture_requires_force_and_cannot_reuse_source():
    with pytest.raises(SystemExit):
        parse_args(["--quality-recapture"])
    with pytest.raises(SystemExit):
        parse_args(["--force", "--quality-recapture", "--resume-same-day"])
    assert parse_args(["--quality-recapture", "--force"]).quality_recapture


def test_revision_success_requires_every_asset_hash(public):
    manifest = copy.deepcopy(public[1])
    manifest["payload_revision"] = {"revision": 1, "generation_id": "bound"}
    changed = copy.deepcopy(manifest)
    changed["files"]["bank_history"]["sha256"] = "0" * 64
    assert _same_payload_revision(manifest, manifest)
    assert not _same_payload_revision(manifest, changed)


@pytest.mark.parametrize("corrupt_asset", ["details", "search_index"])
def test_catalogue_membership_detects_equal_count_substitution_without_rates(tmp_path, corrupt_asset):
    details = json.loads(gzip.decompress((EVIDENCE / "v1-details.json.gz").read_bytes()))
    search = json.loads(gzip.decompress((EVIDENCE / "v1-search_index.json.gz").read_bytes()))
    day = details["run_date"]
    keys = sorted(details["products"])
    assert keys and keys == sorted(search["products"]) and details.get("schema_version") == search.get("schema_version")
    products = [{"product_key": key} for key in keys] + [{"product_key": None}]
    current = {**audit_rows(products, []), "run_date": day}
    assert current["missing_product_keys"] == 1
    files = {}
    for asset, document in (("details", details), ("search_index", search)):
        published = copy.deepcopy(document)
        if asset == corrupt_asset:
            victim = next(iter(published["products"]))
            published["products"][victim + "-wrong"] = published["products"].pop(victim)
        path = tmp_path / f"{asset}.json.gz"
        path.write_bytes(gzip.compress(json.dumps(published, separators=(",", ":")).encode()))
        files[asset] = {"name": path.name}
    receipts, issues = _catalogue_membership(tmp_path, {"files": files}, current)
    assert {row["products"] for row in receipts.values()} == {len(keys)}
    assert [(row["asset"], row["code"]) for row in issues] == [
        (corrupt_asset, "PUBLIC_PRODUCT_MEMBERSHIP_MISMATCH"),
    ]
