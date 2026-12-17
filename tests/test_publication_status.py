import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import publication_status as status
from app_payload_revisions_github import GitHubRevisionStore
from app_payload_revisions_state import RevisionError
from app_payload_secure_upload import secure_upload
from release_transport import encrypt_transport
from tests.test_app_payload_revisions import DAY, REPO, MemoryStore, build_payload, publish

KEY = bytes(range(32))


class WireStore(GitHubRevisionStore):
    def __init__(self, objects):
        super().__init__(REPO, gh='technical-gh')
        self.objects = objects
        self.writes = []

    def read_wire_url(self, url, limit=status.LIMIT):
        raw = self.objects.get(url)
        if raw is not None and len(raw) > limit + 72:
            raise ValueError('oversized public response')
        return raw

    def _run(self, args, **kwargs):
        def runner(command, **kwargs):
            path = Path(command[4]);raw = path.read_bytes()
            self.objects[self.url(command[3], path.name)] = raw
            self.writes.append(path.name)
            return SimpleNamespace(returncode=0)
        return secure_upload([self.gh, *args], runner=runner)


@pytest.fixture
def publication(tmp_path, monkeypatch):
    key = tmp_path / 'key';key.write_text(KEY.hex())
    monkeypatch.setenv('AR_LOCAL_PAYLOAD_KEY_FILE', str(key))
    build_payload(tmp_path / 'payload')
    private = MemoryStore();revision = publish(tmp_path, private)
    raw = (revision.archive_dir / 'manifest.json').read_bytes()
    private.objects[(status.TAG, 'manifest.json')] = raw
    store = WireStore({private.url(tag, name): encrypt_transport(body, KEY)
                       for (tag, name), body in private.objects.items()})
    return store, raw


def test_dated_retry_requires_its_exact_index_head_before_receipt(publication):
    store, manifest = publication
    expected = json.loads(manifest)
    altered = {**expected, 'generated_at': '2026-05-19T18:00:00Z'}
    with pytest.raises(ValueError, match='historical revision changed'):
        status.publish(store, manifest, expected_dated=altered)
    assert not store.writes
    status.publish(store, manifest, expected_dated=expected)
    assert store.writes == [status.NAME]


def test_publisher_authenticates_then_hosted_check_requires_no_key(publication, monkeypatch):
    store, manifest = publication
    receipt = status.publish(store, manifest)
    assert set(receipt) == {'schema_version', 'run_date', 'revision', 'assets'}
    assert store.writes == [status.NAME]
    monkeypatch.delenv('AR_LOCAL_PAYLOAD_KEY_FILE')
    monkeypatch.setattr('app_payload_secure_upload.publication_key', lambda: pytest.fail('host accessed key'))
    monkeypatch.setattr('app_payload_revisions_github.GitHubRevisionStore', lambda *a, **kw: store)
    assert status.check(DAY)['publication_current']
    assert not status.check('2026-05-20')['publication_current']


def test_identical_verified_retry_does_not_clobber_receipt(publication):
    store, manifest = publication
    receipt = status.publish(store, manifest)
    assert status.publish(store, manifest) == receipt
    assert store.writes == [status.NAME]
    del store.objects[store.url(status.TAG, status.NAME)]
    assert status.publish(store, manifest) == receipt
    assert store.writes == [status.NAME, status.NAME]


def listing(args, names, *, failed=False):
    if args[1:3] == ['release', 'view']:
        return SimpleNamespace(returncode=0)
    assert args[1] == 'api' and '--slurp' not in args
    assets = [dict(id=i, name=name) for i, name in enumerate(names, 1)]
    if '--paginate' in args:
        output = '\n'.join(json.dumps(assets[i:i+100]) for i in range(0, len(assets), 100)) or '[]'
    else:
        output = json.dumps(dict(id=1, tag_name=status.TAG, assets=assets))
    return SimpleNamespace(returncode=int(failed), stdout=output)


@pytest.mark.parametrize('changed', [False, True])
def test_matching_alias_is_authenticated_without_replacement(publication, tmp_path, monkeypatch, changed):
    import app_payload
    from app_payload_publish import publish_payload
    store, raw = publication
    live = json.loads(raw)
    archive = tmp_path / 'state' / 'revisions' / DAY / 'r000001'
    names = [entry['name'] for entry in live['files'].values()]
    for name in names:
        store.objects[store.url(status.TAG, name)] = store.objects[store.url(live['tag'], name)]
    status.publish(store, raw)
    if changed:
        store.objects[store.url(status.TAG, 'manifest.json')] = encrypt_transport(raw + b' ', KEY)
    def view(args, **kwargs):
        return listing(args, names)
    monkeypatch.setattr(app_payload, '_gh_available', lambda: 'technical-gh')
    monkeypatch.setattr(app_payload, '_gh_authed', lambda _: True)
    monkeypatch.setattr(app_payload, '_live_manifest_status', lambda *_: ('present', live))
    monkeypatch.setattr(app_payload.subprocess, 'run', view)
    monkeypatch.setattr('app_payload_revisions_github.GitHubRevisionStore', lambda *args, **kw: store)
    if changed:
        with pytest.raises(RevisionError, match='alias changed'):
            publish_payload(archive, repo=REPO)
    else:
        assert publish_payload(archive, repo=REPO)
    assert store.writes == [status.NAME]


@pytest.mark.parametrize('failure', ['unknown', 'exhausted'])
def test_unsafe_inventory_stops_before_alias_upload(publication, tmp_path, monkeypatch, failure):
    import app_payload
    from app_payload_publish import publish_payload
    store, _ = publication
    archive = tmp_path / 'state' / 'revisions' / DAY / 'r000001'

    def view(args, **kwargs):
        return listing(args, [f'asset-{i}' for i in range(1000)], failed=failure == 'unknown')

    monkeypatch.setattr(app_payload, '_gh_available', lambda: 'technical-gh')
    monkeypatch.setattr(app_payload, '_gh_authed', lambda _: True)
    monkeypatch.setattr(app_payload.subprocess, 'run', view)
    monkeypatch.setattr('app_payload_revisions_github.GitHubRevisionStore', lambda *a, **kw: store)
    with pytest.raises(RevisionError, match='capacity' if failure == 'exhausted' else 'listing failed'):
        publish_payload(archive, repo=REPO)
    assert store.writes == []


@pytest.mark.parametrize('fault', [None, 'moved-head', 'missing-immutable', 'wrong-route'])
def test_full_rolling_v1_publishes_only_verified_manifest(publication, tmp_path, monkeypatch, fault):
    import app_payload
    from app_payload_publish import publish_payload

    store, raw = publication
    manifest = json.loads(raw)
    archive = tmp_path / 'state' / 'revisions' / DAY / 'r000001'
    controls = ['manifest.json', 'manifest-v2.json', 'dates-index.json', status.NAME]
    names = controls + [f'retained-{i}' for i in range(996)]
    uploads = []
    index = store.url(status.TAG, 'dates-index.json')
    core = manifest['files']['core']
    if fault == 'missing-immutable':
        del store.objects[core['url']]
    if fault == 'wrong-route':
        core['url'] = store.url(status.TAG, core['name'])
        revised = json.dumps(manifest).encode()
        (archive / 'manifest.json').write_bytes(revised)
        store.objects[store.url(manifest['tag'], 'manifest.json')] = encrypt_transport(revised, KEY)
        current = json.loads(store.read(status.TAG, 'dates-index.json'))
        from app_payload_revisions_state import digest
        current['revision_heads'][DAY]['manifest_sha256'] = digest(revised)
        store.objects[index] = encrypt_transport(json.dumps(current).encode(), KEY)

    def runner(args, **kwargs):
        if args[1:3] == ['release', 'upload']:
            assert args[3] == status.TAG and '--clobber' in args
            paths = [Path(arg) for arg in args[4:args.index('--repo')]]
            assert [p.name for p in paths] == ['manifest.json']
            uploads.append(paths[0].name)
            store.objects[store.url(status.TAG, 'manifest.json')] = paths[0].read_bytes()
            return SimpleNamespace(returncode=0)
        return listing(args, names)

    def guard():
        if fault == 'moved-head':
            del store.objects[index]

    monkeypatch.setattr(app_payload, '_gh_available', lambda: 'technical-gh')
    monkeypatch.setattr(app_payload, '_gh_authed', lambda _: True)
    monkeypatch.setattr(app_payload, '_live_manifest_status', lambda *_: ('missing', None))
    monkeypatch.setattr(app_payload, '_update_release_title', lambda *_: None)
    monkeypatch.setattr(app_payload.subprocess, 'run', runner)
    monkeypatch.setattr('app_payload_revisions_github.GitHubRevisionStore', lambda *a, **kw: store)
    monkeypatch.setattr('app_payload_v2_archive.GitHubRevisionStore', lambda *a, **kw: store)
    if fault:
        with pytest.raises(ValueError, match='index|asset|immutable'):
            publish_payload(archive, repo=REPO, pre_promotion_guard=guard)
        assert not uploads and not store.writes
    else:
        assert publish_payload(archive, repo=REPO, pre_promotion_guard=guard)
        assert uploads == ['manifest.json'] and store.writes == [status.NAME]
        assert store.read(status.TAG, 'manifest.json', require_encrypted=True) == raw


def test_replacement_does_not_need_an_extra_asset_slot():
    from app_payload_publication_listing import check_release_capacity
    full = {f'asset-{i}' for i in range(999)} | {'manifest.json'}
    check_release_capacity(status.TAG, full, {'asset-1', 'manifest.json'})
    with pytest.raises(RevisionError, match='capacity'):
        check_release_capacity(status.TAG, full, {'publication-status.json', 'manifest.json'})


def test_historical_index_refresh_preserves_current_manifest_and_repairs_receipt(publication, monkeypatch):
    from app_payload_secure_upload import decode_public_bytes
    store, manifest = publication
    status.publish(store, manifest)
    monkeypatch.setattr('app_payload_revisions_github.GitHubRevisionStore', lambda *a, **kw: store)
    rolling = store.objects[store.url(status.TAG, 'manifest.json')]
    index_url = store.url(status.TAG, 'dates-index.json')
    index = json.loads(decode_public_bytes(store.objects[index_url], status.LIMIT))
    # Pure index protocol metadata: add an earlier legacy publication date.
    index['dates'].insert(0, '2026-05-18');index['count'] += 1
    store.objects[index_url] = encrypt_transport(json.dumps(index).encode(), KEY)
    assert not status.check(DAY)['publication_current']
    receipt = status.refresh_current(REPO)
    assert receipt['run_date'] == DAY
    assert status.check(DAY)['publication_current']
    assert store.objects[store.url(status.TAG, 'manifest.json')] == rolling
    assert store.writes == [status.NAME, status.NAME]


def test_historical_receipt_refresh_refuses_an_unverified_current_pointer(publication, monkeypatch):
    store, manifest = publication
    status.publish(store, manifest)
    original = store.objects[store.url(status.TAG, status.NAME)]
    store.objects[store.url(status.TAG, 'manifest.json')] = encrypt_transport(manifest + b' ', KEY)
    monkeypatch.setattr('app_payload_revisions_github.GitHubRevisionStore', lambda *a, **kw: store)
    with pytest.raises(ValueError, match='manifest changed'):
        status.refresh_current(REPO)
    assert store.objects[store.url(status.TAG, status.NAME)] == original


@pytest.mark.parametrize('asset', ['manifest', 'index', 'selected'])
@pytest.mark.parametrize('fault', ['missing', 'tampered', 'plaintext', 'oversized'])
def test_host_rejects_interrupted_or_changed_publication(publication, monkeypatch, asset, fault):
    store, manifest = publication;receipt = status.publish(store, manifest)
    url = status.urls(store, receipt)[asset];raw = store.objects[url]
    if fault == 'missing':store.objects.pop(url)
    elif fault == 'tampered':store.objects[url] = raw[:-1] + bytes([raw[-1] ^ 1])
    elif fault == 'plaintext':store.objects[url] = manifest
    else:store.objects[url] = raw + b'x' * (status.LIMIT + 73)
    monkeypatch.setattr('app_payload_revisions_github.GitHubRevisionStore', lambda *a, **kw: store)
    result = status.check(DAY)
    assert not result['publication_current'] and result['publication_issues']


@pytest.mark.parametrize('fault', ['wrong_key', 'mismatched_alias', 'mismatched_index'])
def test_publisher_never_emits_success_for_unauthenticated_or_inconsistent_inputs(publication, fault):
    store, manifest = publication
    if fault == 'wrong_key':store.objects[store.url(status.TAG, 'manifest.json')] = encrypt_transport(manifest, bytes(reversed(KEY)))
    elif fault == 'mismatched_alias':store.objects[store.url(status.TAG, 'manifest.json')] = encrypt_transport(manifest + b' ', KEY)
    else:store.objects[store.url(status.TAG, 'dates-index.json')] = encrypt_transport(b'{}', KEY)
    with pytest.raises((ValueError, RevisionError)):status.publish(store, manifest)
    assert store.writes == []


@pytest.mark.parametrize('fault', ['extra_root', 'extra_asset', 'bool_revision', 'bad_date', 'bad_hash', 'huge_size'])
def test_egress_refuses_unclassified_or_nonoperational_receipt_fields(publication, tmp_path, fault):
    store, manifest = publication;value = copy.deepcopy(status.publish(store, manifest))
    if fault == 'extra_root':value['products'] = ['must not publish']
    elif fault == 'extra_asset':value['assets']['index']['secret'] = 'must not publish'
    elif fault == 'bool_revision':value['revision'] = True
    elif fault == 'bad_date':value['run_date'] = '2026-02-30'
    elif fault == 'bad_hash':value['assets']['index']['sha256'] = 'private/key'
    else:value['assets']['index']['bytes'] = status.LIMIT + 73
    path = tmp_path / status.NAME;path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        secure_upload(['gh', 'release', 'upload', status.TAG, str(path)],
                      runner=lambda *a, **kw: pytest.fail('invalid receipt escaped'))


def test_duplicate_receipt_fields_and_wrong_release_refused(publication, tmp_path):
    store, manifest = publication;value = status.publish(store, manifest)
    raw = json.dumps(value).replace('"schema_version": 1', '"schema_version": 1,"schema_version": 1')
    with pytest.raises(ValueError, match='duplicate'):status.validate(raw.encode())
    path = tmp_path / status.NAME;path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match='rolling'):
        secure_upload(['gh', 'release', 'upload', 'wrong-tag', str(path)],
                      runner=lambda *a, **kw: pytest.fail('wrong release accepted'))


def test_configured_rolling_tag_binds_reads_writes_and_keyless_check(publication, monkeypatch, tmp_path):
    store, manifest = publication
    original = status.TAG
    monkeypatch.setattr(status, 'TAG', 'configured-app-feed')
    for name in ('manifest.json', 'dates-index.json'):
        store.objects[store.url(status.TAG, name)] = store.objects.pop(store.url(original, name))
    receipt = status.publish(store, manifest)
    assert store.url(status.TAG, status.NAME) in store.objects
    assert store.url(original, status.NAME) not in store.objects
    monkeypatch.setattr('app_payload_revisions_github.GitHubRevisionStore', lambda *a, **kw: store)
    assert status.check(DAY)['publication_current']
    path = tmp_path / status.NAME;path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match='rolling'):
        secure_upload(['gh', 'release', 'upload', original, str(path)],
                      runner=lambda *a, **kw: pytest.fail('unconfigured release accepted'))


@pytest.mark.parametrize('fault', ['upload', 'readback'])
def test_same_revision_retries_receipt_after_transient_failure(publication, monkeypatch, fault):
    from app_payload_publish import _manifest_should_replace
    store, manifest = publication;live = json.loads(manifest)
    original_run, original_read = store._run, store.read_wire_url
    if fault == 'upload':
        monkeypatch.setattr(store, '_run', lambda *a, **kw: (_ for _ in ()).throw(OSError('interrupted upload')))
    else:
        monkeypatch.setattr(store, 'read_wire_url', lambda url, limit=status.LIMIT:
                            None if url.endswith('/' + status.NAME) else original_read(url, limit))
    with pytest.raises((OSError, ValueError)):
        status.publish(store, manifest)
    assert _manifest_should_replace('present', live, our_run_date=live['run_date'],
                                   our_gen=live['generated_at'], tag=status.TAG, force=False,
                                   our_revision=live['payload_revision']) == (True, 'revision')
    monkeypatch.setattr(store, '_run', original_run)
    monkeypatch.setattr(store, 'read_wire_url', original_read)
    status.verify(store, status.publish(store, manifest))


def test_receipt_cli_honors_configured_repository_and_rejects_conflicting_urls():
    code = '''
from publication_status import check, TAG
from scripts.pi_ingest_manifest_check import parse_args
assert check.__defaults__ == ('example/private-feed',)
assert TAG == 'custom-feed'
assert parse_args(['--public-receipt']).manifest_url == 'https://github.com/example/private-feed/releases/download/custom-feed/manifest.json'
for flag in ('--manifest-url', '--dates-index-url'):
    try:parse_args(['--public-receipt', flag, 'https://github.com/other/repo/releases/download/other/manifest.json'])
    except SystemExit as error:assert error.code == 2
    else:raise AssertionError('conflicting target accepted')
'''
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=30,
                            env={**os.environ, 'AR_LOCAL_REPO': 'example/private-feed',
                                 'AR_LOCAL_APP_PAYLOAD_TAG': 'custom-feed'})
    assert result.returncode == 0, result.stderr
