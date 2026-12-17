# Restricted D-027 quality admission

This change supplies source for the existing manual quality workflow. Leave
`pi-quality` uncommissioned until the recovery, review and native proofs in
[CI_PI_ACCESS.md](CI_PI_ACCESS.md) have passed. This document grants no
authority to install files, add accounts, provision keys or change policy.

## Scope

The hosted role gets a bounded preflight, discovery of recognised quality
directories, inspection of one terminal receipt, sealing a closed source
audit cache and guarded private replay for an approved current main commit.
Preparation of interpreters, changes to backup gate files and operator
deployment stay with the operator. Use the approved host maintenance
process for packages and gate installation. Use the separately protected
`pi-deploy-canary` process for deployment. No changes are made to the
human recovery route. The old hosted modes `prepare-python`, `install-gate`
and `operator-deploy` have no quality credential authority.

The preflight shows service states, next ingest, capacity and the presence
of the approved interpreter and queue. It cannot attest that an offsite copy
restores. Use independently retrieved archive and boot receipts for that.
Discovery no longer walks home directories. Inspect returns a terminal
result and digest for a matching operation, candidate and commit. Keep full
logs and disposition contents private on the Pi.

## Server contract for independent review

* The root-controlled directory `/usr/local/libexec/ar-local-quality` holds
  the exact LF Git blobs of `scripts/pi_quality_command.py` as executable
  `command` and `deploy/pi/quality-canary-worker.sh` as `worker.sh`, plus a
  separate root-approved `approval.json`. The isolated Python login rejects
  writable ancestry, links, ownership changes and mismatched digests.
* The account `ar-local-quality` has its own primary group, no supplementary
  groups, no writable home, no data permissions and only that login shell.
  The sole delegation is the installed absolute command with exactly
  `--submit` as unprivileged `pi`, with no environment selection or shell.
  No direct permission to run a queue command, Git, a worker, systemctl or
  systemd-run is granted to the login. The receiving command repeats
  admission. The worker runs as the existing operator account using its
  existing canary helpers. This remains a consequential delegation.
* Reserve `/var/lib/ar-local-quality-ci` to the worker account at mode 0700.
  Keep claim records and associated private receipts. Refuse prior operation
  IDs, including incomplete attempts. A retry needs a newly approved ID.
* Verify the prepared Python environment, libraries, queue wrapper, worker
  paths, candidate checkout and production identities independently. Keep
  the restricted account unable to modify any of these. Retain the exact
  versions and hashes in the commissioning approval. The runtime identifier
  selects a single prepared interpreter under
  `/srv/ar-local/quality-python-<12 hex>-<YYYYMMDD>/bin/python3`. Neither
  package installation nor a caller-selected executable is accepted.

The bundle digest is the SHA-256 of the two lowercase hex SHA-256 digests
of the command and worker, in that order, each followed by LF. Calculate
from the reviewed Git blobs and independently from the installed files.
The approval is a JSON object with exactly these fields.

| Field | Required value |
| --- | --- |
| `bundle` | Reviewed bundle digest |
| `target` | Approved 40-character main commit |
| `runtime` | Approved prepared interpreter identifier |
| `read` | List drawn from preflight, discover and inspect |
| `grants` | Exact mutation request hashes, empty for read-only use |
| `expires` | Integer Unix seconds, within the next 24 hours and within approved evidence validity |

The wire format uses one ASCII space between fields and no trailing newline.

```text
quality-v1 MODE TARGET BUNDLE RUNTIME OPERATION PROFILE MINUTES CACHE CACHE_SHA256
```

Inspection and sealing use the existing `gh-<number>-<attempt>` operation ID.
A canary requires an independently reserved new ID of the same form in the
workflow's operation_id input. Preflight and discovery use a dash. Only a
canary can specify a profile, duration and optional sealed cache operation
and hash. Other unused fields are single dashes. Hash the complete
reviewed canary or seal-cache wire string without a newline for each grant.
No wildcard, prefix grant or free-form path is supported. A cache grant
must name a closed protected run on the same exact candidate commit.
Retain the operator's protected-run closure proof before granting sealing.

The hosted runner generates an ephemeral 256-bit owner token for a single
canary and sends it on stdin. The server retains a hash and the exact
request digest. Only the matching stop with that token can cancel the job.
Keep the same installation and grant in place through cleanup, even after
expiry. On missing proof or a mismatched receipt, retain ownership and have
the existing operator reconcile the queue, process and child unit.
The server relays SSH hangups to the detached queue submitter, waits for
cleanup and checks the exact queued request even when the submitter PID
is missing. Hosted replay binds its systemd child to the admitting queue
service in its own cgroup path. The worker reaps its launcher before
confirming the child is stopped. Validate both units before releasing a
failed operation for a retry. A fresh checkout uses private staging and
no-replace promotion. Existing dirty candidates need operator review.
Cache sealing reopens and validates private staging before
an atomic no-replace promotion. Retain interrupted staging for review.
A failed attempt cannot occupy the final name.

## Admission and acceptance

The server reserves the full queue wait, workload and two extra minutes
before the earlier of approval expiry and 00:30 Hobart. Recheck after
admission. Sealing uses one CPU slot and a 1,800 second runtime. Canary
uses two and 6,000 or 9,600 seconds for 90 or 150 minutes. Missing queue,
stale main, dirty source, changed dispositions or incomplete natural daily
validation must fail closed. The canary helper retains its resource limits,
private replay, ingest checks and deadlines.

Qualify on a recovery host first. Check both SSH transports, pinned server
and client fingerprints, main-only environment, denial of alternate
commands, extra arguments, PTY, forwarding, other roles and stale grants.
Test rejection at the window, approval rotation while queued, duplicate IDs,
unrelated units and PID reuse. Interrupt a queued job and a live canary.
Verify the child stops before admission is surrendered, retain the receipts
and demonstrate rollback by disabling this credential while preserving the
tested human route. Verify a successful read, closed-cache seal and exact
canary before proposing operational acceptance. No new scheduler is needed.
