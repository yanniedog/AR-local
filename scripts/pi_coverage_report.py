"""Bounded, read-only Pi coverage diagnostics; no URLs or response bodies emitted."""
import calendar
import collections
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata

MAX_PROVIDERS = 512
MAX_REQUESTS = 8192
DENIED = []


def safe(value, limit=80):
    text = str(value if value is not None else "unknown")
    text = re.sub(r"[a-zA-Z][a-zA-Z0-9+.-]*://\S+", "<url>", text)
    text = re.sub(r"[A-Za-z0-9_/+=-]{40,}", "<redacted>", text)
    return re.sub(r"[\x00-\x1f\x7f]", " ", text)[:limit]


def readonly_fd(path, *, directory=False):
    """Resolve every component relative to its open parent. Never follow Linux data links."""
    path = os.path.abspath(path)
    if sys.platform != "linux":
        return os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    current = os.open("/", flags)
    try:
        parts = path.strip("/").split("/")
        for part in (parts if directory else parts[:-1]):
            child = os.open(part, flags, dir_fd=current)
            os.close(current)
            current = child
        if directory:
            return os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("Expected a regular report file")
        except BaseException:
            os.close(fd)
            raise
        return fd
    finally:
        os.close(current)


@contextmanager
def entries(path):
    fd = readonly_fd(path, directory=True) if sys.platform == "linux" else None
    try:
        with os.scandir(path if fd is None else fd) as listing:
            yield listing
    finally:
        if fd is not None:
            os.close(fd)


def valid_day(name):
    try:
        return (isinstance(name, str) and name.startswith("20") and
                date.fromisoformat(name).isoformat() == name)
    except ValueError:
        return False


def exact_coverage_anchors(anchor_day):
    """Today, then nine exact horizons. Calendar months clamp to month end."""
    if not valid_day(anchor_day):
        raise ValueError("Expected an exact YYYY-MM-DD anchor date")
    day = date.fromisoformat(anchor_day)
    def months_before(n):
        year, month0 = divmod(day.year * 12 + day.month - 1 - n, 12)
        month = month0 + 1
        return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))
    anchors = [("today", day)]
    anchors.extend((f"{n}d", day - timedelta(days=n)) for n in (1, 3, 7, 14))
    anchors.extend((f"{n}m", months_before(n)) for n in (1, 3, 6, 9, 12))
    result = [(label, value.isoformat()) for label, value in anchors]
    if not all(valid_day(value) for _, value in result):
        raise ValueError("Anchor horizons outside supported date range")
    return result


def anchor_run_states(path, requested):
    """Distinguish absent exact names from non-directory/symlink evidence."""
    states = {day: "ABSENT" for day in requested}
    with entries(path) as listing:
        for entry in listing:
            if entry.name in states:
                try:
                    states[entry.name] = ("DIRECTORY" if entry.is_dir(follow_symlinks=False)
                                          else "UNVERIFIED")
                except OSError as error:
                    # Keep the failure scoped to this listed exact date, but
                    # preserve the existing non-success read-error exit.
                    DENIED.append(error)
                    states[entry.name] = "UNVERIFIED"
    return states


def run_names(path):
    with entries(path) as listing:
        return [entry.name for entry in listing
                if valid_day(entry.name) and entry.is_dir(follow_symlinks=False)]


def load(path, limit=4 << 20, *, missing=None, record=None):
    try:
        with os.fdopen(readonly_fd(path), "rb") as handle:
            data = handle.read(limit + 1)
        if len(data) > limit:
            return None
        if record is not None and (record.get("bytes") != len(data)
                                   or record.get("sha256") != hashlib.sha256(data).hexdigest()):
            return None
        return json.loads(data)
    except FileNotFoundError:
        return missing
    except OSError as error:
        DENIED.append(error)
        return None
    except (ValueError, RecursionError):
        return None


def count(value):
    return value if type(value) is int and value >= 0 else None


def counts(value):
    if not isinstance(value, dict) or len(value) > MAX_PROVIDERS:
        return None
    if any(not isinstance(k, str) or count(v) is None for k, v in value.items()):
        return None
    return value


def provider_names(status):
    aliases, states = {}, {}
    rows = status.get("provider_states")
    rows = rows if isinstance(rows, list) else []
    for row in rows[:MAX_PROVIDERS]:
        if not isinstance(row, dict):
            continue
        name = row.get("brand_name") or row.get("provider_dir") or row.get("provider_uid")
        if not isinstance(name, str):
            continue
        for key in (row.get("provider_dir"), row.get("provider_uid"), name):
            if isinstance(key, str):
                aliases[key] = name
        if count(row.get("failure_records")) is not None:
            states[name] = states.get(name, 0) + row["failure_records"]
    return aliases, states


def status_report(status):
    """Counts are aggregates; unresolved requests are a separate deduplicated sample."""
    status = status if isinstance(status, dict) else {}
    aliases, state_counts = provider_names(status)
    raw_counts = counts(status.get("by_provider"))
    if raw_counts is None and "by_provider" not in status and state_counts:
        raw_counts = state_counts
    provider_counts = collections.Counter()
    for name, number in (raw_counts or {}).items():
        provider_counts[safe(aliases.get(name, name), 64)] += number
    state_totals = collections.Counter()
    for name, number in state_counts.items():
        state_totals[safe(name, 64)] += number
    state_rows = status.get("provider_states")
    states_agree = (not isinstance(state_rows, list) or
                    (len(state_rows) <= MAX_PROVIDERS and state_totals == provider_counts and
                     all(isinstance(row, dict) and count(row.get("failure_records")) is not None
                         for row in state_rows)))
    total = count(status.get("total"))
    known = (total is not None and raw_counts is not None and
             sum(raw_counts.values()) == total and states_agree and
             status.get("failure_provenance_complete") is True)
    samples = collections.Counter()
    requests = status.get("unresolved_requests")
    request_schema_known = isinstance(requests, list)
    requests = requests if request_schema_known else []
    malformed = 0
    for row in requests[:MAX_REQUESTS]:
        if not isinstance(row, dict):
            malformed += 1
            continue
        name = next((row.get(key) for key in ("provider_dir", "provider_uid", "bank", "provider", "brand_name", "brand")
                     if isinstance(row.get(key), str) and row[key]), None)
        if name is None:
            malformed += 1
            continue
        key = (safe(aliases.get(name, name), 64), safe(row.get("phase"), 32),
               safe(row.get("failure_category") or row.get("category"), 40), safe(row.get("status"), 40))
        samples[key] += 1
    categories = {}
    raw_categories = status.get("by_provider_failure_category")
    if isinstance(raw_categories, dict):
        for name, values in list(raw_categories.items())[:MAX_PROVIDERS]:
            if counts(values) is not None:
                target = categories.setdefault(safe(aliases.get(name, name), 64), collections.Counter())
                target.update({safe(k, 40): v for k, v in values.items()})
    return {"total": total if known else None, "reported_total": total,
            "providers": dict(provider_counts), "categories": categories, "samples": samples,
            "sample_complete": request_schema_known and status.get("unresolved_requests_complete") is True and
                               len(requests) <= MAX_REQUESTS and not malformed,
            "sample_unknown": malformed, "capped": len(requests) > MAX_REQUESTS,
            "aggregates": {field: {safe(k, 40): v for k, v in (counts(status.get(field)) or {}).items()}
                           for field in ("by_phase", "by_status", "by_failure_category")}}


def journal_report(path):
    """Use one known journal, never sum natural/revision copies of the same failures."""
    rows, providers = [], collections.Counter()
    capped = False
    try:
        with os.fdopen(readonly_fd(path), "rb") as handle:
            for index in range(5001):
                line = handle.readline((64 << 10) + 1)
                if not line:
                    break
                if index == 5000 or len(line) > 64 << 10:
                    capped = True
                    break
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or not isinstance(row.get("bank"), str):
                    continue
                providers[row["bank"]] += 1
                rows.append(row)
    except OSError as error:
        DENIED.append(error)
    # EOF in an append-only journal is a sample, never finalization evidence.
    report = status_report({"total": sum(providers.values()), "by_provider": dict(providers),
                            "unresolved_requests": rows, "unresolved_requests_complete": False,
                            "failure_provenance_complete": False})
    report["capped"] = capped
    return report


def shape(node):
    if not isinstance(node, dict):
        return type(node).__name__
    return {safe(k, 40): (v if isinstance(v, (int, float, bool, type(None))) else
                          type(v).__name__ + ("[%d]" % len(v) if isinstance(v, (list, dict)) else ""))
            for k, v in list(node.items())[:60]}


def public_population_label(value):
    """Conservative display label: never emit shortened/path-like input as identity."""
    if (not isinstance(value, str) or not value or value != value.strip()
            or len(value) > 64 or safe(value, 64) != value
            or any(ch in value for ch in ("/", "\\", ":", "@"))
            or any(unicodedata.category(ch).startswith("C") for ch in value)
            or re.search(r"(?i)\b(?:https?|www\.|localhost\b)", value)
            # Conservatively withhold dotted tokens, including bare DNS names.
            # A legitimate dotted brand label can be withheld rather than leaked.
            or re.search(r"[\w-]+[.\u3002\uff0e\uff61][\w-]+", value)
            or re.search(r"(?:\d{1,3}\.){3}\d{1,3}", value)):
        return None
    return value


def project_population_findings(findings):
    """A bounded enumeration of one observed report list, never a coverage verdict."""
    if not isinstance(findings, list):
        return {"reported_findings": None, "shown_findings": 0,
                "omitted_findings": None, "malformed_sampled_findings": None,
                "unknown_dispositions": None, "label_withheld_findings": None, "capped": None,
                "enumeration_complete": False, "findings": []}
    rows = []
    malformed = unknown_dispositions = withheld = 0
    for finding in findings[:MAX_PROVIDERS]:
        if not isinstance(finding, dict):
            malformed += 1
            continue
        label = public_population_label(finding.get("provider"))
        if label is None:
            withheld += 1
        disposition = finding.get("disposition")
        disposition = (disposition if isinstance(disposition, str) and disposition in
                       {"UNVERIFIED_SOURCE_ABSENCE", "CDR_PARTICIPATION_CEASED"} else None)
        if disposition is None:
            unknown_dispositions += 1
        known = finding.get("population_known")
        last = finding.get("last_nonempty")
        last_nonempty = None
        if isinstance(last, dict):
            day = last.get("observation_date")
            try:
                if (isinstance(day, str) and re.fullmatch(r"20\d\d-\d\d-\d\d", day)
                        and date.fromisoformat(day).isoformat() == day):
                    last_nonempty = {"observation_date": day,
                                     "products": count(last.get("products")),
                                     "rates": count(last.get("rates"))}
            except ValueError:
                pass
        # Do not copy provider identities, endpoints, source paths, raw evidence
        # or arbitrary metadata into hosted logs. No absence becomes a removal.
        rows.append({"provider": label if label is not None else "<withheld>",
                     "disposition": disposition, "population_known": known if type(known) is bool else None,
                     "last_nonempty": last_nonempty,
                     **({"label_withheld": True} if label is None else {})})
    return {"reported_findings": len(findings), "shown_findings": len(rows),
            "omitted_findings": len(findings) - len(rows),
            "malformed_sampled_findings": malformed,
            "unknown_dispositions": unknown_dispositions, "label_withheld_findings": withheld,
            "capped": len(findings) > MAX_PROVIDERS,
            "enumeration_complete": len(findings) == len(rows) and not unknown_dispositions and not withheld,
            "findings": rows}


def validated_population(value, day):
    block = value.get("provider_population") if isinstance(value, dict) else None
    if not isinstance(block, dict) or value.get("run_date") != day:
        return None
    status, findings = block.get("status"), block.get("findings")
    if (status not in ("PASS", "WARN", "UNKNOWN") or not isinstance(findings, list)
            or (status != "UNKNOWN" and block.get("unresolved_prior"))
            or (status == "WARN") != bool(findings) or len(findings) > MAX_PROVIDERS):
        return None
    providers = []
    for row in findings:
        name = row.get("provider") if isinstance(row, dict) else None
        if (not isinstance(name, str) or not name.strip() or name in providers
                or row.get("code") != "provider_population_disappeared"
                or row.get("severity") != "HIGH" or row.get("population_known") is not False
                or row.get("disposition") != "UNVERIFIED_SOURCE_ABSENCE"
                or any(count(row.get(k)) is None for k in ("products_prev", "products_curr",
                                                          "rates_prev", "rates_curr"))):
            return None
        carried = row.get("carried_unresolved") is True or isinstance(row.get("historical_absence"), dict)
        if not carried and (not row["products_prev"] or row["products_curr"] or row["rates_curr"]):
            return None
        providers.append(name)
    return status, findings, block


def population_display(findings):
    """Keep the documented legacy sample and explicitly enumerate the bounded list."""
    projected = project_population_findings(findings)
    legacy = [row["provider"] for row in projected["findings"][:12]]
    return legacy, {"legacy_sample_limit": 12, "legacy_sample_count": len(legacy),
                    "legacy_sample_omitted_shown_findings": len(projected["findings"]) - len(legacy),
                    **projected}


def project_participation_cessations(rows, day, *, population_validated):
    """Separate source assertions; this reader never re-verifies lifecycle evidence."""
    evidence_state = ("SOURCE_RECORDED_DISPOSITIONS_NOT_REVERIFIED" if population_validated
                      else "UNVALIDATED_SOURCE_LIST")
    if not isinstance(rows, list):
        return {"evidence_state": evidence_state, "reported_cessations": None,
                "shown_cessations": 0, "omitted_cessations": None,
                "malformed_sampled_cessations": None, "label_withheld_cessations": None,
                "capped": None, "enumeration_complete": False, "cessations": []}
    result = []
    malformed = withheld = 0
    for row in rows[:MAX_PROVIDERS]:
        if not isinstance(row, dict):
            malformed += 1
            continue
        label = public_population_label(row.get("provider"))
        if label is None:
            withheld += 1
        observed = row.get("observed_at")
        # Only an actual timestamp with timezone can be emitted, never copied
        # arbitrary evidence text. Keep the exact timestamp string if valid.
        try:
            valid_timestamp = (isinstance(observed, str) and bool(re.fullmatch(
                r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", observed))
                and datetime.fromisoformat(observed.replace("Z", "+00:00")).tzinfo is not None)
        except ValueError:
            valid_timestamp = False
        recorded = (valid_timestamp and row.get("applicable_observation_date") == day
                    and valid_day(day) and row.get("disposition") == "CDR_PARTICIPATION_CEASED"
                    and row.get("current_register_membership") == "absent"
                    and row.get("product_withdrawal_confirmed") is False)
        if not recorded:
            malformed += 1
        result.append({"provider": label if label is not None else "<withheld>",
                       "recorded_disposition": "CDR_PARTICIPATION_CEASED" if recorded else None,
                       "observed_at": observed if valid_timestamp else None,
                       "applicable_observation_date": day if recorded else None,
                       "current_register_membership_as_recorded": "absent" if recorded else None,
                       "product_withdrawal_confirmed": False if recorded else None,
                       **({"label_withheld": True} if label is None else {})})
    return {"evidence_state": evidence_state, "reported_cessations": len(rows),
            "shown_cessations": len(result), "omitted_cessations": len(rows) - len(result),
            "malformed_sampled_cessations": malformed, "label_withheld_cessations": withheld,
            "capped": len(rows) > MAX_PROVIDERS,
            "enumeration_complete": len(rows) == len(result) and not malformed and not withheld,
            "cessations": result,
            "scope": "separate source assertions; never evidence of product withdrawal"}


def population_not_checked(value, day):
    block = value.get("provider_population") if isinstance(value, dict) and value.get("run_date") == day else None
    findings = block.get("findings") if isinstance(block, dict) else None
    reported = len(findings) if isinstance(findings, list) else None
    return {"status": "NOT_CHECKED", "reported_findings": reported,
            "capped": reported > MAX_PROVIDERS if reported is not None else None,
            "enumeration_complete": False,
            # A correct-day but invalid/oversized block remains NOT_CHECKED;
            # keep only its bounded projection, never upgrade its evidence.
            "unvalidated_findings": ({"evidence_state": "UNVALIDATED_SOURCE_LIST",
                                      **project_population_findings(findings)}
                                     if isinstance(findings, list) else None),
            "participation_cessations": (project_participation_cessations(
                block.get("participation_cessations"), day, population_validated=False)
                if isinstance(block, dict) and "participation_cessations" in block else None),
            "scope": "source population schema/date/provenance or bound unverified"}


def population_report(value, day):
    validated = validated_population(value, day)
    if validated is None:
        return "NOT_CHECKED", population_not_checked(value, day)
    status, findings, block = validated
    legacy, projected = population_display(findings)
    # The current parser accepts UNKNOWN with an inherited unresolved list but
    # does not verify its rows against this observation. Expose the bounded list
    # separately, explicitly unvalidated, never merge it into verified findings.
    inherited = None
    if status == "UNKNOWN" and "unresolved_prior" in block:
        inherited = {"evidence_state": "UNVALIDATED_PRIOR_LIST",
                     **project_population_findings(block.get("unresolved_prior"))}
    cessations = (project_participation_cessations(block.get("participation_cessations"), day,
                                                   population_validated=status in ("PASS", "WARN"))
                  if "participation_cessations" in block else None)
    return [(status, legacy)], {"status": status, "findings": projected,
                               "unresolved_prior": inherited,
                               "participation_cessations": cessations,
                               "scope": "validated report-list enumeration; not coverage completeness or withdrawal"}


def population_summary(value, day):
    """Legacy label sample compatibility; day_report includes full diagnostics."""
    return population_report(value, day)[0]


def digest(document, *omit):
    material = {key: value for key, value in document.items() if key not in omit}
    canonical = json.dumps(material, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((canonical + "\n").encode()).hexdigest()


def metadata_names(directory, pattern, maximum):
    names = []
    try:
        with entries(directory) as listing:
            for item in listing:
                if not item.name.endswith(".json"):
                    continue
                name = item.name[:-5]
                if (len(names) >= maximum or not re.fullmatch(pattern, name)
                        or not item.is_file(follow_symlinks=False)):
                    raise ValueError
                names.append(name)
    except FileNotFoundError:
        pass
    return names


def metadata(path, limit=65536):
    value = load(path, limit)
    if not isinstance(value, dict):
        raise ValueError
    return value


def selected_generation(directory, day, events):
    """Mirror the bounded historical receipt chain without importing a writable checkout."""
    decisions = {}
    for name in metadata_names(directory, r"[0-9a-f]{64}", 16):
        receipt = metadata(os.path.join(directory, name + ".json"))
        prior, candidate = receipt["previous_generation_id"], receipt["candidate_generation_id"]
        selected = receipt["selected"]
        if (receipt["schema_version"] != 1 or receipt["observation_date"] != day
                or digest(receipt) != name or type(selected) is not bool or prior == candidate
                or events[prior]["event_digest"] != receipt["previous_event_digest"]
                or events[candidate]["event_digest"] != receipt["candidate_event_digest"]):
            raise ValueError
        # A reconsidered refusal can have an acceptance for the same pair.
        predecessor, outcomes = decisions.setdefault(candidate, (prior, set()))
        if prior != predecessor or selected in outcomes:
            raise ValueError
        outcomes.add(selected)
    if not events:
        return None
    initial = set(events) - set(decisions)
    if len(initial) != 1:
        raise ValueError
    current = initial.pop()
    while decisions:
        ready = [key for key, (previous, _) in decisions.items() if previous == current]
        accepted = [key for key in ready if True in decisions[key][1]]
        if not ready or len(accepted) > 1 or (not accepted and len(ready) != len(decisions)):
            raise ValueError
        for key in ready:
            del decisions[key]
        if accepted:
            current = accepted[0]
    return current


def selected_contract(state, day):
    directory = os.path.join(state, "export-contracts-v2", day)
    events = {}
    for generation in metadata_names(directory, rf"obs-{day}-[0-9a-f]{{16}}", 8):
        event = metadata(os.path.join(state, "ledger-v2", "events", day, generation + ".json"))
        if (event["generation_id"] != generation or event["observation_date"] != day
                or event["schema_version"] != 2 or event["ledger_state"] != "finalized"
                or event["contract_path"] != f"export-contracts-v2/{day}/{generation}.json"
                or digest(event, "event_digest") != event["event_digest"]):
            raise ValueError
        events[generation] = event
    generation = selected_generation(os.path.join(state, "observation-selections-v1", day), day, events)
    if generation is None:
        return None
    event = events[generation]
    contract = metadata(os.path.join(directory, generation + ".json"), 16 << 20)
    if (contract["schema_version"] != 2 or contract["generation_id"] != generation
            or contract["observation_date"] != day or contract["observation_state"] != event["observation_state"]
            or contract["contract_digest"] != event["contract_digest"]
            or digest(contract, "contract_digest", "generation_id") != event["contract_digest"]):
        raise ValueError
    source = contract["source_path"]
    revision = re.fullmatch(rf"runs/{day}/_revisions/([A-Za-z0-9_-]{{1,100}})/_exports", source)
    if not revision and source != f"runs/{day}/_exports":
        raise ValueError
    marker_name = f"{day}.revision.{revision[1]}.json" if revision else f"{day}.done.json"
    if contract["completion_marker_path"] != marker_name:
        raise ValueError
    marker = metadata(os.path.join(state, marker_name))
    if (marker["finalization_schema_version"] != 2 or marker["run_date"] != day
            or marker["generation_id"] != generation or marker["ledger_state"] != "finalized"
            or marker["observation_state"] != event["observation_state"]
            or marker["export_contract_path"] != event["contract_path"]
            or marker["export_contract_digest"] != event["contract_digest"]
            or marker["ledger_event_digest"] != event["event_digest"]):
        raise ValueError
    return contract, event["event_digest"]


def selected_files(root):
    day = os.path.basename(root)
    if not valid_day(day) or os.path.basename(os.path.dirname(root)) != "runs":
        return None
    data = os.path.dirname(os.path.dirname(root))
    state = os.path.join(data, "state")
    binding = selected_contract(state, day)
    missing = object()
    pointer = load(os.path.join(state, "observation-pointers-v2", "latest-observation.json"), 65536, missing=missing)
    if pointer is not missing:
        if not isinstance(pointer, dict) or not valid_day(pointer.get("observation_date")):
            raise ValueError
        if pointer["observation_date"] == day:
            if binding is None:
                raise ValueError
            contract, event_digest = binding
            if (pointer["schema_version"] != 2 or pointer["generation_id"] != contract["generation_id"]
                    or pointer["observation_state"] != contract["observation_state"]
                    or pointer["ledger_event_digest"] != event_digest
                    or pointer["marker_path"] != contract["completion_marker_path"]
                    or pointer["export_path"] != contract["source_path"]):
                raise ValueError
    if binding is None:
        return None
    contract, _ = binding
    directory = os.path.join(data, contract["source_path"])

    def artifact(name, limit):
        matching = [record for record in contract["artifacts"] if record["path"] == name]
        if len(matching) == 1:
            return load(os.path.join(directory, name), limit, record=matching[0])
        return None

    return artifact("ingest-status.json", 4 << 20), artifact("provider-population-report.json", 512 << 10)


def day_report(root):
    try:
        selected = selected_files(root)
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return dict(status_report(None), source="selection-unverified", population="NOT_CHECKED",
                    population_diagnostics=population_not_checked(None, os.path.basename(root))), None
    if selected is not None:
        status, population = selected
        summary, diagnostics = population_report(population, os.path.basename(root))
        return dict(status_report(status), source="selected-ingest-status",
                    population=summary, population_diagnostics=diagnostics), status
    # Only a missing file permits fallback. A broken export must remain unknown.
    missing = object()
    for directory in ("_exports", "banks"):
        status = load(os.path.join(root, directory, "ingest-status.json"), 64 << 20, missing=missing)
        if status is not missing:
            report = status_report(status)
            report["source"] = "ingest-status"
            break
    else:
        status = None
        report = journal_report(os.path.join(root, "banks", "failures.jsonl"))
        report["source"] = "primary-journal"
    value = load(os.path.join(root, "_exports", "provider-population-report.json"))
    report["population"], report["population_diagnostics"] = population_report(value, os.path.basename(root))
    return report, status


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    data = args[0] if args else "/srv/ar-local/data"
    if args and args[0] == "--anchor-date":
        args = ["/srv/ar-local/data", *args]
        data = args[0]
    anchors = None
    if len(args) > 1 and args[1] == "--anchor-date":
        try:
            if len(args) != 3:
                raise ValueError("Expected one anchor date")
            anchors = exact_coverage_anchors(args[2])
        except ValueError:
            print("INVALID_ANCHOR_DATE expected YYYY-MM-DD")
            return 2
    else:
        days = max(1, min(60, int(args[1]))) if len(args) > 1 else 14
    runs = os.path.join(data, "runs")
    DENIED.clear()
    try:
        if anchors is None:
            dates = sorted(run_names(runs))[-days:]
        else:
            horizon = {day: label for label, day in anchors}
            dates = sorted(horizon)
            states = anchor_run_states(runs, dates)
    except OSError as error:
        print("RUNS_UNREADABLE", safe(type(error).__name__))
        return 3
    by_provider = collections.defaultdict(dict)
    unknown = False
    status_known = 0
    latest_readable = None
    for day in dates:
        if anchors is not None and states[day] != "DIRECTORY":
            unknown = True
            disposition = ("NOT_ASSESSED" if states[day] == "ABSENT" else "UNKNOWN")
            reason = ("exact_run_directory_absent" if states[day] == "ABSENT"
                      else "exact_run_path_not_verified_directory")
            print("ANCHOR", horizon[day], day, "status=" + disposition, "reason=" + reason)
            continue
        report, status = day_report(os.path.join(runs, day))
        unknown |= report["total"] is None
        status_known += report["total"] is not None
        if anchors is not None:
            print("ANCHOR", horizon[day], day,
                  "status=" + ("UNKNOWN" if report["total"] is None else "STATUS_READ"),
                  "population=" + json.dumps(report["population"]))
        print("DAY", day, "failure_rows=%s" % (report["total"] if report["total"] is not None else "UNKNOWN"),
              "reported_total=%s" % report["reported_total"],
              "providers=%d" % sum(v > 0 for v in report["providers"].values()),
              "population=%s" % json.dumps(report["population"]),
              "population_diagnostics=%s" % json.dumps(report["population_diagnostics"]),
              "source=%s" % report["source"],
              "request_sample=%d" % sum(report["samples"].values()),
              "sample_complete=%s" % report["sample_complete"], "CAPPED" if report["capped"] else "")
        if anchors is None and day == dates[-1]:
            print("STATUS_SHAPE", json.dumps(shape(status)))
            print("FAILURE_AGGREGATES", json.dumps(report["aggregates"])[:8000])
        elif anchors is not None and report["total"] is not None:
            latest_readable = (day, shape(status), report["aggregates"])
        names = set(report["providers"]) | {key[0] for key in report["samples"]}
        for name in sorted(names)[:MAX_PROVIDERS]:
            number = report["providers"].get(name) if report["total"] is not None else None
            if number == 0:
                continue
            sample = ["%s/%s/%s x%d" % (*key[1:], n) for key, n in report["samples"].items() if key[0] == name][:16]
            by_provider[name][day] = (number, report["categories"].get(name, {}), sample)
    if anchors is not None:
        if latest_readable is not None:
            day, status_shape, aggregates = latest_readable
            print("ANCHOR_REPORT_SUMMARY date=" + day)
            print("STATUS_SHAPE", json.dumps(status_shape))
            print("FAILURE_AGGREGATES", json.dumps(aggregates)[:8000])
        print("ANCHOR_SUMMARY requested=%d exact_directories=%d status_known=%d" %
              (len(dates), sum(value == "DIRECTORY" for value in states.values()), status_known))
    print("PROVIDER_TABLE days=%d" %
          (len(dates) if anchors is None else sum(value == "DIRECTORY" for value in states.values())))
    for name, history in sorted(by_provider.items(), key=lambda item: -len(item[1]))[:MAX_PROVIDERS]:
        last = max(history)
        number, categories, sample = history[last]
        print(" ", name, "days=%d last=%s failures=%s" % (len(history), last, number if number is not None else "UNKNOWN"),
              "categories=" + json.dumps(categories)[:1200], "request_sample=" + "; ".join(sample)[:2000])
    for pointer in ("latest-observation.json", "latest-complete.json"):
        value = load(os.path.join(data, "state", "observation-pointers-v2", pointer))
        print("POINTER", pointer, json.dumps({k: safe(value[k]) for k in
              ("generation_id", "observation_date", "observation_state") if k in value}) if isinstance(value, dict) else "absent")
    if DENIED:
        print("PERMISSION_OR_READ_ERRORS", len(DENIED), type(DENIED[0]).__name__)
        return 3
    return 2 if unknown or not dates else 0


if __name__ == "__main__":
    raise SystemExit(main())
