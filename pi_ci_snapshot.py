"""Read-only hosted verification evidence, without Git fetch or remote shell text."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import time
from concurrent.futures import ThreadPoolExecutor

import pi_ci_release as release
from pi_ci_activate import (PRODUCTION, SITE, STATE, RUNTIME, PROFILE_UNITS, MANAGER_WATCHDOGS_OFF,
                            check_profile, properties, require_manager_watchdogs_off, local_readback)


class _AcceptancePending(ValueError):
    """The activation worker publishes current.json before finalization proves restoration."""


def snapshot():
    deadline = time.monotonic() + 75

    def guard():
        if time.monotonic() >= deadline:
            raise RuntimeError('read-only snapshot deadline reached')

    profile = release.read(RUNTIME)
    check_profile(profile)
    pointer = STATE / 'accepted/current.json'
    try:
        pointer.lstat()
    except FileNotFoundError:
        # Commissioned runtime (profile and queue closure verified) before the
        # first accepted activation. Distinct from OBSERVED, so check_snapshot()
        # never treats it as an accepted deployment.
        return dict(schema='ar-local-ci-snapshot-v1', result='COMMISSIONED_NOT_ACCEPTED',
                    effective_profile_verified=True, acceptance='NONE')
    # Re-sample the whole observation when publication crosses a read. A missing
    # or incomplete terminal proof must never yield success or a cached result.
    retries = 20
    for attempt in range(retries + 1):
        guard()
        current = release.read(pointer)
        try:
            result = _observe(current, guard)
            if release.read(pointer) == current:
                guard()
                return result
        except _AcceptancePending:
            if attempt == retries:
                raise
        except (ValueError, FileNotFoundError):
            if release.read(pointer) == current:
                raise
        if attempt == retries:
            raise ValueError('accepted release changed during verification')
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))


def _observe(current, guard):
    if (current.get('schema') != 'ar-local-ci-accepted-v1'
            or not release.COMMIT.fullmatch(str(current.get('commit', '')))
            or not release.HEX.fullmatch(str(current.get('release_sha256', '')))):
        raise ValueError('accepted immutable release receipt unavailable')
    descriptor = release.read(STATE / 'accepted' / (current['release_sha256'] + '.json'), current['release_sha256'])
    if descriptor.get('commit') != current['commit']:
        raise ValueError('accepted source identity differs')
    plan = current.get('plan')
    if not isinstance(plan, str) or not release.HEX.fullmatch(plan):
        raise ValueError('accepted release lacks exact terminal plan')
    try:
        completed = release.read(STATE / 'completed' / (plan + '.json'))
    except (FileNotFoundError, json.JSONDecodeError) as error:
        raise _AcceptancePending('independent terminal restoration proof is unavailable') from error
    if (completed.get('plan') != plan or completed.get('result') != 'PASS'
            or completed.get('accepted_release_sha256') != current['release_sha256']
            or completed.get('restored_timers') is not True):
        raise _AcceptancePending('independent terminal restoration proof is unavailable')
    local=current.get('qualification_profile')=='local-only-v1'
    code={name:row['sha256'] for name,row in descriptor['files'].items() if not name.startswith('.git/')}
    if local:
        local_readback(PRODUCTION,current['commit'],code,guard)
    else:
        # Full public immutable verification remains unchanged.
        release.verify_tree(PRODUCTION,descriptor,guard)
    website={}
    if current.get('acceptance')=='POST_SWITCH_D027G_VERIFIED':
        digest=current.get('website_release_sha256','')
        if not release.HEX.fullmatch(digest) or completed.get('accepted_website_sha256')!=digest:raise ValueError('genuine website terminal receipt differs')
        site_descriptor=release.read(STATE/'accepted'/(digest+'.json'),digest)
        if site_descriptor.get('commit')!=current.get('site_commit'):raise ValueError('accepted website commit differs')
        if local:
            site_code={name:row['sha256'] for name,row in site_descriptor['files'].items() if not name.startswith('.git/')}
            local_readback(SITE,current['site_commit'],site_code,guard)
        else:release.verify_tree(SITE,site_descriptor,guard)
        profile=current.get('qualification_profile','full-public-v1')
        if profile not in ('full-public-v1','local-only-v1') or completed.get('qualification_profile','full-public-v1')!=profile:raise ValueError('accepted qualification profile differs')
        website={'site_commit':current['site_commit'],'qualification_profile':profile}
    with ThreadPoolExecutor(max_workers=4) as pool:
        units = dict(zip(PROFILE_UNITS, pool.map(lambda unit: properties(
            unit, state_fields(unit)), PROFILE_UNITS)))
    guard()
    code = {name: row['sha256'] for name, row in descriptor['files'].items() if not name.startswith('.git/')}
    canonical = json.dumps(code, sort_keys=True, separators=(',', ':')).encode()
    watchdogs = require_manager_watchdogs_off()
    guard()
    return dict(schema='ar-local-ci-snapshot-v1', result='OBSERVED', commit=current['commit'],
                source_files_sha256=hashlib.sha256(canonical).hexdigest(), immutable_source_verified=not local, local_tracked_source_verified=local,
                effective_profile_verified=True, units=units, manager_watchdogs=watchdogs,
                acceptance=current.get('acceptance', 'NOT_ASSESSED'),
                last_plan=current.get('plan'), public_payload='SEPARATE_HTTP_VERIFICATION_REQUIRED',**website)


def check_snapshot(value, expected_commit, *, qualification_profile=None):
    """Client-side fail-closed transport validation; does not grant approval."""
    if (not isinstance(value, dict) or value.get('schema') != 'ar-local-ci-snapshot-v1'
            or value.get('result') != 'OBSERVED' or value.get('commit') != expected_commit
            or (not (value.get('qualification_profile')=='local-only-v1' and value.get('immutable_source_verified') is False and value.get('local_tracked_source_verified') is True) if qualification_profile=='local-only-v1' else value.get('immutable_source_verified') is not True)
            or value.get('effective_profile_verified') is not True
            or value.get('manager_watchdogs') != MANAGER_WATCHDOGS_OFF
            or not release.HEX.fullmatch(str(value.get('source_files_sha256', '')))
            or set(value.get('units', {})) != set(PROFILE_UNITS)):
        raise ValueError('restricted deployment snapshot is incomplete or differs from expected commit')
    for unit, state in value['units'].items():
        if set(state) != set(state_fields(unit)) or state['LoadState'] != 'loaded':
            raise ValueError('incomplete native unit state')
        if unit in ('ar-local-dashboard.service', 'ar-local-daily.timer') and state['ActiveState'] != 'active':
            raise ValueError('dashboard or mandatory natural ingest timer is inactive')
    return value


def state_fields(unit):
    common = ('LoadState', 'ActiveState', 'SubState')
    return (*common, 'Result', 'MainPID') if unit.endswith('.service') else common
