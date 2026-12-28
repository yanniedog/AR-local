# AR-local pull-request workflow

Use a fresh topic worktree from the repository default branch and preserve
unrelated changes. Open a draft PR against that exact default branch.

PR automation requires Node.js and Python 3.11 or newer. Wait-state writes use
native file locks and hardlinks on the state filesystem. Kernel ownership is
released on a writer crash; unknown legacy lock files require verified manual
migration.

Run checks appropriate to changed paths. For PR automation changes, run:

```sh
npm run pr:automation:verify -- --pr <actual-PR-number>
git diff --check
```

Read substantive review threads and relevant comments, post one feedback plan,
implement valid fixes, and reply with `Implemented`, `Deferred`, or `Declined`
before resolving each thread. Review vendors are advisory; substantive findings
still need disposition. Applicable product CI and `bot-feedback-gate` must pass.

Explicit reviewer opt-in (`AR_BOT_WAIT_REQUIRED`, or `--require-bots` for
`wait-for-bots`) is a local one-shot policy: `pr:gates:check` and `wait-for-bots`
evaluate current bot activity and the quiet window on every invocation,
including bot/chore PRs.
A green historical presence check never replaces that evaluation. The manual
`pr-bot-presence-gate.yml` workflow is a read-only default-branch diagnostic;
its repository variable controls that diagnostic only. It executes trusted
default-branch code and its result is not PR-head merge evidence.

The single required `bot-feedback-gate` combines substantive review-thread
resolution with applicable deterministic product CI. It stays pending when an
expected workflow is missing or running, and fails for failed, cancelled or
skipped expected jobs. Changed files (including rename sources) are paginated;
workflow identity, current run attempt, expected jobs and the exact PR head/base
are verified. Bot authors and chore titles never waive product CI.

The trusted reporter runs on PR lifecycle, review/comment and CI lifecycle
events. Automatic evaluations execute only default-branch code with the
GitHub Actions token; they never execute PR code or consume its artifacts.
Reports are serialized per PR. Closing a PR stops automatic gate publication.
Main-branch tests and the merged-PR report can legitimately run after merge.

If a thread was resolved without a new event, refresh the gate once:

```sh
gh workflow run pr-bot-feedback-check.yml -f pr_number=<number>
```

To recover a pending evaluation left on a previous head after a lost event,
add `-f retired_head=<previous-40-character-sha>`. This cancels only this PR's
owned pending reports from that old head and refuses to retire the current
open head. It does not cancel product CI or manufacture a passing check.

An explicit manual dispatch can use a reviewed workflow ref for bootstrapping
a reporter change before it is merged. Only manual dispatch checks out that
workflow's exact commit; automatic events always use the default branch.
The reporter never manufactures a pass: the same current-head CI and thread
requirements apply to bootstrap runs.

If a merge races an in-progress gate and leaves the newest head check cancelled,
an explicitly requested merged revalidation can recompute that gate. Only the
default-branch workflow definition may run it: the reporter refuses merged mode
for any other workflow ref, because deployment validation trusts its result.
Pin both the original PR head and its merge commit; do not substitute a
main-branch CI run or select an older successful gate:

```sh
gh workflow run pr-bot-feedback-check.yml --ref main \
  -f pr_number=<number> -f merged_revalidation=true \
  -f expected_head=<40-character-pr-head> -f expected_merge=<40-character-merge>
```

Before an authorized dispatch, verify that the workflow ref resolves to the
reviewed reporter commit. Afterward, bind the Actions run's `head_sha`, attempt
and new check ID to that commit and the requested head/merge. Manual checkout
uses the event's immutable `github.sha`; this does not execute the target PR's
code or artifacts. A moving ref can select different code before dispatch, so a
mismatch requires stopping and a new review, not accepting its result.

This mode requires a merged closed PR in the repository default-branch ancestry.
It re-reads the merged identity, complete feedback and exact-head applicable CI
with latest-attempt verification. Before success, a final complete feedback read
must match the initial snapshot; unresolved threads with absent authors or no
comments block. Applicable CI is re-read after the initial evidence and must be
unchanged, and the complete feedback snapshot (with a final per-thread resolution
recheck) is the last read before publication. Recovery is refused while another
PR (open or closed) shares the merged head, because check runs attach to commits; sharing is rechecked immediately before publication, and applicable CI is re-read after the final feedback snapshot. Explicit
discovery has its own run/attempt namespace. Ordinary and merged evaluations share
one per-PR group with `queue: max`, so a delayed ordinary evaluation cannot publish
after, and supersede, a merged recovery. Closed-PR admission and separate check
ownership keep their writes disjoint. GitHub's queue limit still applies; a
cancelled or unreported dispatch is never acceptance evidence. A stale pre-merge
writer outside this workflow can still create a newer cancelled check.
After dispatch, fetch fresh exact-head check IDs and apply unchanged D027 latest
selection; never accept the recovered success if a newer blocking check exists.
It creates a new pending evaluation with a
separate merged owner identity; ordinary closed/prior-head cleanup cannot retire
it. Existing terminal checks remain unchanged. Missing/running CI stays pending;
failed CI, incomplete evidence and identity races cannot produce success.
Ordinary closed-PR events and manual refreshes still create no new check.

The reporter's scope remains applicable CI and substantive feedback. It gains
no permissions or credentials. D027's unchanged `producer_checks` separately
requires fresh raw effective branch protection/rules, all required checks and
statuses, complete resolved threads, and the newest check on the original head.
Export fresh raw evidence for that existing validator; a new reporter success
alone neither satisfies these remaining gates nor authorizes Pi deployment.
Do not combine merged revalidation with `retired_head`, manually mark a check
successful, remove cancelled history, or relax D027's latest-check selection.

The tracked explicit closeout command is:

```sh
npm run pr:merge -- --pr <number>
```

Run it from the reviewed topic checkout. It checks the PR against the repository
default branch, promotes a draft only through this explicit CLI, and uses the
existing branch sync followed by a guarded direct squash. GitHub branch protection remains
in force. `--dry-run` never promotes a draft. Do not substitute scripts from the
dirty developer checkout, use direct `gh pr merge`, or bypass protection.

Guarded closeout disables any standing native auto-merge request. It independently
rechecks applicable CI and gives reviewers ten minutes from the first trusted
gate for this PR/head or a later ready, reopen, force-push or retarget event.
Comments and repeated check runs leave the timer anchored. The latest passing
feedback gate must have begun after the most recent lifecycle or review
activity, and a fresh read must confirm that substantive threads are resolved.
The final GitHub request pins the reviewed head SHA and performs a direct
squash. A branch update parks closeout until a later invocation can verify the
new head. Missing CI, API errors and stale evidence park closeout. Keep product
path rules and expected job
identities synchronized in `scripts/lib/pr-product-ci-policy.mjs`; the genuine closeout contract checks the actual workflow paths and expected jobs for drift. GitHub's own path-filter limits may leave a large PR without
an expected run; that PR stays blocked until the CI scope is corrected.

Fix actionable state immediately. When only GitHub checks or merge processing
remain, park ownership and check once in a later turn; do not use watch loops.
After merge, run `npm run pr:bot-feedback-audit` and handle actual late findings
through a follow-up PR.

Pi operations and deployment require the separate controlled runbook and latest
complete recovery handoff. A repository merge does not authorize runtime
activation or satisfy natural-backup or physical-recovery acceptance.

For product/Pi changes, complete the authorized deployment of the exact approved
commit, then perform both mandatory post-merge acceptance steps:

1. Inspect the live Pi dashboard at `http://ar-local-pi5/`, including the changed
   behavior and relevant browser errors.
2. Run `npm run verify:local -- --base-url=http://ar-local-pi5/` (equivalently,
   `npm run verify:pi`) against that same Pi deployment.

Record the deployed commit, URL, timestamp and actual results. Passing CI or the
merged-PR audit does not replace either check. A failed check requires a fix and
reverification; a blocked deployment or recovery gate leaves runtime acceptance
pending and ownership retained. Do not substitute localhost or the public
Australian Rates site for Pi acceptance. Repository-only documentation/workflow
changes do not deploy product behavior or authorize Pi mutation.

The GitHub Pi deployment watchdog must fail when SSH/Tailscale configuration is
missing or verification fails. A skipped verification is not Pi acceptance.
Its schedule remains observation-only; changing gate policy never activates a
Pi deployment, timer, repair or backup.

The CI closeout contract runs against the real GitHub event and exact head. For a local check, use the actual open PR number and its exact checked-out head; the command observes real read-only checks and feedback, not merge authorization. Before opening a PR, ordinary source syntax checks remain available; do not fabricate workflow events or run the retired synthetic closeout verifier chain.
