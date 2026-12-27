import test from 'node:test';
import assert from 'node:assert/strict';
import {
  carriedRedRefreshPrs, commitRuns, config, decodeState, evaluatePr, fetchCommit, fetchPr, followUpTargetsForPr, isNoise, markOverdue, mentions, mergeState, redChecks, referencedPrs, renderIssue,
} from './pr-closeout-monitor.mjs';

const cfg = config({ GITHUB_REPOSITORY: 'owner/repo', GRACE_HOURS: '1', IGNORE_CHECKS: 'gemini-review,bookkeeping-job' });
const now = new Date('2026-11-29T12:00:00Z');
const bot = (l) => ({ __typename: 'Bot', login: l });
const user = (l) => ({ __typename: 'User', login: l });
const run = (name, conclusion, startedAt = '2026-11-29T01:00:00Z', status = 'COMPLETED') =>
  ({ name, status, conclusion, startedAt, detailsUrl: `u/${name}` });
const suite = (workflow, runs, { event = 'pull_request', slug = 'github-actions' } = {}) =>
  ({ app: { slug }, workflowRun: { event, workflow: { name: workflow } }, checkRuns: { nodes: runs } });
const commit = (oid, ...suites) => ({ oid, checkSuites: { nodes: suites }, status: { contexts: [] } });
const comment = (id, author, createdAt, body = 'Bug: null deref when the cache is cold', extra = {}) =>
  ({ databaseId: id, author: typeof author === 'string' ? bot(author) : author, authorAssociation: 'NONE', createdAt, body,
    url: `https://github.com/owner/repo/pull/7#discussion_r${id}`, ...extra });
const owner = (id, createdAt, body) => ({ ...comment(id, user('owner'), createdAt, body), authorAssociation: 'OWNER' });
const basePr = (over = {}) => ({
  number: 7, url: 'https://github.com/owner/repo/pull/7', state: 'MERGED', merged: true,
  mergedAt: '2026-11-29T02:00:00Z', closedAt: '2026-11-29T02:00:00Z',
  reviewThreads: { nodes: [] }, reviews: { nodes: [] }, comments: { nodes: [] }, timelineItems: { nodes: [] }, ...over,
});
const thread = (...comments) => ({ reviewThreads: { nodes: [{ isResolved: true, comments: { nodes: comments } }] } });
const openThread = (...comments) => ({ reviewThreads: { nodes: [{ isResolved: false, comments: { nodes: comments } }] } });
const followUp = (number, body, { merged = false, mergedAt = '2026-11-29T06:00:00Z', title = '', repo = 'owner/repo', base = 'main' } = {}) =>
  ({ source: { number, url: `https://github.com/${repo}/pull/${number}`, title, state: merged ? 'MERGED' : 'OPEN', merged,
    mergedAt: merged ? mergedAt : null, body, baseRefName: base, repository: { nameWithOwner: repo, defaultBranchRef: { name: 'main' } } } });
const greenChecks = { head: commit('h', suite('app-ci', [run('mobile-ci', 'SUCCESS')])), merge: commit('m', suite('app-ci', [run('mobile-ci', 'SUCCESS')], { event: 'push' })) };

test('config validates manual inputs', () => {
  assert.throws(() => config({ GITHUB_REPOSITORY: 'o/r', LOOKBACK_HOURS: 'abc' }), /Invalid LOOKBACK_HOURS/);
  assert.throws(() => config({ GITHUB_REPOSITORY: 'o/r', PR_NUMBER: '1.5' }), /Invalid PR_NUMBER/);
  assert.equal(config({ GITHUB_REPOSITORY: 'o/r', PR_NUMBER: '' }).prNumber, null);
  assert.equal(config({ GITHUB_REPOSITORY: 'o/r', GRACE_HOURS: '0' }).graceHours, 0);
});

test('green merge with no late feedback is clear', () => {
  assert.deepEqual(evaluatePr(basePr(), cfg, greenChecks), []);
});

test('checks: newest run per workflow/job decides regardless of input order', () => {
  const runs = commitRuns(commit('h',
    suite('app-ci', [run('mobile-ci', 'SUCCESS', '2026-11-29T01:30:00Z'), run('mobile-ci', 'FAILURE', '2026-11-29T01:00:00Z')]),
    suite('other', [run('mobile-ci', 'FAILURE', '2026-11-29T01:10:00Z')]),
    suite('CodeRabbit', [run('review', 'FAILURE')], { slug: 'coderabbitai' }),
    suite('gemini-review', [run('review', 'FAILURE')]),
    suite('housekeeping', [run('bookkeeping-job', 'FAILURE')]),
  ));
  assert.deepEqual(redChecks(runs, cfg.ignored).map((c) => c.name), ['other / mobile-ci'],
    'same job name in another workflow is independent; vendor apps and ignored workflows/jobs do not count');
});

test('checks: queued rerun is the newest run; red labelled at or after merge; green re-run clears', () => {
  const merged = '2026-11-29T02:00:00Z';
  const judge = (...runs) => redChecks(runs.map((r) => ({ ...r, workflow: 'wf' })), cfg.ignored, merged).map((c) => `${c.name}:${c.result}:${c.phase}`);
  assert.deepEqual(judge(run('ci', 'SUCCESS', '2026-11-29T01:00:00Z'), run('ci', null, null, 'QUEUED')), ['wf / ci:queued:after merge']);
  assert.deepEqual(judge(run('rate-evidence', 'FAILURE', '2026-11-29T02:15:00Z')), ['wf / rate-evidence:failure:after merge']);
  assert.deepEqual(judge(run('ci', 'FAILURE', '2026-11-29T01:50:00Z')), ['wf / ci:failure:at merge']);
  assert.deepEqual(judge(run('ci', 'FAILURE', '2026-11-29T01:50:00Z'), run('ci', 'SUCCESS', '2026-11-29T03:00:00Z')), []);
  assert.deepEqual(judge(run('ci', 'SUCCESS', '2026-11-29T01:30:00Z'), run('ci', 'CANCELLED', '2026-11-29T01:40:00Z')), ['wf / ci:cancelled:at merge']);
  assert.deepEqual(judge({ ...run('ci', 'CANCELLED', null), databaseId: 1 }, { ...run('ci', 'SUCCESS', '2026-11-29T03:00:00Z'), databaseId: 2 }), [],
    'a never-started cancelled run is older than its later green rerun');
  assert.deepEqual(judge({ ...run('ci', 'SUCCESS', '2026-11-29T01:00:00Z'), databaseId: 1 }, { ...run('ci', null, null, 'QUEUED'), databaseId: 2 }),
    ['wf / ci:queued:after merge']);
});

test('red merge commit: only push runs on the merge commit count', () => {
  const checks = { head: greenChecks.head, merge: commit('m', suite('app-ci', [run('mobile-ci', 'FAILURE')], { event: 'push' }),
    suite('pi-ingest-watchdog', [run('watch', 'FAILURE')], { event: 'schedule' })) };
  const [item] = evaluatePr(basePr(), cfg, checks);
  assert.equal(item.detail, 'app-ci / mobile-ci (failure, merge commit)');
});

test('check run continuation is pinned to its suite and commit, including late failing jobs', async () => {
  const initial = () => ({ repository: { object: { oid: 'head', checkSuites: {
    pageInfo: { hasNextPage: false }, nodes: [{
      ...suite('app-ci', []), id: 'suite', checkRuns: { nodes: [run('first', 'SUCCESS')], pageInfo: { hasNextPage: true, endCursor: 'page1' } },
    }],
  } } } });
  const last = { node: { id: 'suite', commit: { oid: 'head' }, checkRuns: {
    nodes: [run('last', 'FAILURE')], pageInfo: { hasNextPage: false },
  } } };
  const read = (response) => fetchCommit(cfg, 'head', async (_query, args) => {
    if (!args.id) return initial();
    assert.deepEqual(args, { id: 'suite', after: 'page1' });
    return response;
  });
  const runs = commitRuns(await read(last));
  assert.deepEqual(runs.map((r) => r.name), ['first', 'last']);
  assert.deepEqual(redChecks(runs, cfg.ignored).map((r) => r.name), ['app-ci / last']);
  await assert.rejects(read({ node: { ...last.node, id: 'other' } }), /identity changed/);
  await assert.rejects(read({ node: { ...last.node, commit: { oid: 'other' } } }), /identity changed/);
  await assert.rejects(fetchCommit(cfg, 'head', async () => ({ repository: { object: null } })), /could not read check suites/);
  await assert.rejects(read({ node: { ...last.node, checkRuns: { nodes: [], pageInfo: { hasNextPage: true, endCursor: 'page1' } } } }), /incomplete check runs/);
});

test('red merge clears only when a follow-up mentioning it merges afterwards', () => {
  const checks = { head: commit('h', suite('app-ci', [run('nativeRelease', 'FAILURE')])), merge: null };
  const pr = basePr();
  assert.equal(markOverdue(evaluatePr(pr, cfg, checks), cfg, now)[0].overdue, true);
  const open = evaluatePr({ ...pr, timelineItems: { nodes: [followUp(9, 'Closes gap from #7')] } }, cfg, checks);
  assert.equal(open[0].followUp.state, 'in-progress');
  assert.deepEqual(evaluatePr({ ...pr, timelineItems: { nodes: [followUp(9, '', { merged: true, title: 'Fix red checks from #7' })] } }, cfg, checks), [],
    'title-only reference counts');
  assert.equal(evaluatePr({ ...pr, timelineItems: { nodes: [followUp(9, 'about #70', { merged: true })] } }, cfg, checks).length, 1);
  assert.equal(evaluatePr({ ...pr, timelineItems: { nodes: [followUp(9, '#7', { merged: true, mergedAt: '2026-11-29T01:00:00Z' })] } }, cfg, checks).length, 1,
    'a follow-up merged before the red merge cannot address it');
});

test('late review: each late comment is judged against later trusted dispositions', () => {
  const late = comment(100, 'chatgpt-codex-connector', '2026-11-29T03:00:00Z');
  assert.equal(evaluatePr(basePr(thread(late)), cfg)[0].kind, 'late');
  assert.deepEqual(evaluatePr(basePr(thread(comment(1, 'sourcery-ai', '2026-11-29T01:00:00Z'))), cfg), [], 'pre-merge feedback is the merge gate\'s job');
  for (const reply of ['declined — not reachable', 'Declined as an introduced regression. Base blob 921f0',
    'Deferred to separately qualified follow-up #1162, commit d9881e5', 'Implemented in 1a2b3c4d', '**Fixed** in abcdef1 with a test']) {
    assert.deepEqual(evaluatePr(basePr(thread(late, owner(101, '2026-11-29T04:00:00Z', reply))), cfg), [], reply);
  }
  assert.equal(evaluatePr(basePr(thread(late, owner(101, '2026-11-29T04:00:00Z', 'System.Collections.Hashtable.body'))), cfg).length, 1,
    'broken automation output is not a disposition');
  const collaborator = { ...comment(101, user('teammate'), '2026-11-29T04:00:00Z', 'Declined — covered by the gate'), authorAssociation: 'COLLABORATOR' };
  assert.deepEqual(evaluatePr(basePr(thread(late, collaborator)), cfg), [], 'collaborator dispositions count');
  const collabFinding = { ...comment(103, user('teammate'), '2026-11-29T03:00:00Z', 'The rollback deletes live user data before copying it'), authorAssociation: 'COLLABORATOR' };
  assert.equal(evaluatePr(basePr(thread(collabFinding)), cfg)[0].key, 'late:7:103', 'collaborator findings are tracked');
  assert.deepEqual(evaluatePr(basePr(thread(owner(104, '2026-11-29T03:00:00Z', 'Note for later: consider caching'))), cfg), [],
    'the configured trusted logins never raise findings');
  const unresolved = evaluatePr(basePr(openThread(late, owner(101, '2026-11-29T04:00:00Z', 'Declined — not reachable'))), cfg);
  assert.equal(unresolved[0].followUp.state, 'unresolved', 'a disposed thread must also be resolved');
  assert.equal(markOverdue(unresolved, cfg, now)[0].overdue, false);
  assert.ok(evaluatePr(basePr(thread(late, { ...collaborator, authorAssociation: 'NONE', author: user('random') })), cfg)
    .some((i) => i.key === 'late:7:100'), 'an untrusted "declined" reply does not dispose the finding');
  const again = comment(102, 'chatgpt-codex-connector', '2026-11-29T05:00:00Z', 'Still broken: the retry path also derefs');
  const [item] = evaluatePr(basePr(thread(late, owner(101, '2026-11-29T04:00:00Z', 'Implemented in 1a2b3c4'), again)), cfg);
  assert.equal(item.key, 'late:7:102', 'feedback after a disposition stays outstanding');
});

test('late review: merged follow-up must link the comment and merge after it', () => {
  const late = comment(100, 'chatgpt-codex-connector', '2026-11-29T03:00:00Z');
  const linked = (opts) => basePr({ ...thread(late), timelineItems: { nodes: [followUp(9, 'Fixes https://github.com/owner/repo/pull/7#discussion_r100', opts)] } });
  assert.deepEqual(evaluatePr(linked({ merged: true }), cfg), []);
  assert.equal(evaluatePr(linked({ merged: false }), cfg)[0].followUp.state, 'in-progress', 'an already-open follow-up counts once it merges');
  assert.equal(evaluatePr(basePr({ ...thread(late), timelineItems: { nodes: [followUp(9, 'Follow-up to #7', { merged: true })] } }), cfg).length, 1,
    'a PR number alone does not address a specific comment');
  const second = comment(105, 'chatgpt-codex-connector', '2026-11-29T03:10:00Z', 'Also: the retry path leaks the handle');
  const partial = basePr({ ...thread(comment(99, user('owner'), '2026-11-29T01:00:00Z', 'context'), late, second),
    timelineItems: { nodes: [followUp(9, 'Fixes #discussion_r100', { merged: true })] } });
  assert.deepEqual(evaluatePr(partial, cfg).map((i) => i.key), ['late:7:105'], 'a follow-up linking one finding leaves the other outstanding');
  const openForOne = { ...partial, timelineItems: { nodes: [followUp(9, 'Fixes #discussion_r100')] } };
  const perFinding = markOverdue(evaluatePr(openForOne, cfg), cfg, now);
  assert.deepEqual(perFinding.map((i) => [i.key, i.followUp?.by ?? null, i.overdue]), [['late:7:100', 9, false], ['late:7:105', null, true]],
    'an open follow-up for one finding does not shield the others');
  const whole = { ...partial, timelineItems: { nodes: [followUp(9, 'Fixes #discussion_r99', { merged: true })] } };
  assert.deepEqual(evaluatePr(whole, cfg), [], 'a follow-up linking the thread root covers the thread');
  const fork = basePr({ ...thread(late), timelineItems: { nodes: [followUp(99, 'Fixes https://github.com/owner/repo/pull/7#discussion_r100', { merged: true, repo: 'someone/fork' })] } });
  const [forkItem] = evaluatePr(fork, cfg);
  assert.equal(forkItem.followUp, null, 'a PR merged in another repository or fork never addresses an item');
  const topic = basePr({ ...thread(late), timelineItems: { nodes: [followUp(9, 'Fixes #discussion_r99', { merged: true, base: 'experiment' })] } });
  assert.equal(evaluatePr(topic, cfg)[0].followUp, null, 'a follow-up merged into another branch does not address an item');
});

test('noise filtering is limited to short bot notices and acknowledgements', () => {
  assert.equal(isNoise(comment(1, 'coderabbitai', 'x', 'Rate limit exceeded. Please wait 5 minutes.')), true);
  assert.equal(isNoise(comment(1, 'coderabbitai', 'x', 'Thanks!')), true);
  assert.equal(isNoise(comment(1, 'chatgpt-codex-connector', 'x', "Codex Review: Didn't find any major issues. 🚀")), true);
  assert.equal(isNoise(comment(1, 'coderabbitai', 'x', '👍')), true);
  assert.equal(isNoise(comment(1, user('alice'), 'x', 'The rate limit check fails open when Firestore cannot be read')), false, 'humans are never noise');
  for (const body of ["Hey - I've reviewed your changes and they look great!\n\n### Sourcery assessment\nApproved. " + 'x'.repeat(500),
    '## Staff review\n\nVerdict: approve\n\nNo blocking or actionable findings. ' + 'y'.repeat(500),
    '`@yanniedog`, thank you. This addresses the sidecar durability concern. ' + 'z'.repeat(500),
    '> Skipped: comment is from another GitHub bot.']) {
    assert.equal(isNoise(comment(1, 'sourcery-ai', 'x', body)), true, body.slice(0, 40));
  }
  assert.equal(isNoise(comment(1, 'cursor', 'x', 'Verdict: request changes. The projection drops the offset balance.')), false,
    'a request-changes verdict is a finding');
  assert.equal(isNoise(comment(1, user('alice'), 'x', 'Verdict: approve')), false, 'only bot verdicts are cleared');
  assert.equal(isNoise(comment(1, 'cursor', 'x', 'Verdict: PASS')), true, 'a Cursor pass verdict is clear');
  assert.equal(isNoise(comment(1, user('cursor'), 'x', 'Verdict: PASS')), true, 'unsuffixed review-bot logins are bots');
  assert.equal(isNoise(comment(1, 'coderabbitai', 'x', '@owner, thank you for the update. However, the retry path still deletes the live database before copying it.')), false,
    'a defect after an acknowledgement prefix stays tracked');
  assert.equal(isNoise(comment(1, 'cursor', 'x', 'Verdict: approve. Separately, the cache key ignores the locale.')), false,
    'an approval followed by an independent finding stays tracked');
  assert.equal(isNoise(comment(1, 'sourcery-ai', 'x', '@owner, confirmed.\n\n### Sourcery assessment\nNeeds a human reviewer\n\nHowever, the retry path still deletes the live database before copying it.')), false,
    'an assessment without its closing rule does not swallow a later finding');
  assert.equal(isNoise(comment(1, 'chatgpt-codex-connector', 'x', `Retries ignore rate-limit responses. ${'Details. '.repeat(60)}`)), false,
    'long substantive bot findings are never noise');
});

test('late reviews: body-only reviews are tracked; reviews with inline threads defer to them', () => {
  const review = (id, state, body) => ({ databaseId: id, author: bot('sourcery-ai'), authorAssociation: 'NONE', state, body, submittedAt: '2026-11-29T03:00:00Z', url: `r${id}` });
  const pr = basePr({ reviews: { nodes: [review(55, 'COMMENTED', 'The migration drops the index on rollback; restore it before release.')] } });
  assert.equal(evaluatePr(pr, cfg)[0].key, 'review:7:55');
  assert.deepEqual(evaluatePr({ ...pr, comments: { nodes: [owner(0, '2026-11-29T04:00:00Z', 'Declined — pullrequestreview-55 rollback is not supported')] } }, cfg), []);
  assert.deepEqual(evaluatePr({ ...pr, timelineItems: { nodes: [followUp(9, 'see pullrequestreview-55', { merged: true })] } }, cfg), []);
  const approved = basePr({ reviews: { nodes: [review(57, 'APPROVED', 'Approving, but rollback deletes live user data before copying it.')] } });
  assert.equal(evaluatePr(approved, cfg)[0].key, 'review:7:57', 'approval does not hide a substantive finding');
  assert.deepEqual(evaluatePr(basePr({ reviews: { nodes: [review(58, 'APPROVED', '')] } }), cfg), []);
  const inline = (body) => basePr({ ...thread(comment(100, 'sourcery-ai', '2026-11-29T03:00:00Z', 'x'.repeat(30), { pullRequestReview: { databaseId: 56 } }),
    owner(101, '2026-11-29T04:00:00Z', 'Declined — intended behaviour')), reviews: { nodes: [review(56, 'CHANGES_REQUESTED', body)] } });
  assert.deepEqual(evaluatePr(inline(''), cfg), [], 'an empty review body is covered by its disposed threads');
  assert.deepEqual(evaluatePr(inline("Hey - I've found 3 issues, and left some high level feedback"), cfg), [], 'summary bodies are covered by their threads');
  assert.equal(evaluatePr(inline('Separately, the auth middleware accepts expired tokens when the clock skews.'), cfg)[0].key, 'review:7:56',
    'an independent finding in a review body stays tracked');
  assert.deepEqual(evaluatePr(inline('Verdict: request changes'), cfg), [], 'a bare verdict is covered by its disposed threads');
  assert.equal(evaluatePr(inline('Verdict: request changes. Separately, the auth middleware accepts expired tokens when the clock skews.'), cfg)[0].key, 'review:7:56',
    'a verdict does not hide an independent finding in the body');
  assert.equal(evaluatePr(inline('Summary: The inline issue is fixed. Separately, the auth middleware accepts expired tokens when the clock skews.'), cfg)[0].key,
    'review:7:56', 'a summary marker does not hide an independent finding');
  assert.deepEqual(evaluatePr(inline('Verdict: request changes I found one blocking finding. Summary: see the inline thread.'), cfg), [],
    'a verdict-led summary of inline threads is covered by them');
  assert.equal(evaluatePr(inline('Verdict: request changes\n\nSummary: inline finding reviewed\n\nSeparately, the cache ignores the locale.'), cfg)[0].key,
    'review:7:56', 'only the verdict line is stripped before the finding check');
  assert.equal(evaluatePr(inline('Verdict: request changes - P1: auth accepts expired tokens\n\nSummary: see the inline thread.'), cfg)[0].key,
    'review:7:56', 'a finding attached to the verdict line stays tracked');
  assert.equal(evaluatePr(inline('Verdict: FAIL - auth accepts expired tokens'), cfg)[0].key, 'review:7:56',
    'a verdict carrying its own finding is not verdict-only');
  const humanInline = basePr({ ...thread(comment(100, 'sourcery-ai', '2026-11-29T03:00:00Z', 'x'.repeat(30), { pullRequestReview: { databaseId: 59 } }),
    owner(101, '2026-11-29T04:00:00Z', 'Declined - intended behaviour')), reviews: { nodes: [{ ...review(59, 'CHANGES_REQUESTED',
    'I found one additional bug: the auth middleware accepts expired tokens when the clock skews.'), author: user('alice') }] } });
  assert.equal(evaluatePr(humanInline, cfg)[0].key, 'review:7:59', 'summary markers only skip bot review bodies');
});

test('late PR conversation comments: humans and Gemini workflow reviews are findings', () => {
  const pc = (id, author, body, assoc = 'NONE') => ({ databaseId: id, url: `c${id}`, author, authorAssociation: assoc, body, createdAt: '2026-11-29T03:00:00Z' });
  const pr = (comments) => basePr({ comments: { nodes: comments } });
  assert.equal(evaluatePr(pr([pc(1, user('alice'), 'This breaks the Windows build path handling')]), cfg)[0].key, 'comment:7:1');
  assert.equal(evaluatePr(pr([pc(2, bot('github-actions'), '<!-- gemini-code-review -->\nThe cache key ignores the locale')]), cfg)[0].key, 'comment:7:2');
  assert.deepEqual(evaluatePr(pr([pc(3, bot('github-actions'), 'Deploy preview ready')]), cfg), []);
  assert.deepEqual(evaluatePr(pr([pc(4, bot('coderabbitai'), 'Walkthrough of the changes in this PR and a long summary')]), cfg), [], 'bot summaries are not findings');
  for (const ack of ['Thanks!', 'LGTM 🎉', '👍', 'looks good to me.']) assert.deepEqual(evaluatePr(pr([pc(6, user('alice'), ack)]), cfg), [], ack);
  assert.equal(evaluatePr(pr([pc(8, user('alice'), 'Thanks, but the Windows build is still broken')]), cfg)[0].key, 'comment:7:8',
    'an acknowledgement prefix does not hide a substantive human finding');
  const disposed = [pc(1, user('alice'), 'This breaks the Windows build path handling'),
    { ...pc(5, user('owner'), 'Declined — issuecomment-1 Windows is unsupported', 'OWNER'), createdAt: '2026-11-29T04:00:00Z' }];
  assert.deepEqual(evaluatePr(pr(disposed), cfg), []);
});

test('closed unmerged PRs are checked for late reviews but not red checks', () => {
  const pr = basePr({ merged: false, mergedAt: null, state: 'CLOSED' });
  const checks = { head: commit('h', suite('app-ci', [run('mobile-ci', 'FAILURE')])), merge: null };
  assert.deepEqual(evaluatePr(pr, cfg, checks), []);
  const late = evaluatePr({ ...pr, ...thread(comment(100, 'gemini-code-assist', '2026-11-29T03:00:00Z')) }, cfg, checks);
  assert.equal(late.length, 1);
});

test('grace period: listed but not overdue until it passes', () => {
  const items = evaluatePr(basePr(thread(comment(100, 'gemini-code-assist', '2026-11-29T11:30:00Z'))), cfg);
  assert.equal(markOverdue(items, cfg, now)[0].overdue, false);
  assert.equal(markOverdue(items, cfg, new Date('2026-11-29T13:00:00Z'))[0].overdue, true);
});

test('state round-trips through the issue body for any PR number and escapes cells', () => {
  const items = markOverdue([
    { key: 'red:1234', kind: 'red', pr: 1234, at: '2026-11-29T02:00:00Z', url: 'u', detail: 'a|b\\c', followUp: null },
    { key: 'late:88:5', kind: 'late', pr: 88, at: '2026-11-29T11:30:00Z', author: 'bot', url: 'v', detail: 'd', count: 2, followUp: { state: 'in-progress', by: 90 } },
  ], cfg, now);
  const body = renderIssue(items, cfg);
  assert.match(body, /a\\\|b\\\\c/);
  const back = decodeState(body).items;
  assert.deepEqual(back.map((i) => [i.key, i.pr, i.overdue, i.followUp?.by ?? null]), [['red:1234', 1234, true, null], ['late:88:5', 88, false, 90]]);
  assert.deepEqual(decodeState('no state'), { items: [], pending: [] });
  assert.deepEqual(decodeState(renderIssue([], cfg, [], [41, 40])).pending, [41, 40], 'budget-limited runs persist their unaudited PRs');
  assert.match(renderIssue([], cfg), /All merged and closed PRs in scope are clear/);
  assert.equal(renderIssue(items, cfg), body, 'rendering is deterministic, so unchanged runs do not edit the issue');
});

test('mergeState keeps items for PRs that were not re-checked', () => {
  const prior = [{ key: 'late:5:1', pr: 5 }, { key: 'late:6:1', pr: 6 }];
  const merged = mergeState(prior, [{ key: 'late:6:2', pr: 6 }], new Set([6, 9]));
  assert.deepEqual(merged.map((i) => i.key), ['late:6:2', 'late:5:1']);
});

test('referencedPrs finds #N and pull URLs, not anchors', () => {
  assert.deepEqual([...referencedPrs('Fixes #12 and https://github.com/o/r/pull/34#discussion_r5; see x#9 and &#39;')].sort(), [12, 34]);
});

test('mentions matches whole tokens only', () => {
  assert.equal(mentions('see #7.', '#7'), true);
  assert.equal(mentions('see #70', '#7'), false);
  assert.equal(mentions('x/pull/7#discussion_r12', 'discussion_r1'), false);
  assert.equal(mentions('x/pull/7#discussion_r12', 'discussion_r12'), true);
});

test('draft review comments are late when their review is submitted after close', () => {
  const drafted = comment(300, user('alice'), '2026-11-29T01:00:00Z', 'The retry path deletes the live database before copying it.',
    { pullRequestReview: { databaseId: 77, submittedAt: '2026-11-29T05:00:00Z' } });
  const [item] = evaluatePr(basePr({ reviewThreads: { nodes: [{ isResolved: false, comments: { nodes: [drafted] } }] } }), cfg);
  assert.equal(item.key, 'late:7:300');
  assert.equal(item.at, '2026-11-29T05:00:00Z', 'grace runs from publication');
});

test('Sourcery prompt copies are covered only by matching inline findings on the same review', () => {
  const text = 'P1: the job still fails.';
  const c = comment(101, 'sourcery-ai', '2026-11-29T03:00:00Z', text, { pullRequestReview: { databaseId: 77 } });
  const prompt = (quote) => "Hey - I've found 1 issue\n<details>\n<summary>Prompt for AI Agents</summary>\n<issue_to_address>\n"
    + quote + '\n</issue_to_address>\n</details>';
  const evaluate = (body, threads, author = bot('sourcery-ai')) => evaluatePr(basePr({ ...threads, reviews: { nodes: [{
    databaseId: 77, state: 'COMMENTED', author, submittedAt: c.createdAt, body,
  }] } }), cfg).map((item) => item.key);
  const resolved = thread(c, owner(102, '2026-11-29T04:00:00Z', 'Implemented in abc1234'));
  assert.deepEqual(evaluate(prompt(text), resolved), []);
  assert.deepEqual(evaluate(prompt(text).replace('\n</details>', '  </details>'), resolved), []);
  assert.deepEqual(evaluate(prompt(text), openThread(c)), ['late:7:101']);
  assert.deepEqual(evaluate(prompt('Another problem.'), resolved), ['review:7:77']);
  assert.deepEqual(evaluate(prompt(text) + '\nSeparately, data is lost.', resolved), ['review:7:77']);
  assert.deepEqual(evaluate(prompt(text) + '\nBackups are public.', resolved), ['review:7:77']);
  assert.deepEqual(evaluate('Data is lost.', resolved, user('alice')), ['review:7:77']);
  assert.deepEqual(evaluate('Verdict: approve', resolved, user('alice')), []);
});

test('check connections run past 40 pages and reject stalled suite cursors', async () => {
  const pageInfo = (page) => ({ hasNextPage: page < 42, endCursor: String(page) });
  const query = async (_query, { after, id }) => {
    const page = Number(after) + 1;
    if (id) {
      const nodes = Array.from({ length: 100 }, (_, i) => run(`job-${page}-${i}`, 'SUCCESS'));
      if (page === 42) nodes[99] = run('late failure', 'FAILURE');
      return { node: { id, commit: { oid: 'head' }, checkRuns: { nodes, pageInfo: pageInfo(page) } } };
    }
    const first = { ...suite('ci', []), id: 'suite-1', checkRuns: { nodes: [], pageInfo: pageInfo(0) } };
    const empty = { ...suite('ci', []), id: `suite-${page}`, checkRuns: { nodes: [], pageInfo: { hasNextPage: false } } };
    return { repository: { object: { oid: 'head', checkSuites: {
      nodes: [page === 1 ? first : empty], pageInfo: pageInfo(page),
    } } } };
  };
  const result = await fetchCommit(cfg, 'head', query);
  assert.equal(result.checkSuites.nodes.length, 42);
  assert.equal(result.checkSuites.nodes[0].checkRuns.nodes.length, 4200);
  assert.equal(result.checkSuites.nodes[0].checkRuns.nodes.at(-1).conclusion, 'FAILURE');
  for (const endCursor of [null, 'stuck']) {
    const stalled = async () => ({ repository: { object: { oid: 'head', checkSuites: {
      nodes: [], pageInfo: { hasNextPage: true, endCursor },
    } } } });
    await assert.rejects(fetchCommit(cfg, 'head', stalled), /incomplete check suites/);
  }
});

test('Sourcery fenced prompts cover nested quotes and preserve independent findings', () => {
  const nested = 'A quoted <details>note</details> can still fail.';
  const c = comment(101, 'sourcery-ai', '2026-11-29T03:00:00Z', nested.replace('</details>', '&lt;/details&gt;'),
    { pullRequestReview: { databaseId: 77 } });
  const evaluate = (body) => evaluatePr(basePr({ ...openThread(c), reviews: { nodes: [{
    databaseId: 77, state: 'COMMENTED', author: c.author, submittedAt: c.createdAt, body,
  }] } }), cfg).map((item) => item.key);
  const full = [
    "Hey - I've found 1 issue, and left some high level feedback", '<details>', '<summary>Prompt for AI Agents</summary>',
    '~~~markdown', 'Please address the comments from this code review:', '', '## Individual Comments', '### Comment 1',
    '<location path="monitor.js" line_range="1" />', '<code_context>', 'const sample = "</details>";', '</code_context>',
    '<issue_to_address>', nested, '</issue_to_address>', '~~~', '</details>',
    '[Fix all in Cursor](https://cursor.com/link/prompt?text=encoded)', '### Sourcery assessment', '',
    '**Approval pending.** 1 finding to address first.', 'Blocking findings: `monitor.js:1`', '***',
    '<!--', '<agent_instructions>', 'Generated footer.', '</agent_instructions>', '-->',
  ].join('\n');
  assert.deepEqual(evaluate(full), ['late:7:101']);
  for (const extra of [
    full.replace('and left some high level feedback', 'data exposure here'),
    full.replace('## Individual Comments', 'Independent feedback.\n## Individual Comments'),
    full.replace('~~~\n</details>', 'Separate defect.\n~~~\n</details>'),
    full + '\nAdditional concern.',
  ]) assert.deepEqual(evaluate(extra), ['late:7:101', 'review:7:77']);
});

test('fetchPr returns null for non-PR issueOrPullRequest nodes and loads PullRequest nodes', async () => {
  const issueResult = await fetchPr(cfg, 1212, () => {}, async () => ({
    repository: { issueOrPullRequest: { __typename: 'Issue' } },
  }));
  assert.equal(issueResult, null);

  const missingResult = await fetchPr(cfg, 999999, () => {}, async () => ({
    repository: { issueOrPullRequest: null },
  }));
  assert.equal(missingResult, null);

  const prResult = await fetchPr(cfg, 7, () => {}, async () => ({
    repository: {
      issueOrPullRequest: {
        __typename: 'PullRequest',
        ...basePr(),
        reviewThreads: { nodes: [], pageInfo: { hasNextPage: false, endCursor: null } },
        reviews: { nodes: [], pageInfo: { hasPreviousPage: false, startCursor: null } },
        comments: { nodes: [], pageInfo: { hasPreviousPage: false, startCursor: null } },
        timelineItems: { nodes: [], pageInfo: { hasPreviousPage: false, startCursor: null } },
      },
    },
  }));
  assert.equal(prResult.number, 7);
});

test('referencedPrs filters cross-repo pull URLs when repoSlug is supplied and followUpTargetsForPr queues resolved follow-ups', () => {
  assert.deepEqual(
    [...referencedPrs('Fixes #12 and https://github.com/other/repo/pull/34 and https://github.com/owner/repo/pull/56', 'owner/repo')],
    [12, 56],
  );
  const mergedFollowUp = {
    number: 1218,
    merged: true,
    title: 'Fix late review from #510',
    body: 'See https://github.com/other/repo/pull/999',
  };
  const prior = [
    { pr: 510, followUp: { by: 1218, state: 'in-progress' } },
    { pr: 479, followUp: { by: 1218, state: 'in-progress' } },
    { pr: 471, followUp: { by: 1216, state: 'in-progress' } },
    { pr: 999, followUp: null },
  ];
  assert.deepEqual(
    followUpTargetsForPr(mergedFollowUp, prior, cfg).sort((a, b) => a - b),
    [479, 510],
  );
  assert.deepEqual(
    followUpTargetsForPr({ ...mergedFollowUp, merged: false }, prior, { ...cfg, prNumber: null }).sort((a, b) => a - b),
    [479, 510],
  );
});


// Actual closeout tracker #1214 records from 27 Dec 2026; the monitor log changed
// from 83 to 84 overdue records, with only red:1359 newly overdue. The earlier
// actual run was 10:21:05.115Z and the later run was 14:43:15.892Z.
// This replays the genuine carried data, not an API response or a new job run.
test('actual carried 1359 stays pending without a completed check refresh', () => {
  const rows = [
  [
    "red:1359",
    "red",
    1359,
    "2026-12-27T10:20:34Z",
    "",
    "https://github.com/yanniedog/AR-local/pull/1359",
    "app-ci / payload builder (pytest) (queued, merge commit); app-ci / process liveness (Windows) (queued, merge commit); ap",
    0,
    "",
    1
  ],
  [
    "red:1207",
    "red",
    1207,
    "2026-11-29T22:08:45Z",
    "",
    "https://github.com/yanniedog/AR-local/pull/1207",
    "pr-closeout-ci / closeout-contract (windows-latest) (cancelled, merge commit); pr-closeout-ci / closeout-contract (ubunt",
    0,
    "",
    1
  ]
];
  const actual = rows.map(([key, kind, pr, at, author, url, detail, count, fu, overdue]) => {
    assert.equal(fu, '');
    return { key, kind, pr, at, author, url, detail, count, followUp: null, overdue: Boolean(overdue) };
  });
  const c = config({ GITHUB_REPOSITORY: 'yanniedog/AR-local', GRACE_HOURS: '1' });
  const previous = new Date('2026-12-27T10:21:05.115Z');
  const later = new Date('2026-12-27T14:43:15.892Z');
  const carried = markOverdue(actual, c, previous);
  assert.deepEqual(carried.map(i => [i.key, i.overdue]), [['red:1359', false], ['red:1207', true]]);
  assert.deepEqual(carriedRedRefreshPrs(carried), [1359]);
  const unread = mergeState(carried, [], new Set());
  const assessed = markOverdue(unread, c, later, new Set());
  assert.deepEqual(assessed.map(i => [i.key, i.overdue]), [['red:1359', false], ['red:1207', true]]);
  const pending = carriedRedRefreshPrs(assessed);
  assert.deepEqual(pending, [1359]);
  const rendered = renderIssue(assessed, c, [], pending, new Set(pending));
  assert.match(rendered, /\[#1359\].*check refresh pending/);
  assert.match(rendered, /\[#1207\].*\*\*none\*\*/);
  assert.deepEqual(decodeState(rendered).pending, [1359]);
  assert.deepEqual(decodeState(rendered).items, assessed);
  // Historical age-only arithmetic remains exact when no read-provenance filter
  // is requested; current run uses the explicit successful-check set instead.
  assert.equal(markOverdue(carried, c, later)[0].overdue, true);
});
