"""Lossless bounded dictionary transport for the dashboard's per-row history.

Rows, ordering, missing fields, nulls and carry-forward provenance are unchanged.
The legacy raw endpoint remains available; this representation avoids repeating
large product strings for every observed and carried-forward date.
"""
from __future__ import annotations

import json
import math
from array import array
from collections import Counter
from datetime import date
from io import BytesIO

FORMAT = "ar-dashboard-history-dictionary-v1"
GROUPED_FORMAT = "ar-dashboard-history-grouped-v2"
MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 2_000_000
MAX_TEMPLATES = 100_000
MAX_VALUES = 300_000
MAX_COLUMNS = 64
VARIABLES = ("run_date", "carry_forward")


def _serialize(metadata, indices, v1_bytes, allow_groups):
    """Choose the representation before emitting any rows into the bounded buffer."""
    stream = BytesIO()

    def write(chunk):
        if stream.tell() + len(chunk) > MAX_BYTES:
            raise ValueError("Dashboard history transport exceeds 20 MiB")
        stream.write(chunk)

    encoder = json.JSONEncoder(separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    for token in encoder.iterencode(metadata):
        write(token.encode("utf8"))
    stream.seek(-1, 2)  # Replace the final object brace with the chosen wire fields.
    header = f',"format":"{FORMAT}","observations":['.encode("ascii")
    grouped = stream.tell() + len(header) + v1_bytes + len(b"]}") > MAX_BYTES
    if grouped:
        if not allow_groups:
            raise ValueError("Dashboard history transport exceeds 20 MiB")
        header = f',"format":"{GROUPED_FORMAT}","observation_groups":['.encode("ascii")
    write(header)
    previous = None
    values = iter(indices)
    for template, day, carry in zip(values, values, values, strict=True):
        if not grouped:
            chunk = ("," if previous else "") + f"[{template},{day},{carry}]"
        elif previous == (day, carry):
            chunk = f",{template}"
        else:
            chunk = ("]]," if previous else "") + f"[{day},{carry},[{template}"
        write(chunk.encode("ascii"))
        previous = (day, carry)
    write(b"]]]}" if grouped and previous else b"]}")
    return stream.getvalue()


def encode(payload: dict, *, allow_groups: bool = True) -> bytes:
    rows = payload["rates"]
    if len(rows) > MAX_ROWS:
        raise ValueError("Dashboard history row budget exceeded")
    columns = sorted({key for row in rows for key in row if key not in VARIABLES})
    if len(columns) > MAX_COLUMNS or any(not isinstance(k, str) or not 0 < len(k) <= 128 for k in columns):
        raise ValueError("Dashboard history column budget exceeded")
    values, value_ids, templates, template_ids = [], {}, [], {}
    # Three signed indices per row, with no Python list per observation or group.
    indices = array("i")
    v1_bytes = 0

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
        tid = template_ids[template]
        day, carry = (value_id(row[key]) if key in row else -1 for key in VARIABLES)
        indices.extend((tid, day, carry))
        v1_bytes += len(f"[{tid},{day},{carry}]") + bool(v1_bytes)
    del template_ids, value_ids
    result = {key: value for key, value in payload.items() if key != "rates"}
    if any(key in result for key in ("format", "observations", "observation_groups")):
        raise ValueError("Reserved dashboard history wire field")
    result.update(columns=columns, values=values, templates=templates, row_count=len(rows))
    return _serialize(result, indices, v1_bytes, allow_groups)


def _observations(payload):
    grouped = payload.get("format") == GROUPED_FORMAT
    key = "observation_groups" if grouped else "observations"
    other = "observations" if grouped else "observation_groups"
    rows, expected = payload.get(key), payload.get("row_count")
    if type(expected) is int and expected > MAX_ROWS:
        raise ValueError("Dashboard history row budget exceeded")
    if (other in payload or not isinstance(rows, list) or type(expected) is not int
            or expected < len(rows)):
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
    # Current-only published positions are absent from the legacy history projection.
    expected = Counter(token({k: v for k, v in row.items()
                              if k not in ("rate_index", "source_rate_index")}) for row in rows)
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
