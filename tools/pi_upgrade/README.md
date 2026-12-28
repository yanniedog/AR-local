# Single-command Pi upgrade rehearsal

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
