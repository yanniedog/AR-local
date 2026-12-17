# Pi backup foundation operator notes

This component implements Phase A of [ARL-OPS-001](PI_INGEST_PAYLOAD_RECOVERY_RUNBOOK.md). Read that controlled runbook completely before using any command here. The runbook and its stop conditions remain authoritative.

## Safety boundary

The backup destination must be a physically separate filesystem mounted exactly at `/mnt/ar-local-backup`. The code rejects an unmounted directory, a bind-back to production storage, a separate partition or logical volume backed by the same physical disk, an unexpected device or filesystem, a symlinked destination, incorrect ownership or mode, low free space, and failed write/read/rename verification. There is no `--allow-unmounted` or force bypass.

Do not infer the correct device from `/dev/sdX` names. Establish and record its stable UUID and prove that it is the intended backup device before writing a filesystem, mount configuration, or data. The current unassigned Pi disks are not authorized backup targets.

## Configuration and installation

1. Copy `deploy/pi/backup.env.example` to `/etc/ar-local/backup.env` only after the mount identity has been established.
2. Replace the source with the verified stable device identity. Keep the controlled plan commit and SHA-256 unchanged unless a new runbook version is formally issued.
3. Create `/mnt/ar-local-backup/ar-local` as the ingest service user and group with mode `0700`.
4. Make the configuration readable by the service user; recommended mode is `0640`, owned by `root:<service-group>`.
5. Run the read/write preflight before installing timers:

   ```sh
   python3 pi_backup_foundation.py preflight --config /etc/ar-local/backup.env
   ```

6. Install the disabled-until-configured services only after preflight passes:

   ```sh
   sh deploy/pi/install-backup-foundation.sh /srv/ar-local/AR-local /srv/ar-local/australianrates /srv/ar-local/data <approved-40-character-origin-main-sha>
   ```

The installer first requires a clean checkout whose `HEAD` and `origin/main` both equal the supplied immutable candidate SHA. It then verifies that configured UID/GID values match the actual ingest service account, performs the same preflight, creates `/srv/ar-local/restore-drills` as that account with mode `0700`, and installs a root-owned trusted gate plus a SHA-256 manifest before enabling the 04:00 daily backup and 08:00 daily restore-drill timers. Each latest snapshot therefore receives restore evidence before normal daylight deployment. Candidate commits invoke that installed gate and cannot substitute their own gate implementation. Persistent catch-up is blocked from 00:30 through 03:30 and whenever an ingest service is active. If the ingest ran and failed terminally, its append-only failure record and hashed error evidence permit preservation without a completion marker; a merely missed ingest still blocks maintenance. The installer must not be called on the production Pi until the physical target has been approved.

### Gate-bytes-only (production pin stays put)

When production `/srv/ar-local/AR-local` is intentionally detached behind `origin/main`, do **not** move that HEAD merely to satisfy the installer SHA gate. Prepare a disposable aligned source tree at the approved 40-character `origin/main` SHA, then install gate lib/bins/manifest only:

```sh
# SRC must be a disposable clean tree with HEAD == origin/main == <approved-40-char-sha>
# Invoke the installer from that tree (not from production's older copy of the script).
sh "$SRC/deploy/pi/install-backup-foundation.sh" --gate-bytes-only \
  --prod-repo /srv/ar-local/AR-local \
  --expect-prod-head <current-protected-production-sha> \
  "$SRC" /srv/ar-local/australianrates /srv/ar-local/data \
  <approved-40-character-origin-main-sha>
```

`--gate-bytes-only` skips `backup.env`, mount preflight, systemd unit install, timer enable, and `/srv/ar-local/restore-drills`. It still fail-closes if the source tree is dirty or not exactly the approved SHA. `--expect-prod-head` requires `--prod-repo` and is checked before any timer enable; a post-install HEAD re-check detects drift after install steps (it cannot unwind timers already started in full-install mode). Full foundation (mount + `backup.env` + timers + snapshot/restore/boot proof) remains a later daylight slice after authorized media exists.

## Evidence and acceptance

Snapshots are staged under a create-once `.partial-*` directory, hashed, flushed to storage, then atomically renamed with the parent directory flushed before success. Mount/device identity and the retention ceiling are checked again under the shared lock immediately before publication. The manifest is written last and copied to immutable manifest evidence. Backup and restore receipts are append-only; mutable `latest-*.json` files are pointers, not evidence. Snapshot payloads are never deleted automatically: `AR_BACKUP_RETENTION_COUNT` is a hard ceiling, and reaching it blocks further snapshots until an append-only decision separately authorizes archival or removal. The initial capacity check rejects obviously undersized media before copying. The decisive check uses the complete staged snapshot—including CDR data, macro database, Git bundles, and system configuration—plus a per-generation manifest/receipt allowance and global headroom, and reserves that amount for every remaining retention slot. This remains a lower bound because `runs/` continues to grow.

The data-root scope is explicit and fail-closed. `runs/` and `state/` are mandatory; `runs-archive/`, `predeploy/`, `logs/`, and legacy `.daily-raw-stage/` (retained raw capture evidence) are copied when present. Retained capture stages are frozen copies, so later reuse cannot change snapshot bytes. `.daily-export-stage/` is metadata-only and must be empty. `netdata/` is metadata-only because it contains live telemetry databases plus credential-bearing state owned by a separate service; its contents are never traversed or copied, while its secret-bearing locations are inventoried with no-follow metadata calls that never read bytes. A protected location is recorded as `INACCESSIBLE` or `UNAVAILABLE`, never falsely reported as absent. Any unknown top-level data-root path blocks the snapshot until it is classified. This preserves the CDR databases, raw attempts, export contracts, completion markers, pointers, ledger, publication state, deployment metadata, and history while preventing telemetry credentials or unstable live databases from entering recovery artifacts.

The snapshot also includes Git bundles for both code repositories, the active non-secret backup policy with ownership/mode/hash metadata, installed AR-local systemd units and drop-ins, timer enablement links as metadata, relevant nginx and storage configuration, and metadata for the actual secret locations (including `notify.env`) without reading or copying secret contents. The mutable macro SQLite database is copied through SQLite's online backup API and checked semantically.

Restored data-root SQLite databases undergo quick, full-integrity and foreign-key checks. Daily partitions also require the existing exact legacy v6/v7/v8 schema, population and export/manifest reconciliation, or the current canonical observation/accounting/projection and promoted-attempt checks. Coherent partial business coverage remains partial; it is not upgraded to complete by restore verification.

Retained legacy WAL and rollback journals are interpreted only in a verified private copy. Malformed journal headers and super-journal references are rejected before writable recovery; a documented zero-header non-hot rollback remnant remains preserved. Reports identify this policy as `sqlite_native_committed_view` and retain the source database/journal hashes. SQLite selects committed state and may ignore recycled, uncommitted or invalid trailing frames. This is not an independent checksum audit or proof that every physical journal frame was replayed; all retained raw bytes remain unchanged. Current canonical v11 observations still require a sidecar-free immutable database.

A restore drill creates a missing canonical scratch root when permitted, rejects symlinked roots and any snapshot symlink, requires source-sized free-space headroom, copies the snapshot to a unique scratch directory, and checks every recorded hash, every SQLite database, required daily and macro schemas, export contracts, ledger reachability, and complete observation pointer/marker binding. The unique scratch copy is removed before a passing receipt is written; cleanup failure makes the drill fail. Exceptional copy, validation, and SQLite errors create append-only `FAIL` receipts without replacing the last passing restore pointer. Backup, ingest, deploy, and rollback clients use the same inode-owned lock and stale-recovery mutex; none may blindly delete another client's live lock. A deployment is blocked unless all of the following are independently current and bound to the exact identities:

- a backup receipt for the current production SHA;
- a passing restore receipt for that same snapshot and manifest hash;
- a physical boot proof for the proposed candidate SHA;
- the controlled plan identity and checksum;
- the exact expected mount, filesystem, ownership, mode, capacity, and write/read probe.

Every preflight and deployment gate recomputes the raw and controlled runbook hashes and resolves the document-containing commit from Git. The configured plan identity is therefore checked against the actual controlled document rather than accepted merely because it has the right shape. The deployment gate also re-hashes every snapshot artifact, not only the snapshot manifest.

The software validates every boot-proof record against the checked-in schema but cannot manufacture one. The clone must actually be booted and its network, dashboard, timers, configured device identity, mountpoint, filesystem, code SHA, and evidence hashes recorded. The referenced evidence files must remain present and hash-identical when the deployment gate runs; acceptance then copies every referenced artifact into create-once deployment evidence so later log rotation cannot erase the proof. Until the external mount, restore drill, and physical boot test pass, Phase A remains `BLOCKED` and production deployment remains prohibited.

After an authorized deployment passes exact-SHA synchronization, service checks, and the dashboard smoke test, `pi_deploy_verify.py` invokes the trusted `record-deployment` command. It carries forward the exact immutable backup/restore identities validated by the gate rather than rereading mutable latest pointers, archives the accepted boot proof and all of its artifacts, and writes a create-once acceptance record. A locked monotonic chain orders records even when they are created in the same second; if publishing the mutable head fails after a record is durable, the next attempt validates the complete record chain and repairs only a missing or lagging valid head. The record is bound to the protected and candidate SHAs, plan identities, exact parent and remote commands, evidence hashes, verification results, operator, timestamps, deviations, and the prior deployment-record digest. If the acceptance record cannot be durably created, the deploy command restores the exact protected SHA, re-applies its services, and verifies the dashboard; it never leaves an unaccepted candidate running silently.


## Drive-evidence mode (no local backup disk)

Owner decision 2026-11-10. With `AR_PI_BACKUP_GATE_MODE=drive-evidence`, `pi_deploy_verify.py --deploy` replaces the local-disk gate with `pi_drive_evidence_gate.py` (same trusted install, same `ar-local-backup-gate` wrapper; no `backup.env`). Deployment is admitted only when:

- the day-archive ledger records an archive for the current or previous Hobart day, and
- a backup of the AR-local and site checkouts and `data/state`, taken in the same run for the exact protected and candidate commits, was uploaded to `pre-deploy-backups/` beside the day archives, hash-checked with `rclone check` and its manifest read back.

Receipts and append-only deployment or rollback records live under `<day-archive spool>/pre-deploy/`. This mode records `restore_drill` and `boot_proof` as `NOT_TESTED`: it is not a restore drill, boot proof or full-history backup. Run history relies on the day archives; code rollback relies on `rollback-checkout`. The default mode stays `local-disk`.

Gate installation belongs to the independently approved host operator. Use
the [gate-bytes-only procedure](#gate-bytes-only-production-pin-stays-put)
above from a disposable clean clone under the [shared queue](SHARED_PI_QUEUE.md)
with the approved source and current production pins. Preserve the backup,
maintenance window and rollback evidence. The hosted quality account cannot
install gates or start backup timers.
