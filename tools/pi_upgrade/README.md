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
existing protected real-source canary only when its exact scope and genuine
queue/child closure proof are unchanged. A fresh canary runs through the same
installed exclusive ordinary AR-local queue with the supported bounded protected
child service and verified child/queue closure; it does not run outside
admission. Then the command
checks the exact current controlled runbook and latest recovery handoff, the
owner-authorized local-only scope, actual merged-source/native/app evidence,
and prepares complete paired standalone rollback bundles once, inside an
admitted ordinary AR-local queue task with verified native closure. That task
performs the full retained canary/source inventory verification and all four
bundle imports. The outer command then submits
one ordinary exclusive `ar-local` shared queue task (not `host`; the existing
production lease remains separate) and runs the activation in that task's
actual cgroup. It preserves the actual ignored macro
state and protected data, pairs in-place code changes before dashboard restart,
checks real runtime smoke and restores coordination timers. A normal failure inverses within the same manually retained production lease.
If the owned queue task fails abruptly after publishing an intent, the
same operator command submits one recovery-only task after the original unit
and cgroup have closed. The exact durable manual lease protects collection
across that transition. If the operator process itself is lost, a later
invocation resumes the retained inverse before checking moving remote main;
it never retries a switch. If the original worker wrote PASS and released its
lease but the native-success receipt was never durably recorded, it verifies
the still-exact protected observation and paired target, then writes a distinct
immutable inverse result under a fresh admitted lease. It never infers original
native success or rewrites the worker's terminal. Advanced/ambiguous data HOLD. An interrupted pre-mutation intent is terminalized
without claiming an update. The natural daily timer must be active before
forward mutation and is never stopped; only the two existing coordination
timers are stopped and restored.

The hash-named private plan binds the exact `controlled` document/ledger identity,
`operator: pi`, the supplied `owner_scope_authorization` receipt, and the current
actual qualification evidence. The output includes these identities, actual
commands, timestamps, failure phase, and evidence hashes.

Local-only verifies actual code rollback and preservation, not a public
release, physical handset matrix or independent Drive/data restoration.
Missing genuine evidence is blocked rather than replaced with mocked tests.
An actual normal or interrupted rollback result is distinct from a successful
target update.
