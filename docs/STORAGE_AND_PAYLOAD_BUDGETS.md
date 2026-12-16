# Storage and payload budgets

## Non-negotiable ingest priority

- `ar-local-daily.timer` remains independent from storage monitoring and payload publication.
- `ar-local-daily-watchdog.timer` catches missed boots/runs every 15 minutes.
- App payload build, budget, and publish failures remain non-fatal after ingest finalization.
- The capacity monitor is read-only apart from its small state record. It never prunes or moves retained evidence.

## Pi storage policy

`pi_capacity_monitor.py` samples filesystem counters without walking the 33+ GiB evidence tree. It retains 45 daily samples, estimates conservative p90 daily growth, and alerts at:

- warning: below 250 GiB free or 180 days estimated runway;
- critical: below 100 GiB free or 60 days estimated runway.

Delivery tries SMTP (`/etc/ar-local/notify.env`) and independently reconciles the
GitHub incident spool (`CAPACITY_PRESSURE` via `pi_github_alerts`). The command prints
the warning target, remaining shortfall and each delivery outcome. With `--notify`,
a pending incident revision returns a nonzero status even if email succeeded. The
email cooldown remains in effect during GitHub retries. Neither path deletes evidence. Owner disposition of large
stale restore/freeze/stage trees remains a separate Jan-gated ops action.

No retained CDR evidence may be retired until a byte-verified, independently restorable, off-Pi object-locked copy exists. Storage pressure is handled by adding capacity or verified tiering, not silent deletion. Temporary build/cache cleanup must remain separately allowlisted and must never traverse retained run evidence.

The GitHub fallback refreshes the existing capacity issue after 24 hours of
continued pressure, measured from its acknowledged delivery. The refresh
advances the latest failure time and preserves the original transition time.
An outstanding revision stays pending until the monitor or the independent
issue watchdog delivers it. Check the required and delivered revisions in
`github_revision`, the channel statuses and the issue itself. An issue update
does not prove that a subscriber received an email.

Before activation compare the installed capacity service with the reviewed
unit, including the shared spool and environment file paths. Never print the
credential values. Verify SMTP and GitHub separately. A failed SMTP attempt
can coexist with a successful GitHub update. Preserve the existing timer.

### Verified archival and capacity planning

Run `python3 pi_archive_inventory.py --data-root <data-root>` under shared queue admission.
Use `--state <path>` if the monitor state lives outside `<data-root>/state/capacity-monitor.json`.
The report inspects primary and revised exports older than 90 Hobart days, including
SQLite WAL, shared memory and rollback journal files. Assess all members under each
export path together. The scan skips links and fails if the combined day and revision
directory listings exceed 16,384 entries. It reports logical sizes and an optimistic
runway. No row grants permission to remove a file.
A missing state file or growth series means unknown runway. Account for active ingest, retries,
backups, canary and restore scratch space before allocating storage.

1. Keep the current generation, all rollback checkpoints, active database and WAL
   sets, manifests, selection records, ledger and historical cache inputs on the Pi.
   Resolve each candidate to the selected export contract, immutable generation
   and consuming jobs. Exclude anything required for live reads or still ambiguous.
2. Preserve the existing daily Drive archive. Replicate each complete recovery set
   to independently administered off-Pi storage with object lock. Pin generation,
   source fingerprint, path, size and SHA-256 in a create-only inventory with the
   storage version, lock mode and independently queried retention expiry. An upload
   or a Drive receipt alone cannot establish retention.
3. On an independent case-sensitive host, restore the selected object version to
   private scratch. Verify the compressed hash, exact manifest, member identities
   and bytes, SQLite integrity, foreign keys, WAL consistency and export contract
   using `pi_daily_raw_restore.py`. Retain the verification receipt. Exercise
   rehydration and replay with identical history and rollback results. Any missing
   or changed object, expired lock or failed drill keeps the generation local.
4. Present an itemised dependency review, retrieval times, measured capacity and
   residual runway deficit for separate operator approval. No automatic eviction
   is permitted. If the optimistic estimate remains below the warning threshold,
   plan additional capacity. Keep the incident active until actual measurements recover.

Capacity alerts record the delivery result for their own incident revision. A queued
revision remains pending even when another notification succeeds. Disk pressure and
alert outages must never prevent the natural ingest.

## App transfer budget

Budgets are enforced against the compressed/encrypted bytes declared in `manifest.json` and rechecked against local release assets before publication:

The compatibility-v1 details asset keeps the legacy presentation fields current
mobile clients already consume and, since schema-v2 dual packing (PR #1242), also
attaches `standardized` for progressive AR-app adoption. That dual packing measured
9,513,543 B gzip on the 2026-12-05 guarded canary catalogue, so the details ceiling
is 12 MiB. Lossless normalized facts also remain in daily exports and canonical v3
assets.

| Asset/journey | Budget |
| --- | ---: |
| Manifest | 64 KiB |
| Critical core | 1 MiB |
| Decoded core JSON | 48 MiB |
| Details (on demand) | 12 MiB |
| Decoded details JSON | 144 MiB |
| Search index (on demand) | 2 MiB |
| Bank rate catalogue envelope (deferred optional asset) | 8 MiB compressed / 24 MiB decoded |
| Inner bank rate catalogue archive | 16 MiB compressed / 128 MiB decoded |
| Other individual asset | 1 MiB |
| All rolling assets | 16 MiB |
| Product history sidecar (on demand) | 8 MiB |
| Economic sidecar (on demand) | 1 MiB |

The optional `browse_v1` field in the selected manifest is bounded to 16,384
products and counts against the existing manifest limit. Two independent bits
per unique product in Mortgage, Savings, TD first-occurrence order record the
Android standard-view and lender-page decisions, least-significant bit first.
Only full page validation can authorize a link. The two file hashes and
compiler hash are part of the revision identity. It adds no asset or request.
Older clients ignore it. Incomplete editions, missing compiler support or
unsupported projections retain full-details loading. No provider wording or
product identifiers are copied to the manifest.

Run AR-app's `node mobile/scripts/export-browse-compiler.cjs <output>` with
`contracts/browse-compiler.cjs` as the destination. Keep the generated sibling
`contracts/browse-pages.cjs` alongside it. The producer concatenates the LF
bytes in that order, checks the combined SHA-256 and runs a private temporary
copy of those exact bytes. A missing part disables the optional projection.
A hash mismatch fails packaging. Review the emitted SHA against both repos
before changing the pin. Rerun the producer and Android
parity checks after changing any eligibility rules. The decoded limits are
enforced during packaging, before writing any release files. A highly
compressible edition still has to fit the phone's processing budget.

These active transfer limits match `app_payload_network_budget.py` (details raised
2026-12-05 for dual-schema packing; rolling total unchanged). Soft utilization
target: `CORE_UTILIZATION_TARGET = 0.80` in `app_payload_core_budget.py`.
The manifest records `core_bytes`, `core_max_bytes` and `utilization_target_bytes`
as integers. Keep fractional ratios in private reports because the released
app requires safe integers when computing the manifest bundle hash. Under
pressure packaging demotes artwork first. Publish uses
`require_exact_rate_moves=True` and raises if moves still cannot fit the 1 MiB
cap. Diagnostic `require_exact_rate_moves=False` may omit with
`core_budget.exact_rate_moves=omitted` (never silent). Separate deferred-history
decode and v2 sidecar budgets are unchanged. The measurements below are
historical evidence, not estimates for the larger current population.

Measured 2026-08-16 against the live 2026-08-14 complete manifest:

| Journey | Bytes | 0.5 Mbps | 1 Mbps | 5 Mbps | 20 Mbps |
| --- | ---: | ---: | ---: | ---: | ---: |
| Core only | 241,499 | 3.9s | 1.9s | 0.4s | 0.1s |
| Current standard Home (core + details) | 3,464,749 | 55.4s | 27.7s | 5.5s | 1.4s |
| Deep search (core + details + search) | 4,259,787 | 68.2s | 34.1s | 6.8s | 1.7s |

Times exclude DNS/TLS/GitHub redirect latency, retries, decryption, inflation, JSON parsing, and device scheduling. CI therefore treats them as optimistic lower bounds.

## Delivery sequence

1. Keep core-first startup and cached stale-while-refresh behavior.
2. Publish a small, hash-bound suitability capability so standard Home no longer needs the 3.2 MiB details asset on a cold start.
3. Keep details and search user-triggered, cached by content hash, resumable, and independently replaceable.
4. Keep the raw historical corpus off the phone. Publish the compiled bank rate
   catalogue as the optional `manifest.bank_rate_history_catalogue` capability,
   outside legacy `files`. Fetch and decode it after first paint, using the app's
   native archive codec and content-bound cache. Its date-scoped rows and evidence
   support bank/filter changes locally without downloading every daily core.
5. Add the same compressed-byte/time report to every future capability before activation.

The suitability capability is a cross-repository contract change and must not be activated until producer and app validators, fixtures, cache behavior, and cold-start tests converge on the same bytes.

The critical core cap is 1 MiB. Neither raw `bank_rate_history` nor raw
`bank_rate_history_catalogue` may be embedded in that core: a small gzip archive
can still expand into tens of MiB and block legacy clients before first paint.
The deferred catalogue is included in the 16 MiB total rolling release budget;
its individual cap does not raise that total. See `MOBILE_APP.md` for both byte
domains, core binding, immutable revision routing, and activation acceptance.
