"""Hold Windows restore ancestry stable through payload verification and cleanup."""
import ctypes as ct
from pathlib import Path
from ctypes import wintypes as wt

from ar_local_restore_io import checkpoint
from cdr_replay_paths import _windows_private
from pi_plain_backup_restore import windows_private_directory


class UnicodeString(ct.Structure):
    _fields_ = [("length", wt.USHORT), ("maximum_length", wt.USHORT), ("buffer", wt.LPWSTR)]


class ObjectAttributes(ct.Structure):
    _fields_ = [("length", wt.ULONG), ("root", wt.HANDLE), ("name", ct.POINTER(UnicodeString)),
                ("attributes", wt.ULONG), ("security", wt.LPVOID), ("quality", wt.LPVOID)]


class IoStatus(ct.Structure):
    _fields_ = [("status", wt.LPVOID), ("information", ct.c_size_t)]


def _api(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


kernel = ct.WinDLL("kernel32", use_last_error=True)
native = ct.WinDLL("ntdll")
open_path = _api(kernel, "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD,
                 wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
close = _api(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
set_info = _api(kernel, "SetFileInformationByHandle", wt.BOOL, wt.HANDLE,
                ct.c_int, wt.LPVOID, wt.DWORD)
drive_type = _api(kernel, "GetDriveTypeW", wt.UINT, wt.LPCWSTR)
attributes = _api(kernel, "GetFileInformationByHandleEx", wt.BOOL, wt.HANDLE,
                  ct.c_int, wt.LPVOID, wt.DWORD)
create = _api(native, "NtCreateFile", wt.LONG, ct.POINTER(wt.HANDLE), wt.ULONG,
              ct.POINTER(ObjectAttributes), ct.POINTER(IoStatus), wt.LPVOID,
              wt.ULONG, wt.ULONG, wt.ULONG, wt.ULONG, wt.LPVOID, wt.ULONG)
dos_error = _api(native, "RtlNtStatusToDosError", wt.ULONG, wt.LONG)

LIST_DIRECTORY = 0x1
READ_ATTRIBUTES = 0x80
SYNCHRONIZE = 0x100000
DIRECTORY_SYNCHRONOUS = 0x21  # FILE_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT
SHARE_READ_WRITE = 3  # Withhold FILE_SHARE_DELETE on the directories themselves.
OPEN_REPARSE_POINT = 0x00200000
FILE_OPEN = 1
FILE_CREATE = 2


def _check_directory(handle):
    info = (wt.DWORD * 2)()  # FILE_ATTRIBUTE_TAG_INFO
    if not attributes(handle, 9, info, ct.sizeof(info)):
        raise ct.WinError(ct.get_last_error())
    if not info[0] & 0x10 or info[0] & 0x400:
        raise ValueError("restore ancestry must contain real directories without reparse points")


def _child(parent, name, disposition, descriptor=None, *, delete_access=False):
    # RootDirectory binds a single name to the selected parent, like POSIX dir_fd.
    buffer = ct.create_unicode_buffer(name)
    size = ct.sizeof(buffer) - ct.sizeof(ct.c_wchar)
    component = UnicodeString(size, ct.sizeof(buffer), ct.cast(buffer, wt.LPWSTR))
    obj = ObjectAttributes(ct.sizeof(ObjectAttributes), parent, ct.pointer(component),
                           0x40, descriptor, None)  # OBJ_CASE_INSENSITIVE
    handle, status = wt.HANDLE(), IoStatus()
    access = READ_ATTRIBUTES | SYNCHRONIZE | LIST_DIRECTORY
    if delete_access:
        access |= 0x10000  # DELETE, for rollback of a newly created destination.
    result = create(ct.byref(handle), access, ct.byref(obj), ct.byref(status),
                    None, 0, SHARE_READ_WRITE, disposition, OPEN_REPARSE_POINT | DIRECTORY_SYNCHRONOUS, None, 0)
    if result < 0:
        raise ct.WinError(dos_error(result))
    return handle


def _create_private(parent, path, *, delete_access=False):
    return windows_private_directory(
        path, create_relative=lambda sd: _child(parent, path.name, FILE_CREATE, sd, delete_access=delete_access)
    )


def create_restore_directory(root, name, custody):
    if len(root.drive) != 2 or root.drive[1] != ":" or drive_type(root.anchor) not in (2, 3):
        raise ValueError("restore scratch requires a local disk")
    handle = open_path(root.anchor, READ_ATTRIBUTES | LIST_DIRECTORY, SHARE_READ_WRITE, None, 3,
                       OPEN_REPARSE_POINT | 0x02000000, None)  # FILE_FLAG_BACKUP_SEMANTICS
    if handle == wt.HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    custody.callback(close, handle)
    handles = [handle]
    path = Path(root.anchor)
    for component in root.parts[1:]:
        checkpoint()
        _check_directory(handle)
        path = path / component
        try:
            child = _child(handle, component, FILE_OPEN)
        except FileNotFoundError:
            try:
                child = _create_private(handle, path)
            except FileExistsError:
                child = _child(handle, component, FILE_OPEN)
        custody.callback(close, child)
        handles.append(child)
        handle = child
    # Every ancestor now contains its pinned child and cannot be converted to
    # a reparse point. Recheck each handle before relying on the pathname.
    for ancestor in handles:
        _check_directory(ancestor)
    _windows_private(root)
    destination = root / name
    child = _create_private(handle, destination, delete_access=True)
    try:
        _check_directory(handle)
        _check_directory(child)
        _windows_private(root)
        _windows_private(destination)
    except BaseException:
        # Roll back only the exact empty directory we created, without a name lookup.
        delete = ct.c_ubyte(1)
        if not set_info(child, 4, ct.byref(delete), ct.sizeof(delete)):  # FileDispositionInfo
            raise ct.WinError(ct.get_last_error())
        raise
    finally:
        close(child)
    return destination
