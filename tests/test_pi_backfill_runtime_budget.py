from __future__ import annotations

from datetime import datetime, timedelta
import io
from pathlib import Path
import re
import sys
import textwrap
from zoneinfo import ZoneInfo

import pytest

import pi_shared_queue_policy
from scripts import pi_archive_maintenance

ROOT = Path(__file__).resolve().parents[1]
HOBART = ZoneInfo("Australia/Hobart")


def _extract_budget_script(workflow_relpath: str) -> str:
    text = (ROOT / workflow_relpath).read_text(encoding="utf-8")
    match = re.search(r"read -r MAX_RUNTIME WAIT_TIMEOUT < <\(python3 - \"\$MODE\" <<'PY'\n(.*?)\n\s*PY\n", text, re.S)
    assert match is not None, f"budget python block not found in {workflow_relpath}"
    return textwrap.dedent(match.group(1))


def _eval_budget(script: str, mode: str, now_hobart: datetime) -> tuple[int, int]:
    import datetime as real_datetime
    import types

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now_hobart if tz is None else now_hobart.astimezone(tz)

    fake_dt = types.ModuleType("datetime")
    fake_dt.datetime = _FixedDatetime
    fake_dt.timedelta = timedelta

    stdout = io.StringIO()
    old_argv, old_stdout, old_mod = sys.argv, sys.stdout, sys.modules["datetime"]
    try:
        sys.argv = ["budget", mode]
        sys.stdout = stdout
        sys.modules["datetime"] = fake_dt
        exec(compile(script, "<workflow-budget>", "exec"), {}, {})
    finally:
        sys.modules["datetime"] = old_mod
        sys.argv, sys.stdout = old_argv, old_stdout
        _ = real_datetime
    max_rt, wait_to = stdout.getvalue().strip().split()
    return int(max_rt), int(wait_to)


def _assert_admitted(now_hobart: datetime, max_runtime: int, wait_timeout: int) -> None:
    for offset in (0, wait_timeout):
        ts = now_hobart + timedelta(seconds=offset)
        job = {
            "id": "backfill-budget-check",
            "project": "ar-local",
            "resources": ["ar-local"],
            "mode": "exclusive",
            "ready_since": now_hobart.isoformat(),
            "sequence": 1,
            "max_duration_seconds": max_runtime,
            "state": "waiting",
            "cpu_slots": 2,
        }
        ok, reason = pi_shared_queue_policy.admission(job, [], ts)
        assert ok, f"rejected at offset={offset}s ({ts.isoformat()}): {reason}"


@pytest.mark.parametrize(
    ("workflow", "mode", "hour", "minute", "expected_cap"),
    [
        (".github/workflows/pi-payload-backfill.yml", "publish", 17, 15, 14400),
        (".github/workflows/pi-payload-backfill.yml", "publish", 21, 15, 9780),
        (".github/workflows/pi-payload-backfill.yml", "publish", 23, 30, 1740),
        (".github/workflows/pi-payload-backfill.yml", "publish", 23, 55, 1200),
        (".github/workflows/pi-payload-backfill.yml", "report", 21, 15, 1200),
        (".github/workflows/pi-payload-backfill.yml", "inventory", 23, 55, 1000),
        (".github/workflows/pi-day-archive-backfill.yml", "plan-backfill", 5, 45, 20400),
        (".github/workflows/pi-day-archive-backfill.yml", "plan-backfill", 21, 15, 9780),
        (".github/workflows/pi-day-archive-backfill.yml", "plan-dates", 21, 15, 9780),
        (".github/workflows/pi-day-archive-backfill.yml", "status", 23, 55, 600),
    ],
)
def test_backfill_workflow_budget_fits_before_ingest_window(
    workflow: str, mode: str, hour: int, minute: int, expected_cap: int
) -> None:
    now = datetime(2026, 12, 3, hour, minute, 0, tzinfo=HOBART)
    if "day-archive" in workflow:
        max_runtime, wait_timeout = pi_archive_maintenance.budget(mode, now)
    else:
        max_runtime, wait_timeout = _eval_budget(_extract_budget_script(workflow), mode, now)
    assert max_runtime == expected_cap
    assert 60 <= wait_timeout <= 1800
    _assert_admitted(now, max_runtime, wait_timeout)


@pytest.mark.parametrize(
    ("workflow", "mode", "hour", "minute"),
    [
        (".github/workflows/pi-payload-backfill.yml", "publish", 0, 15),
        (".github/workflows/pi-payload-backfill.yml", "publish", 1, 0),
        (".github/workflows/pi-payload-backfill.yml", "publish", 2, 30),
        (".github/workflows/pi-payload-backfill.yml", "report", 3, 29),
        (".github/workflows/pi-day-archive-backfill.yml", "plan-backfill", 0, 15),
        (".github/workflows/pi-day-archive-backfill.yml", "status", 1, 0),
        (".github/workflows/pi-day-archive-backfill.yml", "plan-dates", 2, 30),
        (".github/workflows/pi-day-archive-backfill.yml", "plan-backfill", 3, 29),
    ],
)
def test_backfill_workflow_budget_fails_fast_near_or_inside_ingest_window(
    workflow: str, mode: str, hour: int, minute: int
) -> None:
    now = datetime(2026, 12, 4, hour, minute, 0, tzinfo=HOBART)
    if "day-archive" in workflow:
        with pytest.raises(ValueError):
            pi_archive_maintenance.budget(mode, now)
    else:
        with pytest.raises(SystemExit):
            _eval_budget(_extract_budget_script(workflow), mode, now)
