"""Audit exact v1 movements against every selected daily edition through the claim date."""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import json
import math
from pathlib import Path
import re
import zlib

from app_payload_bank_rates import MOVE_ENCODING, rate_percent
from app_payload_common import DEFAULT_REPO, VALID_SECTIONS
from app_payload_history_census import read_edition, read_index
from app_payload_revisions_state import RevisionError, digest
from app_payload_tier_identity import comparable, reused_occurrences, tier_signature


@dataclass(frozen=True)
class Claim:
    edition: str
    section: str
    product: str
    ordinal: int
    signature: str
    before_day: str
    before: float
    after_day: str
    after: float
    decimal_fractions: bool


def _date(text):
    if isinstance(text, str):
        try:
            value = date.fromisoformat(text)
            if value.isoformat() == text:
                return value
        except ValueError:
            pass
    raise RevisionError("Expected a calendar date in YYYY-MM-DD form")


def _rate(value):
    return type(value) in (int, float) and 0 <= value and math.isfinite(value * 100)


def _claim(edition, section, product, position, move, selected, decimal_fractions):
    if not isinstance(position, str) or not re.fullmatch(r"[1-9][0-9]*", position):
        raise RevisionError("Invalid movement position")
    ordinal = int(position)
    row = selected.get((product, ordinal))
    if row is None or row.get("exact_alert_eligible", True) is not True:
        raise RevisionError(f"Missing, ambiguous or ineligible selected position on {edition}")
    if not isinstance(move, list) or len(move) != 4:
        raise RevisionError("Expected two observation dates and prices")
    earlier, before, later, after = move
    if (_date(later) - _date(earlier)).days != 1 or later > edition:
        raise RevisionError(f"Nonconsecutive or future movement on {edition}")
    if not _rate(before) or not _rate(after) or math.isclose(before * 100, after * 100, abs_tol=1e-10):
        raise RevisionError(f"Invalid or unchanged movement prices on {edition}")
    return Claim(edition, section, product, ordinal, tier_signature(row), earlier, before, later, after,
                 decimal_fractions)


def _rates(core, section):
    rows = core["sections"][section]["rates"]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RevisionError(f"Invalid rate table for {section}")
    return rows


def _claims(edition, core):
    decimal_fractions = "exact_rate_move_encoding" in core
    if decimal_fractions and core["exact_rate_move_encoding"] != MOVE_ENCODING:
        raise RevisionError(f"Unknown movement encoding on {edition}")
    moves = core.get("exact_rate_moves")
    if not isinstance(moves, dict) or set(moves) != set(VALID_SECTIONS):
        raise RevisionError(f"Missing or malformed movement table on {edition}")
    for section in VALID_SECTIONS:
        products = moves[section]
        if not isinstance(products, dict):
            raise RevisionError("Invalid movement products")
        selected = {}
        for row in _rates(core, section):
            key = row.get("product_key"), row.get("rate_index")
            if key[0] in products and type(key[1]) is int:
                selected[key] = None if key in selected else row
        for product, positions in products.items():
            if not isinstance(product, str) or not product.strip() or not isinstance(positions, dict) or not positions:
                raise RevisionError("Invalid product or empty movement positions")
            for position, move in positions.items():
                yield _claim(edition, section, product, position, move, selected, decimal_fractions)


def _observations(core, claims):
    wanted = defaultdict(set)
    for claim in claims:
        wanted[claim.section].add(claim.product)
    observations = defaultdict(list)
    for section, products in wanted.items():
        rows = [row for row in _rates(core, section) if row.get("product_key") in products]
        # JSON 61 and 61.0 have the same JS numeric position. A malformed
        # sibling cannot establish that the selected occurrence was unique.
        invalid = {row["product_key"] for row in rows
                   if type(row.get("rate_index")) is not int or not 0 < row["rate_index"] < 2**53}
        repeated = reused_occurrences(rows)
        for row in rows:
            valid = (row["product_key"] not in invalid and comparable(row, repeated)
                     and row.get("exact_alert_eligible", True) is True)
            raw = row.get("rate")
            value = raw if valid and rate_percent(raw) is not None else None
            observations[section, tier_signature(row)].append(value)
    return observations


def _observed_fraction(raw, decimal_fractions):
    if not decimal_fractions:
        return rate_percent(raw) / 100
    # Verify against the observation itself, independently of the writer's
    # conversion from its compact percentage spans.
    number = Decimal(str(raw))
    if number > 1:
        sign, digits, exponent = number.as_tuple()
        number = Decimal((sign, digits, exponent - 2))
    return float(number)


def _mismatch(values, expected):
    if not values:
        return "missing_identity"
    if len(values) != 1:
        return "ambiguous_identity"
    if values[0] is None:
        return "invalid_price_or_position"
    if values[0] != expected:
        return "different_price"
    return None


def _check_day(day, core, active, report):
    observations = _observations(core, active)
    remaining = []
    for claim in active:
        # A single observation can support claims in both old and new editions.
        # Apply only the claiming edition's encoding, never a price tolerance.
        values = observations.get((claim.section, claim.signature))
        if values and len(values) == 1 and values[0] is not None:
            values = [_observed_fraction(values[0], claim.decimal_fractions)]
        expected = claim.before if day == claim.before_day else claim.after
        reason = _mismatch(values, expected)
        if reason is not None:
            report["findings"].append(dict(
                edition=claim.edition, section=claim.section, product=claim.product, position=claim.ordinal,
                identity_sha256=digest(claim.signature.encode()), observation=day, reason=reason,
                expected=expected, observed=values[0] if values and len(values) == 1 else None,
            ))
        elif day == claim.before_day:
            report["editions"][claim.edition]["matched"] += 1
        else:
            remaining.append(claim)
    return remaining


def _requests(editions):
    expected = {}
    for day, count in editions:
        _date(day)
        if day in expected or type(count) is not int or count < 0:
            raise RevisionError("Expected a unique edition and a nonnegative movement count")
        expected[day] = count
    if not expected:
        raise RevisionError("Specify at least one edition")
    return expected


def _replay(editions, read):
    # Sweep backwards. A move must reach the selected price every day, even
    # when a publisher omitted a date from its compact run-length encoding.
    expected = _requests(editions)
    report = dict(identity_version=1, editions={}, inspected={}, findings=[])
    active = []
    while expected or active:
        if not active:
            day = max(expected)
        manifest, core, head = read(day)
        report["inspected"][day] = dict(manifest_sha256=head["manifest_sha256"],
                                        core_sha256=manifest["files"]["core"]["sha256"])
        if day in expected:
            claims = list(_claims(day, core))
            if len(claims) != expected.pop(day):
                raise RevisionError(f"Unexpected number of movements on {day}")
            report["editions"][day] = dict(claims=len(claims), matched=0)
            active.extend(claims)
        active = _check_day(day, core, active, report)
        if active:
            day = (_date(day) - timedelta(days=1)).isoformat()
    report["status"] = "findings" if report["findings"] else "matched"
    return report


def audit(mirror, editions, *, index_sha256, repo=DEFAULT_REPO):
    root = mirror.resolve(strict=True)
    heads = read_index(root, index_sha256=index_sha256, repo=repo)["revision_heads"]

    def read(day):
        if day not in heads:
            raise RevisionError(f"No selected observation for {day}")
        manifest, core = read_edition(root, day, heads[day], repo)
        source = manifest.get("source_observation")
        if "source_observation" in manifest and (
            not isinstance(source, dict) or source.get("observation_date") != day
        ):
            raise RevisionError(f"Inconsistent source date for {day}")
        return manifest, core, heads[day]

    return dict(index_sha256=index_sha256, **_replay(editions, read))


def main(*, repo=DEFAULT_REPO):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mirror", type=Path)
    parser.add_argument("--index-sha256", required=True, help="Independently trusted digest of the dates index")
    parser.add_argument("--edition", action="append", required=True, metavar="YYYY-MM-DD=COUNT")
    args = parser.parse_args()
    try:
        editions = []
        for item in args.edition:
            day, _, count = item.partition("=")
            if not re.fullmatch(r"0|[1-9][0-9]*", count):
                raise RevisionError("Expected YYYY-MM-DD=COUNT")
            editions.append((day, int(count)))
        result = audit(args.mirror, editions, index_sha256=args.index_sha256, repo=repo)
    except (OSError, EOFError, zlib.error, RevisionError, ValueError, TypeError, OverflowError, KeyError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))
    return int(bool(result["findings"]))


if __name__ == "__main__":
    raise SystemExit(main())
