# Payload backfill admission

This is a source proposal for the existing backfill schedule. No account,
key, sudo rule, server program, publication grant or new schedule is installed.
The recovery owner retains control of publication and the human recovery route.
Follow [CI Pi access](CI_PI_ACCESS.md) for the complete offsite recovery,
restore and boot-configuration proofs, independent review, protected environment
and approvals. A successful test on a workstation cannot commission a login.

## Authority

The protected workflow sends one ASCII command, with exactly one space between
fields. The five fields are `payload-v1`, mode, policy, selection and bundle.
The modes are `inventory`, `report` and `publish`. The policies are `population`
and `all`. The selection is a strictly increasing list of comma-separated
observed calendar dates, or `auto` for a report or publication scan starting
on 29 October 2026. The server checks the Hobart date independently. A missing
observation never authorises a fabricated rate. Explicit manual publication
still requires the existing typed confirmation on the protected workflow.

Keep the private server installation under
`/usr/local/libexec/ar-local-payload`. All ancestors must be root-owned and
protected from group and other writes. Review and pin the LF bytes of these
three ordinary single-link root-owned files in this order.

| Installed name | Git source | Role |
| --- | --- | --- |
| `command` | `scripts/pi_payload_backfill_command.py` | Isolated Python login shell and admission checks |
| `worker.sh` | `deploy/pi/payload-backfill-worker.sh` | Fixed queue worker |
| `runner.py` | `scripts/pi_population_waiver_publish.py` | Sealed production report, publication and verification |

Use 0755 for the command, 0644 for the other files. The bundle is the SHA-256
of the three lowercase SHA-256 digests in order, each followed by one LF.
Verify the root-controlled installation against the approved Git blobs before
admitting any client. Treat installation and approval changes as exclusive
maintenance. Drain queued and active submissions before replacing code.

The fourth root-owned file `approval.json` is required. Reviewers must verify
the actual policy bytes, deployed production commit, queue, service account,
login shell, commands and client fingerprint together. The only allowed keys
are listed below. A missing, unreviewed or mismatched approval blocks use.

| Key | Reviewed value |
| --- | --- |
| `bundle` | Exact installed bundle digest |
| `production` | Approved 40-character deployed Git commit |
| `modes` | Array of permitted read operations. Start with inventory only |
| `publications` | Empty array until the recovery owner independently authorises each publication scope |

Each publication grant is the lowercase SHA-256 of the exact five-field
command, without a trailing newline. A grant covers one specified policy,
selection and bundle. It is reusable while installed. Automatic selection
authorises repeated scheduled scans, so treat it as a standing grant. A
manual confirmation or permission to read cannot grant publication. A
change of production source needs a new approval. Recheck the policy after
queue admission and before each child. Revocation stops subsequent phases.
An already running child stays under the transaction, runtime and cleanup
rules. Never start a second writer to interrupt it.

The admission check rejects masked index entries, ignored importable modules,
native extensions and ignored links. Normal runtime data can stay in place.
The worker uses isolated Python with bytecode writes disabled and redirects
cache lookup to an unusable path so existing interpreter caches cannot supply
the imported code. During cancellation, an empty unit state requires a
successful, exact all-state lookup confirming collection. A failed lookup
leaves ownership uncertain and the worker continues its bounded stop check.

## Commissioning evidence

1. Verify the independent recovery and owner approvals first. Require the
   protected `pi-payload-backfill` environment, main-only ref, approved
   reviewers, unique client key, pin and host key. Reject the deployment,
   watchdog and human keys on this account. Verify effective OpenSSH and
   Tailscale restrictions separately.
2. The dedicated `ar-local-payload-backfill` identity has a private group,
   no supplementary memberships or write access to code, policy, exports,
   queues or credentials. Its fixed login shell receives only `-c` and one
   command. Deny interactive access, subsystems, PTY, forwarding, environment
   injection and user startup scripts. An authorized-key restriction alone
   cannot establish the boundary on both transports.
3. Independently review the **only** permitted delegation to the existing
   non-root daily owner `pi`, the exact fixed command with the single literal
   argument `--submit`. No root, generic interpreter, shell, systemd, file,
   queue or argument wildcard grant. The server revalidates the bounded
   request from standard input and admits it through the shared queue. No
   client program is staged. If the owner, service group, fixed paths,
   queue implementation or command restrictions differ, stop commissioning.
4. Exercise bad digests, altered dates, different policies, wrong accounts,
   revoked grants and stale source. Test denial at the quiet boundary and
   after a queued wait. Verify the selected install and clean deployed commit
   immediately before each operation. Test cancellation, child termination
   and release of the sole queue claim with the responsible operator.
5. Run inventory against approved real dates. Verify the ledger identities
   independently, then repeat the report under a separate read approval.
   Compare the result to the publication controls and owner receipts before
   proposing any repair. For rollback withdraw the hosted credential and
   grants, retain control evidence, verify the queue and preserve the human
   route. Do not fall back to SSH shell access or a second scheduler.
