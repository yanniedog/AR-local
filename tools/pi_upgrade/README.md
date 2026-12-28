# Single-command Pi upgrade

## Genuine ARM64 rehearsal

- Scope: disposable ARM64 QEMU/KVM guest only; no live activation authority.
- Authority: root-owned `/etc/ar-local-upgrade-rehearsal/approved-plan.json`; exact commits, controlled runbook identity, predecessor-built manifest/core provenance, deadline and fixed native service.
- Queue: exclusive AR-local + host resources. No legacy mocked suite.
- Inputs: actual retained read-only observation, exact predecessor/target and site Git objects, root-approved service and audited fixed export root.
- Candidate imports: isolated native bubblewrap worker; read-only input mounts, no host network, privileges, credentials or arbitrary commands.
- Output: private immutable intent, verified standalone bundles, named evidence receipts, actual forward and inverse service checks, terminal result. No app-native parity or off-device recovery claim.
- Profile: retained-source only for service activation; published-core-only sandbox evidence is not native service qualification.

```sh
pi-shared-task --project ar-local --resource ar-local --resource host --mode exclusive --cpu-slots 2 --wait-timeout 10 --max-runtime 1200 -- \
 /usr/bin/python3 -B tools/pi_upgrade/pi_upgrade.py --plan /etc/ar-local-upgrade-rehearsal/approved-plan.json
```

- Interrupted transaction: retain operation and lock; separately root-authorize the original plan, exchange journal, retained-result, published-qualification and optional restored-marker digests plus a fresh deadline and unique recovery attempt ID in `/etc/ar-local-upgrade-rehearsal/recovery-approval.json`. Run the same command with `--recover`; verify actual predecessor, service and terminal receipt. No blind retry.
- Results: PASS (actual forward/inverse), ROLLED_BACK (restored after interruption), BLOCKED (no qualification). No automatic deployment.

## Owner-local Pi upgrade

Use the existing D-027 entrypoint as the ordinary Pi owner, with one exact
hash-named plan. No immutable CI/root foundation, SSH changes or physical-boot
approval is required for the local-only code deployment.

```sh
/usr/bin/python3 -B /path/to/exact-candidate/pi_cdr_quality_activate.py upgrade-local --plan /path/to/private/local-upgrade-PLAN_SHA256.json
```

The command verifies exact producer and site main/predecessors, reuses the
existing protected real-source canary when its observation is unchanged,
checks actual merged-source/native/app evidence, prepares complete paired
standalone rollback bundles once, then runs one ordinary local transaction
under the original production lease. It preserves the actual ignored macro
state and protected data, pairs in-place code changes before dashboard restart,
checks real runtime smoke and restores coordination timers. A normal failure inverses within the same manually retained production lease;
the transient unit's ordinary stop hook adopts that exact durable lease after abrupt interruption, without a natural-ingest gap. A later
invocation resumes a retained recovery intent instead of retrying a switch.

Local-only verifies actual code rollback and preservation, not a public
release, physical handset matrix or independent Drive/data restoration.
Missing genuine evidence is blocked rather than replaced with mocked tests.
An actual normal or interrupted rollback result is distinct from a successful
target update.
