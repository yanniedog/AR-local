"""Small, bounded public GET probes; these never claim a complete capture."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
from urllib.parse import quote, urlsplit, urlunsplit

from cdr_compatibility import (
    ProductIndexTracker, classify_fetch_failure, pagination_accounting_error,
    parse_supported_versions, response_shape_error,
)
from cdr_http_policy import (
    DEFAULT_HTTP_POLICY, DNS_TEMPORARY_FAILURE, HttpPolicyError, canonical_https_url, pagination_next_url,
    request_https, sanitize_url,
)
from cdr_ingest_support import (
    DEFAULT_USER_AGENT, PRODUCT_DETAIL_VERSION_ORDER, PRODUCT_INDEX_VERSION_ORDER,
    REGISTER_URL_SUMMARY, allocate_bank_dir, brand_sort_key, extract_products,
    has_cdr_errors, iter_banking_brands_from_payload, pick_text,
    product_index_request_url,
)

PROBE_HTTP_POLICY = replace(
    DEFAULT_HTTP_POLICY, max_redirects=1, max_request_seconds=8,
    max_logical_fetch_seconds=12, max_total_attempts=2,
    max_compressed_bytes=2 * 1024 * 1024, max_inflated_bytes=2 * 1024 * 1024,
    max_body_bytes=2 * 1024 * 1024,
)
PROBE_DNS_RETRY_DELAY_SECONDS = 0.25


def probe_request(url: str, *, phase: str, product_id: str = "", deadline: float,
                  version_offset: int = 0, allow_partial_index: bool = False) -> dict:
    versions = {
        "register_discovery": [2, 1],
        "products_index": PRODUCT_INDEX_VERSION_ORDER,
    }.get(phase, PRODUCT_DETAIL_VERSION_ORDER)
    offset = version_offset % len(versions)
    versions = versions[offset:] + versions[:offset]
    stop = min(deadline, time.monotonic() + PROBE_HTTP_POLICY.max_logical_fetch_seconds)
    attempts = []
    attempted_versions = set()
    while versions and len(attempts) < PROBE_HTTP_POLICY.max_total_attempts and time.monotonic() < stop:
        version = versions.pop(0)
        if version in attempted_versions:
            continue
        attempted_versions.add(version)
        try:
            response = request_https(
                url, {"Accept": "application/json", "User-Agent": DEFAULT_USER_AGENT,
                      "x-v": str(version), "x-min-v": str(version)},
                timeout=min(8.0, max(0.001, stop - time.monotonic())),
                deadline=stop, policy=PROBE_HTTP_POLICY,
            )
            body = response.body
            status = response.status
            try:
                data = json.loads(body)
            except (UnicodeError, ValueError, RecursionError):
                data = None
            shape_error = response_shape_error(data, phase=phase, product_id=product_id)
            partial_index = None
            if allow_partial_index and phase == "products_index" and shape_error and not has_cdr_errors(data):
                from cdr_partial_index import partial_index_evidence, partial_probe_summary
                partial_index = partial_index_evidence(data)
                if partial_index:
                    partial_index = partial_probe_summary(partial_index)
            valid = status == 200 and not has_cdr_errors(data) and shape_error is None
            attempt = {"status": status, "version": version, "body_bytes": len(body),
                       "body_sha256": hashlib.sha256(body).hexdigest(), "valid": valid}
            attempts.append(attempt)
            if valid or (status == 200 and partial_index):
                return {"ok": True, "url": sanitize_url(url), "attempts": attempts,
                        "body_sha256": attempt["body_sha256"], "data": data,
                        **({"partial_index": partial_index} if partial_index else {}),
                        "complete_capture": False}
            text = body.decode("utf-8", errors="replace")
            failure = classify_fetch_failure(status, text)
            attempt["failure_category"] = failure.category
            if shape_error:
                attempt["validation_error"] = shape_error
            if failure.category == "incompatible_version":
                versions = [v for v in parse_supported_versions(text) if v not in attempted_versions] + versions
            if (failure.category == "upstream_gateway_html" and failure.retryable
                    and len(attempts) < PROBE_HTTP_POLICY.max_total_attempts
                    and time.monotonic() < stop):
                # Same-version retry only — HTML interstitials are not version faults.
                attempted_versions.discard(version)
                versions.insert(0, version)
                time.sleep(min(PROBE_DNS_RETRY_DELAY_SECONDS, max(0.0, stop - time.monotonic())))
                continue
            if not failure.negotiate:
                break
        except HttpPolicyError as error:
            attempts.append({"status": error.status, "version": version,
                             "failure_category": error.code, "valid": False})
            if (error.code != DNS_TEMPORARY_FAILURE or len(attempts) >= PROBE_HTTP_POLICY.max_total_attempts
                    or time.monotonic() + PROBE_DNS_RETRY_DELAY_SECONDS >= stop):
                break
            # A DNS failure precedes HTTP and tells us nothing about CDR version support.
            time.sleep(PROBE_DNS_RETRY_DELAY_SECONDS)
            attempted_versions.remove(version)
            versions.insert(0, version)
    return {"ok": False, "url": sanitize_url(url), "attempts": attempts,
            "complete_capture": False}


def probe_register(*, deadline: float) -> tuple[dict, list[dict]]:
    report = probe_request(REGISTER_URL_SUMMARY, phase="register_discovery", deadline=deadline)
    data = report.pop("data", None)
    brands = list(iter_banking_brands_from_payload(data)) if report["ok"] else []
    if not brands:
        report.update(ok=False, failure_category="register_population_unavailable")
    return report, brands


def index_identity_conflict_cleared(data: object, product_id: str) -> bool:
    if not product_id or not isinstance(data, dict) or response_shape_error(data, phase="products_index"):
        return False
    products = extract_products(data)
    if (not products or data.get("links", {}).get("next")
            or pagination_accounting_error(data, pages=1, products=len(products), has_next=False)):
        return False
    tracker = ProductIndexTracker()
    observed = False
    for product in products:
        if pick_text(product, ("productId", "id")) != product_id:
            continue
        observed = True
        if tracker.observe(product_id, product) == "conflicting":
            return False
    return observed


def current_target_url(request: dict, provider: dict, brands: list[dict]) -> str:
    """Use the fresh register; endpoint changes require a unique identity match."""
    identity = tuple(" ".join(str(provider.get(key) or "").split()).casefold()
                     for key in ("brand_name", "legal_entity_name"))
    if not any(identity):
        raise ValueError("provider identity unavailable")
    matches = [row for row in brands if tuple(" ".join(str(row.get(key) or "").split()).casefold()
               for key in ("brand_name", "legal_entity_name")) == identity]
    if len(matches) != 1:
        raise ValueError("fresh register provider identity is missing or ambiguous")
    seen = set()
    for row in sorted(brands, key=brand_sort_key):
        directory = allocate_bank_dir(str(row.get("brand_name") or ""), str(row.get("legal_entity_name") or ""),
                                      str(row.get("endpoint_url") or ""), seen)
        if row is matches[0] and directory != provider.get("provider_dir"):
            raise ValueError("fresh register changed the provider directory identity")
    base = canonical_https_url(matches[0]["endpoint_url"]).url.rstrip("/")
    if request["phase"] != "products_index":
        if not request.get("product_id"):
            raise ValueError("detail probe lacks product identity")
        return base + "/" + quote(request["product_id"], safe="")
    prior = canonical_https_url(str(provider["endpoint_url"])).url.rstrip("/")
    original = pagination_next_url(prior, str(request.get("url") or prior))
    if request.get("status") in ("conflicting_product_identity", "resume_identity_conflict"):
        product_id = str(request.get("product_id") or "")
        if product_id and original == prior + "/" + quote(product_id, safe=""):
            # Older queues used the implicated ID to construct a detail URL.
            original = prior
    old_parts, original_parts, new_parts = urlsplit(prior), urlsplit(original), urlsplit(base)
    if not original_parts.path.startswith(old_parts.path):
        if base != prior:
            raise ValueError("changed endpoint cannot resolve its old pagination path")
        return product_index_request_url(original)
    suffix = original_parts.path[len(old_parts.path):]
    if suffix and not suffix.startswith("/"):
        raise ValueError("probe path is outside the product-index endpoint")
    return product_index_request_url(urlunsplit((new_parts.scheme, new_parts.netloc, new_parts.path + suffix,
                                                original_parts.query, "")))
