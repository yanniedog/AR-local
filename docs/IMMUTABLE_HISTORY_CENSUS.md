# Historical publication coverage

Use the selected revision for each date. Rolling release filenames measure space
usage only. To run a read-only check on a local mirror from the delivery service,
preserve the original decrypted bytes at these relative paths.

* `app-payload-latest/dates-index.json` pins all dates and revision heads in one read.
* For each head, use the immutable tag and filename from the validated index.
  Save `<tag>/manifest.json` and `<tag>/<files.core.name>`. Keep the original
  compressed core. Do not recompress it, retag it or substitute a rolling file.

Run `python app_payload_history_census.py MIRROR --start 2026-09-19 --end 2026-12-16`.
An optional pair of arguments `--rolling-assets N --new-per-day M` models the
current rolling slot limit with a measured inventory and an explicit growth
scenario. Supply fresh counts from a complete release listing, including controls.
The result assumes no pruning. It does not predict churn or authorise retirement.

The output is newline-delimited JSON. Each dated record contains its manifest
and core hashes, bytes by asset, original counts, priced brand count, section
totals and product rows of [section, provider, category, product key, offer count].
Only the selected index, manifests and core bytes are verified by this command.
The other asset sizes are declared values. Keep registered, attempted and priced
populations separate. A missing source count remains absent. A product key is
scoped to its day and section. This inventory makes no claim about continuity
across a rename or identifier change.

Require exit status zero and the final index hash plus verified-day count.
Discard partial output on failure. An absent date is a gap, never a withdrawal
or a replay request. Preserve the automatic publication boundary. New history
belongs on immutable revision tags. Keep current client pointers, predecessor
receipts and rolling compatibility assets intact. Use the normal publication
transaction for any pointer changes and retain existing hard capacity checks.
