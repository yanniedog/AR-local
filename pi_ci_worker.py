"""Fixed NNP, read-only deployment verification phases; never acquires a lease.

Root owns host admission, source replacement and fixed service transitions.
Candidate imports happen only after privilege and read-only mount checks.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import sys
import stat


def boundary(data, candidate):
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    if (os.geteuid() == 0 or status.get('NoNewPrivs', '').strip() != '1'
            or any(int(status.get(key, '-1').strip(), 16) != 0 for key in ('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb'))):
        raise ValueError('read-only verifier requires non-root, NNP and zero capabilities')
    context = Path('/namespace.json'); info = context.lstat()
    if info.st_uid != 0 or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o222 or info.st_size > 4096:
        raise ValueError('fixed root namespace attestation required')
    value = json.loads(context.read_bytes())
    namespaces = {name: Path('/proc/self/ns/' + name).stat().st_ino for name in ('user', 'pid', 'mnt')}
    if (value.get('schema') != 'ar-local-ci-namespace-v1' or os.getuid() != value['uid']
            or os.getgid() != value['gid'] or os.getgroups()
            or namespaces['user'] != value['namespaces']['user']
            or any(namespaces[name] == value['namespaces'][name] for name in ('pid', 'mnt'))
            or Path('/proc/self/cgroup').read_text().strip() != '0::' + value['cgroup']):
        raise ValueError('private PID/mount namespace or faithful host UID mapping is unavailable')
    for root in (Path(data), Path(candidate), Path('/srv/ar-local/AR-local')):
        if not os.statvfs(root).f_flag & os.ST_RDONLY:
            raise ValueError('verifier source and authoritative data must be read-only')


def verify(phase, manifest, manifest_sha256, previous, work):
    # This import path is fixed by the root launcher, never by CI request text.
    boundary('/srv/ar-local/data', '/candidate')
    sys.path.insert(0, '/candidate')
    from contextlib import nullcontext
    from pi_cdr_quality_read_io import require_dropbehind_reads
    # Forward verification keeps the D-027 "required drop-behind snapshot
    # reads" contract (as the activation path does); rollback stays portable.
    with nullcontext() if phase.startswith('rollback') else require_dropbehind_reads():
        return _verify(phase, manifest, manifest_sha256, previous, work)


def genuine_precheck(value, manifest_sha256):
    """One real pre-switch evidence validation (no pytest or source re-audit)."""
    from datetime import datetime,timezone,timedelta
    import importlib.util
    from pi_cdr_quality_activate_evidence import checked,read,sha
    check_spec=importlib.util.spec_from_file_location('genuine_checks','/genuine_checks.py')
    genuine_checks=importlib.util.module_from_spec(check_spec);check_spec.loader.exec_module(genuine_checks)
    if value.get('schema')!='ar-local-quality-genuine-activation-v1' or value.get('authority')!='D-027G':raise ValueError('distinct genuine seal required')
    now=datetime.now(timezone.utc);created=datetime.fromisoformat(value['created_at']);expires=datetime.fromisoformat(value['expires_at'])
    if created.tzinfo is None or expires.tzinfo is None or not created<=now<expires or expires-created>timedelta(hours=6):raise ValueError('genuine activation lifetime invalid')
    evidence=value['evidence']
    # The mounted helper is part of the root-approved installed closure, not a
    # candidate import. Existing producer functions execute as ordinary UID in
    # the already verified read-only native scope.
    spec=importlib.util.spec_from_file_location('genuine_source_binding', '/genuine_source_binding.py')
    helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
    source=helper.verify(checked(evidence['source_binding']),evidence['source_binding']['sha256'],checked(evidence['resources']),evidence['resources']['sha256'],source=value['source_root'],production=value['production_root'],data=value['data_root'],operation=value['operation_root'],target=value['target_commit'],previous=value['previous_commit'])
    binding=read(checked(evidence['source_binding']))
    for k in ('source_files','protected_files','publication_controls','rollback_contract'):
        if binding[k]!=value[k]:raise ValueError('genuine seal differs from actual source binding')
    if binding['python']!=value['verifier_interpreter']:raise ValueError('genuine interpreter differs')
    profile=value.get('qualification_profile','full-public-v1')
    if profile=='local-only-v1':
        if value.get('source_generation_id')!=source['generation_id']:
            raise ValueError('local recovery cannot bind another actual observation')
        genuine_checks.local_code_bundle_checks(read(checked(evidence['local_recovery'])),
            target=value['target_commit'],previous=value['previous_commit'],
            site_target=value['site_target_commit'],site_previous=value['site_previous_commit'],
            generation=source['generation_id'])
    elif profile=='full-public-v1':
        genuine_checks.unchanged_canary_gates(read(checked(evidence['unchanged_canary_gates'])),
            target=value['target_commit'],generation=source['generation_id'],
            snapshot=value['preservation_snapshot_sha256'],completed_at=value['created_at'])
    else:raise ValueError('unrecognized explicit genuine profile')
    producer=read(checked(evidence['producer_review']))
    if (producer.get('result')!='PASS' or producer.get('repository')!='yanniedog/AR-local' or producer.get('merge_commit')!=value['target_commit'] or producer.get('base')!='main' or producer.get('merged') is not True or producer.get('review_dispositions_complete') is not True):raise ValueError('exact producer review binding missing')
    # Actual effective protection/required checks remain mandatory; real ARM
    # rehearsal was bound separately by the root plan, not a mocked CI result.
    genuine_checks.producer_review_checks(producer,value['target_commit'],runtime_checks=set())
    app=read(checked(evidence['app_acceptance']))
    if (app.get('result')!='PASS' or app.get('producer_commit')!=value['target_commit'] or app.get('revision_protocol')!=1 or app.get('candidate_core_sha256')!=source['core_sha256']):raise ValueError('exact genuine app candidate binding missing')
    genuine_checks.merged_pr(genuine_checks.raw(app['pull_request']),'yanniedog/AR-app',app['app_commit'])
    genuine_checks.private_app_payload_checks(app,{'candidate_manifest':binding['candidate_manifest'],'run_date':source['run_date']})
    # D-027 app_binding requires revision/retention and accounting at the
    # exact shipping app, plus actual private-candidate asset acceptance. It does
    # not prescribe a fresh Android build or matrix for every producer update.
    spec=importlib.util.spec_from_file_location('genuine_app','/genuine_app.py')
    financial=importlib.util.module_from_spec(spec);spec.loader.exec_module(financial)
    audit=read(checked(app['headless_audit']))
    financial.validate_headless_reader(audit,manifest=read(checked(binding['candidate_manifest'])),
                                      manifest_sha256=binding['candidate_manifest']['sha256'],app_commit=app['app_commit'])
    if not app.get('reader_binding'):
        raise ValueError('HOLD: actual same-day shipping-reader selection/cache/restart and stale/mixed rejection evidence missing')
    financial.validate_native_phase_chain(app['reader_binding'],app_commit=app['app_commit'],checked=checked)
    financial.validate_reader_refusals(app['reader_binding'],app_commit=app['app_commit'],checked=checked)
    # The owner's local-only profile preserves actual private candidate
    # financial integrity (source reconciliation and shipping-headless metrics)
    # and applicable reader retention, not a new public/native UI release.
    # A supplied exact-candidate native financial finding must never be ignored.
    if app.get('native_financial') is None:
        if profile!='local-only-v1':raise ValueError('HOLD: actual exact candidate native financial evidence required')
    else:
        financial.validate_rate_evidence(read(checked(app['native_financial'])),core_sha256=source['core_sha256'],run_date=source['run_date'])
    return value


def _verify(phase, manifest, manifest_sha256, previous, work):
    from pi_cdr_quality_activate_evidence import read, sha, validate_manifest
    from pi_cdr_quality_activate import protected_files, source_files, git, smoke
    from pi_cdr_quality_runtime_state import require_controls, require_predecessor
    if sha(manifest) != manifest_sha256:
        raise ValueError('root-sealed intent digest differs')
    # A consumed intent remains valid for its own guarded rollback after expiry.
    raw_value=read(manifest)
    if raw_value.get('authority')=='D-027G':
        # Actual source/app admission is performed once before switching. The
        # post/rollback paths retain exact sealed digest, protected source,
        # candidate/predecessor identity, controls and real runtime smoke.
        value=genuine_precheck(raw_value,manifest_sha256) if phase=='pre' else raw_value
        if value.get('schema')!='ar-local-quality-genuine-activation-v1':raise ValueError('invalid genuine manifest')
    else:
        value=raw_value if phase.startswith('rollback') else validate_manifest(manifest,manifest_sha256)
    predecessor = read(previous)
    production = Path('/srv/ar-local/AR-local')
    data = Path('/srv/ar-local/data')
    require_controls(data, value['publication_controls'], value['rollback_contract'])
    if phase == 'rollback-check':
        return {'result': 'PASS', 'phase': phase, 'controls': 'UNCHANGED'}
    if protected_files(data) != value['protected_files']:
        raise ValueError('protected observation changed since sealed canary')
    expected_commit = value['target_commit'] if phase == 'post' else value['previous_commit']
    expected_files = value['source_files'] if phase == 'post' else predecessor['source_files']
    if (git(production, 'rev-parse', 'HEAD') != expected_commit
            or git(production, 'status', '--porcelain', '--untracked-files=no')
            or source_files(production) != expected_files):
        raise ValueError('live tracked source differs from approved predecessor/candidate')
    if phase == 'pre':
        require_predecessor(production, value['rollback_contract'])
    # Every path uses the exact sealed candidate verifier, including rollback.
    smoke(Path(value['source_root']), operation=work, phase=phase,
          commit=value['target_commit'], files=value['source_files'])
    require_controls(data, value['publication_controls'], value['rollback_contract'])
    if protected_files(data) != value['protected_files']:
        raise ValueError('protected observation changed during runtime checks')
    return {'result': 'PASS', 'phase': phase, 'commit': expected_commit,
            'protected_data': 'UNCHANGED', 'publication_controls': 'UNCHANGED'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('pre', 'post', 'rollback-check', 'rollback'))
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--sealed-sha256', required=True)
    args = parser.parse_args(argv)
    result = verify(args.phase, Path('/sealed.json'), args.sealed_sha256, Path('/previous.json'), args.work)
    with (args.work / 'result.json').open('x') as output:
        json.dump(result, output, sort_keys=True); output.flush(); os.fsync(output.fileno())
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({'result': 'FAIL', 'error_type': type(error).__name__}))
        raise SystemExit(2)
