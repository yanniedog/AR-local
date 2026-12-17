# Day archive inventory from a restricted login

This is a source proposal. No account, access rule, timer or key is installed.
Keep the hosted environment empty until the [recovery and independent review
requirements](CI_PI_ACCESS.md) are met. The current human recovery owner
retains all repair and emergency authority.

The manual workflow reads the dedicated daily raw ledger through one Linux
login shell. The former hosted upload, global stop, folder merge and trash
operations are deliberately unavailable. The three inputs are now `status`,
`plan-dates` and `plan-backfill`. The latter two produce proposals only.
A stale dispatcher asking for any previous write mode fails. See the
[archive worker](DAILY_CDR_DAY_ARCHIVES.md) for the human recovery procedure.

## Review before enabling

1. Require the approved offsite raw and filesystem proofs, restore and boot
   configuration evidence, independent hash-bound review and a tested human
   rollback route. Review the final commit, the LF Git blob of
   `scripts/pi_archive_maintenance.py` and the installed bytes together.
2. The only accepted login is a dedicated unprivileged `ar-local-day-archive`
   with its own private group. The root-owned shell is
   `/usr/local/libexec/ar-local-day-archive-login`, mode 0755, invoked with
   isolated system Python. No supplementary groups, sudo, forwarding,
   environment injection, terminal, user startup files, SFTP or alternative
   shell. Use root-controlled access policy on **both** SSH paths. Test real
   denials including subsystem requests and alternate user logins before
   admitting a hosted key. An authorized-key restriction alone is insufficient.
3. Verify the producer is `pi` and the spool is the fixed production path.
   Allow directory traversal and read access only to the existing regular
   ledger `/var/lib/ar-local-day-archives/meta/raw-progress.jsonl`. Neither
   the ledger nor its parents may be group or other writable. No credential,
   request, journal or backup directory grants. Refuse commissioning if these
   constraints cannot be met. During authorised migration verify the new
   installer sets only the metadata child to 0751 with the service UID as
   owner. The reader refuses a metadata directory that other users can list.
   Leave file permissions and the other spool children intact.
   Recheck the ledger after rotation. A dry-run record never proves upload.
4. Protect `pi-day-archive` with reviewer approval, main-only access, a unique
   credential, client fingerprint, verified host pin and the approved
   Tailscale policy. Exercise the command and all rejected paths in isolation.
   To withdraw hosted access, disable this environment and its dedicated
   login under the reviewed rollback procedure. Preserve operator access,
   the scheduled service and all stored copies.

## Interpreting the output

The first output line is ASCII JSON. The second gives its SHA-256 excluding
the newline. Recompute it, check the installed login digest, ledger digest,
Hobart timestamp, through-date, disagreements and exact selection. No raw
error, provider, command, path or journal content is forwarded. The bounded
read refuses a changed or incomplete file. The hash binds a snapshot and is
neither a signature nor permission to act. A ledger PASS concerns one
completed date. Verify the corresponding Drive bytes, generation, full
restore and all required observation evidence separately.

Use `status` first. Report disputed dates, missing gap receipts and upstream
failures to the owner. A repeated receipt for the same bytes is harmless.
Conflicting object bytes, a failure after a pass or an outstanding failed
generation alongside a different successful capture require human investigation.
An explicit foreign series invalidates the snapshot, including on failed rows.
Explicit plans reject every date outside the set of missing or failed days.
Backfill selects the oldest eligible dates and binds the requested limit
to the snapshot even when fewer dates qualify.
A GAP marker never counts as a recovered day. No publication boundary changes.

The command is a bounded read. It cannot acquire a maintenance transaction,
write a spool marker, run a worker or start another schedule. In particular,
the installed archive timer's own time policy cannot authorise manual work.
For an approved repair the owner must recheck the current inventory, original
sources and pending jobs, obtain a fresh [queue admission](SHARED_PI_QUEUE.md)
with the required resources and production locks, verify all Drive holds,
then use the exact approved dates. Recompute runtime, wait and cleanup
reserves at submission. The displayed limits expire with the snapshot.
Preserve the natural 01:00 ingest and 00:30 to 03:30 Hobart quiet period.
A proposal alone cannot demonstrate a successful upload or restore.
