/**
 * Canonical PR merge flags for AR-local ship bar (WORKFLOW.md step 7).
 * Squash + auto-merge + delete branch is the default for all automation.
 */
import { spawnSync } from 'node:child_process';
import { githubApi, readApiPages } from './pr-product-ci.mjs';
import { readMergeCi } from './pr-ci-readiness.mjs';

/** gh pr merge flags used by agents, pr-watch, and CI workflows. */
export const PR_MERGE_FLAGS = ['--auto', '--squash', '--delete-branch'];

const GH_TIMEOUT_MS = 120_000;

/** Anchor the review opportunity to GitHub's observation of this head and lifecycle. */
export function readReviewWindow(prNumber, ci, { api = githubApi, now = Date.now() } = {}) {
  const root = `repos/${ci.repository}`;
  const events = readApiPages(api, `${root}/issues/${prNumber}/timeline`);
  const pr = api(`${root}/pulls/${prNumber}`);
  if (pr.state !== 'open' || pr.draft !== false || pr.head?.sha !== ci.headSha || pr.base?.sha !== ci.baseSha) {
    throw new Error('PR readiness or head/base changed during review window verification');
  }
  const firstCheck = ci.checks.find(check => check.name === 'bot-feedback-gate' && check.appId === 15368);
  const dates = [pr.created_at, firstCheck?.firstObservedAt,
    ...events.filter(event => ['ready_for_review', 'reopened', 'head_ref_force_pushed', 'base_ref_changed'].includes(event.event))
      .map(event => event.created_at)];
  const anchor = Math.max(...dates.map(date => Date.parse(date)));
  if (!Number.isFinite(anchor)) throw new Error('Missing GitHub review-window timestamp');
  return now - anchor >= 10 * 60_000;
}

/**
 * @param {number} prNumber
 * @param {{ dryRun?: boolean, extraArgs?: string[] }} [opts]
 * @returns {{ ok: boolean, stdout: string, stderr: string, exitCode: number }}
 */
export function mergePullRequest(prNumber, opts = {}) {
  const { dryRun = false, extraArgs = [], readCi = readMergeCi, reviewWindow = readReviewWindow, run = spawnSync } = opts;
  if (extraArgs.some((arg) => /^--(?:admin|match-head-commit|merge|rebase)(?:=|$)/.test(arg))) {
    return { ok: false, stdout: '', stderr: 'Merge safety flags cannot be overridden', exitCode: 1 };
  }
  const ci = readCi(prNumber);
  if (!ci.ok || ci.failed || ci.pending || !/^[0-9a-f]{40}$/.test(ci.headSha || '')) {
    const detail = ci.error || (ci.failed ? `CI failed: ${(ci.failedNames || []).join(', ')}` :
      `CI pending: ${(ci.pendingNames || []).join(', ') || 'verified current head unavailable'}`);
    return { ok: false, stdout: '', stderr: detail, exitCode: ci.ok && !ci.failed && ci.pending ? 2 : 1 };
  }
  try {
    if (!reviewWindow(prNumber, ci)) {
      return { ok: false, stdout: '', stderr: 'Review window open; retry guarded closeout after ten minutes', exitCode: 2 };
    }
  } catch (error) {
    return { ok: false, stdout: '', stderr: error.message, exitCode: 2 };
  }
  const args = ['pr', 'merge', String(prNumber), ...PR_MERGE_FLAGS, '--match-head-commit', ci.headSha, ...extraArgs];
  if (dryRun) {
    return { ok: true, stdout: `gh ${args.join(' ')}`, stderr: '', exitCode: 0 };
  }
  const r = run('gh', args, { encoding: 'utf8', timeout: GH_TIMEOUT_MS });
  if (r.error?.code === 'ETIMEDOUT') {
    return {
      ok: false,
      stdout: '',
      stderr: `gh timed out after ${GH_TIMEOUT_MS}ms`,
      exitCode: 1,
    };
  }
  if (r.error) {
    return {
      ok: false,
      stdout: '',
      stderr: r.error.message,
      exitCode: 1,
    };
  }
  return {
    ok: r.status === 0,
    stdout: (r.stdout || '').trim(),
    stderr: (r.stderr || '').trim(),
    exitCode: r.status ?? 1,
  };
}

/** Human/agent one-liner (documented in skills and WORKFLOW.md). */
export function mergeCommandLine(prNumber) {
  return `gh pr merge ${prNumber} ${PR_MERGE_FLAGS.join(' ')}`;
}
