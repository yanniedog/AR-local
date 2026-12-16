"""Audit local, decrypted immutable release mirrors without changing any pointer."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, timedelta
import gzip
import io
import json
from pathlib import Path

from app_payload_common import DEFAULT_REPO, DEFAULT_TAG, VALID_SECTIONS
from app_payload_network_budget import CORE_MAX_BYTES
from app_payload_publication_listing import RELEASE_ASSET_LIMIT
from app_payload_revisions_state import (
    MAX_DOCUMENT_BYTES, RevisionError, bundle_sha256, decode_document, digest,
    revision_tag, validate_index, validate_manifest,
)

MAX_CORE_DECODED = 64 * 1024**2


def _read(root, tag, name, limit, expected=None):
    path = root / tag / name
    if path.parent.is_symlink() or path.is_symlink() or path.resolve().parent != root / tag:
        raise RevisionError("Unexpected release mirror path")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit or expected and digest(raw) != expected:
        raise RevisionError(f"Size or SHA-256 mismatch for {tag}/{name}")
    return raw


def _edition(root, day, head, repo):
    tag = revision_tag(day, head["revision"])
    manifest = decode_document(_read(root, tag, "manifest.json", MAX_DOCUMENT_BYTES, head["manifest_sha256"]))
    validate_manifest(manifest)
    revision = manifest.get("payload_revision") or {}
    if (manifest.get("tag") != tag or manifest.get("run_date") != day or manifest.get("repo") != repo
            or any(revision.get(k) != head[k] for k in ("revision", "generation_id", "bundle_sha256"))
            or bundle_sha256(manifest) != head["bundle_sha256"]):
        raise RevisionError(f"Incorrect revision selection for {day}")
    entry = manifest["files"]["core"]
    if entry["url"] != head["manifest_url"].removesuffix("manifest.json") + entry["name"]:
        raise RevisionError("Core does not belong to selected immutable revision")
    raw = _read(root, tag, entry["name"], CORE_MAX_BYTES, entry["sha256"])
    if len(raw) != entry["bytes"]:
        raise RevisionError("Core descriptor size mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as source:
        decoded = source.read(MAX_CORE_DECODED + 1)
    if len(decoded) > MAX_CORE_DECODED:
        raise RevisionError("Oversized expanded core")
    core = json.loads(decoded)
    if core.get("run_date") != day or core.get("schema_version") != 1:
        raise RevisionError("Core observation date or schema mismatch")
    return manifest, core


def _counts(core):
    products = Counter()
    providers = set()
    by_section = {}
    for section in VALID_SECTIONS:
        rows = core["sections"][section]["rates"]
        if not isinstance(rows, list):
            raise RevisionError("Invalid rates array")
        for row in rows:
            if not isinstance(row, dict) or not row.get("product_key") or not row.get("provider"):
                raise RevisionError("Missing offer identity")
            providers.add(row["provider"])
            products[(section, row["provider"], row.get("category") or "", row["product_key"])] += 1
        by_section[section] = len(rows)
    return dict(offers=sum(products.values()), by_section=by_section, priced_brands=len(providers),
                priced_products=len(products), products=[[*key, n] for key, n in sorted(products.items())])


def gaps(start: date, end: date, observed: set[str]) -> list[str]:
    if not 0 <= (end - start).days <= 36600:
        raise RevisionError("Invalid observation window")
    days = ((start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1))
    return [day for day in days if day not in observed]


def capacity(existing, daily_new):
    """A no-pruning scenario. Rolling assets never establish historical coverage."""
    if type(existing) is not int or existing < 0 or type(daily_new) is not int or daily_new <= 0:
        raise ValueError("Expected actual asset count and positive daily additions")
    remaining = RELEASE_ASSET_LIMIT - existing
    return dict(rolling_assets=existing, remaining_slots=remaining, assumed_new_assets_per_day=daily_new,
                whole_days_without_pruning=max(0, remaining) // daily_new)


def census(root, start=None, end=None, *, repo=DEFAULT_REPO):
    root = root.resolve(strict=True)
    raw = _read(root, DEFAULT_TAG, "dates-index.json", MAX_DOCUMENT_BYTES)
    index = decode_document(raw)
    validate_index(index, repo=repo)
    dates = index["dates"]
    # min_date is a policy floor and may precede the first observed date.
    if (not dates or index.get("count") != len(dates)
            or index.get("latest_date") != dates[-1] or set(index.get("revision_heads", {})) != set(dates)):
        raise RevisionError("Incomplete dates index or immutable revision coverage")
    start = start or date.fromisoformat(dates[0])
    end = end or date.fromisoformat(dates[-1])
    absent = gaps(start, end, set(dates))
    for day in dates:
        if not start.isoformat() <= day <= end.isoformat():
            continue
        head = index["revision_heads"][day]
        manifest, core = _edition(root, day, head, repo)
        yield dict(date=day, revision=head["revision"], manifest_sha256=head["manifest_sha256"],
                   core_sha256=manifest["files"]["core"]["sha256"], counts=manifest.get("counts", {}),
                   asset_bytes={k: v["bytes"] for k, v in manifest["files"].items()}, **_counts(core))
    yield dict(index_sha256=digest(raw), start=start.isoformat(), end=end.isoformat(), missing_dates=absent,
               verified_days=(end - start).days + 1 - len(absent))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mirror", type=Path)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--rolling-assets", type=int)
    parser.add_argument("--new-per-day", type=int)
    args = parser.parse_args()
    if (args.rolling_assets is None) != (args.new_per_day is None):
        parser.error("Set both rolling capacity inputs together")
    for record in census(args.mirror, args.start, args.end):
        if "verified_days" in record and args.rolling_assets is not None:
            record["capacity"] = capacity(args.rolling_assets, args.new_per_day)
        print(json.dumps(record, separators=(",", ":")))


if __name__ == "__main__":
    main()
