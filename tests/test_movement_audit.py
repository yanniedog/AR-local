"""Observed Maitland change and negative controls over isolated copies of those rows."""
import gzip
import json
from pathlib import Path
import sys

import pytest

import app_payload_movement_audit as audit
from app_payload_build import _package
from app_payload_common import DEFAULT_TAG, VALID_SECTIONS
from app_payload_revisions_state import RevisionError, digest
from tests.test_app_payload_revisions import MemoryStore, REPO, publish


FIXTURE = Path(__file__).parent / "fixtures/exact-movement-20261217.json"
FIRST, SECOND, LATEST = "2026-12-15", "2026-12-16", "2026-12-17"


@pytest.fixture
def history():
    evidence = json.loads(FIXTURE.read_bytes())
    days = {}
    for obs in evidence["observations"]:
        day, row = obs["day"], obs["row"]
        moves = {key: {} for key in VALID_SECTIONS}
        if day == LATEST:
            moves["TD"][row["product_key"]] = {str(row["rate_index"]): evidence["move"]}
        sections = {key: {"rates": [row] if key == "TD" else []} for key in VALID_SECTIONS}
        days[day] = dict(schema_version=1, run_date=day, sections=sections, exact_rate_moves=moves)
    return days


def _mirror(tmp_path, history):
    store = MemoryStore()
    for day, core in history.items():
        directory = tmp_path / day
        details = dict(schema_version=1, run_date=day, products={})
        _package(core, details, day, directory, repo=REPO, tag=DEFAULT_TAG, counts={})
        publish(tmp_path, store, directory)
    mirror = tmp_path / "mirror"
    for (tag, name), raw in store.objects.items():
        (mirror / tag).mkdir(parents=True, exist_ok=True)
        (mirror / tag / name).write_bytes(raw)
    return mirror, digest((mirror / DEFAULT_TAG / "dates-index.json").read_bytes())


def _rows(history, day):
    return history[day]["sections"]["TD"]["rates"]


def _claim(history):
    return next(iter(history[LATEST]["exact_rate_moves"]["TD"].values()))["61"]


def _check(tmp_path, history, editions=((LATEST, 1),)):
    root, pin = _mirror(tmp_path, history)
    return audit.audit(root, editions, index_sha256=pin, repo=REPO)


def test_same_observation_supports_legacy_and_decimal_editions(tmp_path, history):
    # In the retained Maitland edition the final price was serialized as
    # 4.4 / 100. The claim on the next day can use decimal scaling instead.
    from app_payload_bank_rates import attach_history

    latest = history[LATEST]
    second = history[SECOND]
    previous = _claim(history).copy()
    assert previous[3] == 4.4 / 100 != 0.044
    product = _rows(history, SECOND)[0]["product_key"]
    second["exact_rate_moves"]["TD"] = {product: {"61": previous}}
    days = [FIRST, SECOND, LATEST]
    attach_history(latest, [(day, {"TD": _rows(history, day)}) for day in days], days)
    assert latest["exact_rate_move_encoding"] == "decimal-fraction-v1"
    assert latest["exact_rate_moves"]["TD"][product][61] == [FIRST, 0.051, SECOND, 0.044]
    result = _check(tmp_path, history, [(SECOND, 1), (LATEST, 1)])
    assert result["status"] == "matched" and not result["findings"]


def test_decimal_contract_rejects_legacy_division_even_one_step_away(tmp_path, history):
    history[LATEST]["exact_rate_move_encoding"] = "decimal-fraction-v1"
    assert _check(tmp_path, history)["findings"][0]["reason"] == "different_price"


@pytest.mark.parametrize("raw_before,raw_after,expected_before,expected_after", [
    ("0.055", "0.052000000000000005", 0.055, 0.052000000000000005),
    ("0.052000000000000005", "0.055", 0.052000000000000005, 0.055),
    ("0.055", "5.2000000000000005", 0.055, 0.052000000000000005),
])
def test_high_precision_source_rate_matches_writer_and_audit(
    tmp_path, history, raw_before, raw_after, expected_before, expected_after
):
    from app_payload_bank_rates import attach_history

    _rows(history, FIRST)[0]["rate"] = raw_before
    _rows(history, SECOND)[0]["rate"] = raw_after
    _rows(history, LATEST)[0]["rate"] = raw_after
    latest = history[LATEST]
    product = _rows(history, LATEST)[0]["product_key"]
    days = [FIRST, SECOND, LATEST]
    attach_history(latest, [(day, {"TD": _rows(history, day)}) for day in days], days)
    assert latest["exact_rate_moves"]["TD"][product][61] == [FIRST, expected_before, SECOND, expected_after]
    result = _check(tmp_path, history)
    assert result["status"] == "matched" and not result["findings"]

    # Truncating the high-precision endpoint to 0.052 must still fail audit.
    if raw_after in ("0.052000000000000005", "5.2000000000000005"):
        latest["exact_rate_moves"]["TD"][product][61] = [FIRST, expected_before, SECOND, 0.052]
        assert _check(tmp_path / "truncated", history)["findings"][0]["reason"] == "different_price"


@pytest.mark.parametrize("encoding", [None, "", "decimal-fraction-v2"])
def test_unknown_encoding_never_falls_back_to_legacy(tmp_path, history, encoding):
    history[LATEST]["exact_rate_move_encoding"] = encoding
    with pytest.raises(RevisionError, match="Unknown movement encoding"):
        _check(tmp_path, history)


def test_price_representation_and_changed_position(tmp_path, history):
    first = _rows(history, FIRST)[0]
    first["rate_index"] += 1
    first.pop("has_lender_website", None)
    result = _check(tmp_path, history, [(FIRST, 0), (LATEST, 1)])
    assert result["status"] == "matched" and result["findings"] == []
    assert result["editions"][LATEST] == {"matched": 1, "claims": 1}
    assert list(result["inspected"]) == [LATEST, SECOND, FIRST]


@pytest.mark.parametrize("change, reason", [
    ({"currency": "USD"}, "missing_identity"),
    ({"term_months": "12"}, "missing_identity"),
    ({"balance_min": "0"}, "missing_identity"),
    ({"interest_payment": "annually"}, "missing_identity"),
    ({"rate": "0.044"}, "different_price"),
    ({"rate": None}, "invalid_price_or_position"),
    ({"rate_index": True}, "invalid_price_or_position"),
    ({"exact_alert_eligible": False}, "invalid_price_or_position"),
])
def test_evidence_breaks(tmp_path, history, change, reason):
    _rows(history, FIRST)[0].update(change)
    result = _check(tmp_path, history)
    assert result["status"] == "findings"
    assert result["editions"][LATEST]["matched"] == 0
    [issue] = result["findings"]
    assert issue["observation"] == FIRST and issue["reason"] == reason


@pytest.mark.parametrize("duplicate,reason", [
    (dict(rate_index=62), "ambiguous_identity"),
    (dict(term_months="12"), "invalid_price_or_position"),
])
def test_two_rows_cannot_prove_one_occurrence(tmp_path, history, duplicate, reason):
    rows = _rows(history, SECOND)
    rows.append(dict(rows[0], **duplicate))
    [issue] = _check(tmp_path, history)["findings"]
    assert issue["reason"] == reason and issue["observation"] == SECOND


def test_original_price_must_persist_to_selected_day(tmp_path, history):
    _rows(history, LATEST)[0]["rate"] = _rows(history, FIRST)[0]["rate"]
    [issue] = _check(tmp_path, history)["findings"]
    assert issue["reason"] == "different_price" and issue["observation"] == LATEST


def test_missing_date_breaks_even_if_the_price_is_unchanged(tmp_path, history):
    del history[SECOND]
    with pytest.raises(RevisionError, match="No selected observation"):
        _check(tmp_path, history)


@pytest.mark.parametrize("i,value", [(0, SECOND), (2, LATEST), (2, "2026-12-18"), (3, True), (1, -1)])
def test_malformed_or_non_daily_claim(history, i, value):
    _claim(history)[i] = value
    with pytest.raises(RevisionError):
        list(audit._claims(LATEST, history[LATEST]))


def test_duplicate_claim_position_and_missing_table(history):
    rows = _rows(history, LATEST)
    rows.append(dict(rows[0]))
    with pytest.raises(RevisionError, match="ambiguous"):
        list(audit._claims(LATEST, history[LATEST]))
    del history[LATEST]["exact_rate_moves"]
    with pytest.raises(RevisionError, match="movement table"):
        list(audit._claims(LATEST, history[LATEST]))


def test_omitted_claim_or_bad_pin_cannot_pass(tmp_path, history):
    root, pin = _mirror(tmp_path, history)
    with pytest.raises(RevisionError, match="number of movements"):
        audit.audit(root, [(LATEST, 2)], index_sha256=pin, repo=REPO)
    with pytest.raises(RevisionError, match="SHA-256"):
        audit.audit(root, [(LATEST, 1)], index_sha256="0" * 64, repo=REPO)


def test_corrupt_earlier_core_leaves_no_partial_success(tmp_path, history, monkeypatch, capsys):
    root, pin = _mirror(tmp_path, history)
    earlier, = root.glob(f"app-payload-{FIRST}-r*/core-*.json.gz")
    earlier.write_bytes(earlier.read_bytes()[:-1])
    monkeypatch.setattr(sys, "argv", ["replay", str(root), "--index-sha256", pin, "--edition", LATEST + "=1"])
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        audit.main(repo=REPO)
    captured = capsys.readouterr()
    assert not captured.out and stopped.value.code == 2
    assert "descriptor mismatch" in captured.err


def test_cli_rejects_interrupted_chain(tmp_path, history, monkeypatch, capsys):
    _rows(history, SECOND).clear()
    root, pin = _mirror(tmp_path, history)
    monkeypatch.setattr(sys, "argv", ["replay", str(root), "--index-sha256", pin, "--edition", LATEST + "=1"])
    capsys.readouterr()
    assert audit.main(repo=REPO) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "findings" and result["findings"][0]["observation"] == SECOND


def test_duplicate_edition_is_invalid():
    with pytest.raises(RevisionError, match="unique edition"):
        audit._requests([(LATEST, 1), (LATEST, 1)])


@pytest.mark.parametrize("day", [FIRST, LATEST])
@pytest.mark.parametrize("index", [61.0, "61", None, True, -1, 2**53])
def test_invalid_occurrence_cannot_disambiguate_a_product(tmp_path, history, day, index):
    rows = _rows(history, day)
    rows.append(dict(rows[0], rate_index=index, term_months="12"))
    [issue] = _check(tmp_path, history)["findings"]
    assert issue["reason"] == "invalid_price_or_position"
    assert issue["observation"] == day


@pytest.mark.parametrize("bad_member", [
    # Collection in separate processes must produce identical bytes and node IDs.
    pytest.param(gzip.compress(b"{}", mtime=0)[:-4], id="truncated-trailer"),
    pytest.param(b"\x1f\x8b\x08" + bytes(7) + b"\x07", id="invalid-block"),
])
def test_unreadable_gzip_after_digest_check_is_input_failure(tmp_path, history, monkeypatch, capsys, bad_member):
    root, pin = _mirror(tmp_path, history)
    monkeypatch.setattr(sys, "argv", ["replay", str(root), "--index-sha256", pin, "--edition", LATEST + "=1"])
    # Supply a malformed member at the verified-bytes boundary. Truncating the
    # file in the mirror itself only exercises the earlier descriptor check.
    monkeypatch.setattr("app_payload_history_census._core_bytes", lambda *_: bad_member)
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        audit.main(repo=REPO)
    assert stopped.value.code == 2 and capsys.readouterr().out == ""
