"""Tamper-evidence + continuity verification for the permanent CDR ledger.

Exercises cdr_ledger_integrity over synthetic daily partitions: a clean chain
verifies, and every corruption mode (changed bytes, missing manifest, broken
chain link, fabricated gap) is detected.
"""

import json

import pytest

import cdr_ledger_integrity as li

EPOCH = "2026-05-13"
TODAY = "2026-05-16"  # dates: 13, 14 (gap), 15, 16
GAPS = ("2026-05-14",)


def make_partition(runs_root, date, rates=5, sqlite_bytes=b"db-bytes"):
    export_root = runs_root / date / "_exports"
    export_root.mkdir(parents=True, exist_ok=True)
    (export_root / "local-cdr.sqlite").write_bytes(sqlite_bytes)
    cache = export_root / "dashboard-cache"
    cache.mkdir(exist_ok=True)
    (cache / "latest.json").write_text(
        json.dumps({"run_date": date, "banks_counts": {"rates": rates}}), encoding="utf-8"
    )
    return export_root


def write_marker(state_dir, date, rates=5):
    # Mirrors cdr_daily.marker_path: a finalized day has a trusted <date>.done.json.
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / f"{date}.done.json").write_text(
        json.dumps({"run_date": date, "banks_counts": {"rates": rates}}), encoding="utf-8"
    )


def finalize_day(runs_root, state_dir, date, rates=5):
    make_partition(runs_root, date, rates=rates)
    write_marker(state_dir, date, rates=rates)


def seed_ledger(tmp_path):
    runs = tmp_path / "runs"
    state = tmp_path / "state"
    for date in ("2026-05-13", "2026-05-15", "2026-05-16"):
        finalize_day(runs, state, date)
    # 2026-05-14 is a known gap: deliberately no partition.
    return runs, state


def test_iter_ledger_dates_inclusive():
    assert list(li.iter_ledger_dates("2026-05-13", "2026-05-16")) == [
        "2026-05-13", "2026-05-14", "2026-05-15", "2026-05-16",
    ]


def test_build_then_verify_is_clean(tmp_path):
    runs, state = seed_ledger(tmp_path)
    summary = li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    assert summary["written"] == ["2026-05-13", "2026-05-15", "2026-05-16"]
    assert summary["gaps"] == ["2026-05-14"]
    report = li.verify_chain(runs, state, EPOCH, TODAY, GAPS)
    assert report["ok"] is True, report["findings"]
    assert report["checked"] == 4
    # The gap got an explicit gap manifest, not fabricated content.
    gap_manifest = json.loads(li.manifest_path(state, "2026-05-14").read_text())
    assert gap_manifest["gap"] is True and gap_manifest["files"] == []


def test_detects_changed_partition_bytes(tmp_path):
    runs, state = seed_ledger(tmp_path)
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    # Mutate a finalized partition after the baseline was taken.
    (runs / "2026-05-15" / "_exports" / "local-cdr.sqlite").write_bytes(b"tampered")
    report = li.verify_chain(runs, state, EPOCH, TODAY, GAPS)
    assert report["ok"] is False
    assert {"date": "2026-05-15", "issue": "CHANGED"} in report["findings"]


def test_detects_missing_manifest(tmp_path):
    runs, state = seed_ledger(tmp_path)
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    li.manifest_path(state, "2026-05-15").unlink()
    report = li.verify_chain(runs, state, EPOCH, TODAY, GAPS)
    issues = {(f["date"], f["issue"]) for f in report["findings"]}
    assert ("2026-05-15", "MISSING_MANIFEST") in issues
    assert report["ok"] is False


def test_detects_broken_chain_link(tmp_path):
    runs, state = seed_ledger(tmp_path)
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    path = li.manifest_path(state, "2026-05-15")
    record = json.loads(path.read_text())
    record["prev_sha"] = "deadbeef"
    path.write_text(json.dumps(record), encoding="utf-8")
    report = li.verify_chain(runs, state, EPOCH, TODAY, GAPS)
    issues = {(f["date"], f["issue"]) for f in report["findings"]}
    assert ("2026-05-15", "BROKEN_CHAIN") in issues


def test_detects_fabricated_gap(tmp_path):
    runs, state = seed_ledger(tmp_path)
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    # Someone drops current data under the 2026-05-14 gap.
    make_partition(runs, "2026-05-14")
    report = li.verify_chain(runs, state, EPOCH, TODAY, GAPS)
    issues = {(f["date"], f["issue"]) for f in report["findings"]}
    assert ("2026-05-14", "GAP_FABRICATED") in issues
    assert report["ok"] is False


def test_detects_unreadable_manifest(tmp_path):
    runs, state = seed_ledger(tmp_path)
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    li.manifest_path(state, "2026-05-15").write_text("{not-json", encoding="utf-8")
    report = li.verify_chain(runs, state, EPOCH, TODAY, GAPS)
    assert {"date": "2026-05-15", "issue": "UNREADABLE", "detail": "manifest"} in report["findings"]


def test_detects_unreadable_partition(tmp_path, monkeypatch):
    runs, state = seed_ledger(tmp_path)
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)

    def boom(_root):
        raise OSError("cannot read partition")

    monkeypatch.setattr(li, "hash_export_root", boom)
    report = li.verify_chain(runs, state, EPOCH, TODAY, GAPS)
    assert {"date": "2026-05-15", "issue": "UNREADABLE", "detail": "partition"} in report["findings"]


def test_detects_interior_missing_day(tmp_path):
    # 2026-05-15 has neither content nor a manifest and is not a known gap, but a
    # later day (2026-05-16) is finalized, so the hole is a genuine interior gap.
    runs = tmp_path / "runs"
    state = tmp_path / "state"
    finalize_day(runs, state, "2026-05-13")
    finalize_day(runs, state, "2026-05-16")  # 14 is a known gap; 15 is the missing hole
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    report = li.verify_chain(runs, state, EPOCH, TODAY, GAPS)
    issues = {(f["date"], f["issue"]) for f in report["findings"]}
    assert ("2026-05-15", "MISSING_DAY") in issues
    assert report["ok"] is False


def test_trailing_unfinalized_day_is_not_flagged(tmp_path):
    # An in-progress day after the latest finalized one must NOT fail verify.
    runs, state = seed_ledger(tmp_path)  # finalized through 2026-05-16
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    report = li.verify_chain(runs, state, EPOCH, "2026-05-17", GAPS)
    assert report["ok"] is True, report["findings"]


def test_inverted_range_raises(tmp_path):
    runs, state = seed_ledger(tmp_path)
    with pytest.raises(ValueError, match="inverted"):
        li.build_chain(runs, state, "2026-05-16", "2026-05-13", GAPS)


def test_rebuild_is_idempotent(tmp_path):
    runs, state = seed_ledger(tmp_path)
    first = li.build_chain(runs, state, EPOCH, TODAY, GAPS)["head_sha"]
    second = li.build_chain(runs, state, EPOCH, TODAY, GAPS)["head_sha"]
    assert first == second
    assert li.verify_chain(runs, state, EPOCH, TODAY, GAPS)["ok"] is True


def test_append_day_manifest_matches_build_chain(tmp_path):
    # Appending each present day incrementally (the daily-ingest path) must yield
    # the same verified chain as a full build_chain.
    runs, state = seed_ledger(tmp_path)
    for date in ("2026-05-13", "2026-05-14", "2026-05-15", "2026-05-16"):
        li.append_day_manifest(runs, state, date, EPOCH, GAPS)
    assert li.verify_chain(runs, state, EPOCH, TODAY, GAPS)["ok"] is True
    incremental_head = li.chain_sha(json.loads(li.manifest_path(state, "2026-05-16").read_text()))
    # A full rebuild over the same finalized days reproduces the same chain head.
    built_head = li.build_chain(runs, state, EPOCH, TODAY, GAPS)["head_sha"]
    assert incremental_head == built_head


def test_append_day_manifest_backfills_gap(tmp_path):
    runs, state = seed_ledger(tmp_path)
    li.append_day_manifest(runs, state, "2026-05-13", EPOCH, GAPS)
    # Appending 15 backfills the 2026-05-14 gap so the chain stays contiguous;
    # 15 links to the gap, not over it.
    rec = li.append_day_manifest(runs, state, "2026-05-15", EPOCH, GAPS)
    assert li.manifest_path(state, "2026-05-14").is_file()
    gap_sha = li.chain_sha(json.loads(li.manifest_path(state, "2026-05-14").read_text()))
    assert rec["prev_sha"] == gap_sha


def test_append_day_manifest_backfills_missing_finalized_day(tmp_path):
    # Codex P2: 2026-05-14 (gap) and 2026-05-15 (finalized) have no manifest when
    # 2026-05-16 is appended (e.g. their best-effort writes failed). Appending 16
    # must backfill them so the chain is contiguous and verify stays clean — no
    # BROKEN_CHAIN that only a full rebuild could heal.
    runs, state = seed_ledger(tmp_path)
    li.append_day_manifest(runs, state, "2026-05-13", EPOCH, GAPS)
    li.append_day_manifest(runs, state, "2026-05-16", EPOCH, GAPS)
    assert li.manifest_path(state, "2026-05-14").is_file()
    assert li.manifest_path(state, "2026-05-15").is_file()
    assert li.verify_chain(runs, state, EPOCH, "2026-05-16", GAPS)["ok"] is True


def test_append_does_not_baseline_unfinalized_partition(tmp_path):
    # Codex P1: a day with raw _exports content but a zero-rate (invalid) export
    # manifest is a failed/partial ingest, not a finalized day, and must NOT be
    # baselined as a clean ledger entry.
    runs, state = seed_ledger(tmp_path)
    li.append_day_manifest(runs, state, "2026-05-13", EPOCH, GAPS)
    partial = runs / "2026-05-15" / "_exports" / "dashboard-cache" / "latest.json"
    partial.write_text(json.dumps({"run_date": "2026-05-15", "banks_counts": {"rates": 0}}), encoding="utf-8")
    li.append_day_manifest(runs, state, "2026-05-16", EPOCH, GAPS)
    assert not li.manifest_path(state, "2026-05-15").is_file()  # partial day not baselined


def test_append_does_not_baseline_markerless_day(tmp_path):
    # Codex: a day with a valid export manifest but NO completion marker (crash
    # after copying exports, before .done.json) is not finalized and must not be
    # baselined or linked into the chain.
    runs, state = seed_ledger(tmp_path)
    li.append_day_manifest(runs, state, "2026-05-13", EPOCH, GAPS)
    (state / "2026-05-15.done.json").unlink()  # drop 15's completion marker
    li.append_day_manifest(runs, state, "2026-05-16", EPOCH, GAPS)
    assert not li.manifest_path(state, "2026-05-15").is_file()


def test_append_refuses_to_overwrite_unreadable_manifest(tmp_path):
    # Codex P2: a corrupt prior manifest must not be silently rewritten, which would
    # erase the UNREADABLE evidence verify reports.
    runs, state = seed_ledger(tmp_path)
    li.append_day_manifest(runs, state, "2026-05-13", EPOCH, GAPS)
    li.append_day_manifest(runs, state, "2026-05-15", EPOCH, GAPS)
    li.manifest_path(state, "2026-05-15").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(li.LedgerIntegrityError):
        li.append_day_manifest(runs, state, "2026-05-16", EPOCH, GAPS)
    assert li.manifest_path(state, "2026-05-15").read_text() == "{corrupt"  # preserved


def test_append_day_manifest_first_day_prev_sha_none(tmp_path):
    runs, state = seed_ledger(tmp_path)
    rec = li.append_day_manifest(runs, state, "2026-05-13", EPOCH, GAPS)
    assert rec["prev_sha"] is None  # no prior manifest exists
    assert li.manifest_path(state, "2026-05-13").is_file()


def test_rewriting_an_older_day_relinks_its_successors(tmp_path):
    # Re-running an older --date after newer manifests exist (e.g. self-healing a
    # day whose partition changed) must keep the chain contiguous.
    runs, state = seed_ledger(tmp_path)
    for date in ("2026-05-13", "2026-05-14", "2026-05-15", "2026-05-16"):
        li.append_day_manifest(runs, state, date, EPOCH, GAPS)
    make_partition(runs, "2026-05-15", sqlite_bytes=b"healed-db-bytes")
    li.append_day_manifest(runs, state, "2026-05-15", EPOCH, GAPS)
    assert li.verify_chain(runs, state, EPOCH, TODAY, GAPS)["ok"] is True


def test_relinking_keeps_successor_baselines_so_later_drift_is_still_reported(tmp_path):
    runs, state = seed_ledger(tmp_path)
    for date in ("2026-05-13", "2026-05-14", "2026-05-15", "2026-05-16"):
        li.append_day_manifest(runs, state, date, EPOCH, GAPS)
    make_partition(runs, "2026-05-16", sqlite_bytes=b"tampered")
    li.append_day_manifest(runs, state, "2026-05-15", EPOCH, GAPS)
    report = li.verify_chain(runs, state, EPOCH, TODAY, GAPS)
    assert report["ok"] is False
    assert any(f.get("date") == "2026-05-16" and f.get("issue") == "CHANGED" for f in report["findings"])


def test_relinking_fails_closed_on_an_unreadable_successor(tmp_path):
    runs, state = seed_ledger(tmp_path)
    for date in ("2026-05-13", "2026-05-14", "2026-05-15", "2026-05-16"):
        li.append_day_manifest(runs, state, date, EPOCH, GAPS)
    li.manifest_path(state, "2026-05-16").write_text("{broken", encoding="utf-8")
    rewritten = li.manifest_path(state, "2026-05-15")
    before = rewritten.read_bytes()
    make_partition(runs, "2026-05-15", sqlite_bytes=b"healed-db-bytes")
    with pytest.raises(ValueError, match="unreadable integrity manifest for 2026-05-16"):
        li.append_day_manifest(runs, state, "2026-05-15", EPOCH, GAPS)
    assert li.manifest_path(state, "2026-05-16").read_text(encoding="utf-8") == "{broken"
    # The failed append writes nothing: the rewritten day keeps its old manifest.
    assert rewritten.read_bytes() == before


@pytest.mark.parametrize("missing", ["2026-05-14", "2026-05-15"])
def test_relinking_preserves_later_links_when_an_interior_baseline_is_missing(tmp_path, missing):
    runs, state = seed_ledger(tmp_path)
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    last = li.manifest_path(state, TODAY)
    original = last.read_bytes()
    li.manifest_path(state, missing).unlink()
    make_partition(runs, EPOCH, sqlite_bytes=b"corrected")
    with pytest.raises(ValueError, match=f"missing integrity manifest for {missing}"):
        li.append_day_manifest(runs, state, EPOCH, EPOCH, GAPS)
    assert last.read_bytes() == original
    assert not li.manifest_path(state, missing).exists()


def test_relinking_refuses_a_successor_chain_that_is_already_broken(tmp_path):
    # An edited baseline (valid JSON) breaks the next link; relinking must not
    # overwrite that link and hide the tampering from verify_chain.
    runs, state = seed_ledger(tmp_path)
    for date in ("2026-05-13", "2026-05-14", "2026-05-15", "2026-05-16"):
        li.append_day_manifest(runs, state, date, EPOCH, GAPS)
    edited = li.manifest_path(state, "2026-05-15")
    record = json.loads(edited.read_text(encoding="utf-8"))
    edited.write_text(json.dumps({**record, "row_count": record.get("row_count", 0) + 1}), encoding="utf-8")
    first = li.manifest_path(state, "2026-05-13").read_bytes()
    with pytest.raises(ValueError, match="already broken at 2026-05-16"):
        li.append_day_manifest(runs, state, "2026-05-13", EPOCH, GAPS)
    assert li.manifest_path(state, "2026-05-13").read_bytes() == first
    assert li.verify_chain(runs, state, EPOCH, TODAY, GAPS)["ok"] is False


def test_an_interrupted_append_is_finished_by_the_next_append(tmp_path, monkeypatch):
    runs, state = seed_ledger(tmp_path)
    for date in ("2026-05-13", "2026-05-14", "2026-05-15", "2026-05-16"):
        li.append_day_manifest(runs, state, date, EPOCH, GAPS)
    make_partition(runs, "2026-05-13", sqlite_bytes=b"healed-db-bytes")
    real_write = li._write_json_atomic
    calls = []

    def crash_after_two(path, data):
        calls.append(path.name)
        if len(calls) == 4:  # journal, rewritten day, first successor written; crash on the second
            raise OSError("power lost")
        real_write(path, data)

    monkeypatch.setattr(li, "_write_json_atomic", crash_after_two)
    with pytest.raises(OSError):
        li.append_day_manifest(runs, state, "2026-05-13", EPOCH, GAPS)
    monkeypatch.setattr(li, "_write_json_atomic", real_write)
    assert li.verify_chain(runs, state, EPOCH, TODAY, GAPS)["ok"] is False
    li.append_day_manifest(runs, state, "2026-05-16", EPOCH, GAPS)
    assert li.verify_chain(runs, state, EPOCH, TODAY, GAPS)["ok"] is True
    assert not (state / li._PENDING_WRITES).exists()


def test_a_rebuild_supersedes_an_interrupted_append(tmp_path, monkeypatch):
    runs, state = seed_ledger(tmp_path)
    for date in ("2026-05-13", "2026-05-14", "2026-05-15", "2026-05-16"):
        li.append_day_manifest(runs, state, date, EPOCH, GAPS)
    make_partition(runs, "2026-05-13", sqlite_bytes=b"first-correction")
    real_write = li._write_json_atomic
    calls = []

    def crash_after_journal(path, data):
        calls.append(path.name)
        if len(calls) == 2:
            raise OSError("power lost")
        real_write(path, data)

    monkeypatch.setattr(li, "_write_json_atomic", crash_after_journal)
    with pytest.raises(OSError):
        li.append_day_manifest(runs, state, "2026-05-13", EPOCH, GAPS)
    monkeypatch.setattr(li, "_write_json_atomic", real_write)
    make_partition(runs, "2026-05-13", sqlite_bytes=b"second-correction")
    li.build_chain(runs, state, EPOCH, TODAY, GAPS)
    assert li.verify_chain(runs, state, EPOCH, TODAY, GAPS)["ok"] is True
    li.append_day_manifest(runs, state, "2026-05-16", EPOCH, GAPS)
    assert li.verify_chain(runs, state, EPOCH, TODAY, GAPS)["ok"] is True
