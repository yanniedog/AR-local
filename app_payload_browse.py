"""Compile the Android browse gate from the exact compressed edition pair."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

COMPILER = Path(__file__).parent / "contracts" / "browse-compiler.cjs"
COMPILER_SHA = "f3a4034cfec33f8ed3cfee6c3823b88b30c7f4caf825566408551fb14e8a9bef"
MAX_PRODUCTS = 16384
MAX_CORE_DECODED = 48 * 1024 * 1024
MAX_DETAILS_DECODED = 144 * 1024 * 1024

# Only the two local files just written by _package are read. Check the digest
# before expanding and keep the large catalogue out of subprocess arguments,
# stdout and exception messages.
_RUN = """
const [compiler, ...args] = process.argv.slice(1);
const fs = require('node:fs'), crypto = require('node:crypto'), zlib = require('node:zlib');
function asset(i) {
  const data = fs.readFileSync(args[i]);
  if (crypto.createHash('sha256').update(data).digest('hex') !== args[i+1]) throw Error('asset mismatch');
  return JSON.parse(zlib.gunzipSync(data, {maxOutputLength: Number(args[i+2])}).toString('utf8'));
}
process.stdout.write(JSON.stringify(require(compiler)(asset(0), asset(3))));
"""


def compile_browse(root: Path, files: dict) -> dict | None:
    """No partial gates. Unsupported hosts/editions retain the full-details path."""
    node = shutil.which("node")
    if not node or not COMPILER.is_file():
        return None
    if hashlib.sha256(COMPILER.read_bytes()).hexdigest() != COMPILER_SHA:
        raise ValueError("Browse compiler does not match the reviewed Android rules")
    args = [node, "-e", _RUN, str(COMPILER.resolve())]
    for kind, limit in (("core", MAX_CORE_DECODED), ("details", MAX_DETAILS_DECODED)):
        entry = files[kind]
        if entry.get("enc"):
            return None
        name = entry["name"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.json\.gz", name):
            raise ValueError("Invalid browse input name")
        args.extend([str(root / name), entry["sha256"], str(limit)])
    try:
        output = subprocess.run(args, capture_output=True, check=True, timeout=90).stdout
    except (OSError, subprocess.SubprocessError):
        print("[app_payload] browse index unavailable, using full details", file=sys.stderr)
        return None
    if len(output) > 8192:
        raise ValueError("Oversized browse index")
    result = json.loads(output)
    if result is None:
        return None
    count, bits = result["count"], result["bits"]
    if (type(count) is not int or not 0 < count <= MAX_PRODUCTS or not isinstance(bits, str)
            or not re.fullmatch("[0-9a-f]+", bits) or len(bits) != 2 * ((count + 7) // 8)
            or count % 8 and int(bits[-2:], 16) >> (count % 8)):
        raise ValueError("Invalid browse index")
    return {"compiler_sha256": COMPILER_SHA, "core_sha256": files["core"]["sha256"],
            "details_sha256": files["details"]["sha256"], "count": count, "bits": bits}
