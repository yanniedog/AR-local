#!/usr/bin/env node
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { PRODUCT_CI_WORKFLOWS, getApplicableProductCi, pathMatches } from './lib/pr-product-ci-policy.mjs';
import { readProductCi, evaluateProductCi, latestProductRun, readApiPages } from './lib/pr-product-ci.mjs';
import { readRequiredCi, readMergeCi, readUniversalCheck } from './lib/pr-ci-readiness.mjs';
import { mergePullRequest, readReviewWindow } from './lib/pr-merge.mjs';
import { progressPullRequest } from './lib/pr-branch-sync.mjs';

const head = 'a'.repeat(40), base = 'b'.repeat(40);
const repository = 'owner/repo';
const workflow = PRODUCT_CI_WORKFLOWS.find((item) => item.name === 'app-ci');
const meta = { number: 42, state: 'open', headSha: head, baseSha: base, baseRef: 'main',
  headRef: 'feature', headRepository: repository, repository, changedFiles: 1 };
const pr = { number: 42, state: 'open', changed_files: 1, head: { sha: head, ref: 'feature', repo: { full_name: repository } },
  base: { sha: base, ref: 'main', repo: { full_name: repository } } };
const run = { id: 10, run_attempt: 1, workflow_id: 20, path: workflow.path,
  run_started_at: '2026-10-12T01:00:00Z',
  event: 'pull_request', head_sha: head, head_branch: 'feature', repository: { full_name: repository },
  head_repository: { full_name: repository }, pull_requests: [], status: 'completed', conclusion: 'success' };
const jobs = workflow.jobs.map((name, index) => ({ id: index + 1, name, run_id: run.id, head_sha: head,
  status: 'completed', conclusion: 'success' }));
const evaluate = (observed = {}, selected = workflow) => evaluateProductCi({ meta, workflows: [selected],
  observations: { [selected.path]: { run, jobs, ...observed } } });
assert.equal(evaluate().failed, false);
assert.equal(evaluate().pending, false);
assert.equal(evaluate({ run: undefined }).pending, true, 'missing workflow blocks');
for (const status of ['queued', 'in_progress', 'waiting', 'requested', 'pending']) {
  assert.equal(evaluate({ run: { ...run, status } }).pending, true, `${status} blocks`);
}
for (const conclusion of ['failure', 'cancelled', 'skipped', 'neutral', 'timed_out', 'action_required', null]) {
  assert.equal(evaluate({ run: { ...run, conclusion } }).failed, true, `${conclusion} blocks`);
}
assert.equal(evaluate({ jobs: jobs.slice(1) }).failed, true, 'missing expected job blocks despite successful workflow');
assert.equal(evaluate({ jobs: [...jobs, jobs[0]] }).failed, true, 'ambiguous duplicate jobs block');
assert.equal(evaluate({ jobs: jobs.map((job) => ({ ...job, head_sha: base })) }).failed, true, 'jobs from another head block');
assert.equal(evaluate({ jobs: jobs.map((job) => ({ ...job, run_id: 9 })) }).failed, true, 'jobs from another run block');
assert.equal(evaluate({ jobs: [{ ...jobs[0], conclusion: 'skipped' }, ...jobs.slice(1)] }).failed, true);

const identified = { ...workflow, id: 20 };
for (const wrong of [{ workflow_id: 21 }, { path: 'other.yml' }, { event: 'push' }, { head_sha: base },
  { repository: { full_name: 'attacker/repo' } }, { head_repository: { full_name: 'attacker/repo' } },
  { head_branch: 'other' }, { pull_requests: [{ number: 43 }] }]) {
  assert.equal(latestProductRun([{ ...run, ...wrong }], meta, identified), undefined, 'untrusted workflow source rejected');
}
assert.equal(latestProductRun([run, { ...run, id: 11, status: 'queued' }], meta, identified).id, 11);
assert.equal(latestProductRun([run, { ...run, run_attempt: 2, status: 'queued' }], meta, identified).run_attempt, 2);
assert.equal(latestProductRun([{ ...run, id: 11 }, { ...run, run_attempt: 2, status: 'queued' }], meta, identified).id, 10,
  'a rerun of an older run cannot hide behind a newer successful run');
assert.equal(latestProductRun([{ ...run, id: 11 }, { ...run, run_attempt: 2, conclusion: 'failure',
  run_started_at: '2026-10-12T02:00:00Z' }], meta, identified).conclusion, 'failure');
for (const ref of ['main', 'refs/heads/feature', 'refs/pull/42/merge', head, 'feature/with@sign']) {
  assert.equal(latestProductRun([{ ...run, path: `${workflow.path}@${ref}` }], meta, identified)?.id, run.id,
    `documented ref-qualified workflow path accepted: ${ref}`);
}
for (const path of [`${workflow.path}.other@main`, `${workflow.path}/other@main`, `other/${workflow.path}@main`,
  ...['', '@', '/main', 'main/', 'refs//main', '.hidden', 'refs/.hidden', 'main.lock', 'main.',
    'main..other', 'main@{1}', 'main branch', 'main\n', 'main\\other', 'main[1]', 'main?', 'main:', 'main\x7f']
    .map((ref) => `${workflow.path}@${ref}`)]) {
  assert.equal(latestProductRun([{ ...run, path }], meta, identified), undefined, `invalid path/ref rejected: ${JSON.stringify(path)}`);
}

assert.deepEqual(getApplicableProductCi(['README.md']), []);
assert.throws(() => getApplicableProductCi([{}]), /Invalid changed-file/);
assert.throws(() => getApplicableProductCi([null]), /Invalid changed-file/);
assert.deepEqual(getApplicableProductCi(['app_payload.py']).map((item) => item.name), ['app-ci']);
assert.deepEqual(getApplicableProductCi(['app_payload_secure_upload.py']).map((item) => item.name), ['app-ci', 'app-data-service-ci']);
assert.deepEqual(getApplicableProductCi(['firebase/functions/package-lock.json']).map((item) => item.name), ['Firebase functions CI']);
assert.deepEqual(getApplicableProductCi(['.github/workflows/firebase-functions-ci.yml']).map((item) => item.name), ['Firebase functions CI', 'pr-closeout-ci']);
assert.equal(getApplicableProductCi([{ filename: 'docs/moved.md', previous_filename: 'cdr_daily.py' }])[0].name, 'app-ci');
assert.equal(getApplicableProductCi(['scripts/lib/pr-required-gate.mjs'])[0].name, 'pr-closeout-ci');
for (const file of ['deploy/pi/ar-local-ingest-watchdog.service', 'dashboard/app.js', 'scripts/check.py', 'cdr_domain/models.py', 'cdr_pipeline/stage.py']) {
  assert.ok(getApplicableProductCi([file]).some((item) => item.name === 'app-ci'), `${file} requires full product suite`);
}
assert.equal(pathMatches('nested/cdr_daily.py', 'cdr_*.py'), false);
assert.throws(() => pathMatches('a', '!**'), /Unsupported/);
assert.throws(() => pathMatches('a.py', 'a\\.py'), /Unsupported/);
assert.equal(pathMatches('fileXpy', 'file.py'), false, 'literal dots are escaped');

// Every PR workflow needs an intentional classification. Adding a new product
// workflow must update the required policy instead of silently making it advisory.
const advisoryWorkflowPaths = new Set([
  '.github/workflows/gemini-review.yml',
  '.github/workflows/pr-bot-feedback-check.yml',
  '.github/workflows/pr-bot-presence-gate.yml',
  '.github/workflows/pr-bot-spreadsheet.yml',
  '.github/workflows/pr-closeout-monitor.yml',
]);
function hasPullRequestTrigger(source) {
  const cleaned = `${source.replace(/\r/g, '').replace(/^\s*#.*$/gm, '')}\n`;
  const on = cleaned.match(/^(?:on|'on'|"on"):[ \t]*([^\n]*)(?:\n((?:[ \t][^\n]*\n|\n)*))?/m);
  if (!on) return false;
  const inline = on[1].split('#')[0];
  if (/(?:^|[\[\{,\s'"])pull_request(?:$|[\]\}:,\s'"])/.test(inline)) return true;
  const block = on[2] || '';
  const indentation = block.match(/^( +)\S/m)?.[1] || '  ';
  return new RegExp(`^${indentation}(?:pull_request|'pull_request'|"pull_request")\\s*:`, 'm').test(block);
}
function unclassifiedPrWorkflows(entries) {
  const productPaths = new Set(PRODUCT_CI_WORKFLOWS.map((item) => item.path));
  return entries.filter((item) => hasPullRequestTrigger(item.source) &&
    !productPaths.has(item.path) && !advisoryWorkflowPaths.has(item.path)).map((item) => item.path);
}
const workflowDirectory = new URL('../.github/workflows/', import.meta.url);
const workflowInventory = fs.readdirSync(workflowDirectory).filter((name) => /\.ya?ml$/.test(name))
  .map((name) => ({ path: `.github/workflows/${name}`, source: fs.readFileSync(new URL(name, workflowDirectory), 'utf8') }));
assert.deepEqual(unclassifiedPrWorkflows(workflowInventory), [], 'Every pull_request workflow must be registered as product CI or explicitly advisory/reporting');
const futureWorkflow = '.github/workflows/firebase-ci.yaml';
for (const trigger of ['on:\n  pull_request:\n    paths: [firebase/**]\n', 'on: [push, pull_request]\n', "'on': pull_request\n"]) {
  assert.deepEqual(unclassifiedPrWorkflows([{ path: futureWorkflow, source: `${trigger}jobs:\n  test:\n    runs-on: ubuntu-latest\n` }]), [futureWorkflow]);
}
assert.equal(hasPullRequestTrigger('on:\n  workflow_dispatch:\n    inputs:\n      pull_request:\n        type: string\njobs:\n'), false);
assert.equal(hasPullRequestTrigger('on:\n  pull_request_target:\n  pull_request_review:\njobs:\n'), false);
assert.ok(getApplicableProductCi([futureWorkflow]).some((item) => item.name === 'pr-closeout-ci'));

// Guard policy drift with the real workflow triggers, not test-only copies.
const reporterSource = fs.readFileSync(new URL('../.github/workflows/pr-bot-feedback-check.yml', import.meta.url), 'utf8');
const reporterNames = reporterSource.match(/^\s+workflows: \[([^\]]+)\]/m)?.[1].split(',').map((name) => name.trim()) || [];
for (const expected of PRODUCT_CI_WORKFLOWS) {
  assert.ok(reporterNames.includes(expected.name), `${expected.name} completion must refresh the required gate`);
  const source = fs.readFileSync(new URL(`../${expected.path}`, import.meta.url), 'utf8');
  const declaredName = source.match(/^name:\s*(.+)$/m)?.[1].trim();
  assert.equal(declaredName, expected.name, `${expected.path} declared workflow name must match the CI policy and completion trigger`);
  for (const event of ['pull_request', 'push']) {
    const section = source.split(new RegExp(`^  ${event}:`, 'm'))[1]?.split(/^\S|^  [a-z_]+:/m)[0];
    assert.ok(section, `${expected.name} has ${event} trigger`);
    const paths = section.split('paths:')[1];
    assert.ok(paths, `${expected.name} has paths policy`);
    const actual = [...paths.matchAll(/'([^']+)'/g)].map((match) => match[1]);
    assert.deepEqual(actual.sort(), [...expected.paths].sort(), `${expected.name} ${event} path policy drift`);
  }
}

function fixture(overrides = {}) {
  const calls = [];
  let prReads = 0;
  const api = (endpoint) => {
    calls.push(endpoint);
    if (overrides.api) {
      const value = overrides.api(endpoint, calls);
      if (value !== undefined) return value;
    }
    if (endpoint === `repos/${repository}`) return { full_name: repository, default_branch: 'main' };
    if (endpoint === `repos/${repository}/pulls/42`) {
      prReads += 1;
      return structuredClone(prReads > 1 && overrides.finalPr ? overrides.finalPr : overrides.pr || pr);
    }
    if (endpoint.includes('/pulls/42/files?')) return [{ filename: 'cdr_daily.py' }];
    if (endpoint.endsWith('/actions/workflows/app-ci.yml')) return { id: 20, path: workflow.path, name: workflow.name };
    if (endpoint.includes('/actions/workflows/20/runs?')) return { workflow_runs: overrides.runs || [run], total_count: overrides.runs?.length ?? 1 };
    if (endpoint.includes('/actions/runs/10/jobs?')) return { jobs, total_count: jobs.length };
    if (endpoint.endsWith('/actions/runs/10')) return overrides.refreshedRun || run;
    throw new Error(`Unexpected request: ${endpoint}`);
  };
  return { api, calls };
}
const read = (overrides = {}) => readProductCi(42, { repository, ...fixture(overrides) });
assert.equal(read().ok, true);
assert.equal(read().failed, false);
assert.equal(read().pending, false);
const qualifiedRun = { ...run, path: `${workflow.path}@refs/pull/42/merge` };
assert.equal(read({ runs: [qualifiedRun], refreshedRun: qualifiedRun }).failed, false);
assert.equal(read({ runs: [qualifiedRun], refreshedRun: qualifiedRun }).pending, false);
assert.equal(read({ runs: [] }).pending, true);
assert.equal(read({ runs: [{ ...run, status: 'in_progress', conclusion: null }], refreshedRun: { ...run, status: 'in_progress', conclusion: null } }).pending, true);
assert.equal(read({ refreshedRun: { ...run, run_attempt: 2, status: 'queued', conclusion: null } }).pending, true);
assert.equal(read({ pr: { ...pr, changed_files: 2 } }).ok, false, 'truncated files fail closed');
assert.equal(read({ pr: { ...pr, state: 'closed' } }).ok, false);
assert.equal(read({ pr: { ...pr, base: { ...pr.base, ref: 'feature-base' } } }).ok, false);
assert.equal(read({ finalPr: { ...pr, head: { ...pr.head, sha: base } } }).pending, true, 'head changes during read block');
assert.equal(read({ finalPr: { ...pr, base: { ...pr.base, sha: head } } }).pending, true, 'base changes during read block');
assert.equal(read({ api: () => { throw new Error('API unavailable'); } }).ok, false);
assert.equal(readProductCi(42, { repository, ...fixture(), expectedHeadSha: base }).ok, false);

// The same workflow/job/pagination/rerun rules apply under explicit merged policy.
const mergeSha = 'c'.repeat(40);
const mergedPr = { ...pr, state: 'closed', merged: true, merged_at: '2026-11-02T01:00:00Z', merge_commit_sha: mergeSha };
const readMerged = (overrides = {}) => readProductCi(42, { repository,
  ...fixture({ pr: mergedPr, ...overrides }), expectedHeadSha: head, expectedMergeSha: mergeSha });
{
  const merged = readMerged();
  assert.deepEqual([merged.ok, merged.pending, merged.failed], [true, false, false], 'merged success is exclusive');
  assert.equal(merged.workflowRuns[0].runAttempt, 1);
}
for (const changes of [{ merged: false }, { merged_at: null }, { state: 'open' },
  { merge_commit_sha: head }, { head: { ...pr.head, sha: base } }]) {
  assert.equal(readMerged({ pr: { ...mergedPr, ...changes } }).ok, false);
}
assert.equal(readMerged({ pr: { ...mergedPr, changed_files: 2 } }).ok, false);
{
  const rerun = readMerged({ refreshedRun: { ...run, run_attempt: 2, status: 'queued', conclusion: null } });
  assert.deepEqual([rerun.pending, rerun.failed], [true, false], 'queued merged rerun is pending, not failed');
}
assert.equal(readMerged({ runs: [{ ...run, run_attempt: 2, conclusion: 'failure' }],
  refreshedRun: { ...run, run_attempt: 2, conclusion: 'failure' } }).failed, true);
assert.equal(readMerged({ runs: [{ ...run, workflow_id: 999 }] }).pending, true);
assert.equal(readMerged({ api: (endpoint) => endpoint.includes('/jobs?') ?
  { jobs: jobs.map((job) => ({ ...job, head_sha: base })), total_count: jobs.length } : undefined }).failed, true);
assert.equal(readMerged({ finalPr: { ...mergedPr, merge_commit_sha: head } }).ok, false);

// Workflow A can rerun while workflow B's jobs are read. Revalidating A before
// reading B misses the change even though the PR's head and base remain stable.
function multiWorkflowRead(change) {
  const second = PRODUCT_CI_WORKFLOWS.find((item) => item.name === 'app-data-service-ci');
  const secondRun = { ...run, id: 30, workflow_id: 21, path: second.path };
  let secondJobsRead = false;
  const f = fixture({ api: (endpoint) => {
    if (endpoint.includes('/pulls/42/files?')) return [{ filename: 'app_payload_secure_upload.py' }];
    if (endpoint.endsWith(`/actions/workflows/${second.path.split('/').pop()}`)) return { ...second, id: 21 };
    if (endpoint.includes('/actions/workflows/21/runs?')) return { workflow_runs: [secondRun], total_count: 1 };
    if (endpoint.includes('/actions/runs/30/jobs?')) {
      secondJobsRead = true;
      return { jobs: second.jobs.map((name, id) => ({ id: id + 30, name, run_id: 30,
        head_sha: head, status: 'completed', conclusion: 'success' })), total_count: second.jobs.length };
    }
    if (endpoint.endsWith('/actions/runs/30')) return secondRun;
    if (secondJobsRead && change && endpoint.endsWith('/actions/runs/10')) return change.id === run.id ? change : run;
    if (secondJobsRead && change && endpoint.includes('/actions/workflows/20/runs?')) {
      return { workflow_runs: change.id === run.id ? [change] : [run, change], total_count: change.id === run.id ? 1 : 2 };
    }
    return undefined;
  } });
  return { result: readProductCi(42, { repository, api: f.api }), calls: f.calls };
}
const multipleGreen = multiWorkflowRead();
assert.ok(multipleGreen.result.ok && !multipleGreen.result.pending && !multipleGreen.result.failed);
assert.ok(multipleGreen.calls.indexOf(`repos/${repository}/actions/runs/10`) >
  multipleGreen.calls.findIndex((endpoint) => endpoint.includes('/actions/runs/30/jobs?')),
  'all selected runs are revalidated only after the complete job snapshot');
for (const change of [{ ...run, run_attempt: 2, status: 'queued', conclusion: null },
  { ...run, run_attempt: 2, conclusion: 'failure' }, { ...run, conclusion: 'failure' },
  { ...run, id: 12, status: 'in_progress', conclusion: null }]) {
  const snapshot = multiWorkflowRead(change).result;
  assert.ok(snapshot.ok && snapshot.pending, 'a rerun, failure, or new run during another workflow read blocks success');
}

const many = Array.from({ length: 300 }, (_, index) => ({ filename: `docs/${index}.md` }));
many.push({ filename: 'cdr_daily.py' });
const paged = fixture({ pr: { ...pr, changed_files: many.length }, finalPr: { ...pr, changed_files: many.length },
  api: (endpoint) => endpoint.includes('/files?') ? many.slice((Number(new URLSearchParams(endpoint.split('?')[1]).get('page')) - 1) * 100,
    Number(new URLSearchParams(endpoint.split('?')[1]).get('page')) * 100) : undefined });
assert.equal(readProductCi(42, { repository, api: paged.api }).checks.length, 1, 'path past GitHub 300-file trigger limit still requires CI');
assert.equal(paged.calls.filter((endpoint) => endpoint.includes('/files?')).length, 4);
const hundred = Array.from({ length: 100 }, () => ({}));
assert.equal(readApiPages((endpoint) => endpoint.endsWith('page=1') ? { jobs: hundred, total_count: 101 } : { jobs: [{}], total_count: 101 }, 'jobs', 'jobs').length, 101);
assert.throws(() => readApiPages(() => ({ jobs: [], total_count: 1 }), 'jobs', 'jobs'), /Incomplete/);
assert.throws(() => readApiPages(() => hundred, 'files', null, { maxPages: 2 }), /Pagination limit/);

const requiredOutput = (checks) => ({ status: 0, stdout: JSON.stringify(checks) });
const bot = { id: 100, name: 'bot-feedback-gate', head_sha: head, app: { id: 15368, slug: 'github-actions' },
  status: 'completed', conclusion: 'success', external_id: `ar-local-required:42:${head}`,
  details_url: `https://github.com/${repository}/actions/runs/100` };
const botOptions = { repository, headSha: head, api: () => ({ check_runs: [bot], total_count: 1 }) };
assert.equal(readRequiredCi(42, { ...botOptions, api: () => ({ check_runs: [], total_count: 0 }), run: () => requiredOutput([]) }).pending, true, 'missing universal check never passes');
const requiredSuccess = readRequiredCi(42, { ...botOptions, run: () => requiredOutput([{ name: 'bot-feedback-gate', bucket: 'pass' }]) });
assert.ok(requiredSuccess.ok && !requiredSuccess.pending && !requiredSuccess.failed);
assert.equal(readRequiredCi(42, { ...botOptions, api: () => ({ check_runs: [{ ...bot, conclusion: 'skipped' }] }), run: () => requiredOutput([]) }).failed, true);
const duplicateCustom = [100, 101].map((id) => ({ name: 'bot-feedback-gate', bucket: 'pass', workflow: '', link: `https://github.com/${repository}/actions/runs/${id}` }));
assert.equal(readRequiredCi(42, { ...botOptions, api: () => ({ check_runs: [bot, { ...bot, id: 101, status: 'in_progress' }] }),
  run: () => requiredOutput(duplicateCustom) }).pending, true, 'custom check duplicates retain trusted API producer identity');
assert.equal(readUniversalCheck(42, { ...botOptions, api: () => ({ check_runs: [{ ...bot, app: { id: 999, slug: 'attacker' } }] }) }).bucket, 'pending');
assert.equal(readUniversalCheck(42, { ...botOptions, api: () => ({ check_runs: [{ ...bot, external_id: `ar-local-required:43:${head}` }] }) }).bucket, 'pending');
for (const external_id of [undefined, null, '', 'unrelated-reporter', '123', `ar-local-required:42:${base}`]) {
  const foreign = { ...bot, id: 101, external_id };
  assert.equal(readUniversalCheck(42, { ...botOptions, api: () => ({ check_runs: [foreign] }) }).bucket, 'pending',
    'generic Actions app/name alone cannot satisfy the local reporter identity');
  assert.equal(readUniversalCheck(42, { ...botOptions, api: () => ({ check_runs: [bot, foreign] }) }).id, bot.id,
    'newer unrelated checks cannot supersede the exact reporter');
  assert.equal(readUniversalCheck(42, { ...botOptions, api: () => ({ check_runs: [{ ...bot, conclusion: 'failure' }, foreign] }) }).bucket, 'fail');
}
const ciGreen = { ok: true, ...meta, pending: false, failed: false, pendingNames: [], failedNames: [], checks: [] };
const currentView = { number: 42, state: 'OPEN', headRefOid: head, baseRefOid: base, baseRefName: 'main' };
const mergedRead = { readProduct: () => ciGreen, read: () => currentView,
  api: botOptions.api, run: () => requiredOutput([{ name: 'bot-feedback-gate', bucket: 'pass' }]) };
const mergedSuccess = readMergeCi(42, mergedRead);
assert.ok(mergedSuccess.ok && !mergedSuccess.pending && !mergedSuccess.failed);
assert.equal(readMergeCi(42, { ...mergedRead, api: () => ({ check_runs: [{ ...bot, conclusion: 'failure' }] }) }).failed, true);
assert.equal(readMergeCi(42, { ...mergedRead, read: () => ({ ...currentView, headRefOid: base }) }).pending, true);
assert.equal(readMergeCi(42, { ...mergedRead, readProduct: () => ({ ...ciGreen, pending: true, pendingNames: ['payload'] }) }).pending, true);

// Replay the ready timestamp and stale passing gate observed on AR-local #1196.
const reviewPr = {
  number: 1196, state: 'open', draft: false, auto_merge: null,
  created_at: '2026-11-28T15:42:12Z', updated_at: '2026-11-28T19:04:59Z',
  head: { sha: '25b4af7eddc4c361d9d1d12c5679eb4f4576f2bd' },
  base: { sha: 'ffb86da144d1987121098176ab021820388692f7', ref: 'main' },
};
const ready = { event: 'ready_for_review', created_at: '2026-11-28T19:00:40Z' };
const gate = { name: 'bot-feedback-gate', appId: 15368, bucket: 'pass',
  firstObservedAt: '2026-11-28T16:26:41Z', startedAt: '2026-11-28T19:01:07Z' };
const reviewCi = { repository: 'yanniedog/AR-local', headSha: reviewPr.head.sha,
  baseSha: reviewPr.base.sha, baseRef: reviewPr.base.ref, checks: [gate] };
const reviewEvidence = new Map([
  ['pulls/1196', reviewPr],
  ['issues/1196/timeline', [
    ready, { event: 'reviewed', state: 'commented', submitted_at: '2026-11-28T19:04:58Z' },
  ]],
  ['issues/1196/events', [ready]],
  ['pulls/1196/comments', [{ updated_at: '2026-11-28T19:04:59Z' }]],
]);
const reviewReads = [];
const reviewApi = (endpoint) => {
  const path = endpoint.replace('repos/yanniedog/AR-local/', '').split('?')[0];
  reviewReads.push(path);
  assert.ok(reviewEvidence.has(path), endpoint);
  return reviewEvidence.get(path);
};
const readyAt = Date.parse(ready.created_at);
assert.equal(readReviewWindow(1196, reviewCi, { api: reviewApi, now: readyAt + 599_999 }), false);
assert.deepEqual(reviewReads, ['pulls/1196', 'issues/1196/timeline', 'issues/1196/events']);
assert.throws(() => readReviewWindow(1196, reviewCi, {
  api: reviewApi, now: readyAt + 600_000, readGate: () => gate,
}), /current lifecycle and review feedback/, 'a passing gate older than a review cannot close out the PR');

for (const blocked of [{ ...ciGreen, pending: true }, { ...ciGreen, failed: true }, { ok: false, error: 'denied' }]) {
  let mutations = 0;
  const outcome = mergePullRequest(42, { readCi: () => blocked, disarm: () => {},
    run: () => { mutations += 1; return { status: 0 }; } });
  assert.equal(outcome.ok, false);
  assert.equal(mutations, 0, 'pending/failed/error CI cannot invoke merge');
}
const closeoutSteps = [];
const closeoutOptions = { readCi: () => { closeoutSteps.push('CI'); return ciGreen; },
  disarm: () => closeoutSteps.push('disarm'),
  reviewWindow: () => { closeoutSteps.push('review'); return true; } };
assert.equal(mergePullRequest(42, { ...closeoutOptions, expectedHead: head, run: (_, args) => {
  closeoutSteps.push('merge');
  assert.deepEqual(args, ['api', '--method', 'PUT', `repos/${repository}/pulls/42/merge`,
    '-f', 'merge_method=squash', '-f', `sha=${head}`]);
  return { status: 0, stdout: JSON.stringify({ merged: true, sha: head }) };
} }).ok, true);
assert.deepEqual(closeoutSteps, ['disarm', 'CI', 'review', 'merge']);
closeoutSteps.length = 0;
const doNotMerge = () => { throw new Error('must not merge'); };
assert.match(mergePullRequest(42, { ...closeoutOptions, expectedHead: 'f'.repeat(40),
  reviewWindow: doNotMerge, run: doNotMerge }).stderr, /differs from PR head/);
assert.deepEqual(closeoutSteps, ['disarm', 'CI']);
closeoutSteps.length = 0;
assert.equal(mergePullRequest(42, { ...closeoutOptions, reviewWindow: () => false, run: doNotMerge }).exitCode, 2);
assert.deepEqual(closeoutSteps, ['disarm', 'CI']);
assert.equal(mergePullRequest(42, { ...closeoutOptions, dryRun: true, disarm: doNotMerge, run: doNotMerge }).ok, true);
assert.equal(mergePullRequest(42, { ...closeoutOptions, disarm: () => { throw new Error('disable rejected'); },
  run: doNotMerge }).stderr, 'disable rejected');
const branchSteps = [];
const updated = progressPullRequest(42, {
  fetchMeta: () => ({ number: 42, mergeStateStatus: 'BEHIND', autoMergeRequest: bot }),
  disarm: () => branchSteps.push('disarm'),
  updateBranch: () => {
    branchSteps.push('update');
    return { ok: true, action: 'updated', detail: 'updated', exitCode: 0 };
  },
  merge: () => branchSteps.push('merge'),
});
assert.equal(updated.ok, false);
assert.equal(updated.sync.exitCode, 2);
assert.deepEqual(branchSteps, ['disarm', 'update'], 'disarm before updating, then park until fresh CI');
console.log('verify-pr-product-ci: pass (missing/pending/failed CI, identities, pagination, reruns, races, scopes and merge pinning)');
