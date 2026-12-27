"""Daily, read-only audit of the selected public edition using the standard library."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
from collections import Counter
from datetime import date, datetime
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from app_payload_decision_facts import MEASUREMENT_VERSION, decision_inventory, disclosure_counts
from app_payload_disclosure_guide import extension_drift, guide, reconcile_guides, savings_occurrences
from app_payload_population_diagnostics import population_diagnostics
from cdr_atomic import atomic_write_json

MIB = 1024 * 1024


def _fetch(path, limit):
    url = "https://ar-app-data.jkokavec.workers.dev/v1/release/" + path
    req = Request(url, headers={"User-Agent": "AustralianRates/1.0", "Cache-Control": "no-cache",
                                "Accept-Encoding": "identity"})
    with urlopen(req, timeout=60) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized edition asset")
    return raw


def _asset(tag, kind, item, read):
    name = item["name"]
    size = item["bytes"]
    limit = MIB if kind == "core" else 12 * MIB
    if (not re.fullmatch(kind + r"-\d{4}-\d\d-\d\d-[0-9a-f]{12}\.json\.gz", name)
            or type(size) is not int or not 0 < size <= limit):
        raise ValueError("unexpected asset descriptor")
    raw = read(f"{tag}/{name}", size)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != item["sha256"]:
        raise ValueError(f"{kind} digest or size mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        plain = stream.read(192 * MIB + 1)
    if len(plain) > 192 * MIB:
        raise ValueError("oversized expanded asset")
    return json.loads(plain)


def selected_edition(read=_fetch):
    index = json.loads(read("app-payload-latest/dates-index.json", 8 * MIB))
    day = date.fromisoformat(index["latest_date"]).isoformat()
    head = index["revision_heads"][day]
    revision = head["revision"]
    if type(revision) is not int or not 1 <= revision <= 999999:
        raise ValueError("invalid revision")
    tag = f"app-payload-{day}-r{revision:06d}"
    raw = read(tag + "/manifest.json", 65536)
    if hashlib.sha256(raw).hexdigest() != head["manifest_sha256"]:
        raise ValueError("manifest digest mismatch")
    manifest = json.loads(raw)
    if manifest["tag"] != tag or manifest["run_date"] != day:
        raise ValueError("manifest identity mismatch")
    core, details = (_asset(tag, k, manifest["files"][k], read) for k in ("core", "details"))
    if core["run_date"] != day or details["run_date"] != day:
        raise ValueError("mixed publication dates")
    return head["manifest_sha256"], core, details


def _published_contract(day, details, sections, facts, guides):
    """Compare the whole edition under one generation. Never fall back per product."""
    products = details["products"]
    inventories = [p.get("decisionFacts") for p in products.values() if "decisionFacts" in p]
    if "decision_measurement_version" in details or any(
            isinstance(v, dict) and "measurementVersion" in v for v in inventories):
        version = details.get("decision_measurement_version")
        if type(version) is not int or version != MEASUREMENT_VERSION:
            return "invalid", list(products), extension_drift(products, "decisionGuide", guides)
        return ("measurements-v1", extension_drift(products, "decisionFacts", facts),
                extension_drift(products, "decisionGuide", guides))

    guided = (any("decisionGuide" in p for p in products.values()) or
              any(isinstance(v, dict) and "guideVersion" in v for v in inventories))
    if not inventories and not guided:
        return "pre-inventory", [], []
    # Prior inventory generations shared the same bonus parser. The guided
    # generation additionally used its own frozen review, brand and URL pins.
    previous = dict(decision_inventory(products, sections, original=True))
    prior_guides = {}
    if guided:
        catalog = json.loads(Path(__file__).with_name("disclosure_audit_guides_v1.json").read_bytes())
        occurrences = savings_occurrences(sections)
        for key, inventory in previous.items():
            evidence = guide(key, products[key], inventory, day, occurrences, original_catalog=catalog)
            if evidence:
                prior_guides[key] = evidence
                inventory["guideVersion"] = 1
    return ("guides-v1" if guided else "inventory-v1", extension_drift(products, "decisionFacts", previous),
            extension_drift(products, "decisionGuide", prior_guides))


def audit(core, details):
    sections, products = core["sections"], details["products"]
    if not products or any(not sections[k]["rates"] for k in ("Savings", "Mortgage", "TD")):
        raise ValueError("empty edition population")
    missing, unkeyed = Counter(), []
    mapped = {section: {"rates": []} for section in sections}
    for section, data in sections.items():
        for index, row in enumerate(data["rates"]):
            key = row.get("product_key") if isinstance(row, dict) else None
            if not isinstance(key, str) or not key.strip():
                unkeyed.append({"section": section, "rowIndex": index})
            elif key not in products:
                missing[key] += 1
            else:
                mapped[section]["rates"].append(row)
    facts = dict(decision_inventory(products, mapped))
    published = sum("decisionFacts" in p for p in products.values())
    guide_stats, guides = reconcile_guides(core["run_date"], products, facts, mapped)
    for key in guides["guides"]:
        facts[key]["guideVersion"] = 1
    contract, drift, guide_drift = _published_contract(core["run_date"], details, mapped, facts, guides["guides"])
    guides["guideDrift"] = guide_drift
    guide_stats.update(guideDrift=len(guide_drift), publishedDisclosureFormat=contract)
    coverage = core.get("coverage") or {}
    providers = coverage.get("provider_observations")
    # Older editions only provide failure groups. A single provider can
    # appear in several groups, so they cannot stand in for provider counts.
    failures = coverage.get("provider_failures") or coverage.get("failures") or []
    population = population_diagnostics(core)
    summary = {"date": core["run_date"], **disclosure_counts(facts.values()), **guide_stats,
               "providers": Counter(p["state"] for p in providers) if providers else None,
               "providerFailureGroups": len(failures),
               "providerPopulationEvidenceState": population["evidenceState"],
               "providerPopulationFindings": population["reportedFindings"],
               "providerPopulationAbsentRegister": population["recordedAbsentRegister"],
               "missingDetailRows": sum(missing.values()) + len(unkeyed),
               "publishedInventories": published,
               "inconsistentInventories": len(drift)}
    return {"summary": summary, **guides, "providerFailures": failures,
            "providerPopulationDiagnostics": population,
            "unresolvedProviders": [p for p in providers if p["state"] != "complete"] if providers else None,
            "missingDetails": missing, "unkeyedRows": unkeyed, "inconsistent": drift, "inventory": facts}


def selected_status(day, digest):
    """Check again after the potentially slow bank reads, before any verdict."""
    try:
        index = json.loads(_fetch("app-payload-latest/dates-index.json", 8 * MIB))
        if index["latest_date"] != day or index["revision_heads"][day]["manifest_sha256"] != digest:
            return "changed"
        return "selected"
    except (OSError, HTTPException, KeyError, ValueError, TypeError):
        return "unavailable"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--edition-only", action="store_true", help="Skip public bank reference checks")
    args = parser.parse_args()
    digest, core, details = selected_edition()
    report = audit(core, details)
    report["manifestSha256"] = digest
    atomic_write_json(args.output, report)
    print(json.dumps(report["summary"], indent=2))
    if not args.edition_only:
        from disclosure_source_watch import check_report, reference_report
        report["bankReferences"] = reference_report()
        report["selectionAfterReferences"] = selected_status(core["run_date"], digest)
        atomic_write_json(args.output, report)
        if report["selectionAfterReferences"] != "selected":
            raise SystemExit("Published edition changed or could not be rechecked during the audit.")
        check_report(report["bankReferences"])
    if core["run_date"] != datetime.now(ZoneInfo("Australia/Hobart")).date().isoformat():
        raise SystemExit("No current Hobart edition. Audit retained for selected date.")
    if report["summary"]["missingDetailRows"] or report["inconsistent"] or report["guideDrift"]:
        raise SystemExit("Incomplete or inconsistent row mapping. Inspect the inventory.")
    if not report["summary"]["reviewCurrent"] or report["summary"]["guideConflicts"]:
        print("::warning::Expired or conflicting bank evidence. Review the affected products.")
    if report["measurementDisagreements"] or report["unparsedScopes"]:
        print("::warning::Conflicting or unparsed bonus evidence. Inspect measurementDisagreements and unparsedScopes.")
    if report["unresolvedProviders"] != [] or report["providerFailures"] or report["summary"]["missingFields"]:
        print("::warning::Unresolved disclosures or providers. Inventory is not full financial coverage.")
    if (report["summary"]["providerPopulationEvidenceState"] != "SOURCE_RECORDED_NOT_REVERIFIED"
            or report["summary"]["providerPopulationFindings"]):
        print("::warning::Unverified population evidence. Inspect providerPopulationDiagnostics; absence is not removal.")


if __name__ == "__main__":
    main()
