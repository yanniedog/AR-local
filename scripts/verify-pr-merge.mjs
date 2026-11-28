#!/usr/bin/env node
/**
 * Verify promotion and disarming for guarded closeout. Run: node scripts/verify-pr-merge.mjs
 */
import { disarmNativeAutoMerge } from './lib/pr-merge.mjs';
import { strict as check } from 'node:assert';
import { prepareExplicitCloseout } from './lib/pr-closeout-guard.mjs';

function fixture(overrides = {}) {
  const calls = [];
  return {
    calls,
    read: (args) => args[0] === 'repo' ? { defaultBranchRef: { name: 'release' } } :
      { number: 42, state: 'OPEN', baseRefName: 'release', isDraft: true, autoMergeRequest: null, ...overrides },
    run: (...args) => { calls.push(args); return { status: 0 }; },
  };
}
for (const overrides of [{ baseRefName: 'main' }, { state: 'CLOSED' },
  { number: 43 }, { isDraft: null }]) {
  const f = fixture(overrides);
  check.throws(() => prepareExplicitCloseout(42, f));
  check.equal(f.calls.length, 0);
}
const missingBase = fixture();
check.throws(() => prepareExplicitCloseout(42, { ...missingBase, read: () => ({}) }));
check.equal(missingBase.calls.length, 0);
for (const options of [{ dryRun: true }, { isDraft: false }, { state: 'MERGED' }]) {
  const f = fixture(options);
  prepareExplicitCloseout(42, { ...f, dryRun: options.dryRun });
  check.equal(f.calls.length, 0);
}
const f = fixture();
prepareExplicitCloseout(42, f);
check.equal(f.calls.length, 1);
check.deepEqual(f.calls[0].slice(0, 2), ['gh', ['pr', 'ready', '42']]);
check.throws(() => prepareExplicitCloseout(42, {
  ...fixture(), run: () => ({ status: 1, stderr: 'denied' }),
}), /denied/);

const armed = fixture({ autoMergeRequest: { enabledAt: '2026-11-28T15:42:12Z' } });
prepareExplicitCloseout(42, armed);
check.deepEqual(armed.calls.map(call => call[1]), [
  ['pr', 'merge', '42', '--disable-auto'],
  ['pr', 'ready', '42'],
], 'standing auto-merge is disabled before promotion');
const disarmed = fixture();
disarmNativeAutoMerge(42, disarmed);
check.equal(disarmed.calls.length, 0, 'disarming an unarmed PR needs no mutation');
check.throws(() => disarmNativeAutoMerge(42, { ...armed,
  run: () => ({ status: 1, stderr: 'disable rejected' }),
}), /disable rejected/);
console.log('verify-pr-merge: pass');
