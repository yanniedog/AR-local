"""Keep one copy of the Bankwest product graph through search, then only its bytes."""
import gc
import gzip
import json
import weakref

import pytest

import app_payload_build as builder
from app_payload_core_budget import gzip_core
from tests.test_bank_rate_history_selected_source import DAY, banks, save_export


@pytest.mark.parametrize("rolling", [False, True])
def test_history_starts_after_product_release_and_exact_detail_encoding(tmp_path, banks, monkeypatch, rolling):
    monkeypatch.setenv("AR_LOCAL_RBA_OFFICIAL_FETCH", "0")
    exports = save_export(tmp_path, banks)
    expected = builder._compute_payload(exports, include_history=rolling)
    make = builder.build_details
    history = builder.app_payload_bank_rates.bank_rate_history_rows
    refs, visits = [], []

    class Products(dict):
        pass

    def tracked(*args, **kwargs):
        result = Products(make(*args, **kwargs))
        refs.append(weakref.ref(result))
        return result

    def check_release(*args, **kwargs):
        gc.collect()
        assert len(refs) == 1 and refs[0]() is None
        visits.append(True)
        return history(*args, **kwargs)

    monkeypatch.setattr(builder, "build_details", tracked)
    monkeypatch.setattr(builder.app_payload_bank_rates, "bank_rate_history_rows", check_release)
    output = tmp_path / "release"
    manifest = builder.build_payload(exports, output, tag=builder.DEFAULT_TAG if rolling else "app-payload-" + DAY)
    assert visits == [True]
    files = manifest["files"]
    raw = (output / files["details"]["name"]).read_bytes()
    assert raw == gzip_core(expected["details"])
    assert json.loads(gzip.decompress(raw))["products"]
    assert ("search_index" in files) == rolling
    if rolling:
        assert json.loads(gzip.decompress((output / files["search_index"]["name"]).read_bytes())) == expected["search_index"]
    assert "bank_rate_history_ready" in manifest


def test_details_limit_still_precedes_writes_and_compilation(tmp_path, banks, monkeypatch):
    import app_payload_browse

    monkeypatch.setenv("AR_LOCAL_RBA_OFFICIAL_FETCH", "0")
    exports = save_export(tmp_path, banks)
    output = tmp_path / "rejected"
    monkeypatch.setattr(app_payload_browse, "MAX_DETAILS_DECODED", 1)
    monkeypatch.setattr(builder.app_payload_bank_rates, "bank_rate_history_rows",
                        lambda *_: pytest.fail("History should not start with oversized details"))
    with pytest.raises(ValueError, match="Decoded mobile payload bytes"):
        builder.build_payload(exports, output)
    assert not output.exists()


@pytest.mark.parametrize("key", ["terms_root", "executable_root", "executable_v2_root",
                                  "executable_v3_root", "executable_v4_root"])
def test_original_graph_for_every_product_reader(tmp_path, banks, monkeypatch, key):
    from cdr_terms import executable_v4_contract

    # Test only data handoff at the package boundary. No publication attempt.
    if key == "executable_v4_root":
        monkeypatch.setattr(executable_v4_contract, "require_publication_ready", lambda: None)
    monkeypatch.setenv("AR_LOCAL_RBA_OFFICIAL_FETCH", "0")
    exports = save_export(tmp_path, banks)
    observed = []

    def inspect(data, _root):
        observed.append(data["details"]["products"])

    monkeypatch.setattr(builder, "_attach_terms", inspect)
    monkeypatch.setattr(builder, "_package_payload", lambda data, *_args, **_kwargs: data["details"])
    result = builder.build_payload(exports, tmp_path / "out", **{key: tmp_path})
    assert observed == [result["products"]]
    assert result["products"]


def test_ready_history_compiles_and_validates_without_temporary_storage(monkeypatch):
    import tempfile
    import app_payload_bank_history_ready_asset as ready
    from tests.test_app_payload_bank_catalogue import FIXTURE, packed

    def full(*args, **kwargs):
        raise OSError("No space for compiler input")

    catalogue = packed(json.loads(FIXTURE.read_bytes())["observations"])
    monkeypatch.setattr(tempfile, "TemporaryFile", full)
    result = ready.compile_ready(catalogue)
    assert ready._invoke(result, validate=True) == ready.compiler_identity()[1]


@pytest.mark.parametrize("validate", [False, True])
def test_ready_history_input_uses_compiler_deadline(monkeypatch, banks, validate):
    import subprocess
    import app_payload_bank_history_ready_asset as ready

    node = ready.node_runtime()

    def expired(command, *, input, capture_output, timeout, check):
        assert command[:2] == [node, "--optimize-for-size"]
        assert ("--validate" in command) == validate
        assert input == ready.canonical(banks) and timeout == 120
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(ready.subprocess, "run", expired)
    with pytest.raises(ValueError, match="exceeded its deadline; publication deferred"):
        ready._invoke(banks, validate=validate)
