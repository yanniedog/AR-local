# Historical publication coverage

Use the selected revision for each date. Rolling release filenames measure space
usage only. To run a read-only check on a local mirror from the delivery service,
preserve the original decrypted bytes at these relative paths.

* Get the expected index SHA-256 from a trusted publication receipt or an
  independent authenticated retrieval. Computing it from an untrusted mirror
  would let a replacement index vouch for its own revision heads.
* `app-payload-latest/dates-index.json` pins all dates and revision heads in one read.
* For each head, use the immutable tag and filename from the validated index.
  Save `<tag>/manifest.json` and `<tag>/<files.core.name>`. Keep the original
  compressed core. Do not recompress it, retag it or substitute a rolling file.
  For a legacy ARE1 core, preserve the descriptor name and configure the existing
  payload key resolver. Either the ciphertext or the original gzip bytes must
  reproduce the exact ciphertext digest. The outer delivery layer must already
  have been removed through the authorised delivery service.

Run `python app_payload_history_census.py MIRROR --index-sha256 SHA256 --start 2026-09-19 --end 2026-12-16`.
An optional pair of arguments `--rolling-assets N --new-per-day M` models the
current rolling slot limit with a measured inventory and an explicit growth
scenario. Supply fresh counts from a complete release listing, including controls.
For selected revisions with all four controls present, use `--new-per-day 0`.
The forecast then reports the free slots and a null day limit because this
publication path consumes no new rolling slots.
The result assumes no pruning. It does not predict churn or authorise retirement.

The output is newline-delimited JSON. Each dated record contains its manifest
and core hashes, bytes by asset, original counts, priced brand count, section
totals and product rows of [section, provider, category, product key, offer count].
Only the selected index, manifests and core bytes are verified by this command.
The remaining asset sizes are declared values, including optional manifest
descriptors. Detached evidence capabilities are counted at their declared size,
without making a claim about their referenced shards. The core's `coverage`
object is retained verbatim when present, including reported failures. A null
value means no such evidence was supplied. Keep registered, attempted and priced
populations separate. A missing source count remains absent. A product key is
scoped to its day and section. This inventory makes no claim about continuity
across a rename or identifier change.

Add `--offer-fingerprints` for offer-level reconciliation. Each section's
`offer_occurrences` list follows the exact order of the selected core. Each
entry contains the zero-based position in `products`, the original rate index
or null, and the same SHA-256 row fingerprint as the revision delta. A repeat
still occupies its own slot. The fingerprint includes the rate and observation
metadata, so it proves row equality only. It cannot identify the same financial
tier across dates.

The CLI stages the output in a temporary file until every selected revision
passes. Leave enough temporary space for the full report. Require exit status
zero and the final index hash plus verified-day count, as an interrupted copy
can still truncate the destination. An absent date is a gap, never a withdrawal
or a replay request. Preserve the automatic publication boundary. New history
belongs on immutable revision tags. Keep current client pointers, predecessor
receipts and rolling compatibility assets intact. Use the normal publication
transaction for any pointer changes and retain existing hard capacity checks.
