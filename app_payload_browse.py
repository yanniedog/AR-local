"""Compile the Android browse gate from the exact compressed edition pair."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

COMPILER_PARTS = tuple(
    Path(__file__).parent / "contracts" / name
    for name in ("browse-compiler.cjs", "browse-pages.cjs")
)
COMPILER_SHA = "c4ef1cb1ff0c713fe9f156d19c115f52cab688cce3dabcf378d08a9f6ae93b19"
MAX_PRODUCTS = 16384
MAX_CORE_DECODED = 48 * 1024 * 1024
MAX_DETAILS_DECODED = 144 * 1024 * 1024

# Pass the exact immutable gzip bytes, even if another build is replacing
# directory entries. Only the local compiler path and numeric bounds are argv.
_RUN = """
const [compiler, split, coreLimit, detailsLimit] = process.argv.slice(1);
const fs = require('node:fs'), zlib = require('node:zlib');
const data = fs.readFileSync(0);
function asset(bytes, limit) {
  return JSON.parse(zlib.gunzipSync(bytes, {maxOutputLength: Number(limit)}).toString('utf8'));
}
const core = asset(data.subarray(0, Number(split)), coreLimit);
const details = asset(data.subarray(Number(split)), detailsLimit);
process.stdout.write(JSON.stringify(require(compiler)(core, details)));
"""


def compile_browse(core_wire: bytes, details_wire: bytes, files: dict) -> dict | None:
    """No partial gates. Unsupported hosts/editions retain the full-details path."""
    node = shutil.which("node")
    if not node:
        return None
    try:
        source = b"".join(part.read_bytes() for part in COMPILER_PARTS)
    except FileNotFoundError:
        return None
    if hashlib.sha256(source).hexdigest() != COMPILER_SHA:
        raise ValueError("Browse compiler does not match the reviewed Android rules")
    for kind, wire in (("core", core_wire), ("details", details_wire)):
        entry = files[kind]
        if entry.get("enc"):
            return None
        if len(wire) != entry["bytes"] or hashlib.sha256(wire).hexdigest() != entry["sha256"]:
            raise ValueError(f"Browse {kind} differs from the packaged asset")
    try:
        # Run exactly the checked bytes. Neither source path is opened again.
        with tempfile.TemporaryDirectory(prefix="ar-browse-") as temporary:
            compiler = Path(temporary).resolve() / "browse-compiler.cjs"
            compiler.write_bytes(source)
            output = subprocess.run(
                [node, "-e", _RUN, str(compiler), str(len(core_wire)),
                 str(MAX_CORE_DECODED), str(MAX_DETAILS_DECODED)],
                input=core_wire + details_wire, capture_output=True, check=True, timeout=90,
            ).stdout
    except (OSError, subprocess.SubprocessError):
        print("[app_payload] browse index unavailable, using full details", file=sys.stderr)
        return None
    if len(output) > MAX_PRODUCTS // 2 + 128:
        raise ValueError("Oversized browse index")
    result = json.loads(output)
    if result is None:
        return None
    count = result["count"]
    if type(count) is not int or not 0 < count <= MAX_PRODUCTS:
        raise ValueError("Invalid browse index")
    for field in ("bits", "page_bits"):
        bits = result.get(field)
        if (not isinstance(bits, str) or not re.fullmatch("[0-9a-f]+", bits)
                or len(bits) != 2 * ((count + 7) // 8)
                or count % 8 and int(bits[-2:], 16) >> (count % 8)):
            raise ValueError("Invalid browse index")
    return {"compiler_sha256": COMPILER_SHA, "core_sha256": files["core"]["sha256"],
            "details_sha256": files["details"]["sha256"], "count": count,
            "bits": result["bits"], "page_bits": result["page_bits"]}
