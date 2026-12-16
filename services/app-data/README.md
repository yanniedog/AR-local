# Automatic app data delivery

AR-app users need no key, account or setup. This standalone service reads only
AR-local app-payload release assets, authenticates ARE2, and returns unchanged
domain bytes over HTTPS. It never returns release keys. Product data is accessible
to app users; encrypted GitHub storage does not prevent extraction by those users.
No existing website routes, Pi services, backup jobs or release assets are changed.

Verify with `node --test services/app-data/worker.test.mjs` (Node24).
Deployment requires the reviewed, merged tree and a hosting token held privately.
Use Wrangler with `--config services/app-data/wrangler.toml`; configure RELEASE_KEYS
as a secret JSON object mapping 32-character transport IDs to 64-character AES keys.
Retain historical keys. Pass secret values through stdin/private files, never CLI
arguments or logs. No package dependencies are required by the service itself.

The public endpoint is `/v1/release/<app-payload-tag>/<approved-asset>`.
Only named app manifests and all producer-approved payload families with exact dates
and 12-character hashes (.json.gz or .json.gz.enc) are served. Preservation records,
provenance and arbitrary JSON are excluded. Only GitHub release-asset redirect hosts
are accepted. Time, redirect, stream-size, per-isolate concurrency and per-IP rate
limits are enforced. The service naming expression is checked against the publisher
contract in CI. Mutable upstream requests carry a freshness nonce, and both legacy
representations vary by digest header; internal cache namespace 2 avoids older cached
responses. Current asset inventory
is below the 12MiB encoded-content cap (aligned with DETAILS_MAX_BYTES); oversized
future assets fail explicitly. Per-isolate concurrency allows up to 8 in-flight
upstream fetches so parallel manifest+core+dates cold starts do not 503.
Content-Encoding is intentionally absent: frozen gzip bytes and hashes must survive
HTTP delivery unchanged. Mutable aliases cache for30seconds, revision tags for1year.
Historical ARE1 decoding additionally requires the exact frozen ciphertext SHA256;
the client first verifies its original size/hash before requesting that decode.

The isolated observed-population capability is
`/v1/capabilities/observed-population-v1/release/<tag>/<asset>`. The mutable
candidate index is `app-payload-observed-v1-candidate/dates-index.json` only and is
never edge-cached (`no-store`). Immutable editions use
`app-payload-observed-v1-YYYY-MM-DD-rNNNNNN` and serve only `manifest.json` and
approved `.json.gz` payloads (no private revision metadata, no `.json.gz.enc`).
The capability takes no query string, version header or legacy digest hint, and
legacy and capability routes reject each other's tags.

After local and hosted checks, deploy the compatible service, set secret storage,
and read back authentic current and historical manifests/core/details. Missing keys,
modified ciphertext, unknown paths and unsafe redirects must fail without data.
Only then release the compatible app. Do not replace signed native/runtime evidence
with these service checks. Roll back a service version using hosting version history;
retain the preceding version and encrypted GitHub assets throughout.

## Compatibility URLs during revision migration

A direct GitHub 404 or 410 on a rolling or same-day v1 data file can use the
selected immutable revision. The service authenticates the current index,
pins the manifest by its full digest, checks the generation, date, file role,
URL, compressed size and full file digest, then rechecks the selection. Only
fixed repository paths are fetched. A changed head stops the response.

The fallback covers core, details, search, the three history files, calendar,
catalogue and ready history. Both reads of the index bypass edge cache.
Recovered bytes are returned with no-store. The same request deadline,
concurrency slot and upstream redirect rules cover the entire operation.
Authentication failures, encrypted legacy domains, v2, documents, candidate
routes and arbitrary release names cannot trigger fallback.

Before changing publication, verify installed clients and a real missing
alias against the reviewed service version. Preserve direct GitHub consumers,
old revisions, existing files, dated aliases and rollback. Service deployment
alone grants no permission to retire assets or stop writing compatibility copies.
