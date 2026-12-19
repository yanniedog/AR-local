"""Protect exact_rate_moves under core transfer-budget pressure (synthesis P0.4)."""

from __future__ import annotations

import base64
import hashlib
from copy import deepcopy

from app_payload_core_budget import (
    CORE_UTILIZATION_TARGET,
    core_budget_manifest_entry,
    fit_core_to_budget,
    gzip_core,
)
from app_payload_network_budget import CORE_MAX_BYTES
from app_payload_provider_avatar import provider_avatar


def _unique_fat_logo(index: int) -> str:
    # Per-brand entropy so gzip cannot collapse repeated artwork.
    raw = hashlib.shake_256(f"logo-pressure-{index}".encode()).digest(12_000)
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def _pressure_core(*, brands: int = 40, moves: int = 400) -> dict:
    return {
        "brands": {
            f"Lender {i}": {
                "logo": _unique_fat_logo(i),
                "logo_source": "artwork",
                "short": f"L{i}",
                "color": "#123456",
            }
            for i in range(brands)
        },
        "exact_rate_moves": {
            "Savings": {
                f"product-{i}": {
                    "previous": 0.04 + (i % 17) * 0.0001,
                    "current": 0.045 + (i % 19) * 0.0001,
                    "changed_on": "2026-12-01",
                    "note": f"move-evidence-{i}-" + ("x" * (i % 32)),
                }
                for i in range(moves)
            }
        },
        "sections": {
            "Savings": [
                {
                    "product_key": f"product-{i}",
                    "rate": 0.045 + (i % 19) * 0.0001,
                    "label": f"row-{i}-" + ("y" * (i % 24)),
                }
                for i in range(moves)
            ]
        },
    }


def _monogram_core(core: dict) -> dict:
    mono = deepcopy(core)
    for brand in mono["brands"].values():
        brand["logo"] = provider_avatar(brand["short"], brand["color"])
        brand["logo_source"] = "monogram"
    return mono


def test_soft_target_and_hard_cap_constants() -> None:
    assert CORE_MAX_BYTES == 1024 * 1024
    assert CORE_UTILIZATION_TARGET == 0.80
    # Measured 2026-12-05 logo-heavy core sat at ~94% — above the soft target.
    assert 988_171 / CORE_MAX_BYTES > CORE_UTILIZATION_TARGET


def test_budget_pressure_demotes_logos_before_dropping_moves() -> None:
    core = _pressure_core()
    full = gzip_core(core)
    mono_wire = gzip_core(_monogram_core(core))
    assert len(mono_wire) < len(full)
    budget = (len(mono_wire) + len(full)) // 2
    assert budget < len(full)

    fitted, wire, report = fit_core_to_budget(core, budget)
    assert "exact_rate_moves" in fitted
    assert report["exact_rate_moves_retained"] is True
    assert report["exact_rate_moves_omitted"] is False
    assert report["artwork_demoted"] > 0
    demoted = sum(1 for brand in fitted["brands"].values() if brand["logo_source"] == "monogram")
    assert demoted == report["artwork_demoted"]
    assert len(wire) <= budget
    assert core["brands"]["Lender 0"]["logo_source"] == "artwork"


def test_soft_target_demotes_artwork_while_retaining_moves() -> None:
    """Ordinary publish days that would sit near the hard cap demote logos to ≪80%."""
    core = _pressure_core(brands=80, moves=500)
    full = len(gzip_core(core))
    soft = int(CORE_MAX_BYTES * CORE_UTILIZATION_TARGET)
    assert full > soft

    fitted, wire, report = fit_core_to_budget(core, CORE_MAX_BYTES)
    assert "exact_rate_moves" in fitted
    assert report["exact_rate_moves_omitted"] is False
    assert report["artwork_demoted"] > 0
    assert len(wire) <= soft
    assert report["within_utilization_target"] is True
    assert core_budget_manifest_entry(report)["exact_rate_moves"] == "retained"


def test_publish_path_refuses_move_omit() -> None:
    import pytest

    core = _pressure_core(brands=12, moves=300)
    mono = _monogram_core(core)
    mono_with_moves = len(gzip_core(mono))
    mono_without = {k: v for k, v in mono.items() if k != "exact_rate_moves"}
    mono_without_bytes = len(gzip_core(mono_without))
    budget = (mono_without_bytes + mono_with_moves) // 2
    assert mono_without_bytes <= budget < mono_with_moves

    with pytest.raises(ValueError, match="would omit exact_rate_moves"):
        fit_core_to_budget(core, available_bytes=budget)


def test_package_refuses_oversized_moves_before_writing_manifest(
    tmp_path, monkeypatch
) -> None:
    import pytest
    import app_payload_network_budget as net
    from app_payload_build import _package

    core = _pressure_core(brands=12, moves=300)
    mono = _monogram_core(core)
    mono_with_moves = len(gzip_core(mono))
    mono_without = {k: v for k, v in mono.items() if k != "exact_rate_moves"}
    mono_without_bytes = len(gzip_core(mono_without))
    budget = (mono_without_bytes + mono_with_moves) // 2
    assert mono_without_bytes <= budget < mono_with_moves
    # Force packaging to use a cap that cannot retain moves after demotion.
    monkeypatch.setattr(net, "CORE_MAX_BYTES", budget)

    out = tmp_path / "out"
    prior = '{"schema_version":1,"run_date":"2026-12-01","tag":"prior"}'
    out.mkdir()
    (out / "manifest.json").write_text(prior, encoding="utf-8")
    (out / "stale-core.bin").write_bytes(b"prior-core")

    with pytest.raises(ValueError, match="would omit exact_rate_moves"):
        _package(
            core,
            {"schema_version": 1, "products": {}},
            "2026-12-07",
            out,
            repo="yanniedog/AR-local",
            tag="app-payload-rolling",
            counts={"products": 1},
        )

    assert (out / "manifest.json").read_text(encoding="utf-8") == prior
    assert (out / "stale-core.bin").read_bytes() == b"prior-core"
    assert not any(out.glob("core-*"))


def test_forced_move_omit_is_explicit_never_silent() -> None:
    core = _pressure_core(brands=12, moves=300)
    core["exact_rate_move_encoding"] = "decimal-fraction-v1"
    mono = _monogram_core(core)
    mono_with_moves = len(gzip_core(mono))
    mono_without = {k: v for k, v in mono.items() if k not in ("exact_rate_moves", "exact_rate_move_encoding")}
    mono_without_bytes = len(gzip_core(mono_without))
    # Cap fits monograms alone but not monograms+moves.
    budget = (mono_without_bytes + mono_with_moves) // 2
    assert mono_without_bytes <= budget < mono_with_moves

    fitted, wire, report = fit_core_to_budget(
        core, available_bytes=budget, require_exact_rate_moves=False
    )
    assert "exact_rate_moves" not in fitted
    assert "exact_rate_move_encoding" not in fitted
    assert report["exact_rate_moves_omitted"] is True
    assert report["exact_rate_moves_retained"] is False
    assert report["artwork_demoted"] > 0
    entry = core_budget_manifest_entry(report)
    assert entry["exact_rate_moves"] == "omitted"
    assert entry["artwork_demoted"] == report["artwork_demoted"]
    assert entry["core_bytes"] == len(wire)
    assert entry["utilization_target_bytes"] == int(budget * CORE_UTILIZATION_TARGET)
    assert "core_utilization" not in entry and "utilization_target" not in entry
    assert isinstance(report["core_utilization"], float)
    assert len(wire) <= budget


def test_still_over_budget_after_omit_is_rejected() -> None:
    import pytest

    core = _pressure_core(brands=12, moves=50)
    with pytest.raises(ValueError, match="still exceed payload budget"):
        fit_core_to_budget(
            core, available_bytes=64, require_exact_rate_moves=False
        )


def test_fit_within_soft_target_keeps_artwork_and_moves() -> None:
    core = _pressure_core(brands=2, moves=3)
    wire = gzip_core(core)
    assert len(wire) <= int(CORE_MAX_BYTES * CORE_UTILIZATION_TARGET)
    fitted, out, report = fit_core_to_budget(core, CORE_MAX_BYTES)
    assert fitted["exact_rate_moves"] == core["exact_rate_moves"]
    assert fitted["brands"]["Lender 0"]["logo_source"] == "artwork"
    assert report["artwork_demoted"] == 0
    assert report["exact_rate_moves_omitted"] is False
    assert core_budget_manifest_entry(report)["exact_rate_moves"] == "retained"
    assert len(out) == len(wire)


def test_legacy_wrapper_prefers_moves_over_artwork() -> None:
    from app_payload_build import _core_with_logo_budget

    core = {
        "brands": {
            "Example": {
                "logo": _unique_fat_logo(99),
                "logo_source": "artwork",
                "short": "E",
                "color": "#123456",
            }
        },
        "exact_rate_moves": {"Savings": {"p": {"previous": 0.01, "current": 0.02}}},
    }
    result, wire = _core_with_logo_budget(core, len(gzip_core(core)) - 1)
    assert "exact_rate_moves" in result
    assert result["brands"]["Example"]["logo_source"] == "monogram"
    assert len(wire) < len(gzip_core(core))


def test_package_manifest_exposes_core_budget_and_keeps_moves(tmp_path) -> None:
    from app_payload_build import _package

    core = _pressure_core(brands=80, moves=500)
    assert len(gzip_core(core)) > int(CORE_MAX_BYTES * CORE_UTILIZATION_TARGET)
    manifest = _package(
        core,
        {"schema_version": 1, "products": {}},
        "2026-12-05",
        tmp_path / "out",
        repo="yanniedog/AR-local",
        tag="app-payload-rolling",
        counts={"products": 1},
    )
    budget = manifest["core_budget"]
    assert budget["exact_rate_moves"] == "retained"
    assert budget["artwork_demoted"] > 0
    assert budget["core_bytes"] == manifest["files"]["core"]["bytes"]
    assert budget["core_max_bytes"] == CORE_MAX_BYTES
    assert budget["within_utilization_target"] is True
    assert budget["core_bytes"] <= budget["utilization_target_bytes"]
    assert not any(isinstance(value, float) for value in budget.values())


def test_absent_moves_are_not_reported_as_retained() -> None:
    core = {"brands": {}, "sections": {}}
    _fitted, _wire, report = fit_core_to_budget(core, CORE_MAX_BYTES)
    assert report["exact_rate_moves_retained"] is False
    assert report["exact_rate_moves_omitted"] is False
    assert core_budget_manifest_entry(report)["exact_rate_moves"] == "absent"


def test_demotion_skips_replacements_that_grow_wire() -> None:
    # Tiny already-monogram-sized "artwork" that a real monogram cannot beat.
    tiny = "data:image/png;base64," + base64.b64encode(b"x").decode()
    core = {
        "brands": {
            "Tiny": {
                "logo": tiny,
                "logo_source": "artwork",
                "short": "T",
                "color": "#123456",
            }
        },
        "exact_rate_moves": {"Savings": {"p": {"previous": 0.01, "current": 0.02}}},
    }
    before = len(gzip_core(core))
    # Default refuse-on-omit: either raise, or keep the tiny artwork + moves.
    # Never accept a larger monogram as a successful demotion.
    try:
        fitted, wire, report = fit_core_to_budget(core, max(64, before - 1))
    except ValueError as exc:
        assert "exact_rate_moves" in str(exc) or "still exceed" in str(exc)
        return
    assert report["artwork_demoted"] == 0
    assert fitted["brands"]["Tiny"]["logo_source"] == "artwork"
    assert fitted["brands"]["Tiny"]["logo"] == tiny
    assert "exact_rate_moves" in fitted
    assert len(wire) <= before
    assert report["exact_rate_moves_omitted"] is False


def test_encrypted_fit_reserves_are1_overhead(tmp_path) -> None:
    from payload_crypto import ASSET_ENC_OVERHEAD
    from app_payload_build import _package

    assert ASSET_ENC_OVERHEAD == 32
    core = _pressure_core(brands=80, moves=500)
    # Near soft target with overhead reserved — must still package cleanly.
    key = hashlib.sha256(b"core-budget-enc-test").digest()
    manifest = _package(
        core,
        {"schema_version": 1, "products": {}},
        "2026-12-05",
        tmp_path / "enc",
        repo="yanniedog/AR-local",
        tag="app-payload-rolling",
        counts={"products": 1},
        enc_key=key,
    )
    budget = manifest["core_budget"]
    assert budget["transfer_overhead"] == ASSET_ENC_OVERHEAD
    assert budget["core_bytes"] == manifest["files"]["core"]["bytes"]
    assert budget["gzip_bytes"] + ASSET_ENC_OVERHEAD == budget["core_bytes"]
    assert budget["exact_rate_moves"] == "retained"
    assert budget["core_bytes"] <= CORE_MAX_BYTES
