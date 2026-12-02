/**
 * PR branch freshness and guarded squash closeout (WORKFLOW.md step 7).
 */
import { spawnSync } from 'node:child_process';
import { disarmNativeAutoMerge, mergePullRequest } from './pr-merge.mjs';
import { ghJson } from './gh-pr-review-threads.mjs';

const GH_TIMEOUT_MS = 120_000;
const PR_VIEW_FIELDS =
  'number,state,headRefName,baseRefName,mergeable,mergeStateStatus,autoMergeRequest';

export function classifyBranchState(meta) {
  const ms = meta?.mergeStateStatus || 'UNKNOWN';
  const mergeable = meta?.mergeable;
  if (ms === 'DIRTY' || mergeable === 'CONFLICTING') {
    return {
      status: 'conflict',
      behind: false,
      canUpdate: false,
      detail: 'merge conflict — rebase onto origin/main and resolve before merge',
    };
  }
  if (ms === 'BEHIND') {
    return {
      status: 'behind',
      behind: true,
      canUpdate: true,
      detail: 'branch behind base — update with gh pr update-branch or rebase origin/main',
    };
  }
  if (ms === 'BLOCKED' && mergeable === 'MERGEABLE') {
    return {
      status: 'blocked',
      behind: false,
      canUpdate: true,
      detail: 'merge blocked (checks or branch protection) — may need branch update',
    };
  }
  if (ms === 'CLEAN' || ms === 'UNSTABLE' || mergeable === 'MERGEABLE') {
    return {
      status: 'current',
      behind: false,
      canUpdate: false,
      detail: 'branch up to date with base (or mergeable)',
    };
  }
  return {
    status: 'unknown',
    behind: false,
    canUpdate: true,
    detail: `merge state ${ms} — try gh pr update-branch if checks require fresh base`,
  };
}

export function fetchPrMergeMeta(prNumber) {
  const view = ghJson(['pr', 'view', String(prNumber), '--json', PR_VIEW_FIELDS]);
  if (view.state !== 'OPEN') {
    throw new Error(`PR #${prNumber} is not open (state=${view.state})`);
  }
  return view;
}

function ghUpdateBranch(prNumber, { dryRun = false } = {}) {
  const args = ['pr', 'update-branch', String(prNumber)];
  if (dryRun) {
    return { ok: true, stdout: `gh ${args.join(' ')}`, stderr: '', exitCode: 0 };
  }
  const r = spawnSync('gh', args, { encoding: 'utf8', timeout: GH_TIMEOUT_MS });
  if (r.error?.code === 'ETIMEDOUT') {
    return { ok: false, stdout: '', stderr: `gh timed out after ${GH_TIMEOUT_MS}ms`, exitCode: 1 };
  }
  if (r.error) {
    return { ok: false, stdout: '', stderr: r.error.message, exitCode: 1 };
  }
  return {
    ok: r.status === 0,
    stdout: (r.stdout || '').trim(),
    stderr: (r.stderr || '').trim(),
    exitCode: r.status ?? 1,
  };
}

export function updatePrBranch(prNumber, { dryRun = false, force = false } = {}) {
  const meta = fetchPrMergeMeta(prNumber);
  const state = classifyBranchState(meta);
  if (state.status === 'conflict') {
    return {
      ok: false,
      action: 'blocked',
      detail: state.detail,
      headRefName: meta.headRefName,
      exitCode: 2,
    };
  }
  if (!force && !state.canUpdate) {
    return {
      ok: true,
      action: 'skipped',
      detail: state.detail,
      headRefName: meta.headRefName,
      exitCode: 0,
    };
  }
  const result = ghUpdateBranch(prNumber, { dryRun });
  if (!result.ok) {
    const hint =
      /merge conflict|conflict/i.test(result.stderr)
        ? 'resolve conflicts locally: git fetch && git rebase origin/main && push'
        : 'try local rebase: git fetch && git checkout <branch> && git rebase origin/main && git push';
    return {
      ok: false,
      action: 'failed',
      detail: result.stderr || result.stdout || `gh pr update-branch exit ${result.exitCode}`,
      hint,
      headRefName: meta.headRefName,
      exitCode: result.exitCode || 1,
    };
  }
  return {
    ok: true,
    action: dryRun ? 'skipped' : 'updated',
    detail: dryRun ? result.stdout : 'branch update requested (GitHub will rebase/merge base into head)',
    headRefName: meta.headRefName,
    exitCode: 0,
  };
}

export function closeoutSquashMerge(prNumber, { dryRun = false, expectedHead } = {}) {
  const result = mergePullRequest(prNumber, { dryRun, expectedHead });
  if (!result.ok) {
    return {
      ok: false,
      action: result.exitCode === 2 ? 'pending' : 'failed',
      detail: result.stderr || result.stdout || `gh pr merge exit ${result.exitCode}`,
      exitCode: result.exitCode || 1,
    };
  }
  return {
    ok: true,
    action: dryRun ? 'skipped' : 'merged',
    detail: dryRun ? result.stdout : `squash merged at ${result.stdout}`,
    exitCode: 0,
  };
}

export function progressPullRequest(prNumber, { dryRun = false, syncBranch = true, closeout = true, expectedHead,
  fetchMeta = fetchPrMergeMeta, updateBranch = updatePrBranch, merge = closeoutSquashMerge, disarm = disarmNativeAutoMerge } = {}) {
  const meta = fetchMeta(prNumber);
  if (meta.autoMergeRequest && !dryRun) disarm(prNumber);
  const state = classifyBranchState(meta);
  const out = {
    prNumber,
    headRefName: meta.headRefName,
    branchState: state,
    sync: null,
    merge: null,
    blocked: false,
    ok: true,
  };
  if (state.status === 'conflict') {
    out.blocked = true;
    out.ok = false;
    return out;
  }
  if (syncBranch && (state.behind || state.status === 'blocked' || state.status === 'unknown')) {
    out.sync = updateBranch(prNumber, { dryRun, force: state.behind });
    if (!out.sync.ok) {
      out.blocked = true;
      out.ok = false;
      return out;
    }
    if (out.sync.action === 'updated') {
      out.blocked = true;
      out.ok = false;
      out.sync.exitCode = 2;
      out.sync.detail += '; recheck CI on the updated head before enabling merge';
      return out;
    }
  } else if (syncBranch) {
    out.sync = { ok: true, action: 'skipped', detail: state.detail, exitCode: 0 };
  }
  if (closeout) {
    out.merge = merge(prNumber, { dryRun, expectedHead });
    if (!out.merge.ok) out.ok = false;
  }
  return out;
}

export function gateBranchFreshMeta(meta) {
  const state = classifyBranchState(meta);
  if (state.status === 'conflict') {
    return {
      id: 'branch-fresh',
      pass: false,
      detail: state.detail,
      action: `Resolve conflicts on ${meta.headRefName}; npm run pr:update-branch -- --pr ${meta.number} after fix`,
    };
  }
  if (state.behind) {
    return {
      id: 'branch-fresh',
      pass: false,
      detail: state.detail,
      action: `npm run pr:update-branch -- --pr ${meta.number}`,
    };
  }
  return {
    id: 'branch-fresh',
    pass: true,
    detail: state.detail || 'Branch current with base',
  };
}

export function gateNoNativeAutoMerge(meta) {
  const disarmed = meta?.autoMergeRequest === null;
  return {
    id: 'native-auto-merge',
    pass: disarmed,
    detail: disarmed ? 'No standing native auto-merge request' : 'Native auto-merge is enabled or its state is unavailable',
    action: disarmed ? undefined : `npm run pr:merge -- --pr ${meta?.number} --no-sync`,
  };
}
