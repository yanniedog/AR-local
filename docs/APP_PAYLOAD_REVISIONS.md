# Immutable app payload revisions

This is the additive v1 protocol owned by `app_payload_revisions.py` and consumed
by AR-app. It does not enable the separate v3 payload format.

## Activation and ownership

Keep `AR_LOCAL_PAYLOAD_REVISIONS=0` until the revision-capable app is shipped and
verified. Activation also requires `AR_APP_REVISION_CONSUMER_SHA` to contain the
40-character commit of that shipped consumer. A valid-looking SHA records the
operator's verified rollout decision; the publisher does not independently prove
an APK installation from the SHA alone.

The Pi is the single publication writer. The caller holds the production
operation lock through archive creation, index promotion, and dated/rolling
compatibility publication. The coordinator additionally holds a separate
publication lock. Its `state_dir` must survive deployments and observation
staging cleanup. There is no distributed GitHub compare-and-swap primitive:
publishing concurrently from another host is unsupported.

## Wire format

`dates-index.json` retains its existing fields and adds:

```json
{
  "revision_protocol": 1,
  "revision_heads": {
    "YYYY-MM-DD": {
      "revision": 1,
      "generation_id": "sha256-<bundle-sha256>",
      "manifest_url": "https://github.com/<owner>/<repo>/releases/download/app-payload-YYYY-MM-DD-r000001/manifest.json",
      "manifest_sha256": "<sha256-of-exact-manifest-bytes>",
      "bundle_sha256": "<bundle-sha256>"
    }
  }
}
```

Each archived manifest includes `payload_revision` with `schema_version: 1`,
`revision`, `generation_id`, `bundle_sha256`, and `parent_revision` (null for the
first selected revision). Every asset URL points to that same immutable release.
The supported revision range is 1–999999 per day.

Bundle SHA-256 uses canonical UTF-8 JSON: sorted keys, compact separators,
unescaped non-ASCII text, and no non-finite numbers. It includes every manifest
field except `generated_at`, `tag`, and `payload_revision`. File descriptors
include all fields except `url`. This binds every asset, coverage field, and
`source_observation`, including its export-contract and event identities.
Timestamp-only rebuilds are idempotent. Details, optional assets, provenance, or
coverage corrections advance the revision even if core rates are unchanged.

## Publication and recovery

1. Validate local hashes and reserve a durable revision number. Reuse an
   interrupted reservation only when its bundle and selected parent both match.
2. Before migrating a date, archive any displaced dated and rolling payloads.
   Preserve the original manifest bytes as `source-manifest.json` and every
   referenced asset; a rewritten manifest provides stable archive URLs.
3. Upload the new full bundle and product/rate delta without clobbering any
   existing archive asset. Download every object and compare exact bytes.
4. Preserve the exact predecessor index and a durable promotion intent. Check
   the public predecessor again, replace the selected index, and read back exact
   bytes with a fresh URL that bypasses stale GitHub redirects.
5. Publish the dated and rolling compatibility manifests from the verified
   archive, then verify their exact public bytes. Optional assets are never
   merged from another generation.

### Bounded rolling release

Revision publication keeps four stable names on `app-payload-latest`.
They are `manifest.json`, `dates-index.json`, `publication-status.json` and
`manifest-v2.json`. Existing data files remain available. The dated alias
must succeed first. Before advertising the rolling v1 manifest the publisher
checks the selected index, generation, exact encrypted revision manifest and
every immutable asset against the staged bytes. A retained rolling copy must
still authenticate. Selection is checked again at promotion and on retries.

If the reviewed history compiler changes, an old readiness receipt cannot
authorize a retry. Rebuild from the same selected export only after matching
the observation, date and contract digest. Preserve the old immutable bytes
and issue a new revision for changed content. A malformed receipt, changed
source or broken compiler pin still blocks reuse.

Download v1 data using the selected manifest's immutable URLs. The
[app-data service](../services/app-data/README.md) can also recover the nine
legacy v1 routes for a selected revision. New v2 insight URLs use the
matching dated release. Both v1 aliases must agree with the public selection
before upload and again before replacing the v2 selector. Preserve prior v2
selectors and assets at their original URLs and in the existing archives.
Unversioned legacy publications retain their original layout.

Compare the authenticated tag inventory against every paginated asset ID
and name. Stop on disagreement, missing capacity or failed readback. At the
limit, replacement of existing controls remains possible. A missing control
needs a free slot. Keep the pending receipt and all earlier assets on failure.
For rollback retain the service fallback and use the previous tested producer
only after its full compatibility batch fits. Never remove immutable data.

A killed index replacement can leave GitHub's mutable asset absent. On restart,
the coordinator restores the latest prepared predecessor (or the already
committed index when a receipt exists), without clobbering a newly appearing
index, then resumes normal verification and promotion. Missing/corrupt local
recovery bytes fail closed. An uncertain archive upload succeeds only after an
exact public byte match.

`revision-delta.json` contains added/removed/corrected product identities, complete
rate-row fingerprint multiplicities, and changed asset names. A removed row is
an observed difference; it is not automatically classified as a withdrawn
product. Reservations, archives, deltas, and publication provenance are retained.
Returning to an earlier bundle creates a new revision with the current parent.

The legacy refresher refuses to regenerate an index after public revision
adoption, including when an environment flag was accidentally omitted. Legacy
alias writes cannot downgrade a revision-aware manifest. Normal publication
never prunes rolling, dated, revision or preservation releases.

## Verification

`tests/test_app_payload_revisions.py` exercises retained real CDR product/rate
fixtures, details/optional/provenance-only changes, interrupted uploads,
interrupted index promotion, collision handling, downgrade refusal, and byte
preservation. These are protocol regression checks, not proof of a live Pi
deployment, public publication, installed consumer, or natural daily execution.
## Traditional Credit Union Savings balance scope

Current v1 Savings rate rows for TCU001, TCU002, TCU003, TCU004, TCU006, TCU009, TCU0024 and TCU0028 carry an additive `balance_scope_evidence` object. Its `schemaVersion` is 1. The current core owns the rate and exact tier index. Its `product_key` identifies the product in details.

The producer records the bank's disclosure index and its two reviewed PDFs in the same raw HTTP attempt journal as product details. At export, the latest verified HTTP receipts for those resources must fall on the edition date (Hobart for selected daily captures, UTC for the standalone UTC default). The retained index must still list the reviewed documents, the retained PDFs must match their reviewed digests, and the CDR hash and registered product URL must match the selected source record. Historical reprocessing reads the retained evidence. An edition without the required observations keeps its source values unverified.

The `cdr` and `retail` objects separately identify source URLs, content digests, bounds and boundary kinds. CDR identifies the original JSON pointer. Retail identifies the PDF page, printed precision, quoted percentage, effective date and index digest. The row records separate `minimumStatus` and `maximumStatus` values. A proven disagreement makes the overall `status` **conflict**. With no disagreement, an unresolved endpoint makes it **unverified**. Both endpoints must agree for **verified**. Each edition recomputes these fields.

The reviewed personal rates appear on page 2 of [Savings and Investment Accounts, version 26, 1 November 2025](https://tcu.com.au/wp-content/uploads/2025/10/Savings-and-Investment-accounts-IFC-v26-011125.pdf). The business rates appear on page 2 of [Business Accounts, version 11, 17 March 2026](https://tcu.com.au/wp-content/uploads/2026/05/Business-Account-IFC-11-1703.pdf). Both are linked from the [TCU disclosure index](https://tcu.com.au/interest-fees-and-charges/). Each new document version requires a fresh field-level review before use.

The [CDR banking rate tier standard](https://consumerdatastandardsaustralia.github.io/standards/#bankingproductratetierv4) defines omitted upper limits and shared tier boundaries. An invalid literal zero below the floor remains visible. A brochure upper bound printed in whole dollars leaves the treatment of additional cents unresolved. A cent-precise inclusive ceiling can agree with the immediately following exclusive CDR boundary.

The checked-in December 3 TCU CDR bodies and `tests/test_tcu_balance_scope.py` exercise publication through the real core, details and history packaging. Current sources list its second tier at AUD 1,000 in CDR and AUD 10,000 in the personal brochure. The test also changes the CDR inputs to demonstrate how independently agreeing endpoints retire the conflict.

Set `AR_TCU_REVIEWED_CAPTURE` to a retained December 3 ingest directory to run the pinned-bank-bytes acceptance alongside the deterministic controls in `tests/test_tcu_balance_scope.py`. The real-data test verifies production document digests, original bank observations and all 24 outcomes.
