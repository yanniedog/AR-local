import test from 'node:test';
import assert from 'node:assert/strict';
import { carriedState, config, evaluatePr, mentions, redChecks, renderIssue } from './pr-closeout-monitor.mjs';

const cfg = { ...config({ GITHUB_REPOSITORY: 'owner/repo', GRACE_HOURS: '1', IGNORE_CHECKS: 'resolve' }) };
const now = new Date('2026-11-29T12:00:00Z');
const run = (name, conclusion, startedAt = '2026-11-29T01:00:00Z', slug = 'github-actions', status = 'COMPLETED') =>
  ({ __typename: 'CheckRun', name, status, conclusion, startedAt, detailsUrl: `u/${name}`, checkSuite: { app: { slug } } });
const comment = (id, author, createdAt, body = 'Bug: null deref') =>
  ({ databaseId: id, author: { login: author }, createdAt, body, url: `https://github.com/owner/repo/pull/7#discussion_r${id}` });
const basePr = (over = {}) => ({
  number: 7, url: 'https://github.com/owner/repo/pull/7', state: 'MERGED', merged: true,
  mergedAt: '2026-11-29T02:00:00Z', closedAt: '2026-11-29T02:00:00Z',
  commits: { nodes: [{ commit: { statusCheckRollup: { contexts: { nodes: [run('mobile-ci', 'SUCCESS')] } } } }] },
  reviewThreads: { nodes: [] }, reviews: { nodes: [] }, timelineItems: { nodes: [] }, ...over,
});
const withChecks = (...nodes) => ({ commits: { nodes: [{ commit: { statusCheckRollup: { contexts: { nodes } } } }] } });
const followUp = (number, body, merged, createdAt = '2026-11-29T05:00:00Z') =>
  ({ source: { number, url: `https://github.com/owner/repo/pull/${number}`, state: merged ? 'MERGED' : 'OPEN', merged, createdAt, body } });

test('green merge with no late feedback is clear', () => {
  assert.deepEqual(evaluatePr(basePr(), cfg, now), []);
});

test('latest run per check decides; vendor apps and ignored names do not count', () => {
  const red = redChecks([
    run('mobile-ci', 'FAILURE', '2026-11-29T01:00:00Z'), run('mobile-ci', 'SUCCESS', '2026-11-29T01:30:00Z'),
    run('CodeRabbit', 'FAILURE', '2026-11-29T01:00:00Z', 'coderabbitai'), run('resolve', 'FAILURE'),
    run('nativeRelease', 'FAILURE'), run('explore', null, '2026-11-29T01:00:00Z', 'github-actions', 'IN_PROGRESS'),
  ], cfg.ignoredChecks);
  assert.deepEqual(red.map((c) => `${c.name}:${c.result}`), ['nativeRelease:failure', 'explore:in_progress']);
});

test('red is the final state per check, labelled at or after merge; later green re-runs clear', () => {
  const merged = '2026-11-29T02:00:00Z';
  const judge = (...runs) => redChecks(runs, cfg.ignoredChecks, merged).map((c) => `${c.name}:${c.result}:${c.phase}`);
  assert.deepEqual(judge(run('rate-evidence', 'FAILURE', '2026-11-29T02:15:00Z')), ['rate-evidence:failure:after merge'],
    'a post-merge job on the merged head that fails is still red');
  assert.deepEqual(judge(run('bot-feedback-gate', 'SUCCESS', '2026-11-29T01:50:00Z'),
    run('bot-feedback-gate', 'FAILURE', '2026-11-29T02:10:00Z')), ['bot-feedback-gate:failure:after merge']);
  assert.deepEqual(judge(run('mobile-ci', 'FAILURE', '2026-11-29T01:50:00Z')), ['mobile-ci:failure:at merge']);
  assert.deepEqual(judge(run('mobile-ci', 'FAILURE', '2026-11-29T01:50:00Z'), run('mobile-ci', 'SUCCESS', '2026-11-29T03:00:00Z')), [],
    'a green re-run of the merged head clears it');
  assert.deepEqual(judge(run('mobile-ci', 'SUCCESS', '2026-11-29T01:30:00Z'), run('mobile-ci', 'CANCELLED', '2026-11-29T01:40:00Z')),
    ['mobile-ci:cancelled:at merge'], 'an older success does not clear a newer failure');
});

test('mentions matches whole tokens only', () => {
  assert.equal(mentions('see #7.', '#7'), true);
  assert.equal(mentions('see #70', '#7'), false);
  assert.equal(mentions('x/pull/7#discussion_r12', 'discussion_r1'), false);
  assert.equal(mentions('x/pull/7#discussion_r12', 'discussion_r12'), true);
});

test('red merge is outstanding until a later merged PR references it', () => {
  const pr = basePr(withChecks(run('nativeRelease', 'FAILURE')));
  const [item] = evaluatePr(pr, cfg, now);
  assert.equal(item.kind, 'red-merge');
  assert.equal(item.overdue, true);
  const open = evaluatePr({ ...pr, timelineItems: { nodes: [followUp(9, 'Closes gap from #7', false)] } }, cfg, now);
  assert.equal(open[0].followUp.state, 'in-progress');
  assert.equal(open[0].overdue, false);
  assert.deepEqual(evaluatePr({ ...pr, timelineItems: { nodes: [followUp(9, 'Closes gap from #7', true)] } }, cfg, now), []);
  assert.equal(evaluatePr({ ...pr, timelineItems: { nodes: [followUp(9, 'Unrelated #70', true)] } }, cfg, now).length, 1,
    'a different PR number is not a reference');
});

test('late review needs a merged follow-up linking the comment or a trusted disposition', () => {
  const thread = (comments) => ({ reviewThreads: { nodes: [{ isResolved: false, comments: { nodes: comments } }] } });
  const late = comment(100, 'chatgpt-codex-connector[bot]', '2026-11-29T03:00:00Z');
  const pr = basePr(thread([late]));
  assert.equal(evaluatePr(pr, cfg, now)[0].kind, 'late-review');
  assert.deepEqual(evaluatePr(basePr(thread([comment(1, 'sourcery-ai[bot]', '2026-11-29T01:00:00Z')])), cfg, now), [],
    'pre-merge feedback is the merge gate\'s job');
  for (const reply of ['declined — not reachable', 'Declined as an introduced regression. Base blob 921f0',
    'Deferred to separately qualified follow-up #1162, commit d9881e5', 'Implemented in 1a2b3c4d', '**Fixed** in abcdef1 with a test']) {
    assert.deepEqual(evaluatePr(basePr(thread([late, comment(101, 'owner', '2026-11-29T04:00:00Z', reply)])), cfg, now), [], reply);
  }
  assert.equal(evaluatePr(basePr(thread([late, comment(101, 'owner', '2026-11-29T04:00:00Z', 'System.Collections.Hashtable.body')])), cfg, now).length, 1,
    'broken automation output is not a disposition');
  assert.equal(evaluatePr(basePr(thread([late, comment(101, 'owner', '2026-11-29T04:00:00Z', 'thanks')])), cfg, now).length, 1);
  assert.equal(evaluatePr(basePr(thread([late, comment(101, 'random', '2026-11-29T04:00:00Z', 'declined — no')])), cfg, now).length, 1,
    'only trusted logins can dispose');
  const linked = { ...pr, timelineItems: { nodes: [followUp(9, 'Fixes https://github.com/owner/repo/pull/7#discussion_r100', true)] } };
  assert.deepEqual(evaluatePr(linked, cfg, now), []);
  const mentionOnly = { ...pr, timelineItems: { nodes: [followUp(9, 'Follow-up to #7', true)] } };
  assert.equal(evaluatePr(mentionOnly, cfg, now).length, 1, 'a late review needs the comment link, not just the PR number');
  assert.deepEqual(evaluatePr(basePr(thread([comment(5, 'coderabbitai', '2026-11-29T03:00:00Z', 'Rate limit exceeded')])), cfg, now), []);
});

test('late review inside grace is listed but not overdue', () => {
  const pr = basePr({ reviewThreads: { nodes: [{ comments: { nodes: [comment(100, 'gemini-code-assist[bot]', '2026-11-29T11:30:00Z')] } }] } });
  assert.equal(evaluatePr(pr, cfg, now)[0].overdue, false);
});

test('late changes-requested review body is tracked by review link', () => {
  const review = { databaseId: 55, author: { login: 'human' }, state: 'CHANGES_REQUESTED', body: 'Revert this', submittedAt: '2026-11-29T03:00:00Z', url: 'x' };
  const pr = basePr({ reviews: { nodes: [review] } });
  assert.equal(evaluatePr(pr, cfg, now).length, 1);
  assert.deepEqual(evaluatePr({ ...pr, timelineItems: { nodes: [followUp(9, 'see pullrequestreview-55', true)] } }, cfg, now), []);
});

test('closed unmerged PRs are checked for late reviews but not red checks', () => {
  const pr = basePr({ merged: false, mergedAt: null, state: 'CLOSED', ...withChecks(run('mobile-ci', 'FAILURE')) });
  assert.deepEqual(evaluatePr(pr, cfg, now), []);
});

test('issue body round-trips carried PR numbers and escapes table cells', () => {
  const items = evaluatePr(basePr(withChecks(run('a|b', 'FAILURE'))), cfg, now);
  const body = renderIssue(items, [], cfg, 'run');
  assert.match(body, /a\\\|b/);
  const state = carriedState(body);
  assert.deepEqual([...state.keys], ['red:7']);
  assert.deepEqual(state.prs, [7]);
  assert.deepEqual(carriedState(undefined).prs, []);
  assert.match(renderIssue([], [], cfg, 'run'), /All merged and closed PRs in scope are clear/);
});
