# Merge policy (AR-local)

PRs to `main` use a guarded direct squash merge of the reviewed head.

## Agent / automation command

If the PR is behind `main`, run `gh pr update-branch <n>` and fast-forward the
topic checkout to the updated PR head. Review and verify the new commit. From
that checkout, run the following commands in order. Proceed to merge once the
gate check exits **0**. With `--no-sync`, the wrapper reads the local commit at
startup and requires the PR head to match before submitting the squash.

```sh
npm run pr:gates:check -- --pr <n>
npm run pr:merge -- --pr <n> --no-sync
```

The wrapper disables any standing native auto-merge request, checks applicable
product CI, the review window and feedback on the current head, then pins the
direct squash to that commit. All merges must use this wrapper so the review
window and feedback checks apply. Follow [WORKFLOW.md](../WORKFLOW.md) for review
dispositions and the post-merge audit.

## `gh pr create`

Squash is **not** set at PR creation. Opening a PR does not choose merge method; use the merge command above when gates pass.

## Repository settings (squash-only)

Apply via API (admin token):

```sh
npm run repo-merge-settings:apply
```

Target:

| Setting | Value |
|---------|-------|
| `allow_squash_merge` | true |
| `allow_merge_commit` | false |
| `allow_rebase_merge` | false |
| `delete_branch_on_merge` | true |
| `allow_auto_merge` | true |

If the API returns 403, apply manually: **Settings → General → Pull Requests** (see script output).

## Branch protection

Strict branch protection on `main` requires `bot-feedback-gate` from GitHub
Actions. The gate enforces applicable product CI and substantive review
resolution. Reviewer presence is advisory. The administrative command for
applying branch protection is `npm run branch-protection:apply`.
