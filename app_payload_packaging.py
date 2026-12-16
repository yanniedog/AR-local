"""Write content-addressed assets and select the complete mobile manifest."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Optional
from uuid import uuid4

import app_payload_network_budget as network
import payload_crypto
from app_payload_browse import compile_browse


def _replace(path: Path, data: bytes) -> None:
    """Make only complete files visible to a concurrent reader."""
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    stream = temporary.open("xb")
    try:
        with stream:
            stream.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def asset(
    out_dir: Path,
    kind: str,
    run_date: str,
    gz: bytes,
    release_base: str,
    enc_key: Optional[bytes] = None,
) -> Dict[str, Any]:
    # Content-addressed name (kind-<run_date>-<sha12>.json.gz[.enc]): a new/corrected
    # payload gets a NEW filename, so uploading it never overwrites an asset the
    # previously published manifest still references. Old manifests stay internally
    # consistent until the new manifest.json is published last. Encryption uses a
    # plaintext-derived nonce, so encrypted bytes are equally rebuild-stable.
    data = payload_crypto.encrypt_asset(gz, enc_key) if enc_key else gz
    sha = hashlib.sha256(data).hexdigest()
    suffix = ".json.gz.enc" if enc_key else ".json.gz"
    name = f"{kind}-{run_date}-{sha[:12]}{suffix}"
    _replace(out_dir / name, data)
    entry: Dict[str, Any] = {
        "name": name,
        "bytes": len(data),
        "sha256": sha,
        "url": f"{release_base}/{name}",
    }
    if enc_key:
        entry["enc"] = {"alg": payload_crypto.ALG, "key_id": payload_crypto.key_id(enc_key)}
    return entry


def _encode(manifest: dict) -> bytes:
    return json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def finish_manifest(
    manifest: dict, out_dir: Path, core_wire: bytes, details_wire: bytes, *, include_browse: bool,
) -> dict:
    """Bind the optional index to the same pair that produced the file descriptors."""
    if include_browse:
        projection = compile_browse(core_wire, details_wire, manifest["files"])
        if projection is not None:
            candidate = {**manifest, "browse_v1": projection}
            if len(_encode(candidate)) <= network.MANIFEST_MAX_BYTES:
                manifest = candidate
    manifest_bytes = _encode(manifest)

    transfer_report = network.validate_payload_network_budget(
        manifest,
        manifest_bytes=len(manifest_bytes),
        asset_root=out_dir,
    )
    print(
        "[app_payload] transfer budget "
        f"critical_core={transfer_report['journeys']['critical_core']} "
        f"current_standard_home={transfer_report['journeys']['current_standard_home']}"
    )
    _replace(out_dir / "manifest.json", manifest_bytes)
    return manifest
