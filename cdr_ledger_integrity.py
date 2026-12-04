"""Integrity manifests + continuity verification for the permanent CDR ledger.

Provides tamper-evidence and missing-day/gap detection over the immutable daily
partitions, per the Permanent CDR Ledger Invariant (audit Section 2 / Phase 0A).

Each finalized day gets an integrity manifest recording the SHA-256 of every file
in its ``_exports`` partition, the banking rate count, and a hash-chain link to the
previous day's manifest. Known gaps (e.g. 2026-05-14) are recorded as explicit gap
manifests in the chain — never fabricated from later data.

Manifests are DERIVED metadata stored beside the daily completion markers (the
state dir), separate from the immutable ledger bytes they describe. (Re)generating
them never mutates ledger data. True off-device tamper-anchoring is an operational
follow-up; this module makes accidental change / corruption / loss / gap-fill
DETECTABLE against a stored baseline.

CLI:
    python -m cdr_ledger_integrity build    # (re)generate the manifest chain
    python -m cdr_ledger_integrity verify   # exit non-zero on any integrity finding
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

from ar_local_pi_runtime import (
    data_runs_root,
    data_state_root,
    export_manifest_is_valid,
    load_exports_manifest,
    manifest_banks_rate_count,
)


class LedgerIntegrityError(RuntimeError):
    """Raised when an append would erase tamper-evidence (e.g. an unreadable manifest)."""

# Ledger epoch and the explicit, must-never-be-fabricated gaps.
LEDGER_EPOCH = "2026-05-13"
KNOWN_GAPS = ("2026-05-14",)

_DATE_FMT = "%Y-%m-%d"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def local_date() -> str:
    return datetime.now().strftime(_DATE_FMT)


def _validate_range(epoch: str, today: str) -> None:
    """Reject an inverted range early so it can't masquerade as an empty chain."""
    start = datetime.strptime(epoch, _DATE_FMT).date()
    end = datetime.strptime(today, _DATE_FMT).date()
    if end < start:
        raise ValueError(f"ledger range inverted: today ({today}) is before epoch ({epoch})")


def iter_ledger_dates(epoch: str, today: str) -> Iterable[str]:
    """Yield every YYYY-MM-DD from ``epoch`` to ``today`` inclusive."""
    start = datetime.strptime(epoch, _DATE_FMT).date()
    end = datetime.strptime(today, _DATE_FMT).date()
    day = start
    while day <= end:
        yield day.strftime(_DATE_FMT)
        day += timedelta(days=1)


def _write_json_atomic(path: Path, data: dict) -> None:
    """Write JSON via a temp file + rename so an interrupt can't leave half a file."""
    # Unique temp name: concurrent writers of the same manifest must not share one.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{os.urandom(6).hex()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def export_root_for(runs_root: Path, date: str) -> Path:
    return (runs_root / date / "_exports").resolve()


def manifest_path(state_dir: Path, date: str) -> Path:
    return state_dir / f"{date}.integrity.json"


def _export_root_has_content(root: Path) -> bool:
    return root.is_dir() and any(root.iterdir())


def _completion_marker_ok(state_dir: Path, date: str) -> bool:
    """Whether ``date`` has a trusted completion marker (mirrors cdr_daily)."""
    # Filename mirrors cdr_daily.marker_path; checked here (not imported) to avoid a
    # circular import, since cdr_daily imports this module.
    try:
        recorded = json.loads((state_dir / f"{date}.done.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(recorded, dict) and manifest_banks_rate_count(recorded) > 0


def _is_finalized_day(runs_root: Path, state_dir: Path, date: str, gaps: set) -> bool:
    """Whether ``date`` is a real ledger day eligible for an integrity manifest.

    A known gap qualifies. Otherwise the day must be genuinely finalized — the same
    bar cdr_daily.marker_is_trustworthy uses: a trusted completion marker
    (``<date>.done.json`` with banking rates) AND a valid export manifest whose
    run_date matches. Raw ``_exports`` content is not enough, nor is the export
    manifest alone: the RAM-staged ingest copies the export tree into place before
    the zero-rate guard / marker write, so a crashed run can leave a markerless or
    partial day behind (Codex). Gating on both stops an uncompleted day being
    baselined as a clean ledger entry.
    """
    if date in gaps:
        return True
    if not _completion_marker_ok(state_dir, date):
        return False
    manifest = load_exports_manifest(export_root_for(runs_root, date))
    return (
        manifest is not None
        and str(manifest.get("run_date") or "") == date
        and export_manifest_is_valid(manifest)
    )


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_export_root(export_root: Path) -> list[dict]:
    """Sorted [{path, sha256, size}] for every file under ``export_root``."""
    files = []
    for path in sorted(p for p in export_root.rglob("*") if p.is_file()):
        rel = path.relative_to(export_root).as_posix()
        files.append({"path": rel, "sha256": hash_file(path), "size": path.stat().st_size})
    return files


def row_count(export_root: Path) -> int:
    manifest = load_exports_manifest(export_root)
    return manifest_banks_rate_count(manifest) if manifest else 0


def chain_sha(record: dict) -> str:
    """Stable hash over the chain-relevant fields (excludes volatile computed_at).

    Includes prev_sha so altering any earlier link cascades through every later
    day's sha — a proper hash chain.
    """
    payload = {
        "date": record.get("date"),
        "gap": bool(record.get("gap")),
        "files": record.get("files") or [],
        "row_count": record.get("row_count", 0),
        "prev_sha": record.get("prev_sha"),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def compute_record(runs_root: Path, date: str, prev_sha: Optional[str], known_gaps: set[str]) -> dict:
    """Build the integrity record for one ledger date (gap or finalized).

    ``known_gaps`` is a set materialized once by the caller (cheap membership in
    the per-date loop).
    """
    export_root = export_root_for(runs_root, date)
    if date in known_gaps:
        return {
            "date": date,
            "gap": True,
            "files": [],
            "row_count": 0,
            "prev_sha": prev_sha,
            "computed_at": datetime.now().isoformat(timespec="seconds"),
        }
    return {
        "date": date,
        "gap": False,
        "files": hash_export_root(export_root),
        "row_count": row_count(export_root),
        "prev_sha": prev_sha,
        "computed_at": datetime.now().isoformat(timespec="seconds"),
    }


def build_chain(
    runs_root: Path,
    state_dir: Path,
    epoch: str = LEDGER_EPOCH,
    today: Optional[str] = None,
    known_gaps: Iterable[str] = KNOWN_GAPS,
) -> dict:
    """Generate/refresh the integrity manifest chain from epoch to today.

    Skips dates with neither partition content nor a known-gap status (not yet
    finalized) so the chain only links real, present days. Returns a summary.
    """
    today = today or local_date()
    _validate_range(epoch, today)
    state_dir.mkdir(parents=True, exist_ok=True)
    # A full rebuild regenerates every manifest from the partitions, so it supersedes
    # an interrupted append; dropping its pending writes stops a later append from
    # replaying stale records over the rebuilt baselines.
    (state_dir / _PENDING_WRITES).unlink(missing_ok=True)
    gaps = set(known_gaps)
    prev_sha: Optional[str] = None
    written, skipped, gap_days = [], [], []
    for date in iter_ledger_dates(epoch, today):
        is_gap = date in gaps
        if not _is_finalized_day(runs_root, state_dir, date, gaps):
            skipped.append(date)
            continue
        record = compute_record(runs_root, date, prev_sha, gaps)
        _write_json_atomic(manifest_path(state_dir, date), record)
        prev_sha = chain_sha(record)
        (gap_days if is_gap else written).append(date)
    return {"written": written, "gaps": gap_days, "skipped": skipped, "head_sha": prev_sha}


_MANIFEST_SUFFIX = ".integrity.json"


def _latest_manifest_before(state_dir: Path, epoch: str, date: str) -> tuple[Optional[str], Optional[str]]:
    """``(date, chain_sha)`` of the most recent existing manifest strictly before ``date``.

    Single directory listing (not a per-day stat loop from the epoch) so the daily
    ingest's head lookup stays O(#manifests) however far back the epoch is (Gemini).
    """
    if not state_dir.is_dir():
        return None, None
    days = sorted(
        day
        for path in state_dir.glob(f"*{_MANIFEST_SUFFIX}")
        if _DATE_RE.match(day := path.name[: -len(_MANIFEST_SUFFIX)]) and epoch <= day < date
    )
    for day in reversed(days):
        try:
            record = json.loads(manifest_path(state_dir, day).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            # Don't skip + later overwrite a corrupt head manifest: that would erase
            # the UNREADABLE evidence verify_chain should report (Codex). Refuse so
            # the corrupt manifest is preserved and surfaced.
            raise LedgerIntegrityError(
                f"unreadable integrity manifest for {day}; refusing to append over it "
                f"(run `cdr_ledger_integrity verify`): {exc}"
            ) from exc
        return day, chain_sha(record)
    return None, None


def latest_manifest_sha_before(state_dir: Path, epoch: str, date: str) -> Optional[str]:
    """chain_sha of the most recent existing manifest strictly before ``date``."""
    return _latest_manifest_before(state_dir, epoch, date)[1]


def append_day_manifest(
    runs_root: Path,
    state_dir: Path,
    date: str,
    epoch: str = LEDGER_EPOCH,
    known_gaps: Iterable[str] = KNOWN_GAPS,
) -> dict:
    """Generate/refresh ``date``'s integrity manifest, keeping the chain contiguous.

    Cheap incremental alternative to a full ``build_chain`` for the daily ingest:
    finds the prior chain head via one directory listing, then **backfills any
    finalized day between that head and ``date`` whose manifest is missing** before
    linking ``date``. Backfilling matters because otherwise a day whose best-effort
    manifest write failed becomes a permanent hole, and healing it later would
    orphan its successor's ``prev_sha`` (BROKEN_CHAIN until a full rebuild) — Codex.
    The backfill range is normally empty (consecutive days) so the common case
    still only hashes ``date``. Returns ``date``'s record.
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    _replay_pending_writes(state_dir)
    gaps = set(known_gaps)
    prev_date, prev_sha = _latest_manifest_before(state_dir, epoch, date)
    # Build every record and check every successor before writing anything, so a
    # successor that cannot be relinked fails the append with no partial writes.
    pending: list[tuple[Path, dict]] = []
    # By construction no manifests exist strictly between prev_date and date, so any
    # finalized day in that span is a hole to backfill (in order) before `date`.
    for day in iter_ledger_dates(prev_date or epoch, date):
        if day == date or (prev_date is not None and day <= prev_date):
            continue
        if _is_finalized_day(runs_root, state_dir, day, gaps):
            filler = compute_record(runs_root, day, prev_sha, gaps)
            pending.append((manifest_path(state_dir, day), filler))
            prev_sha = chain_sha(filler)
    record = compute_record(runs_root, date, prev_sha, gaps)
    pending.append((manifest_path(state_dir, date), record))
    pending.extend(_relinked(_load_successors(runs_root, state_dir, epoch, date, gaps), chain_sha(record)))
    _commit_writes(state_dir, pending)
    return record


def _load_successors(runs_root: Path, state_dir: Path, epoch: str, date: str,
                     gaps: set) -> list[tuple[Path, dict]]:
    """Read and check the manifests after ``date`` that a rewrite must relink.

    Re-running an older ``--date`` after newer manifests exist changes that day's
    chain sha, which would orphan its successor's ``prev_sha``. Only the link is
    later updated: each successor keeps its recorded file hashes and row count, so
    drift in a later partition is still reported by ``verify_chain`` rather than
    being re-baselined. A missing, unreadable or malformed successor, or a later link
    that is already broken, fails closed here, before the caller writes anything.
    """
    if not state_dir.is_dir():
        return []
    later = {
        day
        for path in state_dir.glob(f"*{_MANIFEST_SUFFIX}")
        if _DATE_RE.match(day := path.name[: -len(_MANIFEST_SUFFIX)]) and epoch <= day and day > date
    }
    if not later:
        return []
    # A missing baseline has no filename to enumerate. Check known gaps and
    # finalized dates inside the existing chain before rewriting later links.
    last = max(later)
    candidates = gaps | {path.name.removesuffix(".done.json") for path in state_dir.glob("*.done.json")}
    for day in sorted(candidates - later):
        if date < day < last and _DATE_RE.fullmatch(day) and _is_finalized_day(runs_root, state_dir, day, gaps):
            raise ValueError(f"cannot relink missing integrity manifest for {day}")
    successors: list[tuple[Path, dict]] = []
    for day in sorted(later):
        path = manifest_path(state_dir, day)
        try:
            successor = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"cannot relink unreadable integrity manifest for {day}") from exc
        if not isinstance(successor, dict) or successor.get("date") != day:
            raise ValueError(f"cannot relink malformed integrity manifest for {day}")
        if successors and successor.get("prev_sha") != chain_sha(successors[-1][1]):
            # The later chain is already broken (e.g. an edited baseline). Relinking
            # would overwrite the link that reports it, so leave it for verify_chain.
            raise ValueError(f"cannot relink: integrity chain is already broken at {day}")
        successors.append((path, successor))
    return successors


def _relinked(successors: list[tuple[Path, dict]], head_sha: str) -> list[tuple[Path, dict]]:
    """Return the successor manifests whose link must change to follow ``head_sha``."""
    writes: list[tuple[Path, dict]] = []
    prev_sha = head_sha
    for path, successor in successors:
        if successor.get("prev_sha") != prev_sha:
            successor = {**successor, "prev_sha": prev_sha}
            writes.append((path, successor))
        prev_sha = chain_sha(successor)
    return writes


# One append rewrites several manifests. They are recorded here first and the file
# is removed once every write lands, so an interrupted append is finished by the
# next append instead of leaving a half-relinked chain behind.
_PENDING_WRITES = "ledger-append.pending"


def _commit_writes(state_dir: Path, writes: list[tuple[Path, dict]]) -> None:
    journal = state_dir / _PENDING_WRITES
    _write_json_atomic(journal, {"writes": [[path.name, value] for path, value in writes]})
    for path, value in writes:
        _write_json_atomic(path, value)
    journal.unlink()


def _replay_pending_writes(state_dir: Path) -> None:
    journal = state_dir / _PENDING_WRITES
    if not journal.exists():
        return
    try:
        writes = json.loads(journal.read_text(encoding="utf-8"))["writes"]
        entries = [(str(name), value) for name, value in writes]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError("cannot finish an interrupted ledger append: pending writes are unreadable") from exc
    for name, value in entries:
        day = name.removesuffix(_MANIFEST_SUFFIX)
        if name == day or not _DATE_RE.fullmatch(day) or not isinstance(value, dict) or value.get("date") != day:
            raise ValueError("cannot finish an interrupted ledger append: pending writes are malformed")
    for name, value in entries:
        _write_json_atomic(state_dir / name, value)
    journal.unlink()


def verify_chain(
    runs_root: Path,
    state_dir: Path,
    epoch: str = LEDGER_EPOCH,
    today: Optional[str] = None,
    known_gaps: Iterable[str] = KNOWN_GAPS,
) -> dict:
    """Verify partition integrity, continuity links, and gap status.

    Returns ``{"ok": bool, "findings": [...], "checked": int}``. Findings:
      MISSING_MANIFEST, BROKEN_CHAIN, CHANGED (file hashes differ from baseline),
      UNREADABLE, GAP_FABRICATED (content present at a known gap), MISSING_DAY.
    """
    today = today or local_date()
    _validate_range(epoch, today)
    gaps = set(known_gaps)
    findings: list[dict] = []
    prev_sha: Optional[str] = None
    checked = 0
    # Verify only through the latest FINALIZED day (has content, a manifest, or is
    # a known gap). Trailing days after it are not yet ingested (e.g. today before
    # the daily run) and must not be flagged MISSING_DAY (Gemini). Interior missing
    # days within the finalized span are still genuine gaps and are flagged.
    dates = list(iter_ledger_dates(epoch, today))
    latest = -1
    for i, date in enumerate(dates):
        if _is_finalized_day(runs_root, state_dir, date, gaps) or manifest_path(state_dir, date).is_file():
            latest = i
    for date in dates[: latest + 1]:
        is_gap = date in gaps
        export_root = export_root_for(runs_root, date)
        # "finalized" = real ledger day (valid export manifest or gap); raw content
        # is tracked separately only to flag a fabricated gap.
        finalized = _is_finalized_day(runs_root, state_dir, date, gaps)
        has_content = _export_root_has_content(export_root)
        path = manifest_path(state_dir, date)
        if not path.is_file():
            # A finalized day must have a manifest; otherwise it's a genuine gap.
            findings.append({"date": date, "issue": "MISSING_MANIFEST" if finalized else "MISSING_DAY"})
            continue
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            findings.append({"date": date, "issue": "UNREADABLE", "detail": "manifest"})
            continue
        checked += 1
        if stored.get("prev_sha") != prev_sha:
            findings.append({"date": date, "issue": "BROKEN_CHAIN"})
        if is_gap:
            if has_content:
                findings.append({"date": date, "issue": "GAP_FABRICATED"})
        elif not finalized:
            # A manifest exists but the partition it described is gone/invalid.
            findings.append({"date": date, "issue": "MISSING_DAY"})
        else:
            try:
                current_files = hash_export_root(export_root)
            except OSError:
                findings.append({"date": date, "issue": "UNREADABLE", "detail": "partition"})
                prev_sha = chain_sha(stored)
                continue
            if current_files != (stored.get("files") or []):
                findings.append({"date": date, "issue": "CHANGED"})
        prev_sha = chain_sha(stored)
    return {"ok": not findings, "findings": findings, "checked": checked}


def _resolve_roots(args: argparse.Namespace) -> tuple[Path, Path]:
    repo_root = Path(__file__).resolve().parent
    runs_root = (args.runs.expanduser().resolve() if args.runs else data_runs_root(repo_root))
    state_dir = (args.state.expanduser().resolve() if args.state else data_state_root(repo_root))
    return runs_root, state_dir


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="CDR ledger integrity manifests + verification.")
    parser.add_argument("command", choices=("build", "verify"))
    parser.add_argument("--runs", type=Path, default=None)
    parser.add_argument("--state", type=Path, default=None)
    parser.add_argument("--epoch", default=LEDGER_EPOCH)
    parser.add_argument("--today", default=None, help="Override end date YYYY-MM-DD")
    args = parser.parse_args(argv)
    if args.today is not None:
        try:
            datetime.strptime(args.today, _DATE_FMT)
        except ValueError:
            parser.error(f"invalid --today {args.today!r}; expected YYYY-MM-DD")
    runs_root, state_dir = _resolve_roots(args)
    if args.command == "build":
        summary = build_chain(runs_root, state_dir, args.epoch, args.today)
        print(json.dumps(summary, indent=2))
        return 0
    report = verify_chain(runs_root, state_dir, args.epoch, args.today)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
