#!/usr/bin/env node
import { execFileSync } from 'node:child_process';
import { progressPullRequest, closeoutSquashMerge } from './lib/pr-branch-sync.mjs';
import { hasGh } from './lib/gh-pr-review-threads.mjs';
import { prepareExplicitCloseout } from './lib/pr-closeout-guard.mjs';

function parseArgs(argv) {
  const out = { pr: null, dryRun: false, enableOnly: false, noSync: false };
  for (let i = 2; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--dry-run') out.dryRun = true;
    else if (a === '--enable-only') out.enableOnly = true;
    else if (a === '--no-sync') out.noSync = true;
    else if (a === '--pr' && argv[i + 1]) out.pr = Number(argv[++i]);
    else if (a.startsWith('--pr=')) out.pr = Number(a.slice(5));
  }
  return out;
}

function main() {
  const args = parseArgs(process.argv);
  if (!hasGh() || !args.pr) { console.error('pr-merge: gh + --pr required'); process.exit(1); }
  let expectedHead;
  try {
    if (args.noSync) {
      expectedHead = execFileSync('git', ['rev-parse', '--verify', 'HEAD^{commit}'], { encoding: 'utf8' }).trim();
    }
    if (prepareExplicitCloseout(args.pr, { dryRun: args.dryRun }).merged) {
      console.log(`PR #${args.pr} already merged`);
      return;
    }
  } catch (error) {
    console.error(`pr-merge: ${error.message}`);
    process.exit(1);
  }
  if (args.enableOnly) {
    const merge = closeoutSquashMerge(args.pr, { dryRun: args.dryRun, expectedHead });
    console.log(`merge ${merge.action}: ${merge.detail}`);
    process.exit(merge.ok ? 0 : merge.exitCode || 1);
  }
  const r = progressPullRequest(args.pr, { dryRun: args.dryRun, syncBranch: !args.noSync, closeout: true, expectedHead });
  if (r.sync && !args.noSync) console.log(`sync ${r.sync.action}: ${r.sync.detail}`);
  if (r.merge) console.log(`merge ${r.merge.action}: ${r.merge.detail}`);
  if (r.blocked) process.exit(r.sync?.exitCode === 2 ? 2 : 1);
  process.exit(r.ok ? 0 : r.merge?.exitCode || 1);
}
main();
