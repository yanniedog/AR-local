"""Bounded projection of population warnings in an already verified selected core.

No bank requests, historical acquisitions, coverage clearance or source mutation.
``selected_edition`` owns the edition authentication; this only validates and
projects the population block, not the upstream completeness of the capture.
"""
from datetime import date

from scripts.pi_coverage_report import (
    MAX_PROVIDERS,
    project_participation_cessations,
    project_population_findings,
)

_SOURCE_SCOPE = "published source assertions only; no product withdrawal or current completeness inferred"
_STATES = {"complete", "partial", "failed", "not_attempted"}


def _day(value):
    if not isinstance(value, str) or not value.startswith("20") or date.fromisoformat(value).isoformat() != value:
        raise ValueError("noncanonical observation date")
    return value


def _index(rows):
    if not isinstance(rows, list) or len(rows) > MAX_PROVIDERS:
        raise ValueError("provider inventory unavailable or unbounded")
    result = {}
    for row in rows:
        uid = row.get("provider_uid") if isinstance(row, dict) else None
        if not isinstance(uid, str) or not uid or uid in result:
            raise ValueError("provider identity unavailable or ambiguous")
        result[uid] = row
    return result


def _unknown(reason):
    return {"evidenceState": "UNKNOWN", "reason": reason, "reportedFindings": None,
            "recordedAbsentRegister": None, "findings": None,
            "participationCessations": None, "scope": _SOURCE_SCOPE}


def _validate_population(flags, observations, day):
    membership = []
    for uid, row in flags.items():
        label = row.get("provider")
        last = row.get("last_nonempty")
        if (not isinstance(label, str) or not label
                or row.get("population_known") is not False
                or row.get("disposition") != "UNVERIFIED_SOURCE_ABSENCE"
                or not isinstance(last, dict) or _day(last.get("observation_date")) >= day
                or type(last.get("products")) is not int or last["products"] < 1
                or type(last.get("rates")) is not int or last["rates"] < 0):
            raise ValueError("invalid population assertion")
        current = observations.get(uid)
        absent = row.get("current_register_membership") == "absent"
        if absent:
            if current is not None:
                raise ValueError("contradictory current register membership")
        elif (row.get("current_register_membership") is not None or current is None
              or current.get("brand_name") != label or current.get("state") not in _STATES - {"complete"}):
            raise ValueError("population assertion not bound to current provider state")
        membership.append("ABSENT_AS_RECORDED" if absent else "PRESENT_IN_SOURCE_OBSERVATIONS")
    return membership


def _cessations(rows, flags, observations, day):
    if rows is None:
        # The producer omits an empty field; absence of a record is not clearance.
        return {"evidence_state": "NOT_RECORDED", "reported_cessations": None, "cessations": None}
    try:
        indexed = _index(rows)
        if not indexed or indexed.keys() & (flags.keys() | observations.keys()):
            raise ValueError("empty or conflicting source-recorded participation identity")
        # Validation here is of the separately recorded cessation, not population
        # enumeration. A missing population warning list does not invalidate it.
        projected = project_participation_cessations(rows, day, population_validated=True)
        if projected["malformed_sampled_cessations"]:
            raise ValueError("invalid source-recorded cessation")
        return projected
    except (AttributeError, KeyError, TypeError, ValueError):
        return {"evidence_state": "UNKNOWN", "reported_cessations": None, "cessations": None,
                "reason": "cessation_identity_or_provenance_invalid"}


def population_diagnostics(core):
    """Distinguish observed unresolved populations, register absence and cessation."""
    try:
        day = _day(core.get("run_date"))
        coverage = core.get("coverage")
        if (not isinstance(coverage, dict) or coverage.get("observed_on") != day
                or type(coverage.get("schema_version")) is not int or coverage["schema_version"] != 1
                or coverage.get("failure_provenance_complete") is not True
                or coverage.get("observation_state") not in {"partial", "complete"}):
            return _unknown("dated_coverage_provenance_unverified")
        observations = _index(coverage.get("provider_observations"))
        if not observations or any(
                not isinstance(row.get("brand_name"), str) or not row["brand_name"]
                or row.get("state") not in _STATES for row in observations.values()):
            return _unknown("current_provider_observations_unverified")
        rows = coverage.get("provider_population_unverified")
        if "provider_population_unverified" not in coverage or rows == []:
            # The producer only emits nonempty findings; neither absent nor
            # explicitly empty is a positive source enumeration of zero.
            result = _unknown("population_warning_list_not_recorded")
            result["participationCessations"] = _cessations(
                coverage.get("provider_participation_ceased"), {}, observations, day)
            return result
        flags = _index(rows)
        if flags and (coverage["observation_state"] != "partial"
                      or not isinstance(coverage.get("publication_policy"), dict)
                      or coverage["publication_policy"].get("absence_is_removal") is not False):
            return _unknown("unconfirmed_absence_policy_unverified")
        membership = _validate_population(flags, observations, day)
        projected = project_population_findings(rows)
        if projected["malformed_sampled_findings"] or projected["unknown_dispositions"]:
            return _unknown("population_projection_unverified")
        for row, state in zip(projected["findings"], membership):
            row["currentRegisterEvidence"] = state
        cessation = _cessations(coverage.get("provider_participation_ceased"), flags, observations, day)
        return {"evidenceState": "SOURCE_RECORDED_NOT_REVERIFIED", "observedOn": day,
                "reportedFindings": len(rows), "recordedAbsentRegister": membership.count("ABSENT_AS_RECORDED"),
                "findings": projected, "participationCessations": cessation, "scope": _SOURCE_SCOPE}
    except (AttributeError, KeyError, TypeError, ValueError):
        return _unknown("population_identity_or_provenance_invalid")
