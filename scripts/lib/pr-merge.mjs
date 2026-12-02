/** Direct, exact-head squash closeout after the current review opportunity. */
import { spawnSync } from 'node:child_process';
import { classifyThreads, fetchPullRequestThreads, ghJson } from './gh-pr-review-threads.mjs';
import { githubApi, readApiPages } from './pr-product-ci.mjs';
import { readMergeCi, readUniversalCheck } from './pr-ci-readiness.mjs';

const GH_TIMEOUT_MS = 120_000;
const REVIEW_WINDOW_MS = 10 * 60_000;
const LIFECYCLE_EVENTS = new Set([
  'ready_for_review', 'reopened', 'head_ref_force_pushed', 'base_ref_changed', 'automatic_base_change_succeeded',
]);

function validateReviewSnapshot(pr, prNumber, ci) {
  if (pr.number !== prNumber || pr.state !== 'open' || pr.draft !== false || pr.auto_merge !== null ||
      pr.head?.sha !== ci.headSha || pr.base?.sha !== ci.baseSha || pr.base?.ref !== ci.baseRef) {
    throw new Error('PR readiness, head/base or native auto-merge changed during closeout');
  }
}

function latestTimestamp(timestamps) {
  const latest = Math.max(...timestamps.map(date => Date.parse(date)));
  if (!Number.isFinite(latest)) throw new Error('Missing GitHub review-window timestamp');
  return latest;
}

/** Anchor the review opportunity to GitHub's observation of this head and lifecycle. */
export function readReviewWindow(prNumber, ci, { api = githubApi, now = Date.now(),
  threadReader = fetchPullRequestThreads, readGate = readUniversalCheck } = {}) {
  const root = `repos/${ci.repository}`;
  const path = `${root}/pulls/${prNumber}`;
  const pr = api(path);
  validateReviewSnapshot(pr, prNumber, ci);
  // The issue timeline does not report base_ref_changed. Read both sources.
  const timeline = readApiPages(api, `${root}/issues/${prNumber}/timeline`);
  const issueEvents = readApiPages(api, `${root}/issues/${prNumber}/events`);
  const lifecycle = [...timeline, ...issueEvents].filter(event => LIFECYCLE_EVENTS.has(event.event));
  const firstCheck = ci.checks.find(check => check.name === 'bot-feedback-gate' && check.appId === 15368);
  const lifecycleAt = latestTimestamp([pr.created_at, ...lifecycle.map(event => event.created_at)]);
  const anchor = Math.max(lifecycleAt, latestTimestamp([firstCheck?.firstObservedAt]));
  if (now - anchor < REVIEW_WINDOW_MS) return false;

  const comments = readApiPages(api, `${path}/comments`);
  const reviews = timeline.filter(event => event.event === 'reviewed' && event.state?.toLowerCase() !== 'pending');
  const feedbackAt = latestTimestamp([pr.created_at,
    ...reviews.map(review => review.submitted_at),
    ...comments.map(comment => comment.updated_at)]);
  const gate = readGate(prNumber, { repository: ci.repository, headSha: ci.headSha, api });
  if (gate.bucket !== 'pass' || !Number.isFinite(Date.parse(gate.startedAt)) ||
      Date.parse(gate.startedAt) < Math.max(lifecycleAt, feedbackAt)) {
    throw new Error('Waiting for a passing gate evaluation of current lifecycle and review feedback');
  }

  const feedback = threadReader(...ci.repository.split('/'), prNumber);
  if (feedback.number !== prNumber || feedback.state !== 'OPEN' || !Array.isArray(feedback.threads) ||
      classifyThreads(feedback.threads).length) {
    throw new Error('Current review feedback has unresolved threads or could not be verified');
  }
  const current = api(path);
  validateReviewSnapshot(current, prNumber, ci);
  if (!Number.isFinite(Date.parse(pr.updated_at)) || current.updated_at !== pr.updated_at) {
    throw new Error('PR changed during review window verification');
  }
  return true;
}

function runGh(run, args) {
  const result = run('gh', args, { encoding: 'utf8', timeout: GH_TIMEOUT_MS });
  if (result.error || result.status !== 0) {
    throw new Error(result.stderr?.trim() || result.error?.message || `gh exited ${result.status}`);
  }
  return (result.stdout || '').trim();
}

/** Retire a standing request before checking gates or changing the PR. */
export function disarmNativeAutoMerge(prNumber, { read = ghJson, run = spawnSync } = {}) {
  const pr = read(['pr', 'view', String(prNumber), '--json', 'number,state,autoMergeRequest']);
  if (pr.number !== prNumber || pr.state !== 'OPEN' || !Object.hasOwn(pr, 'autoMergeRequest')) {
    throw new Error('Could not verify native auto-merge state');
  }
  if (pr.autoMergeRequest) runGh(run, ['pr', 'merge', String(prNumber), '--disable-auto']);
}

export function mergePullRequest(prNumber, { dryRun = false, expectedHead, readCi = readMergeCi, reviewWindow = readReviewWindow,
  disarm = disarmNativeAutoMerge, run = spawnSync } = {}) {
  const blocked = (stderr, exitCode = 2) => ({ ok: false, stdout: '', stderr, exitCode });
  if (!Number.isSafeInteger(prNumber) || prNumber <= 0) return blocked('Invalid PR number', 1);
  try {
    if (!dryRun) disarm(prNumber, { run });
  } catch (error) {
    return blocked(error.message);
  }
  const ci = readCi(prNumber);
  if (!ci.ok || ci.failed || ci.pending || !/^[0-9a-f]{40}$/.test(ci.headSha || '') ||
      !/^[\w.-]+\/[\w.-]+$/.test(ci.repository || '')) {
    const detail = ci.error || (ci.failed ? `CI failed: ${(ci.failedNames || []).join(', ')}` :
      `CI pending: ${(ci.pendingNames || []).join(', ') || 'verified current head unavailable'}`);
    return blocked(detail, ci.ok && !ci.failed && ci.pending ? 2 : 1);
  }
  if (expectedHead !== undefined && ci.headSha !== expectedHead) {
    return blocked(`Reviewed checkout ${expectedHead} differs from PR head ${ci.headSha}; review the current head before merging.`);
  }
  try {
    if (!reviewWindow(prNumber, ci)) return blocked('Review window open. Retry guarded closeout after ten minutes.');
    const args = ['api', '--method', 'PUT', `repos/${ci.repository}/pulls/${prNumber}/merge`,
      '-f', 'merge_method=squash', '-f', `sha=${ci.headSha}`];
    if (dryRun) return { ok: true, stdout: `gh ${args.join(' ')}`, stderr: '', exitCode: 0 };
    const result = JSON.parse(runGh(run, args));
    if (result.merged !== true) return blocked(result.message || 'GitHub refused the direct squash');
    return { ok: true, stdout: result.sha, stderr: '', exitCode: 0 };
  } catch (error) {
    return blocked(error.message);
  }
}
