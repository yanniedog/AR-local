"""Read-only capacity planning for the retained export tree. No retirement path."""
from __future__ import annotations

import argparse
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import shutil
import stat
from zoneinfo import ZoneInfo

from pi_capacity_monitor import WARNING_FREE_BYTES, WARNING_RUNWAY_DAYS, _read_state

MIN_HOT_DAYS = 90
MAX_ENTRIES = 16384
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _age(name: str, today: date) -> int | None:
    if not DAY.fullmatch(name):
        return None
    try:
        return (today - date.fromisoformat(name)).days
    except ValueError:
        return None


def _unlinked(path: Path, *, directory: bool = False):
    """Inspect a single component without entering symlinks or Windows junctions."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    if directory:
        return info if stat.S_ISDIR(info.st_mode) else None
    return info if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 else None


def _directory(path: Path) -> Path:
    path = path.expanduser().absolute()
    for component in (*reversed(path.parents), path):
        if component.name == ".." or _unlinked(component, directory=True) is None:
            raise ValueError("Expected a regular directory tree")
    return path


def _generations(root: Path, today: date):
    # Inventory only the day and its immediate revisions. Do not recurse
    # through arbitrary staging trees or silently truncate a capacity report.
    remaining = MAX_ENTRIES
    with os.scandir(root) as days:
        for day in days:
            remaining -= 1
            if remaining < 0:
                raise ValueError("Inventory entry limit exceeded")
            age = _age(day.name, today)
            if age is None or age <= MIN_HOT_DAYS:
                continue
            path = Path(day.path)
            if _unlinked(path, directory=True) is None:
                continue
            yield day.name, path
            revisions = path / "_revisions"
            if _unlinked(revisions, directory=True) is not None:
                with os.scandir(revisions) as entries:
                    for entry in entries:
                        remaining -= 1
                        if remaining < 0:
                            raise ValueError("Inventory entry limit exceeded")
                        revision = Path(entry.path)
                        if _unlinked(revision, directory=True) is not None:
                            yield day.name, revision


def _outputs(day: str, generation: Path):
    base = generation / "_exports"
    if _unlinked(base, directory=True) is None:
        return
    for filename, role in (
        ("banks-" + day + ".xlsx", "workbook"),
        ("banks-" + day + ".json", "export"),
        ("local-cdr.sqlite", "database"),
        ("local-cdr.sqlite-wal", "database_wal"),
        ("local-cdr.sqlite-shm", "database_shm"),
        ("local-cdr.sqlite-journal", "database_journal"),
    ):
        yield base / filename, role
    cache = base / "dashboard-cache"
    if _unlinked(cache, directory=True) and _unlinked(cache / day, directory=True):
        yield cache / day / "banks.json", "history_input"


def inventory(runs: Path, today: date, free_bytes: int, growth: int | None) -> dict:
    """Inspect a bounded list of well-known leaves; sizes are logical upper estimates."""
    if type(free_bytes) is not int or free_bytes < 0:
        raise ValueError("Invalid free space")
    if growth is not None and (type(growth) is not int or growth < 0):
        raise ValueError("Invalid daily growth")
    root = _directory(runs)
    rows = []
    for day, generation in sorted(_generations(root, today)):
        for path, role in _outputs(day, generation):
            info = _unlinked(path)
            if info is not None:
                rows.append(dict(day=day, path=path.relative_to(root).as_posix(), role=role, bytes=info.st_size,
                                 status="keep_hot" if role == "history_input" else "requires_dependency_review"))
    candidate = sum(row["bytes"] for row in rows if row["status"] == "requires_dependency_review")
    target = max(WARNING_FREE_BYTES, (growth or 0) * WARNING_RUNWAY_DAYS)
    return dict(schema_version=1, as_of=today.isoformat(), minimum_hot_days=MIN_HOT_DAYS,
                approval_for_removal=False, authorized_removals=[], inventory=rows,
                candidate_logical_bytes=candidate, free_bytes=free_bytes, warning_target_bytes=target,
                shortfall_bytes=max(0, target - free_bytes), p90_growth_bytes_per_day=growth,
                current_days=free_bytes // growth if growth else None,
                optimistic_days=(free_bytes + candidate) // growth if growth else None,
                minimum_additional_bytes_after_tiering=max(0, target - free_bytes - candidate))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--state", type=Path, help="Monitor state file when stored outside the data root")
    args = parser.parse_args(argv)
    root = _directory(args.data_root)
    runs = _directory(root / "runs")
    state_path = (args.state or root / "state/capacity-monitor.json").expanduser().absolute()
    state = {}
    try:
        _directory(state_path.parent)
    except ValueError:
        pass  # Missing or unsafe state cannot establish a growth estimate.
    else:
        if _unlinked(state_path):
            state = _read_state(state_path)
    today = datetime.now(ZoneInfo("Australia/Hobart")).date()
    result = inventory(runs, today, shutil.disk_usage(runs).free, state.get("growth_bytes_per_day_p90"))
    result["sampled_at"] = state.get("checked_at")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
