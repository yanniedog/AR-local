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
                'target_commit': plan['target_commit'], 'previous_commit': PREVIOUS}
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
