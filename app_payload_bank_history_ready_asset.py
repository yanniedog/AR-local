"""Producer-compiled exact history cohorts; publication fails without readiness."""
from __future__ import annotations

from decimal import Decimal
import json
import math
from functools import lru_cache
from pathlib import Path
import shutil
import subprocess
import sys

from app_payload_bank_history_asset import canonical, digest, _encode_document, _decode_document
from app_payload_bank_history_packed_asset import url_free_descriptor

NAMESPACE = "bank_rate_history_ready"
ASSET_KIND = "bank-rate-history-ready"
SEMANTIC_REVISION = "ar-history-ready-v1"
INNER_JSON_MAX_BYTES = 4 * 1024 * 1024
OUTER_JSON_MAX_BYTES = 2 * 1024 * 1024
ASSET_MAX_BYTES = 1024 * 1024
COMPILER_ROOT = Path(__file__).parent / "contracts" / "history_ready"


def compiler_identity():
    """Only the reviewed vendored compiler can grant semantic readiness."""
    compiler = COMPILER_ROOT / "compiler.cjs"
    metadata = json.loads((COMPILER_ROOT / "compiler-manifest.json").read_bytes())
    identity = digest(compiler.read_bytes())
    if metadata.get("sha256") != identity or metadata.get("semantic_revision") != SEMANTIC_REVISION:
        raise ValueError("Ready history compiler differs from its reviewed pin")
    return compiler, identity


@lru_cache(maxsize=1)
def node_runtime():
    node = shutil.which("node")
    if not node:
        raise ValueError("Ready history requires Node.js 24 or newer; publication deferred")
    version = subprocess.run([node, "--version"], capture_output=True, check=True, timeout=10).stdout.decode("ascii").strip()
    if not version.startswith("v") or int(version[1:].split(".")[0]) < 24:
        raise ValueError("Ready history requires Node.js 24 or newer; publication deferred")
    return node


def _invoke(document, *, validate=False):
    compiler, identity = compiler_identity()
    arguments = [node_runtime(), str(compiler)] + (["--validate"] if validate else [])
    try:
        result = subprocess.run(arguments, input=canonical(document), capture_output=True, timeout=120, check=False)
    except subprocess.TimeoutExpired as error:
        raise ValueError("Ready history compiler exceeded its deadline; publication deferred") from error
    if result.returncode:
        # Compiler stderr can contain source text. Keep it out of public logs.
        raise ValueError("Ready history semantic compilation/validation failed; publication deferred")
    if validate:
        return identity
    print(f"[app_payload] ready history decoded_bytes={len(result.stdout)} "
          f"limit_bytes={INNER_JSON_MAX_BYTES} remaining_bytes={INNER_JSON_MAX_BYTES - len(result.stdout)}",
          file=sys.stderr, flush=True)
    if not 0 < len(result.stdout) <= INNER_JSON_MAX_BYTES:
        raise ValueError("Ready history decoded bytes exceed the processing budget; publication deferred")
    value = json.loads(result.stdout)
    if value.get("semantic_revision") != SEMANTIC_REVISION or value.get("compiler_sha256") != identity:
        raise ValueError("Ready history compiler output is not bound to reviewed semantics")
    return value


_LVR_FIELDS = ("lvr_min", "lvr_max", "lvr_min_inclusive", "lvr_max_inclusive")


def _ready_mortgage(tier):
    """The signed v1 compiler records only the display interval in each cohort.

    Project authoritative endpoints into its exact interval grammar on a copy.
    Defaults match the native lvrRangeForRow. Leave the original catalogue,
    source evidence and movement identity untouched.
    """
    row = tier["row"]
    if not any(key in row for key in _LVR_FIELDS):
        return tier
    if not ("lvr_min" in row or "lvr_max" in row):
        raise ValueError("LVR flags without endpoints")
    for key in _LVR_FIELDS:
        if key not in row:
            continue
        value = row[key]
        if key.endswith("_inclusive"):
            if type(value) is not bool:
                raise ValueError("Invalid LVR endpoint flag")
        elif type(value) not in (float, int) or not 0 <= value <= 100 or not math.isfinite(value):
            raise ValueError("Invalid LVR endpoint")
    lo, hi = row.get("lvr_min", 0), row.get("lvr_max")
    closed = row.get("lvr_min_inclusive", lo > 0)
    upper_closed = row.get("lvr_max_inclusive", True)
    if hi is not None and (hi <= 0 or hi < lo or hi == lo and not (closed and upper_closed)):
        raise ValueError("Empty LVR interval")
    if hi is None and "lvr_max_inclusive" in row:
        raise ValueError("LVR upper endpoint unavailable")
    if "lvr_tier" in row and (not isinstance(row["lvr_tier"], str) or len(row["lvr_tier"]) > 65536):
        raise ValueError("Invalid LVR label")
    left = ">=" if closed else ">"
    lower = format(Decimal(str(lo or 0)), "f")
    label = f"lvr_{left}{lower}"
    if hi is not None:
        right = "<=" if upper_closed else "<"
        label += f"-{right}{Decimal(str(hi)):f}"
    projected = {k: v for k, v in row.items() if k not in _LVR_FIELDS}
    return dict(tier, row=dict(projected, lvr_tier=label + "%"))


def compile_ready(catalogue):
    sections = catalogue.get("sections") if isinstance(catalogue, dict) else None
    mortgages = sections.get("Mortgage") if isinstance(sections, dict) else None
    if isinstance(mortgages, list):
        try:
            prepared = [_ready_mortgage(tier) for tier in mortgages]
        except (TypeError, ValueError, KeyError) as error:
            raise ValueError("Ready history semantic compilation/validation failed; invalid mortgage interval") from error
        catalogue = dict(catalogue, sections=dict(sections, Mortgage=prepared))
    return _invoke(catalogue)


def encode_envelope(catalogue, *, run_date, core_sha256):
    try:
        return _encode_document(compile_ready(catalogue), run_date=run_date, core_sha256=core_sha256,
                                inner_limit=INNER_JSON_MAX_BYTES, outer_json_limit=OUTER_JSON_MAX_BYTES,
                                outer_gzip_limit=ASSET_MAX_BYTES)
    except ValueError as error:
        raise ValueError(f"Ready history publication deferred: {error}") from error


def decode_envelope(raw, *, run_date, core_sha256):
    ready = _decode_document(raw, run_date=run_date, core_sha256=core_sha256,
                             inner_limit=INNER_JSON_MAX_BYTES, outer_json_limit=OUTER_JSON_MAX_BYTES,
                             outer_gzip_limit=ASSET_MAX_BYTES)
    _, identity = compiler_identity()
    if (not isinstance(ready, dict) or ready.get("semantic_revision") != SEMANTIC_REVISION
            or ready.get("compiler_sha256") != identity):
        raise ValueError("Ready history receipt requires the exact reviewed compiler")
    _invoke(ready, validate=True)
    return ready


def descriptor(manifest):
    entry = url_free_descriptor(manifest, NAMESPACE, ASSET_KIND)
    if entry["bytes"] > ASSET_MAX_BYTES:
        raise ValueError("Ready history asset bytes exceed the processing budget")
    return entry


def validate_local_asset(manifest, root):
    entry = descriptor(manifest)
    raw = (root / entry["name"]).read_bytes()
    if entry.get("enc"):
        import payload_crypto
        key = payload_crypto.resolve_key_from_env()
        if key is None or payload_crypto.key_id(key) != entry["enc"]["key_id"]:
            raise ValueError("Ready historical asset requires its private build encryption key")
        raw = payload_crypto.decrypt_asset(raw, key)
    return decode_envelope(raw, run_date=manifest["run_date"], core_sha256=manifest["files"]["core"]["sha256"])


def add_ready_asset(manifest, catalogue, out_dir, release_base, enc_key, write_asset):
    """Ready cohorts precede optional packed raw history; never silently omit."""
    from app_payload_network_budget import ROLLING_TOTAL_MAX_BYTES
    from app_payload_optional_assets import iter_payload_assets
    wire = encode_envelope(catalogue, run_date=manifest["run_date"], core_sha256=manifest["files"]["core"]["sha256"])
    entry = write_asset(out_dir, ASSET_KIND, manifest["run_date"], wire, release_base, enc_key)
    if entry["bytes"] > ASSET_MAX_BYTES:
        raise ValueError("Ready history transport exceeds the processing budget; publication deferred")
    if sum(asset["bytes"] for _, asset in iter_payload_assets(manifest)) + entry["bytes"] > ROLLING_TOTAL_MAX_BYTES:
        raise ValueError("Ready history exceeds the combined transfer budget; publication deferred")
    manifest[NAMESPACE] = {"schema_version": 1, "file": {key: value for key, value in entry.items() if key != "url"}}
