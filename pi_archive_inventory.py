"""Read-only capacity planning for the retained export tree. No retirement path."""
from __future__ import annotations

import argparse
from datetime import date, datetime
import json
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo

from pi_capacity_monitor import WARNING_FREE_BYTES, WARNING_RUNWAY_DAYS

MIN_HOT_DAYS = 90
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _age(name: str, today: date) -> int | None:
    if not DAY.fullmatch(name):
        return None
    try:
        return (today - date.fromisoformat(name)).days
    except ValueError:
        return None


def _regular_size(root: Path, relative: str) -> int | None:
    path = root
    for part in Path(relative).parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            return None
        if path != root / relative and not stat.S_ISDIR(info.st_mode):
            return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return None
    return info.st_size


def inventory(runs: Path, today: date, free_bytes: int, growth: int | None) -> dict:
    """Inspect a bounded list of well-known leaves; sizes are logical upper estimates."""
    if type(free_bytes) is not int or free_bytes < 0:
        raise ValueError("Invalid free space")
    if growth is not None and (type(growth) is not int or growth < 0):
        raise ValueError("Invalid daily growth")
    root = runs.resolve(strict=True)
    rows = []
    for day in sorted(root.iterdir()):
        age = _age(day.name, today)
        if age is None or age <= MIN_HOT_DAYS:
            continue
        base = day.name + "/_exports/"
        for filename, role in (
            ("banks-" + day.name + ".xlsx", "workbook"),
            ("banks-" + day.name + ".json", "export"),
            ("local-cdr.sqlite", "database"),
            ("dashboard-cache/" + day.name + "/banks.json", "history_input"),
        ):
            size = _regular_size(root, base + filename)
            if size is not None:
                rows.append(dict(day=day.name, path=base + filename, role=role, bytes=size,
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    args = parser.parse_args()
    import shutil
    root = args.data_root.resolve(strict=True)
    state = json.loads((root / "state/capacity-monitor.json").read_text(encoding="utf-8"))
    today = datetime.now(ZoneInfo("Australia/Hobart")).date()
    result = inventory(root / "runs", today, shutil.disk_usage(root / "runs").free,
                       state.get("growth_bytes_per_day_p90"))
    result["sampled_at"] = state["checked_at"]
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
