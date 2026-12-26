"""Bound Windows developer Git commands; every other host is status-only."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import subprocess

from ar_local_platform import HostKind, host_kind

ROUTING = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE",
    "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
})


def _environment() -> dict:
    if any(key.upper() in ROUTING or key.upper().startswith("GIT_CONFIG") for key in os.environ):
        raise ValueError("Ambiguous Git routing environment")
    return {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}


def _local_directory(path: Path) -> Path:
    result = path.resolve(strict=True)
    if not result.is_dir() or not result.is_absolute():
        raise ValueError("Unknown Git directory")
    drive_type = ctypes.windll.kernel32.GetDriveTypeW
    drive_type.argtypes = [ctypes.c_wchar_p]
    drive_type.restype = ctypes.c_uint
    if drive_type(result.anchor) != 3:  # DRIVE_FIXED
        raise ValueError("Only fixed local Windows developer directories are admitted")
    return result


def _paths(root: Path, env: dict) -> tuple[Path, Path, Path]:
    result = subprocess.run([
        "git", "--no-optional-locks", "-c", "core.fsmonitor=false", "rev-parse",
        "--show-toplevel", "--absolute-git-dir", "--path-format=absolute", "--git-common-dir",
    ], cwd=root, env={**env, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"},
        capture_output=True, text=True, check=True, timeout=20)
    lines = result.stdout.splitlines()
    if len(lines) != 3 or any(not Path(line).is_absolute() for line in lines):
        raise ValueError("Unknown checkout topology")
    top, git_dir, common = (_local_directory(Path(line)) for line in lines)
    if top != root:
        raise ValueError("Checkout top-level does not match launcher")
    return top, git_dir, common


def ordinary_windows_repo(repo_root: Path) -> bool:
    # Device-tree detection can fail on a Pi. Only the actual Windows developer
    # platform is admitted, not Linux-other or unknown hosts/redirected drives.
    try:
        if host_kind() != HostKind.WINDOWS:
            return False
        env = _environment()
        _paths(_local_directory(repo_root), env)
        return True
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False


def _directory_identity(path: Path) -> tuple:
    value = path.lstat()
    if (not stat.S_ISDIR(value.st_mode) or not value.st_ino
            or getattr(value, "st_file_attributes", 0) & 0x400):
        raise ValueError("Directory is missing or a reparse point")
    return value.st_dev, value.st_ino


@contextmanager
def _pin_directory(path: Path):
    """Native Windows directory handle with no FILE_SHARE_DELETE."""
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    before = _directory_identity(path)
    # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES, READ/WRITE sharing only,
    # OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT.
    handle = create(str(path), 0x81, 0x3, None, 3, 0x02200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if _directory_identity(path) != before:
            raise ValueError("Directory identity changed while pinning")
        yield
    finally:
        close(handle)


def _pin_ancestors(stack: ExitStack, path: Path, pinned: set[Path]):
    for directory in reversed((path, *path.parents)):
        if directory == Path(directory.anchor) or directory in pinned:
            continue
        stack.enter_context(_pin_directory(directory))
        pinned.add(directory)


@dataclass(frozen=True)
class BoundGit:
    root: Path
    git_dir: Path
    common: Path
    env: dict

    def run(self, *args: str, timeout=None):
        return subprocess.run([
            "git", f"--git-dir={self.git_dir}", f"--work-tree={self.root}", *args
        ], cwd=self.root, env={**self.env, "GIT_COMMON_DIR": str(self.common)},
            capture_output=True, text=True, check=True, timeout=timeout)

    def read(self, *args: str) -> str:
        return self.run(*args, timeout=20).stdout.strip()


@contextmanager
def bound_windows_repo(repo_root: Path):
    if host_kind() != HostKind.WINDOWS:
        raise ValueError("Protected or unknown host")
    env = _environment()
    root = _local_directory(repo_root)
    # Root is pinned before discovery and Git metadata paths are pinned before
    # rechecking discovery. Explicit Git arguments bypass a replaced .git
    # pointer and GIT_COMMON_DIR prevents a changed commondir pointer from
    # redirecting the bound command. Ordinary concurrent path renames fail.
    # This is not protection from a privileged actor modifying Git contents.
    with ExitStack() as stack:
        pinned = set()
        _pin_ancestors(stack, root, pinned)
        identity = _paths(root, env)
        for path in identity[1:]:
            _pin_ancestors(stack, path, pinned)
        if _paths(root, env) != identity:
            raise ValueError("Git identity changed before command")
        yield BoundGit(*identity, env)
