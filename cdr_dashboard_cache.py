"""Bound retained dashboard bytes across dates, representations and export roots."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import nullcontext
from dataclasses import dataclass
import gzip
import io
import os
from pathlib import Path
import shutil
import threading
from typing import BinaryIO, Callable, Hashable


# The limits cover response bytes retained between requests. SQLite reads,
# in-flight builders, active clients and Python overhead are separate costs.
MIB = 1024 * 1024
HISTORY_BYTES = 128 * MIB
SECTION_BYTES = 32 * MIB
FILE_BYTES = 32 * MIB
GZIP_MIN_BYTES = 512
GZIP_LEVEL = 6
_COMPRESSIBLE = ("text/", "application/json", "application/javascript", "image/svg+xml")


def maybe_gzip(body: bytes, ctype: str) -> bytes | None:
    if len(body) < GZIP_MIN_BYTES or not (ctype or "").lower().startswith(_COMPRESSIBLE):
        return None
    return gzip.compress(body, compresslevel=GZIP_LEVEL)


@dataclass(frozen=True)
class CompressedBody:
    """One gzip member can also serve clients requesting identity encoding."""

    encoded: bytes
    length: int

    def __len__(self) -> int:
        return self.length

    def write_to(self, dest: BinaryIO) -> None:
        with gzip.GzipFile(fileobj=io.BytesIO(self.encoded), mode="rb") as src:
            shutil.copyfileobj(src, dest, length=64 * 1024)


Body = bytes | CompressedBody
Entry = tuple[Body, bytes | None]


def materialize(body: Body) -> bytes:
    """Only direct in-process consumers need the complete uncompressed bytes."""
    return body if isinstance(body, bytes) else gzip.decompress(body.encoded)


class ResponseCache:
    """LRU of immutable wire bytes, with an optional serial cold-build path."""

    def __init__(self, max_entries: int, max_bytes: int, *, serialize: bool = False):
        if max_entries < 1 or max_bytes < 1:
            raise ValueError("positive cache budgets required")
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self._items: OrderedDict[Hashable, Entry] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self._builder = threading.Lock() if serialize else nullcontext()

    @property
    def retained_bytes(self) -> int:
        with self._lock:
            return self._bytes

    def _lookup(self, key: Hashable) -> Entry | None:
        with self._lock:
            entry = self._items.get(key)
            if entry is not None:
                self._items.move_to_end(key)
            return entry

    def resolve(self, key: Hashable, build: Callable[[], bytes], ctype: str = "application/json") -> Entry:
        cached = self._lookup(key)
        if cached is not None:
            return cached
        # History construction can materialize millions of rows. Recheck after
        # waiting for a builder. Hits never wait behind a different cold query.
        with self._builder:
            cached = self._lookup(key)
            if cached is not None:
                return cached
            body = build()
            encoded = maybe_gzip(body, ctype)
            if encoded is None:
                entry = (body, None)
            else:
                entry = (CompressedBody(encoded, len(body)), encoded)
            self._put(key, entry)
            return entry

    @staticmethod
    def _weight(entry: Entry) -> int:
        return len(entry[1]) if entry[1] is not None else len(entry[0])

    def _put(self, key: Hashable, entry: Entry) -> None:
        weight = self._weight(entry)
        if weight > self.max_bytes:
            return
        with self._lock:
            previous = self._items.pop(key, None)
            if previous is not None:
                self._bytes -= self._weight(previous)
            while len(self._items) >= self.max_entries or self._bytes + weight > self.max_bytes:
                _, old = self._items.popitem(last=False)
                self._bytes -= self._weight(old)
            self._items[key] = entry
            self._bytes += weight


def _version(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class CachedFiles:
    def __init__(self, exports_root: Path, responses: ResponseCache):
        self.exports_root = exports_root.resolve()
        self._responses = responses

    def response(self, path: Path, ctype: str, transform: Callable[[bytes], bytes] | None = None) -> Entry:
        resolved = path.resolve()
        if self.exports_root not in resolved.parents and resolved != self.exports_root:
            raise FileNotFoundError(path)
        version = _version(resolved.stat())

        def read_checked() -> bytes:
            with resolved.open("rb") as handle:
                if _version(os.fstat(handle.fileno())) != version:
                    raise FileNotFoundError(path)
                data = handle.read()
                if _version(os.fstat(handle.fileno())) != version or len(data) != version[2]:
                    raise FileNotFoundError(path)
            return transform(data) if transform else data

        compressible = ctype.lower().startswith(_COMPRESSIBLE)
        return self._responses.resolve((resolved, version, compressible, transform), read_checked, ctype)

    def read(self, path: Path) -> bytes:
        return materialize(self.response(path, "")[0])
