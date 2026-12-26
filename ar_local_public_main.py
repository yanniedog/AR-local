"""Isolated public-main lookup worker; parent enforces full process timeout."""
from __future__ import annotations

import http.client
import json
import re
import ssl
import sys
import time

PI_MAIN_HOST = "api.github.com"
PI_MAIN_PATH = "/repos/yanniedog/AR-local/git/ref/heads/main"
PI_MAIN_MAX_BYTES = 16 * 1024
COMMIT = re.compile(r"[0-9a-f]{40}\Z")


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate API key")
        result[key] = value
    return result


def _parse_main_ref(body: bytes) -> str:
    value = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_json_object)
    if not isinstance(value, dict) or value.get("ref") != "refs/heads/main":
        raise ValueError("No unique main ref")
    obj = value.get("object")
    if not isinstance(obj, dict) or obj.get("type") != "commit":
        raise ValueError("Main ref is not a commit")
    sha = obj.get("sha")
    if not isinstance(sha, str) or not COMMIT.fullmatch(sha):
        raise ValueError("Invalid main commit")
    if obj.get("url") != f"https://{PI_MAIN_HOST}/repos/yanniedog/AR-local/git/commits/{sha}":
        raise ValueError("Main ref is not bound to the expected repository")
    return sha


def fetch_main_commit() -> str:
    # A direct TLS-verified public GET: no Git URL rewriting, proxy settings,
    # credentials, redirects, remote helpers or local Git configuration.
    deadline = time.monotonic() + 15
    connection = http.client.HTTPSConnection(
        PI_MAIN_HOST, timeout=8, context=ssl.create_default_context()
    )
    try:
        connection.request("GET", PI_MAIN_PATH, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "ar-local-pi-update-status/1",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Public main lookup unavailable")
        body = bytearray()
        while True:
            if time.monotonic() >= deadline:
                raise ValueError("Public main lookup timed out")
            chunk = response.read1(min(4096, PI_MAIN_MAX_BYTES + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
            if len(body) > PI_MAIN_MAX_BYTES:
                raise ValueError("Public main response exceeds limit")
        return _parse_main_ref(bytes(body))
    finally:
        connection.close()



if __name__ == "__main__":
    try:
        print(fetch_main_commit())
    except (OSError, ValueError, http.client.HTTPException):
        raise SystemExit(1) from None
