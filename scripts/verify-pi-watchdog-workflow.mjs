/** Execute the actual workflow guard bodies: missing verification must be red. */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

const workflow = readFileSync(new URL('../.github/workflows/pi-deploy-watchdog.yml', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
function stepBody(name) {
  const step = workflow.split('      - name: ').find((part) => part.startsWith(name + '\n'));
  assert.ok(step, 'Missing guard step: ' + name);
  const body = step.split('        run: |\n')[1];
  assert.ok(body, 'Missing guard body');
  return body.split('\n').map((line) => line.replace(/^          /, '')).join('\n');
}
let bash = 'bash';
if (process.platform === 'win32') {
  const git = spawnSync('git', ['--exec-path'], { encoding: 'utf8' });
  assert.equal(git.status, 0);
  bash = path.resolve(git.stdout.trim(), '../../..', 'bin/bash.exe');
}
const directory = mkdtempSync(path.join(tmpdir(), 'ar-watchdog-guard-'));
try {
  const summary = path.join(directory, 'summary.md');
  const run = (name, values = {}) => spawnSync(bash, ['--noprofile', '--norc', '-c', stepBody(name)], {
    cwd: directory, encoding: 'utf8', timeout: 10_000,
    env: { ...process.env, GITHUB_STEP_SUMMARY: summary.replaceAll('\\', '/'), ...values },
  });
  const configure = workflow.indexOf('      - name: Configure SSH for Pi\n');
  assert.ok(configure >= 0 && configure < workflow.indexOf('      - name: Verify Pi deploy\n'));
  for (const name of ['Fail verification (Pi SSH not configured)',
    'Fail verification (Tailscale OAuth missing for hosted runner)']) {
    const result = run(name);
    assert.ok(workflow.indexOf('      - name: ' + name + '\n') < configure,
      'Configuration guards must run before SSH setup queries the Tailscale network map');
    assert.equal(result.status, 1, result.error?.message || result.stderr);
    assert.match(result.stdout, /::error::Pi deployment was not verified/);
    assert.match(readFileSync(summary, 'utf8'), /not verified/);
  }
  for (const exit of ['1', '2', '', 'unknown']) {
    assert.equal(run('Fail on drift or unhealthy runtime', { VERIFY_EXIT: exit }).status, 1);
  }
  assert.equal(run('Fail on drift or unhealthy runtime', { VERIFY_EXIT: '0' }).status, 0);
  const output = path.join(directory, 'result').replaceAll('\\', '/');
  for (const [values, stage, code] of [
    [{ SSH_MISSING: 'failure', SSH_CONFIGURED: 'false' }, 'ssh_config', '1'],
    [{ SSH_MISSING: 'failure', SSH_CONFIGURED: 'false', TS_CONFIGURED: 'false' }, 'ssh_and_tailscale_config', '1'],
    [{ TS_MISSING: 'failure', TS_CONFIGURED: 'false' }, 'tailscale_config', '1'],
    [{ VERIFY_EXIT: '0', OUTCOME_EXIT: '1' }, 'incomplete', '1'],
    [{ VERIFY_EXIT: '0' }, 'incomplete', '1'],
    [{ VERIFY_EXIT: '0', OUTCOME_EXIT: '0' }, 'verify', '0'],
    [{ VERIFY_EXIT: '3', OUTCOME_EXIT: '3' }, 'verify', '3'],
  ]) {
    const result = run('Record watchdog exit for incident reconcile', {
      GITHUB_OUTPUT: output, NEEDS_TS: 'true', SSH_CONFIGURED: 'true', TS_CONFIGURED: 'true',
      VERIFY_EXIT: '', OUTCOME_EXIT: '', SSH_MISSING: 'skipped', TS_MISSING: 'skipped', ...values,
    });
    assert.equal(result.status, 0, result.error?.message || result.stderr);
    assert.equal(readFileSync(path.join(directory, 'watchdog-exit.txt'), 'utf8'), `${code}\nstage=${stage}\n`);
    assert.ok(readFileSync(output, 'utf8').endsWith(`stage=${stage}\nexit=${code}\n`));
  }
  assert.match(workflow, /scripts\/pi_deploy_cloud_incident\.py/);
  assert.match(workflow, /reconcile-incident:/);
  assert.match(workflow, /issues:\s*write/);
  assert.match(workflow, /group:\s*pi-deploy-watchdog/);
  assert.match(workflow, /cancel-in-progress:\s*false/);
  assert.match(workflow, /Record watchdog exit for incident reconcile/);
  assert.doesNotMatch(workflow, /pi_deploy_verify\.py --deploy|systemctl (start|restart|enable)/);
  console.log('Pi watchdog guards: missing configuration and failed verification fail; verified result passes');
} finally {
  const target = path.resolve(directory);
  assert.ok(target.startsWith(path.resolve(tmpdir()) + path.sep) && path.basename(target).startsWith('ar-watchdog-guard-'));
  rmSync(target, { recursive: true, force: true });
}
