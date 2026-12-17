# Ingest resilience: operational continuation

Read the latest `INGEST_RESILIENCE_REPAIR_20261113.md`, mandatory runbook and full recovery ledger first. This is an evidence-backed route map, **not a receipt or authorization to bypass gates**. Source reviewed on 2026-11-13; recheck final integrated bytes. Preserve the accepted fallback and original sources. At 23:22 Hobart the independent Nov13 raw restore has passed; live financial capture, full candidate qualification and deployment remain pending.

## Existing retained-data qualification

Use hosted `pi-quality-canary.yml` only after [quality commissioning](PI_QUALITY_ADMISSION.md).
Set `TARGET` to the approved 40-character current main commit and `PY` to the
approved prepared interpreter. The server must grant preflight for both.

```sh
gh workflow run pi-quality-canary.yml --ref main -f mode=preflight -f target_commit="$TARGET" -f python="$PY"
```

After preflight, check ownership, queue availability, completed natural ingest
and the permanent 03:30–next 00:30 Hobart mutation window. Reserve a fresh
`gh-<number>-<attempt>` operation ID as `OP_ID` and obtain the exact server
grant for this ID, commit, bundle, runtime, legacy profile and 90-minute
request without cache. Reserve a new approved ID for every retry.

```sh
gh workflow run pi-quality-canary.yml --ref main -f mode=canary -f operation_id="$OP_ID" -f target_commit="$TARGET" -f python="$PY" -f confirm=RUN_GUARDED_CANARY -f pressure_profile=legacy -f canary_minutes=90 -f dispositions=docs/evidence/cdr-quality-20260912/historical-dispositions.json -f dispositions_sha256=2992159f9e656a37a05c40c14a52a8e9b745c9f9841ccf289ef4a1c7986d46e9
```

This runs producer tests and retained-source/payload reconciliation under existing resource supervision and `PrivateNetwork=true`. It does not capture live providers, publish, restore or deploy. A source, date, generation or bound-control change requires fresh qualification. Preserve failed receipts; do not rerun blindly or waive gates.

## Live qualification route implemented; execution pending

PR #1137 integrates `pi_live_financial_capture.py`, `pi_live_financial_worker.py` and hash-bound `pi_cdr_quality_window.py`. The final reviewed component is `72d0dde08f0f18cfbda1578d2bc007263765780c`: 143 focused/RAM checks passed, independent review cleared the absolute-deadline and drop-behind corrections. Use only the exact merged source after applicable CI. The paragraphs below describe the implementation requirements, not remaining missing source.

The launcher supports `plan` followed by `run`, with required `--source`, `--operation`, `--expected-commit`, `--python`, and bounded `--runtime-seconds` (300–5400). A new operation must be immediately below `/srv/ar-local/canary`. **Storage correction:** production explicitly configures raw staging on disk; it was not shown to fall back under RAM pressure. PR #1144 is repairing qualification to bind the effective service environment and actual backing filesystem, use a new isolated directory on matching storage, and verify directory identity across sandbox bind mounts. Wait for that exact merged, reviewed source. Its production profile is the acceptance route; optional tmpfs qualification is supplemental only. Preserve automatic pipeline flags; do **not** force `--ram-stage` or `--no-ram-stage`. Committed register evidence, full audit binding and matching local-only archive remain required. Concurrency stays 8 providers × 4 detail workers. Existing 200% CPU, RSS/reserve/pressure/deadline guards remain; the approved canary profile records host/workload swap rather than claiming unavailable hard memory/swap enforcement.

The permanent maintenance policy is **03:30–next 00:30 Hobart daily**. The original one-time extension has expired and is retained only as historical provenance; do not reuse it. Optional hash-bound authorizations may narrow permitted stages/deadlines, never cross the quiet period. Remaining runtime is recalculated after snapshot hashing with cleanup reserve. The restricted CI bundle is absent, not a stale installed cutoff. Next permitted manual start is **03:30 Nov14**. The last full retained-data canary took 86 minutes despite a compatible audit cache: do not start it in a predictably shorter slot.

The dynamic financial register currently contains 306 brands; never hardcode that future count. `pi_canary_shadow_ingest.py` supports only `template` and `canonicalize`, not a supervised ingest runner. Its scalar receipt checks do not prove resource limits, actual provider completeness or isolation. Production `pi_cdr_quality_repair.py` is a post-deployment path and cannot substitute for pre-deployment qualification.

The bounded network-enabled shadow launcher uses the existing `pi_resource_supervisor.py` and shared queue. It binds detached exact source, new isolated `/srv/ar-local/canary/<generation>/` runs/state/spool and local-only archive configuration. Production paths remain read-only, production archive env/Drive credentials inaccessible, and child processes stay within resource accounting and cleanup, with a finite deadline and before/after production preservation receipts. This is a separate route from the retained-data canary's `PrivateNetwork=true` execution.

Real acceptance must reconcile the fresh official financial population and all requested categories against attempted providers, index pages and detail outcomes. Record duration, peak resources, disk growth, payload sizes, raw/normalized identities, failure reasons and selected-generation contracts. Partial upstream responses remain partial. One index probe or an old 115-provider replay cannot satisfy this requirement.

## Existing exact-commit activation

Preferred D027 source activation is documented in `docs/CDR_QUALITY_DEPLOY.md`. Collect fresh raw producer CI/branch-rule/review bindings and current shipping-app acceptance evidence; a summarized PASS or old app receipt is insufficient. With verified candidate C, operation OP, target TARGET and binding paths:

```sh
"$PY" "$C/pi_cdr_quality_activate.py" seal --source "$C" --production /srv/ar-local/AR-local --data-root /srv/ar-local/data --operation "$OP" --expected-commit "$TARGET" --ci-binding "$PRODUCER_BINDING" --app-acceptance "$APP_BINDING"
"$PY" "$C/pi_cdr_quality_activate.py" activate --manifest "$OP/activation.json" --manifest-sha256 "$RETURNED_SEAL_SHA" --dry-run
```

Remove only `--dry-run` after current technical gates pass. With permanent-window PR #1139, seal expires after six hours or the next 00:30 Hobart cutoff, whichever comes first; activation needs at least 30 minutes remaining. Current observations and publication controls are bound into the seal. This source route does not commission unrelated service bundles. Do not confuse quality `canary.json` with the distinct restricted-deployment `canary-acceptance.json`/approved-plan route or fill repository approval variables with the wrong manifest hash. The restricted CI bundle was independently found **absent**, not installed with an old cutoff; do not commission that separate system to perform this repair.

After qualified deployment, the existing production recapture dry run is:

```sh
"$PY" /srv/ar-local/AR-local/pi_cdr_quality_repair.py --expected-commit "$TARGET" --expected-generation "$CURRENT_SELECTED_GENERATION" --reason "Integrated ingest resilience repair PRs" --dry-run
```

It checks ownership, source, selected generation, recovery budget, pending publication and window. Only READY plus current gates permits the non-dry execution. CAPTURED is not proof of publication, backup, app acceptance or a natural daily cycle. Inspect the live Pi dashboard and run `npm run verify:pi` against the exact deployment; retain public asset readback and matching archive evidence separately.

## Independent daily raw restore verification: Nov13 PASS

`pi_daily_raw_restore.py` and `pi_daily_raw_restore_sqlite.py` now implement this route (component `c5dbbb1f847a1caeca724c4c53b03f9d75c30523`, integrated in #1137). Read `docs/DAILY_RAW_RESTORE_QUALIFICATION.md` for the exact CLI and bounds. The source document's original pending-runtime statements are superseded by checkpoint 9 of the progressive handoff. The real downloaded Nov13 generation passed: 42,669 files / 3,011,911,860 bytes, committed SQLite integrity and foreign-key checks, and unchanged originals/input hashes. This qualifies one captured, still-partial generation; broader recovery remains separate.

`pi_daily_cdr_day_archive.py` has backup/request modes, **no restore command or CLI generation selector**. Finalization owns generation-specific archive binding. Use `raw-progress.jsonl` to select the exact generation, source fingerprint, immutable remote name, compressed bytes/hash and manifest. Canonical dates may coexist with generation-suffixed objects; a date-only lookup is insufficient.

Use the dedicated verifier for this archive format. `pi_plain_backup_restore.py` requires its own accepted plaintext catalog/packs and is not a decoder for daily raw archives.

Required independent acceptance: download the exact approved remote object to new private scratch using copy semantics; verify retained receipt size/SHA; validate embedded manifest; reject traversal, absolute paths, duplicate members, links and device entries; reconcile file count, bytes and hashes; validate copied SQLite databases/journals in isolated committed views. Never open originals beside their captured WAL or checkpoint source evidence. Bound decompression, disk and runtime resources; leave failed evidence intact. Produce a generation-bound receipt with actual checks, not a promoted upload PASS. Do not enable obsolete Restic services or delete old recovery copies.

Nov7–13 selected raw archives already have compressed upload/readback PASS receipts; Nov13 now additionally has independent extraction/semantic restore PASS. Full retained-generation inventory, other-generation restores, system recovery and physical boot remain separate proof categories. Email remains explicitly deferred by the operator. Detailed private command/evidence inventory: `C:/code/AR-local/.work/ingest-resilience-20261113/runtime-handoff.md`.

## Consumer detail and quiet-change acceptance remains open

Do not equate complete raw capture with a complete consumer comparison interface. Verified source boundaries:

| Layer | Owning source / concrete continuation |
|---|---|
| Original responses | `cdr_raw_attempt_journal.py` and archive promotion retain the lossless backstop. Verify every successful detail's original body/hash and provenance, including unknown/additive fields. |
| Normalized facts/history | `cdr_product_facts.py` traverses generic fields and records source paths/values, structured bundles, typed facts and stable change identities. `cdr_outputs.py` guards uncertain removals. Verify real adjacent observations for fee/limit/condition additions, edits and removals, preserving unknowns and normalization versions. |
| Published details | `app_payload_details.py` publishes curated fees, features, eligibility, constraints, rate conditions and document references. Its optional `facts` field comes from `app_payload_feature_facts.py`, which deliberately emits conservative **feature facts only**, not the complete generic fact store. Unknown source fields and full structured bundles are therefore not automatically published/searchable merely because raw capture retained them. |
| Change alerts | Reviewed v1/v2 builders do not serialize stored `bank_product_changes` events. Define and test a versioned, bounded evidence/changes transport and its consumer contract; do not simply expose old unqualified removal events. Audit optional activity consumers before connecting watchlists. |
| Linked terms | `cdr_terms` discovery already walks nested references; `contracts/product_terms/document-graph-v1.md` defines bounded captured-document graphs and explicit applicability. Link discovery is not proof that bytes were acquired, interpreted or applicable to a given product/cohort. Confirm deployed collection state, retained versions, scope and comparison evidence. |

Next consumer work should preserve a generic evidence view for unfamiliar fields while keeping typed comparisons conservative. Carry source identity, observation time, raw value and mapping status; avoid guessing eligibility from narrative text. Test payload budgets/chunking and actual AR-app rendering/search/watchlist behavior on retained real products across mortgages, savings and term deposits. Distinguish a factual source change from suspected deceptive intent. No end-to-end consumer/watchlist acceptance was performed in this session.


---

# Consumer completeness: continuation map

Source-only review, 2026-11-14 Hobart. No source changes, publication, activation, Pi access or app qualification changes. Resume alongside `docs/INGEST_RESILIENCE_OPERATIONS_20261113.md`, consumer-broader-open section. Root owns producer #1150 qualification; this is subsequent work, not a claim that the daily repair delivers every consumer detail.

## Exact sources inspected

- Producer `origin/main` **2a87dce3dd8e81904d3e3b8d0e32f2dcfc867ce8**. Source reads used `C:/code/AR-local-final-602ba621-20261114`; compared relevant `app_payload*.py`, `cdr_product*.py`, `cdr_terms/**` against main: unchanged. Read changed `cdr_outputs.py` directly from `origin/main`. Pending #1150 is not represented as merged/activated here.
- Consumer **78612c519fa4ea0f0cb0e49f78dd70db2df7fc85**, shipping v1.0.274, clean detached `C:/code/AR-app-shipping-78612c51-20261114`. Qualified release/retained-payload receipts remain at sibling `app-qualification-78612c51/`; these are NOT fresh expanded-scope Pi-canary evidence. Recheck shipping source when sealing a later canary.
- Paths below are repo-relative to those exact sources. Source inspection only; no new tests run for this handoff.

## What exists, and the precise gap

| Layer | Existing capability | Consumer gap / limit |
|---|---|---|
| Raw capture | Original product bodies and attempt journals are authoritative. `cdr_clean_export.parse_banks_run` passes original `rec` into `clean_fact_rows`, before cleaning. | Do not call `details_json` lossless. `clean_value` strips URL-valued keys/URL text and empty/null values, compacts arrays; official links and discovered nested document references are separately restored. Raw journal/envelope must remain the backstop. |
| Generic facts | `cdr_product_facts.py:305,478`: scalar source paths/patterns, original scalar JSON, typed value, mapping, qualifiers/group identity; semantic/range/text facts; SQLite `bank_product_facts`. Unknown root fields become attributes. | This is not a byte-exact JSON reconstruction: walker excludes `links`/`meta`, null/empty strings and empty containers. Source bodies retain those distinctions. App receives neither this full table nor generic raw provenance. |
| Daily app details | `app_payload_details.py`: descriptions, richly structured fees (currency, caps, accrual, percentage/method variants, discounts), features, eligibility, constraints, validated rate-condition envelope, official links, nested sourceDocuments. | `_detail_items` projects only label/name/value/info for feature/eligibility/constraint arrays. New structured fields outside that projection are unpublished. `app_payload_feature_facts.py` deliberately emits **feature-only** conservative facts: this is not the generic fact store. Qualified/contradictory features remain unknown, correctly. |
| Search/filter/compare | `app_payload_mobile.build_search_index` indexes curated fields and primitive compact fact text. App `productFactsCore.ts`, `productFacts.ts`, type `NormalizedProductFact`, and product detail/compare UI already support multiple kinds and curated filters. | Index does not cover untransported raw fields/document bodies. Current producer feature-only output leaves broader normalized fee/eligibility/constraint fact filtering unpopulated. Do not simply expose `compact_facts(record)` as universally applicable facts: its stronger intermediate interpretation was intentionally restricted by the feature adapter. |
| Structured change history | `cdr_product_changes.py` stores product/fact additions/removals, values, ranges, cadence, conditions, wording/metadata, ambiguous matches; event IDs, before/after values/evidence/signatures, materiality/equivalence/review-required. `cdr_outputs.py` exports `bank_product_changes` and suppression reasons. | Neither reviewed v1 nor v2 builder transports that ledger. `app_payload_mobile`'s last 800 provider events are matched best-rate moves >=5bps, not arbitrary product changes. New exporter suppression covers capture failures/unknown absence; old sealed exports require independent coverage checking before their removal events are ever exposed. Pending #1150 extends unavailable-provider protection: inspect merged result before using it. |
| Terms evidence | `cdr_terms` already discovers nested references, archives/acquires/extracts/reviews, records document hashes, clauses, applicability, revisions and term changes. `app_payload_terms.py` already packages exact-generation published projections into a lazy index/shards. | Discovery is not acquisition, reviewed interpretation, or applicability. Current public projection includes only independently validated current revisions and their clauses (text capped at 2,000 chars, `excerpt_truncated` explicit), not every extracted passage/full document body. Runtime collection/review/publication completeness has NOT been proven here. |
| Terms UI/history | App `productTermsTransport.ts` verifies immutable revision, SHA/bytes/product identity; `ProductTermsDisclosure.tsx` shows staged gaps, clauses, terms and changes; `CanonicalTermsComparison.tsx` compares scoped terms. | `cdr_terms/reporting._revisions` excludes superseded revisions; change IDs can reference an earlier revision absent from current payload. UI explicitly shows Prior/Next revision **Unavailable** in that case. Need bounded historical evidence hydration, not invented before values. Local descriptive reference cache is only16 entries/2MiB total/256KiB each, not a complete historical watchlist ledger. |
| Alerts | `notifications.computeChanges`, `subscriptions.computeSubscriptionChanges`, `resolvedRateNotifications`, `referenceRateAlerts` cover best/saved/search/reference **rate** changes with profile/threshold checks. Details influence filtering/eligibility. | No generic fee/limit/condition/wording/term-change watchlist notification transport or diff path found. `ActivityEvents.tsx` / executable_v4 are savings-account transaction activity calculations, not bank product-change events. Local fact signature helper is not a delivery queue. |

## Daily terms attachment: intentional opt-in, not a one-line safe default

`docs/TERMS_PAYLOAD.md` explicitly says no environment variable automatically enables delivery. Full chain verified:

1. `AR_LOCAL_TERMS_ROOT` enables `cdr_terms.ingest.capture_if_configured`: archives raw products, records capture, queues acquisitions. It performs no HTTP/Codex request during ingest and does not create reviewed/publication projections. Capture failure preserves raw stage and is separate from accepted rate finalization.
2. `build_payload` and `build_and_publish_dual` default `terms_root=None`; `_attach_terms` has no environment fallback. `pi_daily_sync.py:464` is the sole normal dual-publisher caller; it passes selected contract/source and optional public-pricing kwargs, **not terms_root**. `cdr_public_rates_runtime.publication_kwargs` also omits it. The CLI build omits it too. Thus a configured capture store alone cannot publish terms.
3. `load_published_terms` already has the right source checks: complete `ingest_captures` receipt must match selected generation, observation date and contract digest; each latest publication must match current exact product observation and a revalidated/rebuilt projection. Missing publications stay absent; **one stale/invalid present publication fails the whole build**. Older retained days cannot borrow today's terms.
4. Dual publication additionally requires immutable revision mode; existing revision publisher requires shipped-consumer SHA. Terms index schema2 is implemented in current released app. Existing encrypted payload mode rejects terms; app terms reader allows only unencrypted descriptors. Do not infer current Pi encryption/configuration from the local qualification fixture.

Smallest candidate: a distinct explicit delivery opt-in and a prepared, immutable exact-generation terms snapshot descriptor, fed through the same shared daily/queued publication path and selected-source fence. Reuse loader/projector; retain independent review/publication admission. Bind snapshot digest into retry idempotence and recheck before alias promotion; newly ready terms need a new higher payload revision. Never auto-interpret, auto-approve, attach stale terms, or turn an optional terms backlog into perpetual rate-publication failure. If optional readiness is absent, disclose precise terms coverage/pending status and retain bounded retry evidence; never silently claim complete terms. The policy for isolating optional failure needs an explicit implementation decision because existing loader intentionally fails rather than drops stale entries.

Before wiring: obtain read-only evidence of actual current-generation completed captures, validated local publications, publication mode, consumer binding, total/shard sizes and existing collection ownership. None was acquired in this source-only task. Mere `AR_LOCAL_TERMS_ROOT` presence is insufficient. This is why no automatic wiring patch was made during the current source freeze.

## Size constraints that determine implementation

- Parent's actual expanded financial capture produced **~1.109 million fact rows / ~2.5GB full export** and hit export RSS limits. These are workload observations, not a mobile payload measurement or proof all products are complete. #1147 streamed SQL; #1150 addresses further producer export/recovery issues. Do not load the whole export/fact ledger into app JSON or add another full in-memory copy.
- Current app generic inflation ceiling **192MiB** (`payloadInflation.ts`), transport ceiling256MiB; eager parsing can use substantially more heap. Existing v2 product-history contract permits256MiB raw, which is not authority to raise client/global limits for new evidence.
- Terms producer:20,000 products,512KiB raw shard/per-product ceiling,24MiB total snapshot,16MiB per retained blob,512MiB blob verification work. Existing optional packaging contract:64KiB manifest,1MiB compressed per optional asset,8MiB optional aggregate. Consumer terms transport independently caps8MiB compressed/32MiB inflated. These differ: obey the tighter applicable limits.
- New evidence should be product-addressable, content-hashed, lazy and bounded. Separate compact current searchable/filterable summaries from raw evidence/version bodies and paged history. Measure compressed bytes, inflated bytes, parsed heap, Pi peak RSS, archive/Drive growth and retry work on actual expanded capture before choosing budgets. Never silently truncate the facts or pretend a truncated shard is complete.

## Minimum implementation sequence and focused tests

1. **Provenance-preserving optional current evidence.** Stream original public product bodies / `bank_product_facts` by stable product identity from an immutable finalized source; do not serialize HTTP headers/credentials. Add an optional versioned namespace and lazy shards alongside unchanged v1 rates/details. Use existing optional-asset enumeration, immutable bundle hashing/readback and client trust boundaries; do not insert huge assets into legacy eager-download paths. Include generation/date/source digest, normalization version, known/unknown mapping and completeness. Preserve original null/empty/new-field distinctions through raw body evidence. Existing curated facts remain separately scoped. Tests: nested unknown field, unknown enum, URL pointer, explicit null/empty, array reorder/duplicate variants, qualified feature not promoted to true, old-client compatibility, wrong identity/date/hash, manifest/shard budget failures.
2. **Bounded product-change transport.** Publish selected-generation event index + lazy pages from existing ledger, with before/after evidence references, observed vs effective date, normalization version and provider/product coverage. Preserve ambiguous/unknown states and coverage-suppression reasons; ceased CDR participation is not product withdrawal. Dedup identity must include source observation/edition as well as event ID so repeated equal transitions on different dates remain distinguishable. Tests: fees increase with unchanged rate, condition exception added, terms document body changes at unchanged URL, cosmetic wording, true repeated transitions, failed provider/detail/empty/retired source, historical unsafe-removal quarantine, source-normalizer upgrade, same-day revision and offline skipped editions.
3. **Terms delivery and earlier-value hydration.** Once the prerequisites above are evidenced, wire existing current-generation projection transport and bounded late-publication retry. Reuse terms UI; add a separately validated historical evidence resolver for missing earlier revision bodies, without treating historical terms as currently applicable. Tests: stale publication, missing capture/blob, absent publication, current observation drift, wrong-generation retry, encrypted-mode refusal, asset ceilings, changed/removed term with earlier value either verified or explicitly unavailable.
4. **Watchlist integration.** Add event subscriptions/categories beside existing saved product/rate/search references. Deliver through existing notification permission/routing lifecycle; durable edition+event cursor/reservation avoids duplicate alerts on retry/restart. Persist provenance with alert and deep-link to before/after evidence; distinguish unknown coverage from a removal. Background work fetches compact changed-product indexes first, then only watched evidence. Tests: fee-only/limit-only/terms-only changes, no rate change, duplicate refresh, late/new same-day edition, offline gaps, revoked watch/permission, failed delivery and newer-edition supersession. Never label a change deceptive solely from a diff.
5. **Actual consumer acceptance.** Current-day search/comparison and longitudinal details across mortgages/savings/term deposits using genuine captured products; explicit missing/unmapped/applicability states; measured phone resource use; background alert journey and notification deep links. Existing headless D027 audit proves neither these new facts nor rendered/native alert behavior. Preserve old receipts and create separate fresh producer/app-bound qualification.

Reuse producer tests `test_cdr_product_facts.py`, `test_cdr_product_changes.py`, `test_cdr_product_change_coverage.py`, `test_app_payload_feature_facts.py`, `test_app_payload_terms.py`, `test_app_payload_revisions.py`; app `productFacts`, `productFactsPresentation`, `productTerms`, `productTermsReferenceDisclosure`, `notifications`, `subscriptions`, `resolvedRateNotifications`, `payloadRevision` tests. Extend at the changed boundary; do not repeat unrelated full suites until integrating a real source change. Source/publication, daily deployment, Drive readback+restore, current app release, rendered UI and background alert acceptance remain separate receipts.
