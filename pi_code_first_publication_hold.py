"""Code-first producer publication quarantine; no release permit in this revision.

The durable owner marker is required for activation, but its absence cannot
permit egress: every reviewed writer on the actual Pi is fail closed. A later
separately approved and protected change must commission a real one-shot
publication permit and reader-controlled release. No environment override.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
from pathlib import Path

PI_ROOT = Path('/srv/ar-local')
HOLD_FILE = PI_ROOT / 'data/state/code-first-publication-hold.json'
OWNER_SHA = 'a60da795fcfe52d74e30c1a2b2249a1aab0dc4e009e0d8a977b00b606b00104f'
BASE = 'ee228406164b228ab1b0512c70228d6a62af6ba3'
PREVIOUS = '868b2e56075426c59add6ce45184605ae78d96bf'


def code_first(plan):
    return plan.get('owner_scope_authorization', {}).get('sha256') == OWNER_SHA


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate publication hold field')
        value[key] = item
    return value


# Exact continuation of the real 1 January code-first qualification. This is
# not a general control-state waiver; the original canary and reader stay intact.
CONTINUATION_QUALIFIED = 'c7200548a7cff1043228942975743068bd40ea89'
_CONT_ORIGINAL_SHA = '3872c5abb59246b0c7f914214a5f0f06611709e3e834644be3733564ddec292a'
_CONT_CANARY_SHA = '1bfb8b6d9b48ad71c1a0e6b5a05851808414d56266618778611c8f8397bbc7cb'
_CONT_QUEUE_SHA = 'a0f21d075d68ec31edc7aecb4d65dbcec6b79b144eb32a5cef9b09e41c878196'
_CONT_APP_SHA = 'd83cf668d3679f8225bedeaf49f7775a98e90438e3baa193d138ba50713c78b9'
_CONT_HOLD_SHA = '2eca554e5933e6e721e0213a2109e78f4ab713873a703d58e163cdb7e3a3ca17'
_CONT_RETRY = 'app-payload-retries/95049bed04d096182d591fc5118a0da9c7609c33e68f7eba5ba78c69b7df16e3.json'
_CONT_BEFORE = {'bytes':380,'sha256':'cc9c84a867198d54ccdaff00dd15d7a5e219bdd95310f478f40cfb4792cdd965'}
_CONT_AFTER = {'bytes':380,'sha256':'333d3ed99c16c5d963c9e822c77cf8e225a36d2695a04c8974a3a799f87f54cb'}
_CONT_JOURNAL = {'invocation_id':'ef98feacb8774a39929214f8ae7016e2','bytes':6409,
                 'sha256':'e1268ce1feae4697aff95744b9a6d31760f3dae94b3cf2b37a36cc9ca7f26e98'}
_CONT_PATHS = {'pi_cdr_quality_local_upgrade.py','pi_code_first_publication_hold.py',
               'scripts/lib/pr-product-ci-policy.mjs','.github/workflows/arm64-pi-upgrade-rehearsal.yml'}


def _need(value, message):
    if not value:
        raise ValueError(message)


def qualification_plan(plan):
    """Return the original exact qualified plan only for this sealed continuation."""
    ref = plan.get('code_first_continuation')
    if ref is None:
        return plan
    from pi_cdr_quality_local_checkout import private_read
    root = Path(plan['operation_root']).parent
    _need(root.is_absolute() and root.resolve()==root and root.stat().st_uid==os.geteuid() and not root.stat().st_mode&0o077,
          'exact private continuation operation parent differs')
    path = root / 'evidence/code-first-control-continuation.json'
    original_path = root / ('local-upgrade-'+_CONT_ORIGINAL_SHA+'.json')
    _need(code_first(plan) and isinstance(ref,dict) and set(ref)=={'path','sha256'} and ref['path']==str(path)
          and re.fullmatch('[0-9a-f]{64}',ref['sha256']) and path.resolve()==path
          and path.stat().st_uid==os.geteuid() and not path.stat().st_mode&0o077,'exact private continuation reference differs')
    old = private_read(original_path,_CONT_ORIGINAL_SHA)
    target = plan.get('target_commit','')
    _need(re.fullmatch('[0-9a-f]{40}',target) and target!=CONTINUATION_QUALIFIED
          and old['target_commit']==CONTINUATION_QUALIFIED and old['app']['sha256']==_CONT_APP_SHA
          and old['publication_hold']['sha256']==_CONT_HOLD_SHA,'exact original code-first receipt differs')
    expected = {'schema':'ar-local-code-first-control-continuation-v1','qualified_target':CONTINUATION_QUALIFIED,
                'successor_target':target,'original_plan':{'path':str(original_path),'sha256':_CONT_ORIGINAL_SHA},
                'original_canary':{'path':str(root/'operation/canary.json'),'sha256':_CONT_CANARY_SHA},
                'original_queue':{'path':str(root/'operation/canary-queue.json'),'sha256':_CONT_QUEUE_SHA},
                'original_app':old['app'],'publication_hold':old['publication_hold'],
                'retry_delta':{'path':_CONT_RETRY,'before':_CONT_BEFORE,'after':_CONT_AFTER,'journal':_CONT_JOURNAL}}
    _need(private_read(path,ref['sha256'])==expected,'actual narrow continuation receipt differs')
    allowed={'schema','target_commit','source_root','ci','dispositions'}
    _need(plan.get('schema') in ('ar-local-owner-local-upgrade-v1','ar-local-owner-local-activation-v1')
          and all(plan.get(k)==v for k,v in old.items() if k not in allowed)
          and plan['source_root']==str(root/'continuation-producer')
          and plan['dispositions']=={'path':str(root/'continuation-producer/docs/evidence/cdr-quality-20260912/historical-dispositions.json'),
                                    'sha256':old['dispositions']['sha256']},'continuation changes original owner/qualification scope')
    return old


def continuation_state(plan, source, operation, canary):
    """Derive current source/control bindings without rewriting the original canary."""
    import pi_cdr_quality_activate as D
    from pi_cdr_quality_runtime_state import control_state
    old = qualification_plan(plan)
    files = D.source_files(source)
    if old is plan:
        _need(files==canary['source_files'],'actual source/protected observation changed')
        return files,canary['publication_controls']
    old_source=Path(old['source_root'])
    _need(D.sha(operation/'canary.json')==_CONT_CANARY_SHA and D.sha(operation/'canary-queue.json')==_CONT_QUEUE_SHA
          and D.clean_commit(old_source)==CONTINUATION_QUALIFIED and D.git(old_source,'rev-parse','HEAD^{tree}')=='d04d9c940b3da866fd8e2565bebe734d3ccfecf4'
          and D.source_files(old_source)==canary['source_files'],'original genuine qualification/source changed')
    D.git(source,'merge-base','--is-ancestor',CONTINUATION_QUALIFIED,plan['target_commit'])
    changed={k for k in set(files)|set(canary['source_files']) if files.get(k)!=canary['source_files'].get(k)}
    _need(changed==_CONT_PATHS and set(D.git(source,'diff','--name-only',CONTINUATION_QUALIFIED,plan['target_commit']).splitlines())==_CONT_PATHS,
          'continuation changes qualified audit/builder/product source')
    controls={**canary['publication_controls'],'files':dict(canary['publication_controls']['files'])}
    _need(controls['files'].get(_CONT_RETRY)==_CONT_BEFORE and canary['rollback_contract']['queue_compatible'] is True,
          'original exact retry/rollback boundary differs')
    controls['files'][_CONT_RETRY]=_CONT_AFTER
    data=PI_ROOT/'data'
    _need(control_state(data)==controls,'current controls differ beyond exact terminal sidecar retry delta')
    retry=(data/'state'/_CONT_RETRY).read_bytes()
    value=json.loads(retry,object_pairs_hook=_unique)
    _need(len(retry)==_CONT_AFTER['bytes'] and hashlib.sha256(retry).hexdigest()==_CONT_AFTER['sha256']
          and value.get('source_key')==Path(_CONT_RETRY).stem and value.get('status')=='held'
          and value.get('reason')=='sidecar_partial' and value.get('attempts')==4 and value.get('cooldown_seconds')==21600,
          'actual terminal retry bookkeeping/cooldown differs')
    log=subprocess.run(['/usr/bin/journalctl','--no-pager','-o','cat','_SYSTEMD_INVOCATION_ID='+_CONT_JOURNAL['invocation_id']],
                       capture_output=True,timeout=10,check=False)
    _need(log.returncode==0 and len(log.stdout)==_CONT_JOURNAL['bytes'] and hashlib.sha256(log.stdout).hexdigest()==_CONT_JOURNAL['sha256']
          and all(log.stdout.count(marker)==1 for marker in (b'"job_id": "af3606ec9e184db0a56aaa9ef9983c86"',
             b'tag=app-payload-2027-01-01 existing_assets=10 new_assets=0',b'tag=app-payload-latest existing_assets=987 new_assets=0',
             b'publish finished run_date=2027-01-01',b'"publication_retry": "sidecar_partial"')),
          'actual terminal same-alias retry journal proof differs')
    return files,controls


def _read_bound_hold(plan):
    ref = plan.get('publication_hold')
    if not isinstance(ref, dict) or set(ref) != {'path', 'sha256'} or ref['path'] != str(HOLD_FILE):
        raise ValueError('exact code-first publication hold reference missing')
    if HOLD_FILE.resolve() != HOLD_FILE or any(p.is_symlink() for p in (HOLD_FILE, *HOLD_FILE.parents)):
        raise ValueError('publication hold path traverses a symlink')
    fd = os.open(HOLD_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.geteuid() or st.st_mode & 0o077 or not 0 < st.st_size <= 4096:
            raise ValueError('owner-private publication hold custody differs')
        raw = os.read(fd, 4097)
        after = os.fstat(fd)
        latest = HOLD_FILE.lstat()
        shape = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mode, x.st_uid, x.st_nlink, x.st_mtime_ns)
        if shape(st) != shape(after) or shape(after) != shape(latest) or len(raw) != st.st_size or hashlib.sha256(raw).hexdigest() != ref['sha256']:
            raise ValueError('publication hold changed or differs from sealed bytes')
    finally:
        os.close(fd)
    h = json.loads(raw, object_pairs_hook=_unique)
    expected = {'schema': 'ar-local-code-first-publication-hold-v1', 'status': 'HELD',
                'owner_decision_sha256': OWNER_SHA, 'base_qualified_target': BASE,
                'target_commit': qualification_plan(plan)['target_commit'], 'previous_commit': PREVIOUS}
    if (set(h) != set(expected) | {'public_index_sha256', 'public_head_tag', 'public_rolling_manifest_sha256'} or
            any(h.get(k) != v for k, v in expected.items()) or
            not re.fullmatch(r'[0-9a-f]{64}', h.get('public_index_sha256', '')) or
            not re.fullmatch(r'[0-9a-f]{64}', h.get('public_rolling_manifest_sha256', '')) or
            not re.fullmatch(r'app-payload-\d{4}-\d{2}-\d{2}-r\d{6}', h.get('public_head_tag', ''))):
        raise ValueError('publication hold scope or retained public head differs')
    return ref, h


def require_bound_hold(plan):
    return _read_bound_hold(plan)[0]


def verify_public_head(plan):
    """Read the actual retained public index/head under the activation lease.

    Fixed public HTTPS, no token/key lookup, redirects or publisher invocation.
    Each request has a whole-transfer and subprocess deadline. The final index
    read rules out a selected-head transition during the manifest observations.
    """
    from app_payload_revisions_state import validate_index, validate_manifest, revision_tag, bundle_sha256
    _, held = _read_bound_hold(plan)
    delivery = 'https://ar-app-data.jkokavec.workers.dev/v1/release/'
    rolling_tag = 'app-payload-latest'
    index_path = rolling_tag + '/dates-index.json'

    def fetch(path):
        result = subprocess.run(['/usr/bin/curl', '--silent', '--show-error', '--fail',
                                 '--proto', '=https', '--connect-timeout', '8', '--max-time', '15',
                                 '--max-filesize', '1048576', delivery + path],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=18, check=False)
        if result.returncode or not 0 < len(result.stdout) <= 1048576:
            raise ValueError('retained public head readback unavailable')
        return result.stdout

    digest = lambda raw: hashlib.sha256(raw).hexdigest()
    index_raw = fetch(index_path)
    if digest(index_raw) != held['public_index_sha256']:
        raise ValueError('retained public index changed during code-first hold')
    index = json.loads(index_raw, object_pairs_hook=_unique)
    validate_index(index, repo='yanniedog/AR-local')
    day = index['latest_date']
    head = index['revision_heads'][day]
    tag = revision_tag(day, head['revision'])
    if tag != held['public_head_tag']:
        raise ValueError('retained public selected head changed during code-first hold')
    selected_raw = fetch(tag + '/manifest.json')
    selected = json.loads(selected_raw, object_pairs_hook=_unique)
    validate_manifest(selected)
    if (digest(selected_raw) != head['manifest_sha256'] or selected.get('tag') != tag or
            selected.get('run_date') != day or bundle_sha256(selected) != head['bundle_sha256']):
        raise ValueError('retained public selected manifest differs')
    rolling_raw = fetch(rolling_tag + '/manifest.json')
    rolling = json.loads(rolling_raw, object_pairs_hook=_unique)
    validate_manifest(rolling)
    if (digest(rolling_raw) != held['public_rolling_manifest_sha256'] or
            rolling.get('run_date') != day or bundle_sha256(rolling) != head['bundle_sha256']):
        raise ValueError('retained public rolling alias differs')
    if fetch(index_path) != index_raw or require_bound_hold(plan) != plan['publication_hold']:
        raise ValueError('retained public index or hold changed during readback')
    return {'status': 'VERIFIED_RETAINED_PUBLIC_HEAD', 'index_sha256': digest(index_raw),
            'head_tag': tag, 'manifest_sha256': digest(selected_raw),
            'rolling_manifest_sha256': digest(rolling_raw), 'bundle_sha256': head['bundle_sha256']}


def publication_held():
    # Source-level default deny on this exact deployed Pi, including actual
    # detached worktrees and backfill sources importing the production code.
    # Missing/removed/invalid owner marker cannot turn the hold into permission.
    return os.name == 'posix' and (Path(__file__).resolve().is_relative_to(PI_ROOT) or (PI_ROOT / 'AR-local').exists())


def require_publication_allowed():
    if publication_held():
        raise RuntimeError('CODE_FIRST_PUBLICATION_HELD: separate protected one-shot and shipping-reader release required')


def require_gh_read_or_publication(args):
    # Actual callers use fixed argv. Only explicitly read-only shapes bypass
    # the publication gate; unknown or write-capable commands fail closed.
    words = list(args)
    if words[:2] in (['release', 'view'], ['release', 'list'], ['release', 'download'], ['auth', 'status'], ['auth', 'token']):
        return
    if words and words[0] == 'api':
        if '--method' in words:
            pos = words.index('--method')
            method = words[pos + 1] if pos + 1 < len(words) else ''
        elif '-X' in words:
            pos = words.index('-X')
            method = words[pos + 1] if pos + 1 < len(words) else ''
        else:
            method = 'GET'
        write_flags = {'-f', '-F', '--field', '--raw-field', '--input', '-X', '--method'}
        # The actual explicit GET/HEAD method is read-only, but field/input
        # flags can turn implicit GET into POST; deny any such combination.
        if method in ('GET', 'HEAD') and not any(w in write_flags - {'-X', '--method'} or w.startswith(('-f', '-F', '--field=', '--raw-field=', '--input=', '--method=', '-X')) and w not in ('-X', '--method') for w in words):
            return
    require_publication_allowed()
