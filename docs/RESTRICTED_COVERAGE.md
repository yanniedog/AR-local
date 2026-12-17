# Hosted coverage commissioning

The coverage role is read-only. This change prepares a command for review. It does not create an account, grant access, authorise an installation or relax any [recovery or commissioning prerequisite](CI_PI_ACCESS.md). Keep the environment key absent until independent review, offsite recovery and the exact installation approvals have passed. Preserve the tested operator recovery path.

## Command boundary

The only request is `coverage DAYS LOGIN_SHA256 REPORT_SHA256`. Days is a canonical integer from 1 to 60. Both digests are lowercase SHA-256 of the exact Linux files in the reviewed commit. The client requires matching contents at each invocation. The digests detect drift. Authorisation comes from the approved root-controlled installation, separate account, client key, host pin and access policy.

The installation review must cover all of the following.

* The account is `ar-local-coverage` with a locked password and a private, unprivileged primary group of the same name. Verify that no other account uses its primary GID. It has no supplementary groups, sudo, writable home, shell initialisation files, Docker, journal, deployment, publication or backup access.
* The actual login shell is the LF checkout of `scripts/pi_coverage_login.py` at `/usr/local/libexec/ar-local-coverage-login`, root-owned mode 0755. Its isolated system Python invocation is part of the reviewed file. Install the matching `scripts/pi_coverage_report.py` as `/usr/local/libexec/ar-local-coverage-report.py`, root-owned mode 0644. Require trusted root-only custody of the complete path, interpreter, standard library and systemctl. Refuse symlinks, writable ancestors and additional hard links. Never run code from a writable checkout.
* Enforce the command through the account shell on both SSH paths. Keep Tailscale SSH denied to this role unless its enforced behaviour is separately proven. No command substitution, shell fallback, PTY, forwarding, tunnels, agent, user environment, user RC, subsystem or alternate authentication. Confirm the effective sshd policy and all key sources. A forced command that replaces the original request is rejected.
* Limit directory listing to `runs` and dated subdirectories of `state/export-contracts-v2` and `state/observation-selections-v1`. Grant traversal and read access only to the needed status, population, primary failure journal, pointer, selection receipt, ledger event, completion marker and export contract files. Include the selected revision’s status and population. Do not grant broad read access to raw captures, backups, credentials or unrelated directories. Use narrowly scoped read ACLs or a separately reviewed read-only projection. No data link traversal. Verify that access to a new day needs no interactive fix before enabling unattended use.
* Review the exact `pi-coverage` protected environment and attest both fingerprints. No deployments or recovery approvals inherit this identity.

## Acceptance and rollback

For finalized dates the reporter checks up to eight generations and sixteen selection receipts per day, verifies the selected contract against its ledger event and completion marker, then checks the status and population bytes against that contract. The active observation pointer must agree for its date. Verify the selected revision still wins after the pointer advances. Missing or ambiguous selection evidence for a known generation fails the report.

For dates without a recorded generation, only an absent daily status file allows fallback to the banks status, then the primary journal. An inaccessible, malformed or oversized status leaves the day unknown and fails the command. Journal rows are an incomplete sample and cannot establish a final total. A malformed or unsupported population finding yields `NOT_CHECKED`.

In a controlled window test a one-day report and compare its date, provider counts and aggregate totals to the actual selected observation. Verify the 60-day bound with the existing resource controls. A missing or inconsistent aggregate, a read error or a stale hash must fail visibly. A missing or mismatched population report is labelled NOT_CHECKED. The job reports available bytes and selected service and timer state. Raw journal lines and mutable checkout diagnostics remain on the human recovery route. A restricted read failure never retries under the daily identity.

Reject interactive and subsystem sessions, forwarding, stdin, whitespace variants, a 61-day request, stale pins and requests for any other role. Verify a denied request leaves the production state unchanged. Record the independent review and receipts for both allowed and denied cases. If acceptance fails, leave the role disabled. For rollback after activation, suspend the dedicated credential under the approved change plan and preserve the human route. Never fall back to a shared key or to a remotely supplied program.
