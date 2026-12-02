"""Crash-recoverable exclusive lock shared by Pi backup operations."""

from __future__ import annotations

import os
import stat
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ar_local_backup_policy import fsync_directory
from cdr_file_lock import FileLock
from process_safety import process_alive

LOCK_STALE_SECONDS = 6 * 60 * 60
MAX_LOCK_RECORD_BYTES = 16 * 1024
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
UPTIME_PATH = Path("/proc/uptime")


def _current_boot_id() -> str:
    try:
        return BOOT_ID_PATH.read_text(encoding="ascii").strip()
    except OSError:
        return ""


def _boot_epoch() -> float | None:
    try:
        uptime = float(UPTIME_PATH.read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return time.time() - uptime


def _pid_is_alive(pid: int) -> bool:
    # Windows interprets signal zero as CTRL_C_EVENT, not a liveness probe.
    return process_alive(pid)


def _canonical_boot_id(value: str) -> bool:
    try:
        return len(value) == 36 and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError, TypeError):
        return False


def _lock_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        with path.open('rb') as handle:
            body = handle.read(MAX_LOCK_RECORD_BYTES + 1)
    except (OSError, UnicodeError):
        return values
    if len(body) > MAX_LOCK_RECORD_BYTES:
        return {}
    try:
        lines = body.decode('utf-8').splitlines()
    except UnicodeError:
        return {}
    for line in lines:
        if not line:
            continue
        key, separator, value = line.partition("=")
        if not separator or not key or key in values:
            return {}
        values[key] = value.strip()
    return values


def _existing_lock_is_stale(path: Path) -> bool:
    if path.is_symlink():
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    values = _lock_values(path)
    if set(values) - {'pid', 'role', 'boot_id', 'recovery'}:
        return False  # An unfamiliar schema is not an ordinary recoverable owner.
    # Held, partial, unreadable and malformed records are not evidence of a
    # stale ordinary owner. Check this before boot/mtime/PID recovery. Old helper
    # roles are included even when no explicit recovery flag was written.
    if (values.get("recovery", "automatic") != "automatic"
            or values.get("role", "").startswith("drive-hold-")
            or not values.get("role")):
        return False
    try:
        owner_pid = int(values.get("pid", ""))
    except ValueError:
        return False
    if owner_pid <= 0:
        return False
    recorded_boot = values.get("boot_id", "")
    if "boot_id" in values and not _canonical_boot_id(recorded_boot):
        return False  # Truncation is not evidence that an owner belongs to a prior boot.
    boot_id = _current_boot_id()
    if boot_id and not _canonical_boot_id(boot_id):
        return False
    if boot_id and recorded_boot and boot_id != recorded_boot:
        return True
    boot_epoch = _boot_epoch()
    if boot_epoch is not None and info.st_mtime < boot_epoch - 1:
        return True
    return not _pid_is_alive(owner_pid)


def _open_exclusive(path: Path, role: str) -> int:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    boot_id = _current_boot_id()
    payload = f"pid={os.getpid()}\nrole={role}\n"
    if boot_id:
        payload += f"boot_id={boot_id}\n"
    os.write(descriptor, payload.encode("utf-8"))
    os.fsync(descriptor)
    fsync_directory(path.parent)
    return descriptor


def recovery_lock_path(lock_path: Path) -> Path:
    return lock_path.with_name(f".{lock_path.name}.recovery-lock")


def _open_after_network_recovery(path: Path, role: str) -> int:
    """Scheduled work waits for the bounded low-priority network watchdog."""
    started = time.monotonic()
    deadline = started + 120
    while True:
        try:
            return _open_exclusive(path, role)
        except FileExistsError:
            # The owner can release between O_EXCL and this read; retry the
            # freed path instead of reporting a vanished lock as active.
            if not path.is_symlink() and not path.exists() and time.monotonic() < deadline:
                continue
            values = _lock_values(path) if not path.is_symlink() else {}
            # O_EXCL creates the visible file before its owner bytes are
            # written. Briefly retry incomplete ordinary initialization without
            # treating an unknown record as a stale owner or altering it.
            if (role != 'network-watchdog' and not path.is_symlink()
                    and path.is_file() and time.monotonic() < started + 2
                    and not set(values) - {'pid', 'role', 'boot_id', 'recovery'}
                    and values.get('recovery', 'automatic') == 'automatic'
                    and values.get('role') in (None, 'network-watchdog')
                    and (not values.get('pid') or values['pid'].isdigit())
                    and (not values.get('role') or not values.get('pid')
                         or 'boot_id' in values and not _canonical_boot_id(values['boot_id']))):
                time.sleep(0.05)
                continue
            if (role == 'network-watchdog' or values.get('role') != 'network-watchdog'
                    or set(values) - {'pid', 'role', 'boot_id', 'recovery'}
                    or not values.get('pid', '').isdigit() or int(values['pid']) <= 0
                    or values.get('recovery', 'automatic') != 'automatic'
                    or 'boot_id' in values and not _canonical_boot_id(values['boot_id'])
                    or _existing_lock_is_stale(path) or time.monotonic() >= deadline):
                raise
            time.sleep(0.25)


class OwnedProductionLock:
    """Evidence usable only while the acquiring context retains its descriptor."""

    # Avoid @dataclass with postponed annotations: the pinned root queue bridge
    # executes this file without registering spec.name in sys.modules.
    __slots__ = ("path", "descriptor", "role", "acquisition_id", "identity", "pid", "boot_id", "_active")
    __match_args__ = __slots__

    def __init__(self, path: Path, descriptor: int, role: str, acquisition_id: str,
                 identity: tuple[int, int], pid: int, boot_id: str, _active: bool = True) -> None:
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "descriptor", descriptor)
        object.__setattr__(self, "role", role)
        object.__setattr__(self, "acquisition_id", acquisition_id)
        object.__setattr__(self, "identity", identity)
        object.__setattr__(self, "pid", pid)
        object.__setattr__(self, "boot_id", boot_id)
        object.__setattr__(self, "_active", _active)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"cannot assign to field {name!r}")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"cannot delete field {name!r}")

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        fields = OwnedProductionLock.__slots__
        return tuple(getattr(self, f) for f in fields) == tuple(getattr(other, f) for f in fields)

    def __hash__(self) -> int:
        return hash(tuple(getattr(self, f) for f in OwnedProductionLock.__slots__))

    def __repr__(self) -> str:
        fields = ", ".join(f"{name}={getattr(self, name)!r}" for name in OwnedProductionLock.__slots__)
        return f"{type(self).__name__}({fields})"

    def _revoke(self) -> None:
        object.__setattr__(self, "_active", False)

    def verified_record(self) -> dict[str, str]:
        if not self._active or os.getpid() != self.pid:
            raise RuntimeError("production lock acquisition is no longer active")
        owned = os.fstat(self.descriptor)
        current = self.path.lstat()
        expected = {"pid": str(self.pid), "role": self.role, "boot_id": self.boot_id}
        if (not _canonical_boot_id(expected["boot_id"])
                or _current_boot_id() != self.boot_id
                or not stat.S_ISREG(current.st_mode)
                or owned.st_nlink != 1 or current.st_nlink != 1
                or (owned.st_dev, owned.st_ino) != self.identity
                or (current.st_dev, current.st_ino) != self.identity
                or _lock_values(self.path) != expected):
            raise RuntimeError("production lock ownership changed")
        return expected


@contextmanager
def production_lock(lock_path: Path, role: str) -> Iterator[OwnedProductionLock]:
    """Hold an O_EXCL lock and recover only a provably stale predecessor."""

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = _open_after_network_recovery(lock_path, role)
    except FileExistsError as exc:
        if not _existing_lock_is_stale(lock_path):
            raise RuntimeError(f"production lock is active: {lock_path}") from exc
        with FileLock(recovery_lock_path(lock_path)):
            if not _existing_lock_is_stale(lock_path):
                raise RuntimeError(f"production lock changed during stale recovery: {lock_path}")
            stale = lock_path.with_name(f".{lock_path.name}.stale-{uuid.uuid4().hex}")
            try:
                lock_path.replace(stale)
                fsync_directory(lock_path.parent)
                stale.unlink()
                fsync_directory(lock_path.parent)
                descriptor = _open_exclusive(lock_path, role)
            except FileExistsError as retry_exc:
                raise RuntimeError(f"production lock was acquired concurrently: {lock_path}") from retry_exc
    ownership = None
    try:
        acquired = os.fstat(descriptor)
        ownership = OwnedProductionLock(lock_path, descriptor, role, uuid.uuid4().hex,
                                       (acquired.st_dev, acquired.st_ino), os.getpid(), _current_boot_id())
        yield ownership
    finally:
        if ownership is not None:
            ownership._revoke()
        owned_path = False
        try:
            owned = os.fstat(descriptor)
            current = lock_path.stat()
            owned_path = (owned.st_dev, owned.st_ino) == (current.st_dev, current.st_ino)
            if owned_path and os.name != "nt":
                lock_path.unlink()
                fsync_directory(lock_path.parent)
        except OSError:
            pass
        finally:
            os.close(descriptor)
        if owned_path and os.name == "nt":
            lock_path.unlink(missing_ok=True)
