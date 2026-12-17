"""Use pinned private SQLite copies only for retained exports with journal data."""

from contextlib import contextmanager
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import tempfile
import threading
import time

from cdr_dashboard_cache import CacheBusy
from cdr_quality_sqlite import database_files, database_view
from cdr_sqlite_budget import audit_budget


class PendingExportJournal(sqlite3.OperationalError):
    """History reports a gap and current-section requests can retry."""


# The largest retained pair observed in December is 1,278,825,008 bytes.
# The common checkpointed case needs neither temporary files nor a slot.
_MAX_INPUT = 1536 * 1024**2
_SNAPSHOT = threading.BoundedSemaphore(1)


def _scratch() -> Path:
    # The production Pi mounts /tmp in memory. Keep journal copies on disk.
    return Path("/var/tmp") if sys.platform.startswith("linux") else Path(tempfile.gettempdir())


def _guard(paths: list[Path], root: Path) -> int:
    size = sum(path.stat().st_size for path in paths)
    if size > _MAX_INPUT or root.resolve(strict=True) != root:
        raise CacheBusy
    if sys.platform.startswith("linux"):
        # Reject a separate tmpfs or a directory other users can replace.
        info = root.stat()
        if (info.st_dev != Path("/").stat().st_dev or info.st_uid != 0
                or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
            raise CacheBusy
    if shutil.disk_usage(root).free < 3 * size + 128 * 1024**2:
        raise CacheBusy
    return size


@contextmanager
def _private_view(path: Path):
    from ar_local_restore_verification import _retained_journal_policy

    # Only one builder may allocate scratch space. Bound waiting, and never
    # retain a transient resource failure as a partial cached history result.
    if not _SNAPSHOT.acquire(timeout=5):
        raise CacheBusy
    try:
        root = _scratch()
        size = _guard(database_files(path), root)
        with audit_budget(time.monotonic() + 60), database_view(
            path, validate_copy=_retained_journal_policy, scratch_root=root, max_input_bytes=size
        ) as (db, _):
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA schema_version").fetchone()
            yield db
    except (ValueError, OSError) as exc:
        raise CacheBusy from exc
    finally:
        _SNAPSHOT.release()


def export_reader(path: Path, immutable):
    # Opening even a mode=ro SQLite source can change SHM. Never give SQLite
    # an original with nonempty journals or an incomplete WAL pair.
    wal, shm, journal = (Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))
    has_data = False
    for item in (wal, journal):
        try:
            state = item.lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(state.st_mode)
                or (item == wal and (shm.is_symlink() or not shm.is_file()))):
            raise PendingExportJournal
        has_data |= state.st_size > 0
    return _private_view if has_data else immutable
