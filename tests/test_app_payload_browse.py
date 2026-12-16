import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest

import app_payload_browse as browse
from app_payload_build import _package
from app_payload_core_budget import gzip_core
from app_payload_revisions_state import bundle_sha256


def capture():
    # Exact rows and matching complete product details from the published pair.
    # Positions refer to the original first-occurrence order, before subsetting.
    raw = (Path(__file__).parent / "fixtures" / "browse-real-2026-12-16.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "e7894eab1655adb9f10d4f7194849d32ec35affe9e3abf0f2eab4eac720f884b"
    return json.loads(raw)


def edition(tmp_path, *, missing=False, quarantine=False):
    fixture = capture()
    core, details = fixture["core"], fixture["details"]
    sections = core["sections"]
    if missing:
        del details["products"][sections["Savings"]["rates"][0]["product_key"]]
    if quarantine:
        sections["Savings"]["rates"].append(sections["TD"]["rates"].pop())
    return _package(core, details, core["run_date"], tmp_path, repo="yanniedog/AR-local",
                    tag="app-payload-latest", counts={})


def test_compiler_parts_match_android_pin():
    sources = [part.read_bytes() for part in browse.COMPILER_PARTS]
    assert all(0 < len(source.splitlines()) <= 1000 for source in sources)
    assert hashlib.sha256(b"".join(sources)).hexdigest() == browse.COMPILER_SHA


@pytest.mark.parametrize("index", [0, 1])
def test_missing_part_falls_back_but_drift_fails_closed(tmp_path, monkeypatch, index):
    parts = list(browse.COMPILER_PARTS)
    parts[index] = tmp_path / parts[index].name
    monkeypatch.setattr(browse, "COMPILER_PARTS", parts)
    monkeypatch.setattr(browse.shutil, "which", lambda _: "node")
    monkeypatch.setattr(browse.subprocess, "run", lambda *_a, **_k: pytest.fail("unchecked compiler ran"))
    assert "browse_v1" not in edition(tmp_path / "missing")
    parts[index].write_bytes(b"")
    with pytest.raises(ValueError, match="reviewed Android rules"):
        edition(tmp_path / "drift")
    assert not (tmp_path / "drift" / "manifest.json").exists()


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for projection compilation")
def test_only_verified_compiler_snapshot_runs(tmp_path, monkeypatch):
    parts = [Path(shutil.copy(part, tmp_path)) for part in browse.COMPILER_PARTS]
    monkeypatch.setattr(browse, "COMPILER_PARTS", parts)
    run = browse.subprocess.run
    snapshots = []

    def replace_sources_then_run(args, **kwargs):
        for part in parts:
            part.write_bytes(b"")
        snapshot = Path(args[3])
        snapshots.append(snapshot)
        assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == browse.COMPILER_SHA
        return run(args, **kwargs)

    monkeypatch.setattr(browse.subprocess, "run", replace_sources_then_run)
    assert edition(tmp_path / "package")["browse_v1"]["page_bits"] == "1b00"
    assert len(snapshots) == 1 and not snapshots[0].exists()


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for projection compilation")
def test_compact_gate_uses_android_rules_and_binds_both_assets(tmp_path):
    manifest = edition(tmp_path)
    assert json.loads((tmp_path / "manifest.json").read_bytes()) == manifest
    # The independent full-details Android comparison admitted positions
    # 355, 2401, 2425, 2426 and 2956. Tiers share eligibility and rate-page bits.
    assert capture()["source"]["positions"] == [355, 384, 1902, 2396, 2401, 2425, 2426, 2955, 2956]
    assert manifest["browse_v1"] == {
        "compiler_sha256": browse.COMPILER_SHA,
        "core_sha256": manifest["files"]["core"]["sha256"],
        "details_sha256": manifest["files"]["details"]["sha256"],
        "count": 9, "bits": "7101", "page_bits": "1b00",
    }
    changed = copy.deepcopy(manifest)
    changed["browse_v1"]["bits"] = "ff01"
    assert bundle_sha256(changed) != bundle_sha256(manifest)


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for projection compilation")
def test_bonus_sibling_requires_the_eligible_base_row(tmp_path):
    fixture = capture()
    core, details = fixture["core"], fixture["details"]
    rows = core["sections"]["Savings"]["rates"]
    bonus, base = rows[2:4]
    assert bonus["product_key"] == base["product_key"]
    assert [bonus["ribbon_deposit_kind"], base["ribbon_deposit_kind"]] == ["bonus", "base"]
    rows.remove(base)
    manifest = _package(core, details, core["run_date"], tmp_path, repo="yanniedog/AR-local",
                        tag="app-payload-latest", counts={})
    assert manifest["browse_v1"]["bits"] == "6101"


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for projection compilation")
def test_optional_projection_drops_before_manifest_exceeds_budget(tmp_path, monkeypatch):
    with_projection = edition(tmp_path)
    assert "browse_v1" in with_projection
    limit = (tmp_path / "manifest.json").stat().st_size - 100
    monkeypatch.setattr("app_payload_network_budget.MANIFEST_MAX_BYTES", limit)
    reduced = edition(tmp_path)
    assert "browse_v1" not in reduced
    assert (tmp_path / "manifest.json").stat().st_size <= limit
    assert reduced["files"] == with_projection["files"]


@pytest.mark.parametrize("pages", [None, "81", "f", "zz"])
def test_incomplete_or_invalid_rate_pages_never_open_browse(monkeypatch, pages):
    from types import SimpleNamespace

    data = {"count": 1, "bits": "01", "page_bits": pages}
    monkeypatch.setattr(browse.shutil, "which", lambda _: "node")
    monkeypatch.setattr(browse.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(data).encode()))
    files = {key: {"bytes": 1, "sha256": hashlib.sha256(b"x").hexdigest()} for key in ("core", "details")}
    with pytest.raises(ValueError, match="Invalid browse index"):
        browse.compile_browse(b"x", b"x", files)


def test_never_publish_partial_projection(tmp_path, monkeypatch):
    assert "browse_v1" not in edition(tmp_path, missing=True)
    assert "browse_v1" not in edition(tmp_path, quarantine=True)
    monkeypatch.setattr(browse.shutil, "which", lambda _: None)
    assert "browse_v1" not in edition(tmp_path)


def test_decoded_ceiling_counts_utf8_and_rejects_high_expansion(tmp_path, monkeypatch):
    assert gzip_core("é", max_decoded=4)
    with pytest.raises(ValueError, match="Decoded mobile payload"):
        gzip_core("é", max_decoded=3)
    monkeypatch.setattr(browse, "MAX_CORE_DECODED", 100)
    # A wrapped gzip ISIZE can never admit a large core. Reject before compression.
    with monkeypatch.context() as patch:
        patch.setattr("gzip.compress", lambda *_a, **_k: pytest.fail("oversized core reached gzip"))
        with pytest.raises(ValueError, match="Decoded mobile payload"):
            edition(tmp_path)
    monkeypatch.setattr(browse, "MAX_CORE_DECODED", 100000)
    monkeypatch.setattr(browse, "MAX_DETAILS_DECODED", 100)
    with pytest.raises(ValueError, match="Decoded mobile payload"):
        edition(tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for projection compilation")
@pytest.mark.parametrize("kind", ["core", "details"])
def test_reject_mismatched_pair(tmp_path, kind):
    files = edition(tmp_path)["files"]
    wires = {name: (tmp_path / entry["name"]).read_bytes() for name, entry in files.items()}
    wires[kind] = bytes([wires[kind][0] ^ 1]) + wires[kind][1:]
    with pytest.raises(ValueError, match=f"Browse {kind} differs"):
        browse.compile_browse(wires["core"], wires["details"], files)


def test_overlap_cannot_publish_a_different_manifest(tmp_path, monkeypatch):
    import app_payload
    import secrets
    from release_transport import TransportError
    from tests.test_app_payload_v2_archive import Store, TAG, transport

    first = edition(tmp_path)
    replacement = tmp_path / "next"
    second = edition(replacement, missing=True)
    assert first["files"]["details"]["name"] != second["files"]["details"]["name"]
    key = tmp_path / "test-key"
    key.write_text(secrets.token_hex(32))
    monkeypatch.setenv("AR_LOCAL_PAYLOAD_KEY_FILE", str(key))
    store = Store()
    transport(monkeypatch, store)
    monkeypatch.delenv("AR_LOCAL_PAYLOAD_REVISIONS", raising=False)
    monkeypatch.setattr(app_payload, "_gh_available", lambda: "gh")
    monkeypatch.setattr(app_payload, "_gh_authed", lambda _: True)
    monkeypatch.setattr(app_payload, "_live_manifest_status", lambda *_: ("missing", None))

    def finish_second_build():
        (replacement / "manifest.json").replace(tmp_path / "manifest.json")

    with pytest.raises(TransportError, match="changed after inventory"):
        app_payload.publish_payload(tmp_path, repo=store.repo, pre_promotion_guard=finish_second_build)
    assert store.read(TAG, first["files"]["details"]["name"])
    assert store.read(TAG, second["files"]["details"]["name"]) is None
    assert store.read(TAG, "manifest.json") is None
