"""Actual published source evidence; no bank requests or fabricated populations."""
import gzip
import hashlib
import json
import os
from pathlib import Path

import pytest

from app_payload_population_diagnostics import _cessations, _index, population_diagnostics

FIXTURE = Path(__file__).parent / "fixtures" / "coverage-population-public-20261225.json"
EXPECTED = {
    "2026-12-25": ("8557c3076e476d72f92e18d968425ddc3111c3f58723cae8f2a312fcf1407956", 15),
    "2026-12-26": ("9bce85b6038a68a626fa3550b976d4be261328b1f4ae823322d7e0fe1a28c86a", 16),
}


def test_public_projection_cannot_claim_full_dated_source_coverage():
    # This is the existing genuine field-only projection, NOT the selected core.
    actual = json.loads(FIXTURE.read_bytes())
    assert len(actual["findings"]) == 15 and len(actual["participation_cessations"]) == 1
    result = population_diagnostics(actual)
    assert result["evidenceState"] == "UNKNOWN"
    assert result["reportedFindings"] is None and result["findings"] is None
    assert result["recordedAbsentRegister"] is None


@pytest.mark.parametrize("day", tuple(EXPECTED))
def test_opt_in_actual_core_population_evidence(day):
    location = os.getenv("AR_LOCAL_ACTUAL_POPULATION_CORE_" + day[-2:])
    if not location:
        pytest.skip("requires retained exact authenticated published core")
    raw = Path(location).read_bytes()
    digest, count = EXPECTED[day]
    assert hashlib.sha256(raw).hexdigest() == digest
    core = json.loads(gzip.decompress(raw))
    assert core["run_date"] == day
    result = population_diagnostics(core)
    assert result["evidenceState"] == "SOURCE_RECORDED_NOT_REVERIFIED"
    assert result["reportedFindings"] == count and result["recordedAbsentRegister"] == 1
    assert result["findings"]["enumeration_complete"] is True
    rows = result["findings"]["findings"]
    assert len(rows) == count and all(row["population_known"] is False for row in rows)
    absent, = (row for row in rows if row["currentRegisterEvidence"] == "ABSENT_AS_RECORDED")
    assert absent["provider"] == "LJ Hooker Home Loans_prd_pm_productdata_au"
    assert all("provider_uid" not in row for row in rows)
    assert result["participationCessations"]["evidence_state"] == "SOURCE_RECORDED_DISPOSITIONS_NOT_REVERIFIED"
    cessation, = result["participationCessations"]["cessations"]
    assert cessation["provider"] == "Wise" and cessation["product_withdrawal_confirmed"] is False
    if day == "2026-12-25":
        actual = json.loads(FIXTURE.read_bytes())
        assert [{k: v for k, v in row.items() if k != "currentRegisterEvidence"} for row in rows] == actual["findings"]


def test_opt_in_actual_full_selected_edition_audit():
    from app_payload_decision_audit import audit
    core_path = os.getenv("AR_LOCAL_ACTUAL_POPULATION_CORE_25")
    details_path = os.getenv("AR_LOCAL_ACTUAL_POPULATION_DETAILS_25")
    if not core_path or not details_path:
        pytest.skip("requires retained exact authenticated selected core and details")
    core_raw = Path(core_path).read_bytes()
    details_raw = Path(details_path).read_bytes()
    assert hashlib.sha256(core_raw).hexdigest() == EXPECTED["2026-12-25"][0]
    assert hashlib.sha256(details_raw).hexdigest() == "312d2473c705f303458118b82268b20e39fa7497c03cedeeadfd1618ed3f92bc"
    core, details = (json.loads(gzip.decompress(raw)) for raw in (core_raw, details_raw))
    assert core["run_date"] == details["run_date"] == "2026-12-25"
    report = audit(core, details)
    summary = report["summary"]
    population = report["providerPopulationDiagnostics"]
    assert population == population_diagnostics(core)
    assert summary["providerPopulationEvidenceState"] == "SOURCE_RECORDED_NOT_REVERIFIED"
    assert summary["providerPopulationFindings"] == 15 and summary["providerPopulationAbsentRegister"] == 1
    assert summary["providerFailureGroups"] == 18
    # This absent-register finding was not and is not a current attempted provider.
    assert not any(row.get("brand_name") == "LJ Hooker Home Loans_prd_pm_productdata_au"
                   for row in report["unresolvedProviders"])


@pytest.mark.parametrize("day,digest", [
    ("2026-11-19", "81bfc613838415f3ca92dff6a63f6c8587dd0f63c65ecb85f82167b117efdbe5"),
    ("2026-11-20", "e72a7e1c5e58a78098227fa3e9939ba9dfc69484f30e7fa6c28d6e2ce5e84b0e"),
])
def test_opt_in_actual_cessation_without_population_warning(day, digest):
    location = os.getenv("AR_LOCAL_ACTUAL_POPULATION_NOV_" + day[-2:])
    if not location:
        pytest.skip("requires retained exact authenticated November selected core")
    raw = Path(location).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest
    core = json.loads(gzip.decompress(raw))
    assert core["run_date"] == day
    coverage = core["coverage"]
    assert "provider_population_unverified" not in coverage
    result = population_diagnostics(core)
    assert result["evidenceState"] == "UNKNOWN" and result["reportedFindings"] is None
    cessations = result["participationCessations"]
    assert cessations["evidence_state"] == "SOURCE_RECORDED_DISPOSITIONS_NOT_REVERIFIED"
    assert cessations["enumeration_complete"] is True and cessations["reported_cessations"] == 1
    cessation, = cessations["cessations"]
    assert cessation["provider"] == "Wise" and cessation["product_withdrawal_confirmed"] is False
    # A real November receipt is not admissible as evidence for a different
    # genuine published date. Check the independent component boundary without
    # fabricating a malformed source edition or altering any archived data.
    other_day = "2026-11-20" if day == "2026-11-19" else "2026-11-19"
    rejected = _cessations(coverage["provider_participation_ceased"], {},
                           _index(coverage["provider_observations"]), other_day)
    assert rejected["evidence_state"] == "UNKNOWN" and rejected["reported_cessations"] is None
