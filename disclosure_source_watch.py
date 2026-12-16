"""Scheduled public reference check. Never fetch URLs supplied in a payload."""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app_payload_disclosure_guide import SOURCES
from cdr_atomic import atomic_write_json

MAX_BODY = 8 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "noscript"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style", "template", "noscript"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def content(self):
        return " ".join(unicodedata.normalize("NFKC", " ".join(self.parts)).casefold().split())


def watched():
    # A dated PDF may remain accessible when a new schedule replaces it.
    result = {"https://firstoptionbank.com.au/deposit-rates/": ["First Option Bank"]}
    # The six existing transaction-account paths have their own CDR pins
    # in the app. Monitor the separate public eligibility pages as well.
    result.update({
        "https://www.boq.com.au/personal/bank-and-save/smart-saver": ["BOQ Smart Saver"],
        "https://www.boq.com.au/personal/bank-and-save/future-saver": ["BOQ Future Saver"],
        "https://www.greatsouthernbank.com.au/banking/savings-accounts/goal-saver": ["Great Southern Bank Goal Saver"],
        "https://www.greatsouthernbank.com.au/banking/savings-accounts/home-saver": ["Great Southern Bank Home Saver"],
        "https://www.bcu.com.au/everyday-banking/savings-accounts/boss-saver/": ["BCU Boss Saver"],
        "https://www.pnbank.com.au/bank-and-save/savings-accounts/savvy-saver/": ["P&N Savvy Saver"],
    })
    for key, rule in SOURCES["rules"].items():
        result.setdefault(rule["url"], []).append(key)
        if "terms" in rule:
            result.setdefault(rule["terms"], []).append(key)
    for bank, library in SOURCES["libraries"].items():
        for url in library.values():
            result.setdefault(url, []).append(bank)
    return result


def fetch(url):
    parsed = urlsplit(url)
    if (url not in watched() or parsed.scheme != "https" or parsed.port or parsed.username is not None
            or not re.fullmatch(r"(?:[a-z0-9.-]+\.au|www\.judo\.bank|brokenhill\.bank|move\.bank)", parsed.hostname or "")):
        raise ValueError("unreviewed reference")
    request = Request(url, headers={"User-Agent": "AustralianRates/1.0 (public disclosure check)",
                                    "Cache-Control": "no-cache", "Accept-Encoding": "identity"})
    with build_opener(NoRedirect()).open(request, timeout=15) as response:
        if response.status != 200:
            raise ValueError("incomplete response")
        body = response.read(MAX_BODY + 1)
        if not body or len(body) > MAX_BODY:
            raise ValueError("unexpected body size")
        return body


def measure(body, pdf):
    if pdf:
        if not body.startswith(b"%PDF-") or b"%%EOF" not in body[-1024:]:
            raise ValueError("missing PDF")
        return hashlib.sha256(body).hexdigest(), None
    html = VisibleText()
    html.feed(body.decode("utf-8", errors="replace"))
    html.close()
    text = html.content()
    if len(text) < 350 or any(x in text for x in ("just a moment...", "verify you are human",
                                                 "access denied", "one moment, please...")):
        raise ValueError("unreadable source")
    return hashlib.sha256(text.encode()).hexdigest(), text


def check(url, expected, read=fetch):
    try:
        body = read(url)
        digest, text = measure(body, urlsplit(url).path.lower().endswith(".pdf"))
    except (ValueError, OSError, EOFError, RuntimeError, HTTPException) as exc:
        return {"status": "unavailable", "reason": type(exc).__name__, "code": getattr(exc, "code", None)}
    entry = {"sha256": digest}
    if text is None:
        matches = expected and expected.get("sha256") == digest
    elif (expected or {}).get("document"):
        matches = expected["document"].encode("ascii") in body
    else:
        markers = (expected or {}).get("markers", [])
        entry["absentMarkers"] = [i for i, marker in enumerate(markers) if marker not in text]
        matches = markers and not entry["absentMarkers"]
    entry["status"] = ("markersPresent" if text is not None else "sameFile") if matches else "review"
    return entry


def reference_report():
    pins = json.loads(Path(__file__).with_name("disclosure_checks.json").read_bytes())
    sources = watched()
    if set(sources) != set(pins):
        raise ValueError("unaccounted disclosure reference")
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        results = dict(zip(sources, pool.map(lambda url: check(url, pins[url]), sources)))
    return {"at": datetime.now(timezone.utc).isoformat(), "references": sources, "checks": results}


def check_report(audit):
    results = audit["checks"]
    for url, info in results.items():
        if info["status"] in {"review", "unavailable"}:
            print(f'::warning::{url} {info["status"]}. Check the retained evidence.')
    if any(info["status"] == "review" for info in results.values()):
        raise SystemExit("Reviewed document or clause markers changed. Reconcile bank sources.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    options = parser.parse_args()
    audit = reference_report()
    atomic_write_json(options.output, audit)
    check_report(audit)
