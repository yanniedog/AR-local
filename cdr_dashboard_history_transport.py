"""Lossless bounded dictionary transport for the dashboard's per-row history.

Rows, ordering, missing fields, nulls and carry-forward provenance are unchanged.
The legacy raw endpoint remains available; this representation avoids repeating
large product strings for every observed and carried-forward date.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from datetime import date

FORMAT = "ar-dashboard-history-dictionary-v1"
GROUPED_FORMAT = "ar-dashboard-history-grouped-v2"
MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 2_000_000
MAX_TEMPLATES = 100_000
MAX_VALUES = 300_000
MAX_COLUMNS = 64
VARIABLES = ("run_date", "carry_forward")


def _group_observations(observations):
    """Share only adjacent equal (day, carry) indices, keeping order and duplicates."""
    groups = []
    for template, day, carry in observations:
        if not groups or groups[-1][0] != day or groups[-1][1] != carry:
            groups.append([day, carry, []])
        groups[-1][2].append(template)
    return groups


def _serialize(result):
    return json.dumps(result, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf8")


def encode(payload: dict) -> bytes:
    rows = payload["rates"]
    if len(rows) > MAX_ROWS:
        raise ValueError("Dashboard history row budget exceeded")
    columns = sorted({key for row in rows for key in row if key not in VARIABLES})
    if len(columns) > MAX_COLUMNS or any(not isinstance(k, str) or not 0 < len(k) <= 128 for k in columns):
        raise ValueError("Dashboard history column budget exceeded")
    values, value_ids, templates, template_ids, observations = [], {}, [], {}, []

    def value_id(value):
        if type(value) not in (str, int, float, bool, type(None)):
            raise ValueError("Dashboard history requires scalar field values")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Dashboard history contains a non-finite value")
        key = (type(value), value.hex() if isinstance(value, float) else value)
        if key not in value_ids:
            if len(values) >= MAX_VALUES:
                raise ValueError("Dashboard history value budget exceeded")
            value_ids[key] = len(values)
            values.append(value)
        return value_ids[key]

    for row in rows:
        template = tuple(value_id(row[key]) if key in row else -1 for key in columns)
        if template not in template_ids:
            if len(templates) >= MAX_TEMPLATES:
                raise ValueError("Dashboard history template budget exceeded")
            template_ids[template] = len(templates)
            templates.append(template)
        observations.append([template_ids[template], *(
            value_id(row[key]) if key in row else -1 for key in VARIABLES)])
    result = {key: value for key, value in payload.items() if key != "rates"}
    result.update(format=FORMAT, columns=columns, values=values, templates=templates,
                  observations=observations, row_count=len(rows))
    body = _serialize(result)
    if len(body) > MAX_BYTES:
        # Keep v1 wherever it fits. Discard the oversized body before packing.
        del body
        result["format"] = GROUPED_FORMAT
        result["observation_groups"] = _group_observations(result.pop("observations"))
        del observations
        body = _serialize(result)
    if len(body) > MAX_BYTES:
        raise ValueError("Dashboard history transport exceeds 20 MiB")
    return body


def _observations(payload):
    grouped = payload.get("format") == GROUPED_FORMAT
    key = "observation_groups" if grouped else "observations"
    other = "observations" if grouped else "observation_groups"
    rows, expected = payload.get(key), payload.get("row_count")
    if (other in payload or not isinstance(rows, list) or type(expected) is not int
            or not len(rows) <= expected <= MAX_ROWS):
        raise ValueError("Invalid dashboard history row count")
    count = 0
    for row in rows:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("Invalid dashboard history observation")
        if not grouped:
            count += 1
            yield row
            continue
        day, carry, templates = row
        if not isinstance(templates, list) or not templates or len(templates) > expected - count:
            raise ValueError("Invalid dashboard history observation group")
        count += len(templates)
        for template in templates:
            yield template, day, carry
    if count != expected:
        raise ValueError("Invalid dashboard history row count")


def validate(payload: dict, section: str, run_date: str) -> None:
    """Validate the complete response, without constructing a second row array."""
    if (payload.get("format") not in (FORMAT, GROUPED_FORMAT)
            or "rates" in payload or payload.get("section") != section):
        raise ValueError("Dashboard history format or section differs")
    columns, values = payload.get("columns"), payload.get("values")
    templates = payload.get("templates")
    if (not isinstance(columns, list) or len(columns) > MAX_COLUMNS
            or any(not isinstance(k, str) or not 0 < len(k) <= 128 or k in VARIABLES for k in columns)
            or len(set(columns)) != len(columns)):
        raise ValueError("Invalid dashboard history columns")
    if (not isinstance(values, list) or len(values) > MAX_VALUES or any(
            type(v) not in (str, int, float, bool, type(None)) or isinstance(v, float) and not math.isfinite(v)
            for v in values)):
        raise ValueError("Invalid dashboard history values")
    if not isinstance(templates, list) or len(templates) > MAX_TEMPLATES:
        raise ValueError("Invalid dashboard history templates")
    valid_index = lambda value: type(value) is int and -1 <= value < len(values)
    if any(not isinstance(t, list) or len(t) != len(columns) or not all(map(valid_index, t)) for t in templates):
        raise ValueError("Invalid dashboard history template")
    dates = payload.get("run_dates")
    if (not isinstance(dates, list) or any(not isinstance(day, str) or date.fromisoformat(day).isoformat() != day
                                         or day > run_date for day in dates) or dates != sorted(set(dates))):
        raise ValueError("Invalid dashboard history dates")
    known_dates = set(dates)
    carried = 0
    for template, day, carry in _observations(payload):
        if (type(template) is not int or not 0 <= template < len(templates)
                or not valid_index(day) or not valid_index(carry)
                or day == -1 or values[day] not in known_dates):
            raise ValueError("Invalid dashboard history observation")
        carried += carry != -1 and values[carry] == "1"
    if type(payload.get("carry_forward_count")) is not int or payload["carry_forward_count"] != carried:
        raise ValueError("Invalid dashboard history carry-forward count")


def validate_current(payload: dict, current: dict, section: str, run_date: str) -> None:
    """Compare shared wire fields and duplicate counts across the two projections."""
    rows = current.get("rates")
    if (current.get("run_date") != run_date or current.get("section") != section
            or not isinstance(rows, list) or len(rows) > MAX_ROWS
            or current.get("counts", {}).get("rates") != len(rows)
            or any(not isinstance(row, dict) for row in rows)):
        raise ValueError("Invalid current section for history reconciliation")
    def token(row):
        return json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    # Current-only rate_index is absent from the legacy history projection.
    expected = Counter(token({k: v for k, v in row.items() if k != "rate_index"}) for row in rows)
    actual = Counter()
    columns, values, templates = payload["columns"], payload["values"], payload["templates"]
    for template_id, day_id, carried_id in _observations(payload):
        if values[day_id] != run_date:
            continue
        if carried_id != -1 and values[carried_id] == "1":
            raise ValueError("Current history date cannot contain carried observations")
        template = templates[template_id]
        # The current section deliberately omits comparison_rate; history carries
        # it for fee-inclusive aggregates. All shared fields stay exact.
        row = {key: values[index] for key, index in zip(columns, template)
               if index != -1 and key != "comparison_rate"}
        actual[token(row)] += 1
    if actual != expected:
        raise ValueError("History current rows differ from complete current section")
