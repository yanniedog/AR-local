"""Audit local, decrypted immutable release mirrors without changing any pointer."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, timedelta
import json
import math
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

import payload_crypto
from app_payload_bank_history_asset import _document as decode_core, _inflate
from app_payload_common import DEFAULT_REPO, DEFAULT_TAG, VALID_SECTIONS
from app_payload_network_budget import CORE_MAX_BYTES
from app_payload_optional_assets import iter_payload_assets
from app_payload_product_evidence_reference import LANES
from app_payload_publication_assets import has_evidence, validate_root
from app_payload_publication_listing import RELEASE_ASSET_LIMIT
from app_payload_revisions_state import (
    HASH_RE, MAX_DOCUMENT_BYTES, MAX_EXPANDED_BYTES, RevisionError, bundle_sha256, canonical, decode_document, digest,
    revision_tag, validate_index, validate_manifest,
)


def _read(root, tag, name, limit, expected=None):
    path = root / tag / name
    if (path.parent.is_symlink() or path.is_symlink() or path.resolve().parent != root / tag
            or not path.is_file()):
        raise RevisionError("Unexpected release mirror path")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise RevisionError("Unexpected release mirror file")
        raw = stream.read(limit + 1)
    if len(raw) != info.st_size or (expected is not None and digest(raw) != expected):
        raise RevisionError(f"Size or SHA-256 mismatch for {tag}/{name}")
    return raw


def _core_bytes(root, tag, entry):
    raw = _read(root, tag, entry["name"], CORE_MAX_BYTES)
    if "enc" not in entry:
        if len(raw) != entry["bytes"] or digest(raw) != entry["sha256"]:
            raise RevisionError("Core descriptor mismatch")
        return raw
    key = payload_crypto.resolve_key_from_env()
    if not key or entry["enc"] != {"alg": payload_crypto.ALG, "key_id": payload_crypto.key_id(key)}:
        raise RevisionError("Encrypted core requires its matching key")
    # A decrypted delivery mirror may retain the .enc descriptor. ARE1 is
    # deterministic, so prove its exact ciphertext before accepting either form.
    encrypted = raw if raw.startswith(payload_crypto.MAGIC) else payload_crypto.encrypt_asset(raw, key)
    if len(encrypted) != entry["bytes"] or digest(encrypted) != entry["sha256"]:
        raise RevisionError("Encrypted core descriptor mismatch")
    return payload_crypto.decrypt_asset(encrypted, key)


def _asset_sizes(manifest):
    # validate_root checks evidence references and status before separating
    # them from the base. Include directly declared capability descriptors,
    # without claiming to have downloaded their detached pages or indexes.
    base = validate_root(manifest) if has_evidence(manifest) else manifest
    sizes = {key: entry["bytes"] for key, entry in iter_payload_assets(base)}
    for lane in LANES:
        if lane in manifest:
            if lane in sizes:
                raise RevisionError("Ambiguous evidence asset name")
            sizes[lane] = manifest[lane]["capability"]["bytes"]
    return sizes


def _check_ancestry(revision):
    if (not isinstance(revision, dict)
            or set(revision) != {"schema_version", "revision", "parent_revision", "generation_id", "bundle_sha256"}
            or type(revision["schema_version"]) is not int or revision["schema_version"] != 1
            or type(revision["revision"]) is not int or revision["revision"] < 1):
        raise RevisionError("Invalid payload revision")
    # A failed initial reservation can leave a later first publication with
    # no parent. Existing observed editions can also encode the root as zero.
    parent = revision["parent_revision"]
    if parent is not None and (type(parent) is not int or not 0 <= parent < revision["revision"]):
        raise RevisionError("Invalid payload revision ancestry")


def read_edition(root, day, head, repo):
    tag = revision_tag(day, head["revision"])
    manifest = decode_document(_read(root, tag, "manifest.json", MAX_DOCUMENT_BYTES, head["manifest_sha256"]))
    validate_manifest(manifest)
    revision = manifest.get("payload_revision") or {}
    _check_ancestry(revision)
    if (manifest.get("tag") != tag or manifest.get("run_date") != day or manifest.get("repo") != repo
            or any(revision.get(k) != head[k] for k in ("revision", "generation_id", "bundle_sha256"))
            or bundle_sha256(manifest) != head["bundle_sha256"]):
        raise RevisionError(f"Incorrect revision selection for {day}")
    entry = manifest["files"]["core"]
    if entry["url"] != head["manifest_url"].removesuffix("manifest.json") + entry["name"]:
        raise RevisionError("Core does not belong to selected immutable revision")
    core = decode_core(_inflate(_core_bytes(root, tag, entry), MAX_EXPANDED_BYTES))
    if (not isinstance(core, dict) or core.get("run_date") != day
            or type(core.get("schema_version")) is not int or core["schema_version"] != 1):
        raise RevisionError("Core observation date or schema mismatch")
    return manifest, core


def _product(section, row):
    if not isinstance(row, dict) or not all(
        isinstance(row.get(key), str) and row[key].strip() for key in ("product_key", "provider")
    ):
        raise RevisionError("Missing offer identity")
    value = row.get("rate")
    try:
        if isinstance(value, bool) or not math.isfinite(float(value)):
            raise ValueError
    except (ValueError, OverflowError, TypeError) as error:
        raise RevisionError("Missing or non-finite offer rate") from error
    return section, row["provider"], row.get("category") or "", row["product_key"]


def _counts(core, *, fingerprints=False):
    products = Counter()
    providers = set()
    by_section = {}
    occurrences = {}
    for section in VALID_SECTIONS:
        rows = core["sections"][section]["rates"]
        if not isinstance(rows, list):
            raise RevisionError("Invalid rates array")
        occurrences[section] = []
        for row in rows:
            key = _product(section, row)
            providers.add(row["provider"])
            products[key] += 1
            if fingerprints:
                # Match revision_delta's canonical row hash while retaining
                # repeated occurrences and each original position.
                sha = digest(canonical({"section": section, "rate": row}))
                occurrences[section].append((key, row.get("rate_index"), sha))
        by_section[section] = len(rows)
    result = dict(offers=sum(products.values()), by_section=by_section, priced_brands=len(providers),
                  priced_products=len(products), products=[[*key, n] for key, n in sorted(products.items())])
    if fingerprints:
        positions = {tuple(record[:4]): i for i, record in enumerate(result["products"])}
        result["offer_occurrences"] = {
            section: [[positions[key], ordinal, sha] for key, ordinal, sha in rows]
            for section, rows in occurrences.items()
        }
    return result


def gaps(start: date, end: date, observed: set[str]) -> list[str]:
    if not 0 <= (end - start).days <= 36600:
        raise RevisionError("Invalid observation window")
    days = ((start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1))
    return [day for day in days if day not in observed]


def capacity(existing, daily_new):
    """A no-pruning scenario. Rolling assets never establish historical coverage."""
    if type(existing) is not int or existing < 0 or type(daily_new) is not int or daily_new < 0:
        raise ValueError("Expected actual asset count and nonnegative daily additions")
    remaining = RELEASE_ASSET_LIMIT - existing
    return dict(rolling_assets=existing, remaining_slots=remaining, assumed_new_assets_per_day=daily_new,
                whole_days_without_pruning=max(0, remaining) // daily_new if daily_new else None)


def read_index(root, *, index_sha256, repo=DEFAULT_REPO):
    root = root.resolve(strict=True)
    if not isinstance(index_sha256, str) or not HASH_RE.fullmatch(index_sha256):
        raise RevisionError("A trusted index SHA-256 is required")
    raw = _read(root, DEFAULT_TAG, "dates-index.json", MAX_DOCUMENT_BYTES, index_sha256)
    index = decode_document(raw)
    validate_index(index, repo=repo)
    dates = index["dates"]
    # min_date is a policy floor and may precede the first observed date.
    if (not dates or type(index.get("count")) is not int or index.get("count") != len(dates)
            or index.get("latest_date") != dates[-1] or set(index.get("revision_heads", {})) != set(dates)):
        raise RevisionError("Incomplete dates index or immutable revision coverage")
    return index


def census(root, start=None, end=None, *, index_sha256, repo=DEFAULT_REPO, fingerprints=False):
    root = root.resolve(strict=True)
    index = read_index(root, index_sha256=index_sha256, repo=repo)
    dates = index["dates"]
    start = start or date.fromisoformat(dates[0])
    end = end or date.fromisoformat(dates[-1])
    absent = gaps(start, end, set(dates))
    for day in dates:
        if not start.isoformat() <= day <= end.isoformat():
            continue
        head = index["revision_heads"][day]
        manifest, core = read_edition(root, day, head, repo)
        yield dict(date=day, revision=head["revision"], manifest_sha256=head["manifest_sha256"],
                   core_sha256=manifest["files"]["core"]["sha256"], counts=manifest.get("counts", {}),
                   asset_bytes=_asset_sizes(manifest), coverage=core.get("coverage"),
                   **_counts(core, fingerprints=fingerprints))
    yield dict(index_sha256=index_sha256, start=start.isoformat(), end=end.isoformat(), missing_dates=absent,
               verified_days=(end - start).days + 1 - len(absent))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mirror", type=Path)
    parser.add_argument("--index-sha256", required=True, help="Trusted digest of the selected dates index")
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--offer-fingerprints", action="store_true")
    parser.add_argument("--rolling-assets", type=int)
    parser.add_argument("--new-per-day", type=int)
    args = parser.parse_args()
    if (args.rolling_assets is None) != (args.new_per_day is None):
        parser.error("Set both rolling capacity inputs together")
    forecast = capacity(args.rolling_assets, args.new_per_day) if args.rolling_assets is not None else None
    # Even a late failure must leave stdout empty. Keep only one day of
    # observations in memory, including when all row hashes are requested.
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8", newline="\n") as staged:
        for record in census(args.mirror, args.start, args.end, index_sha256=args.index_sha256,
                             fingerprints=args.offer_fingerprints):
            if "verified_days" in record and forecast is not None:
                record["capacity"] = forecast
            print(json.dumps(record, separators=(",", ":"), allow_nan=False), file=staged)
        staged.seek(0)
        shutil.copyfileobj(staged, sys.stdout)


if __name__ == "__main__":
    main()
