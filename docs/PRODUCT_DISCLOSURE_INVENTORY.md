# Product disclosure inventory

The normal edition build adds optional `decisionFacts.version = 1` to each product in details. The inputs are that edition’s core rows and the retained structured and legacy fields. The original records, source pointers and evidence remain intact. No account information, remote calls or AI enter the build.

* `coverage` distinguishes observed arrays, direct links, document references, core-row wording and missing evidence. A link does not establish the document's contents. A missing fee list does not mean zero fees. Some fields may be inapplicable.
* `feeRefs` groups zero-based references into that product’s fees. Only a scoped name can suggest a cost. A transaction category alone cannot establish a transfer fee. Currency conversion, optional overdraft setup and unrelated services stay outside the switching and opening groups. Loan and term-deposit rules require a single matching product family. Every occurrence remains available, including unclassified fees under `other`. A fee may be in several groups. Review the original amount, currency, frequency, discounts, applicability and caps before any calculation. Never sum group totals.
* `bonus` follows the product's published Savings bonus rows in order. Each entry uses the original rateIndex. `sources` references the row term or a zero-based position in rateConditions.entries. Tier-specific clauses and duplicate indices require resolution. No sibling is substituted.
* `depositCents` contains distinct deposit mentions in cents, not executable minimums. Each row is missing, unscoped, in conflict, or requires review. Signals are search aids, not evidence of permission. Never infer that recycled money qualifies, that a balance increase occurred, or that an advertised rate is additive.

## Daily verification

[Daily product disclosure inventory](../.github/workflows/daily-decision-facts.yml) runs at 21:17 UTC (07:17 AEST or 08:17 AEDT). For an immediate check, run `gh workflow run daily-decision-facts.yml --ref main`. Each attempt saves `decision-facts.json` in `product-disclosures-<run-id>-<attempt>` for 30 days, including reports written before the audit fails on a stale edition or inconsistent inventory.

After upload, the workflow rechecks the latest date and selected manifest digest. If the selection changed during the audit, the run fails and retains the snapshot for inspection. Rerun it to audit the new revision.

The daily build emits the per-product inventory with every new edition. A separate read-only verification command uses the selected revision index, validates the immutable manifest digest, dates, compressed sizes and hashes, and recomputes the inventory even for old editions. Run locally with `python app_payload_decision_audit.py --output decision-facts.json` on Python 3.11+ with Hobart timezone data. The report includes the exact manifest digest, per-product inventory, missing row links, inconsistent producer output and unresolved providers. Stale dates, content drift and missing product mappings fail the check. Missing source fields are visible warnings. The command does not run a second ingest or write to the production store.

Older editions without inventories are reconstructed for inspection. If any product includes an inventory, all products must include one. A missing inventory on a single product then fails reconciliation.

Where provider observations are absent, `summary.providers` and `unresolvedProviders` are null. The audit keeps the original failure groups in `providerFailures`. Multiple groups can refer to a single provider.

Resolve gaps at source, then rebuild a new immutable revision. A green inventory run establishes accounting only. It cannot supply terms a bank has withheld or turn a linked PDF into a verified rule.

## Product rules, tier notes and document gaps

The optional `decisionGuide` keeps four distinct scopes. A dated account rule requires an exact product key, standardised identity and matching CDR overview. Amounts use AUD cents. A tier note retains its original pointer and clause positions. A description can supply review clues only. A provider directory can help locate a missing item but cannot stand in for that product's terms, fee or pricing. None changes a published rate, certifies eligibility or authorises money movement.

`disclosure_sources.json` contains the dated review and first-party URLs. The build uses the edition date. If an individual product rule declares a later `reviewed` date, it becomes available on that date within the registry window. The outer guide retains the registry review date. Outside the review interval it omits dated rules and references. Context and tier notes remain. The app pins the same file under `mobile/src/data/disclosureSources.json`. Update the two copies together after a source review. The reconciliation stage regenerates all four scopes from the protected export.

The daily audit writes the edition inventory first, then checks public bank sources and atomically adds `bankReferences` to that same artifact. Run the bank checks alone with `python disclosure_source_watch.py --output bank-reference-checks.json` or use `--edition-only` on the audit for an edition-only investigation. Only reviewed HTTPS targets are requested. Redirects, challenges and timeouts are unresolved. A changed PDF, missing clause marker or changed First Option schedule link requires review. Matching markers only establish their presence. They cannot detect every change elsewhere in a document. The job retains hashes and statuses without republishing bank pages. It runs independently of capture and publication.

Inspect the audit backlog by provider, then by product. Missing rate wording stays missing even where a product rule is available. `missingBonusRowsWithoutProductRule` counts rows without either source. A rule conflict, ambiguous scope or absent evidence must never enable a transfer. The first pass against 16 December 2026 revision 2 paired all 30 missing bonus rows with dated product references, retained 22 tier groups and located 238 bank directory references. These are replay counts for one edition.

The CDR brand must equal the provider in the product key or its single reviewed alias in `disclosure_provider_pins.json`. If the raw display brand is retained, it must agree with the standardised brand. The pins come from the same edition and the app mirrors them. A different brand needs a new review before bank references or account rules can apply. An explicit withdrawal count in a description remains a context clue. A mismatch with a dated allowance sets the conflict flag, including a zero-withdrawal condition against a rule allowing withdrawals. Access wording or withdrawal fees alone establish no monthly count.

The audit selects one published format for the whole edition. `publishedDisclosureFormat` identifies the comparison used. `inventory` and `guides` always show the latest analysis of the original sources, even before a new producer deploys.

- `pre-inventory` editions have neither extension.
- `inventory-v1` editions require every original fact and the original deposit and signal rules.
- `guides-v1` also requires every original guide against the bank references and aliases frozen in `disclosure_audit_guides_v1.json`. These references are for historical validation only.
- `measurements-v1` requires integer `decision_measurement_version = 1` on the details asset, `decisionFacts.measurementVersion = 1` on each product and every expected current fact and guide. Missing fields, altered observations, mixed versions and unsupported markers fail reconciliation.

The older formats had no independent edition marker. Only the surviving inventories and guide markers distinguish those formats. In a measured edition the root marker keeps complete loss of product inventories detectable. The daily report records `selectionAfterReferences` after the bank requests, including when the bank checks find changed terms. A changed or unverifiable selected revision fails the audit. GitHub also rechecks selection after a successful upload.

`tests/fixtures/decision-formats-20261216.json.gz` contains only the extensions generated by the two original `attach_decision_facts` implementations from commits `ab232925` and `30cf882a`. The test combines the December r2 fixtures with the broader Savings sample supplying all Savings detail fields used by the test and all Savings rows. The other two product families come from the 24-product extract. This exercises 125 products including additions to the new bank registry.

The regression fixture `tests/fixtures/disclosures-20261216-r2.json.gz` retains complete product records and corresponding rate rows for all 21 reviewed rules, IMB Reward Saver Kick Start, a Darling Downs Bank mortgage and an Arab Bank term deposit. The extract includes the immutable revision tag and manifest digest. It was selected from the verified core and details before adding inventories. Its assertions cover 24 products and 98 rates.

## Monthly bonus evidence

The `interestNotDeposit` flag requires wording that directly excludes interest credits from qualifying deposits. It says nothing about balance growth. A condition about holding a deposit account alone cannot establish a deposit event.

`measurements` is optional on a rate or an exact tier. Each entry contains a kind, an integer value and the source ordinals. The literal `term` names the selected core row's wording. All other ordinals index the original condition entries. Money is in AUD cents. Counts, days and months retain their units. A boundary value of 1 includes that day and 0 excludes it. A flag is 1 only for a recognised statement. A missing entry cannot establish a zero, waiver, permission to transfer or account eligibility.

The daily job records each disagreeing kind once per scope in `measurementDisagreements`. It preserves both observations even when deposit amounts conflict. A conflicted rate remains unresolved. Missing or ambiguous rate scope stays in `backlog`. The builder makes no network or model calls.

On a scoped rate or tier, `unparsedSources` names the original nonempty sources with neither a recognised measurement nor a deposit amount. A broad keyword signal cannot resolve a source. The daily report lists affected rates and tiers under `unparsedScopes`, including those with useful figures in other sources. A source with one recognised figure can still contain additional wording that requires review.

The 16 December r2 replay in `tests/fixtures/saver-measurements-20261216.json.gz` includes the fields needed for all 244 bonus rows and every sibling rate index. Of the 192 rows with scoped wording, 188 have measured conditions and the other four have a deposit amount. A closure condition appears on nine rows. It flags a potential forfeiture and cannot provide a personal dollar amount. The 30 rows without rate wording still have a product reference only. The two second-last banking day cutoffs on NAB Reward Saver disagree. Neither takes precedence.

A unique rate with unresolved tiers keeps separate `rateOnly` measurements from the core term and its non-tier clauses. This preserves 22 parent observations alongside 22 exact tier groups. The effective rate stays unscoped. Duplicate indices never receive this layer. For example, a parent's closure or forfeiture condition must not be lost when a tier adds a balance limit.

Each remaining unmeasured source has a reason at the matching position in `unparsedReasons`. This replay has 39 labels, 29 period codes, six unspecified statements, three durations without a subject and one website referral. These 78 sources still appear in `unparsedScopes`. New unmatched wording is classified as `review`. No amount is inferred from a duration or a bare number.

`baseMilliPercent`, `fixedBonusMilliPercent` and `unconditionalMilliPercent` are thousandths of one percentage point as quoted in the condition. A 0.05% fallback has value 50. The advertised rate is untouched. The customer lookback period and introductory months are distinct. All cash thresholds remain AUD cents. The `openedBefore` date uses a calendar integer YYYYMMDD. The scope and original source ordinals are compulsory.

ME HomeME uses the linked SpendME account. Judo Personal Savings has a minimum retained balance and transfers through the nominated account. The review includes the banks' published documents listed in `disclosure_sources.json`. Daily marker checks and PDF hashes in `disclosure_checks.json` keep unavailable sources distinct from changed evidence. Verify new wording before extending the review date.
