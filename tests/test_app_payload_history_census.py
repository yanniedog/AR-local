from datetime import date
import gzip
import json
import os
import sys

import pytest

import app_payload_history_census as audit
import payload_crypto
from app_payload_common import DEFAULT_TAG
from app_payload_history_census import _counts, census, capacity, gaps
from app_payload_revisions_state import RevisionError, canonical, digest
from tests.test_app_payload_bank_history_asset import real_bundle
from tests.test_app_payload_complete_publication import payload
from tests.test_app_payload_revisions import MemoryStore, REPO, publish


def mirror(tmp_path):
    store = MemoryStore()
    _, _, core = real_bundle(tmp_path / "payload")
    released = publish(tmp_path, store)
    root = tmp_path / "mirror"
    for (tag, name), raw in store.objects.items():
        if (tag, name) == (DEFAULT_TAG, "dates-index.json") or (
            tag == released.manifest["tag"] and name in ("manifest.json", released.manifest["files"]["core"]["name"])
        ):
            (root / tag).mkdir(parents=True, exist_ok=True)
            (root / tag / name).write_bytes(raw)
    return root, released.manifest, core


def pin(root):
    return digest((root / DEFAULT_TAG / "dates-index.json").read_bytes())


def test_decrypted_revision_coverage_is_independent_of_rolling_files(tmp_path):
    root, manifest, core = mirror(tmp_path)
    edition, summary = list(census(root, repo=REPO, index_sha256=pin(root)))
    assert edition["date"] == core["run_date"] == manifest["run_date"]
    assert summary["verified_days"] == 1 and not summary["missing_dates"]
    assert edition["offers"] == sum(len(s["rates"]) for s in core["sections"].values())
    assert sum(row[-1] for row in edition["products"]) == edition["offers"]
    assert edition["priced_brands"] == len({row[1] for row in edition["products"]})
    assert len(list((root / DEFAULT_TAG).iterdir())) == 1
    assert "offer_occurrences" not in edition
    assert edition["coverage"] == core.get("coverage")
    assert set(edition["asset_bytes"]) > set(manifest["files"])


def test_occurrences_retain_each_observed_position_and_revision_fingerprint(tmp_path):
    root, manifest, _ = mirror(tmp_path)
    entry = manifest["files"]["core"]
    raw = (root / manifest["tag"] / entry["name"]).read_bytes()
    core = json.loads(gzip.decompress(raw))
    edition, _ = census(root, repo=REPO, fingerprints=True, index_sha256=pin(root))
    for section, observations in edition["offer_occurrences"].items():
        rows = core["sections"][section]["rates"]
        assert len(observations) == len(rows)
        for row, (position, ordinal, sha) in zip(rows, observations):
            assert edition["products"][position][:4] == [
                section, row["provider"], row.get("category") or "", row["product_key"]]
            assert ordinal == row.get("rate_index")
            assert sha == digest(canonical({"section": section, "rate": row}))


def test_unpriced_or_invalid_rows_cannot_claim_priced_coverage(tmp_path):
    _, _, core = mirror(tmp_path)
    row = next(section["rates"][0] for section in core["sections"].values() if section["rates"])
    original = dict(row)
    for field, invalid in (("rate", None), ("rate", ""), ("rate", "Infinity"), ("rate", True), ("provider", "  ")):
        row[field] = invalid
        with pytest.raises(RevisionError):
            _counts(core)
        row.update(original)


@pytest.mark.parametrize("target", ["core", "manifest", "index"])
def test_incomplete_or_changed_data_never_generates_completion_receipt(tmp_path, target):
    root, manifest, _ = mirror(tmp_path)
    if target == "index":
        path = root / DEFAULT_TAG / "dates-index.json"
        index = json.loads(path.read_bytes())
        index["revision_heads"].clear()
        path.write_text(json.dumps(index))
    else:
        path = root / manifest["tag"] / ("manifest.json" if target == "manifest" else manifest["files"]["core"]["name"])
        path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(RevisionError):
        list(census(root, repo=REPO, index_sha256=pin(root)))


def test_calendar_gaps_are_visible_and_capacity_is_separate():
    assert gaps(date(2026, 10, 6), date(2026, 10, 11), {"2026-10-06", "2026-10-11"}) == [
        "2026-10-07", "2026-10-08", "2026-10-09", "2026-10-10"]
    assert capacity(825, 10)["whole_days_without_pruning"] == 17
    assert capacity(1000, 1)["whole_days_without_pruning"] == 0
    assert capacity(836, 0)["whole_days_without_pruning"] is None
    assert capacity(836, 0)["remaining_slots"] == 164
    with pytest.raises(ValueError):
        capacity(825, -1)


def test_cli_validates_before_delivery_even_after_a_completed_day(tmp_path, capsys, monkeypatch):
    root, _, _ = mirror(tmp_path)
    capsys.readouterr()
    args = ["census", str(root), "--index-sha256", pin(root), "--rolling-assets", "825", "--new-per-day"]
    monkeypatch.setattr(sys, "argv", [*args, "-1"])
    with pytest.raises(ValueError, match="nonnegative daily additions"):
        audit.main()
    assert not capsys.readouterr().out

    def interrupted(*args, **kwargs):
        yield next(census(root, repo=REPO, index_sha256=pin(root)))
        raise RevisionError("late revision failure")

    monkeypatch.setattr(sys, "argv", [*args, "10"])
    monkeypatch.setattr(audit, "census", interrupted)
    with pytest.raises(RevisionError, match="late revision failure"):
        audit.main()
    assert not capsys.readouterr().out

    monkeypatch.setattr(audit, "census", lambda *args, **kwargs: census(*args, **kwargs, repo=REPO))
    audit.main()
    edition, summary = map(json.loads, capsys.readouterr().out.splitlines())
    assert edition["date"] == summary["start"]
    assert summary["verified_days"] == 1
    assert summary["capacity"] == capacity(825, 10)
    monkeypatch.setattr(sys, "argv", [*args, "0"])
    audit.main()
    _, steady = map(json.loads, capsys.readouterr().out.splitlines())
    assert steady["capacity"] == capacity(825, 0)


def test_index_pin_blocks_structurally_valid_replacement(tmp_path):
    root, _, _ = mirror(tmp_path)
    expected = pin(root)
    path = root / DEFAULT_TAG / "dates-index.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(RevisionError, match="SHA-256 mismatch"):
        list(census(root, repo=REPO, index_sha256=expected))


def test_encrypted_and_decrypted_core_match_the_same_ciphertext_descriptor(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    key = bytes(range(32))
    monkeypatch.setattr(payload_crypto, "resolve_key_from_env", lambda: key)
    manifest, _, _ = real_bundle(tmp_path / DEFAULT_TAG, enc_key=key)
    entry = manifest["files"]["core"]
    path = tmp_path / DEFAULT_TAG / entry["name"]
    plaintext = payload_crypto.decrypt_asset(path.read_bytes(), key)
    assert audit._core_bytes(tmp_path, DEFAULT_TAG, entry) == plaintext
    path.write_bytes(plaintext)
    assert audit._core_bytes(tmp_path, DEFAULT_TAG, entry) == plaintext
    path.write_bytes(plaintext + b" ")
    with pytest.raises(RevisionError, match="descriptor mismatch"):
        audit._core_bytes(tmp_path, DEFAULT_TAG, entry)
    monkeypatch.setattr(payload_crypto, "resolve_key_from_env", lambda: None)
    with pytest.raises(RevisionError, match="matching key"):
        audit._core_bytes(tmp_path, DEFAULT_TAG, entry)


def test_reference_capabilities_are_counted_without_implying_shard_verification(payload):
    _, manifest = payload
    sizes = audit._asset_sizes(manifest)
    for lane in ("product_evidence_v1", "product_response_evidence_v1"):
        assert sizes[lane] == manifest[lane]["capability"]["bytes"]
    assert sizes["core"] == manifest["files"]["core"]["bytes"]


def test_revision_ancestry_and_unambiguous_json(tmp_path):
    _, manifest, _ = mirror(tmp_path)
    original = manifest["payload_revision"]
    for change in ({"schema_version": 2}, {"schema_version": True}, {"revision": True},
                   {"parent_revision": original["revision"]}, {"parent_revision": -1}, {"parent_revision": False}):
        with pytest.raises(RevisionError):
            audit._check_ancestry({**original, **change})
    with pytest.raises(RevisionError):
        audit._check_ancestry({k: v for k, v in original.items() if k != "parent_revision"})
    for bad in (b'{"sections":{},"sections":{}}', b'{"rate":NaN}'):
        with pytest.raises(ValueError):
            audit.decode_core(bad)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX special files")
def test_fifo_is_never_read_as_an_asset(tmp_path):
    (tmp_path / DEFAULT_TAG).mkdir()
    os.mkfifo(tmp_path / DEFAULT_TAG / "dates-index.json")
    with pytest.raises(RevisionError, match="mirror"):
        audit._read(tmp_path, DEFAULT_TAG, "dates-index.json", 100)
