"""Transport and byte retention tests using a retained publication."""

from concurrent.futures import ThreadPoolExecutor
import gzip
import io
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

import cdr_dashboard_cache as cache
import cdr_dashboard_server as server


@pytest.fixture(scope="module")
def published():
    source = Path(__file__).parents[1] / "docs/evidence/backup-observation-20260911/publication/v1-core.json.gz"
    return gzip.decompress(source.read_bytes())


def test_one_compressed_copy_and_oversize_bypass(published):
    responses = cache.ResponseCache(8, len(published))
    body, encoded = responses.resolve("core", lambda: published)
    assert isinstance(body, cache.CompressedBody)
    assert body.encoded is encoded
    assert len(body) == len(published)
    assert responses.retained_bytes == len(encoded) < len(body)
    assert cache.materialize(body) == published
    assert responses.resolve("core", lambda: pytest.fail("miss"))[0] is body
    small = cache.ResponseCache(8, len(encoded) - 1)
    kept = small.resolve("prefix", lambda: published[:40])
    for _ in range(2):
        assert cache.materialize(small.resolve("core", lambda: published)[0]) == published
        assert small.retained_bytes == 40
        assert small.resolve("prefix", lambda: pytest.fail("evicted")) is kept


def test_lru_respects_count_and_combined_bytes(published):
    responses = cache.ResponseCache(2, 100)
    oldest = responses.resolve(1, lambda: published[:40])
    responses.resolve(2, lambda: published[40:80])
    assert responses.resolve(1, lambda: pytest.fail("miss")) is oldest
    responses.resolve(3, lambda: published[80:90])
    assert responses.retained_bytes == 50
    assert responses.resolve(1, lambda: pytest.fail("miss")) is oldest
    responses.resolve(2, lambda: published[90:185])
    assert responses.retained_bytes == 95
    assert responses.resolve(1, lambda: published[:40]) is not oldest
    assert responses.retained_bytes == 40


def test_history_misses_coalesce_without_blocking_hits(published, monkeypatch):
    responses = cache.ResponseCache(8, len(published), builders=1, max_pending=2)
    hot = responses.resolve("hot", lambda: published[:40])
    building, resume, waiting = threading.Event(), threading.Event(), threading.Event()
    original = cache.Future

    class Follower(original):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)

    monkeypatch.setattr(cache, "Future", Follower)

    def build():
        building.set()
        assert resume.wait(10)
        return published

    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(responses.resolve, "cold", build)
        try:
            assert building.wait(5)
            follower = pool.submit(responses.resolve, "cold", lambda: pytest.fail("duplicate"))
            assert waiting.wait(5)
            with pytest.raises(cache.CacheBusy):
                responses.resolve("extra", lambda: pytest.fail("overload built a response"))
            assert pool.submit(responses.resolve, "hot", lambda: pytest.fail("miss")).result(5) is hot
        finally:
            resume.set()
        assert first.result(5) is follower.result(5)


def test_failed_build_does_not_poison_next_request(published):
    responses = cache.ResponseCache(8, len(published), builders=1)

    def missing():
        raise FileNotFoundError

    with pytest.raises(FileNotFoundError):
        responses.resolve(1, missing)
    assert responses.retained_bytes == 0
    assert responses.resolve(1, lambda: published[:40]) == (published[:40], None)


def test_shared_file_budget_root_and_replacement(tmp_path, published):
    responses = cache.ResponseCache(8, 80)
    root = tmp_path / "exports"
    root.mkdir()
    files = cache.CachedFiles(root, responses)
    other = cache.CachedFiles(tmp_path, responses)
    path = root / "first"
    path.write_bytes(published[:60])
    before = path.stat()
    assert files.read(path) == published[:60]
    replacement = tmp_path / "next"
    replacement.write_bytes(published[60:120])
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert other.read(replacement) == published[60:120]
    with pytest.raises(FileNotFoundError):
        files.read(root / ".." / "next")
    assert responses.retained_bytes == 60
    assert files.read(path) == published[:60]
    replacement.replace(path)
    assert files.read(path) == published[60:120]
    assert responses.retained_bytes == 60


def test_latest_does_not_leak_unsanitized_file(tmp_path, published):
    responses = cache.ResponseCache(8, len(published))
    files = cache.CachedFiles(tmp_path, responses)
    path = tmp_path / "latest.json"
    key = server.RETIRED_SECTOR_KEY
    raw = json.dumps({key: {}, "files": {key + "_json": None}}).encode()
    path.write_bytes(raw)
    assert files.read(path) == raw
    body, _ = files.response(path, "application/json", server._sanitize_latest)
    assert json.loads(cache.materialize(body)) == {"files": {}}
    assert files.read(path) == raw


def test_http_identity_stream_and_gzip_share_one_read(monkeypatch, tmp_path, published):
    site = tmp_path / "site"
    site.mkdir()
    (site / "core.json").write_bytes(published)
    resolver = server.ExportResolver(str(tmp_path), tmp_path / "runs")
    handler = object.__new__(server.make_handler(resolver, site, False))
    handler.path = "/site/core.json"
    plain, _, encoded = handler.route(handler.path, {})
    assert plain == published
    assert gzip.decompress(encoded) == published
    monkeypatch.setattr(gzip, "decompress", lambda *_: pytest.fail("inflated whole response"))
    monkeypatch.setattr(cache, "maybe_gzip", lambda *_: pytest.fail("rebuilt response"))

    class Sink(io.BytesIO):
        def write(self, data):
            assert data is encoded or len(data) <= 64 * 1024
            return super().write(data)

    for request, expected in (("gzip", encoded), ("gzip;q=0", plain), ("", plain)):
        headers = {}
        status = []
        handler.wfile = Sink()
        handler.headers = {"Accept-Encoding": request}
        handler.send_response = status.append
        handler.send_header = headers.__setitem__
        handler.end_headers = lambda: None
        handler.do_GET()
        assert status == [200]
        assert headers["Vary"] == "Accept-Encoding"
        assert headers.get("Content-Encoding") == ("gzip" if request == "gzip" else None)
        assert headers["Content-Length"] == str(len(expected))
        assert handler.wfile.getvalue() == expected


def test_distinct_section_keys_can_build_together(published):
    responses = cache.ResponseCache(8, len(published), builders=2)
    barrier = threading.Barrier(2)

    def build():
        barrier.wait(timeout=5)
        return published[:40]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(responses.resolve, key, build) for key in range(2)]
        assert [task.result(10) for task in results] == [(published[:40], None)] * 2


def test_atomic_replacement_during_open_retries_with_fresh_version(tmp_path, published, monkeypatch):
    responses = cache.ResponseCache(8, len(published))
    files = cache.CachedFiles(tmp_path, responses)
    target, successor = tmp_path / "latest.json", tmp_path / "successor"
    target.write_bytes(published[:40])
    successor.write_bytes(published[40:100])
    original = Path.open

    def replace_first(path, *args, **kwargs):
        if path == target and successor.exists():
            successor.replace(target)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", replace_first)
    assert files.read(target) == published[40:100]
    assert files.read(target) == published[40:100]
    assert responses.retained_bytes == 60


def test_private_journal_copy_has_a_hard_size_bound_and_checks_readback(tmp_path, monkeypatch):
    import cdr_quality_sqlite as views

    path = tmp_path / "source.sqlite"
    path.write_bytes(b"test size limit")
    root = tmp_path / "private"
    root.mkdir()
    with pytest.raises(ValueError, match="exceeds input limit"):
        with views.database_view(path, scratch_root=root, max_input_bytes=1):
            pytest.fail("accepted oversized snapshot")
    assert not list(root.iterdir())
    original = views.copy_stream

    def corrupt(stream, identity, target):
        digest = original(stream, identity, target)
        target.write_bytes(b"modified private copy")
        return digest

    monkeypatch.setattr(views, "copy_stream", corrupt)
    with pytest.raises(ValueError, match="private copy digest"):
        with views.database_view(path, scratch_root=root, max_input_bytes=path.stat().st_size):
            pytest.fail("accepted changed copy")
    assert not list(root.iterdir())
    assert path.read_bytes() == b"test size limit"


def test_scratch_pressure_does_not_start_copy_or_hold_slot(tmp_path, monkeypatch):
    import cdr_dashboard_sqlite as reader

    source = tmp_path / "test.sqlite"
    source.touch()
    monkeypatch.setattr(reader.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(cache.CacheBusy):
        with reader._private_view(source):
            pytest.fail("unexpected view")
    assert reader._SNAPSHOT.acquire(blocking=False)
    reader._SNAPSHOT.release()


def test_incomplete_wal_does_not_open_immutable_or_create_siblings(tmp_path):
    path = tmp_path / "rates.sqlite"
    wal = tmp_path / "rates.sqlite-wal"
    wal.touch()
    with pytest.raises(server.PendingExportJournal):
        with server.connect_readonly(path):
            pytest.fail("incomplete database opened")
    assert list(tmp_path.iterdir()) == [wal]


def test_preload_survives_incomplete_wal(tmp_path, published):
    latest = tmp_path / "dashboard-cache" / "latest.json"
    latest.parent.mkdir()
    day = json.loads(published)["run_date"]
    latest.write_text(json.dumps({"run_date": day}), encoding="utf-8")
    (tmp_path / "local-cdr.sqlite").touch()
    (tmp_path / "local-cdr.sqlite-wal").touch()
    resolver = server.ExportResolver(str(tmp_path), tmp_path / "runs")
    handler = object.__new__(server.make_handler(resolver, tmp_path, True))
    assert json.loads(handler.route("/api/latest", {})[0])["run_date"] == day
    assert handler.route("/", {})[0]
    with pytest.raises(server.PendingExportJournal):
        handler.route("/api/banks/section", {"date": [day], "section": ["Mortgage"]})


def test_wal_metadata_churn_does_not_invalidate_committed_content(tmp_path, monkeypatch):
    db = tmp_path / "local-cdr.sqlite"
    wal = tmp_path / "local-cdr.sqlite-wal"
    shm = tmp_path / "local-cdr.sqlite-shm"
    for path in (db, wal, shm):
        path.touch()
    initial = server.database_signature(db)
    original = Path.stat

    def read_metadata(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path not in (wal, shm):
            return info
        return SimpleNamespace(
            st_dev=info.st_dev, st_ino=info.st_ino, st_size=info.st_size, st_mode=info.st_mode,
            st_mtime_ns=info.st_mtime_ns + int(path == shm), st_ctime_ns=info.st_ctime_ns + 1,
        )

    monkeypatch.setattr(Path, "stat", read_metadata)
    assert server.database_signature(db) == initial
    wal.write_bytes(b"changed")
    assert server.database_signature(db) != initial


@pytest.mark.parametrize("error", [cache.CacheBusy, server.PendingExportJournal])
def test_overload_is_retryable_and_not_publicly_cached(tmp_path, error):
    resolver = server.ExportResolver(str(tmp_path), tmp_path / "runs")
    handler = object.__new__(server.make_handler(resolver, tmp_path, False))
    handler.path = "/api/latest"
    headers, status = {}, []
    handler.send_response = status.append
    handler.send_header = headers.__setitem__
    handler.end_headers = lambda: None

    def busy(*_):
        raise error

    handler._route = busy
    handler.do_GET()
    assert status == [503]
    assert headers["Cache-Control"] == "no-store"
    assert int(headers["Retry-After"]) > 0
    assert headers["Content-Length"] == "0"
