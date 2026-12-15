"""Native Windows adapter for project-scoped workspace mutations.

The adapter opens the attachment root once, walks each child relative to a
retained directory handle, rejects reparse points, and performs exclusive
create/save/import operations without resolving a project target back through
an absolute pathname.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import secrets
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctypes import wintypes

from app.schemas.project_workspace import ProjectWorkspaceAuthority
from app.workspace_mutations import (
    MAX_IMPORT_BYTES,
    MAX_IMPORT_FILES,
    MAX_TEXT_BYTES,
    WorkspaceMutationError,
    validate_workspace_path,
)


# Win32 access, share, disposition, attribute, option, and error constants.
FILE_READ_DATA = 0x0001
FILE_LIST_DIRECTORY = 0x0001
FILE_WRITE_DATA = 0x0002
FILE_ADD_FILE = 0x0002
FILE_APPEND_DATA = 0x0004
FILE_ADD_SUBDIRECTORY = 0x0004
FILE_READ_ATTRIBUTES = 0x0080
FILE_WRITE_ATTRIBUTES = 0x0100
DELETE = 0x00010000
READ_CONTROL = 0x00020000
WRITE_DAC = 0x00040000
SYNCHRONIZE = 0x00100000

TOKEN_DUPLICATE = 0x0002
TOKEN_QUERY = 0x0008
TOKEN_USER = 1
SECURITY_IMPERSONATION = 2
SE_FILE_OBJECT = 1
OWNER_SECURITY_INFORMATION = 0x00000001
GROUP_SECURITY_INFORMATION = 0x00000002
DACL_SECURITY_INFORMATION = 0x00000004
PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
SE_DACL_PROTECTED = 0x1000

FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004

OPEN_EXISTING = 3
FILE_OPEN = 1
FILE_CREATE = 2

FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_FLAG_WRITE_THROUGH = 0x80000000
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000

FILE_DIRECTORY_FILE = 0x00000001
FILE_WRITE_THROUGH = 0x00000002
FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
FILE_NON_DIRECTORY_FILE = 0x00000040
FILE_OPEN_REPARSE_POINT = 0x00200000

OBJ_CASE_INSENSITIVE = 0x00000040
OBJ_DONT_REPARSE = 0x00001000

FILE_ATTRIBUTE_TAG_INFO_CLASS = 9
FILE_ID_INFO_CLASS = 18
FILE_STANDARD_INFO_CLASS = 1
FILE_RENAME_INFO_CLASS = 3
FILE_DISPOSITION_INFO_CLASS = 4

LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
LOCKFILE_EXCLUSIVE_LOCK = 0x00000002

DRIVE_FIXED = 3
ERROR_FILE_NOT_FOUND = 2
ERROR_PATH_NOT_FOUND = 3
ERROR_ACCESS_DENIED = 5
ERROR_SHARING_VIOLATION = 32
ERROR_LOCK_VIOLATION = 33
ERROR_FILE_EXISTS = 80
ERROR_INVALID_PARAMETER = 87
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_ALREADY_EXISTS = 183
ERROR_LOCK_FAILED = 167
ERROR_DIRECTORY = 267
ERROR_NOT_A_REPARSE_POINT = 4390

_BUSY_ERRORS = {ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION, ERROR_LOCK_FAILED}
_EXISTS_ERRORS = {ERROR_FILE_EXISTS, ERROR_ALREADY_EXISTS}
_MISSING_ERRORS = {ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND}
_RECOVERY_ID = re.compile(r"^[0-9a-f]{32}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_JOURNAL_CATEGORIES = {
    "save_transaction": "workspace-file-transactions",
    "import_staging": "workspace-file-imports",
}
_CURRENT_JOURNAL_BOUNDARY = (".control", "workspace-files")
_LEGACY_JOURNAL_BOUNDARY = ("runtime",)
_JOURNAL_LOCK = __import__("threading").RLock()


class _JournalBoundaryUnavailable(Exception):
    """The validated runtime parent cannot safely host protected journals."""


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [
        ("Length", wintypes.USHORT),
        ("MaximumLength", wintypes.USHORT),
        ("Buffer", wintypes.LPWSTR),
    ]


class _OBJECT_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Length", wintypes.ULONG),
        ("RootDirectory", wintypes.HANDLE),
        ("ObjectName", ctypes.POINTER(_UNICODE_STRING)),
        ("Attributes", wintypes.ULONG),
        ("SecurityDescriptor", wintypes.LPVOID),
        ("SecurityQualityOfService", wintypes.LPVOID),
    ]


class _IO_STATUS_BLOCK(ctypes.Structure):
    _fields_ = [("Status", wintypes.LONG), ("Information", ctypes.c_size_t)]


class _FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
    _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]


class _FILE_ID_128(ctypes.Structure):
    _fields_ = [("Identifier", ctypes.c_ubyte * 16)]


class _FILE_ID_INFO(ctypes.Structure):
    _fields_ = [("VolumeSerialNumber", ctypes.c_ulonglong), ("FileId", _FILE_ID_128)]


class _FILE_STANDARD_INFO(ctypes.Structure):
    _fields_ = [
        ("AllocationSize", ctypes.c_longlong),
        ("EndOfFile", ctypes.c_longlong),
        ("NumberOfLinks", wintypes.DWORD),
        ("DeletePending", wintypes.BOOLEAN),
        ("Directory", wintypes.BOOLEAN),
    ]


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


class _FILE_RENAME_INFO(ctypes.Structure):
    _fields_ = [
        ("ReplaceIfExists", wintypes.BOOLEAN),
        ("RootDirectory", wintypes.HANDLE),
        ("FileNameLength", wintypes.DWORD),
        ("FileName", wintypes.WCHAR * 1),
    ]


class _FILE_DISPOSITION_INFO(ctypes.Structure):
    _fields_ = [("DeleteFile", wintypes.BOOLEAN)]


class _GENERIC_MAPPING(ctypes.Structure):
    _fields_ = [
        ("GenericRead", wintypes.DWORD),
        ("GenericWrite", wintypes.DWORD),
        ("GenericExecute", wintypes.DWORD),
        ("GenericAll", wintypes.DWORD),
    ]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]


class _TOKEN_USER(ctypes.Structure):
    _fields_ = [("User", _SID_AND_ATTRIBUTES)]


@dataclass(frozen=True)
class _FileIdentity:
    volume_serial: int
    file_id: bytes
    is_directory: bool
    number_of_links: int
    size: int

    @property
    def token(self) -> str:
        return f"{self.volume_serial:016x}:{self.file_id.hex()}"


class WindowsNativeApi:
    """Typed ctypes surface used by the adapter and its native contract tests."""

    def __init__(self) -> None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

        self.CreateFileW = kernel32.CreateFileW
        self.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        self.CreateFileW.restype = wintypes.HANDLE

        self.GetFileInformationByHandleEx = kernel32.GetFileInformationByHandleEx
        self.GetFileInformationByHandleEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        self.GetFileInformationByHandleEx.restype = wintypes.BOOL

        self.LockFileEx = kernel32.LockFileEx
        self.LockFileEx.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(_OVERLAPPED),
        ]
        self.LockFileEx.restype = wintypes.BOOL

        self.UnlockFileEx = kernel32.UnlockFileEx
        self.UnlockFileEx.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(_OVERLAPPED),
        ]
        self.UnlockFileEx.restype = wintypes.BOOL

        self.ReadFile = kernel32.ReadFile
        self.ReadFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        self.ReadFile.restype = wintypes.BOOL

        self.WriteFile = kernel32.WriteFile
        self.WriteFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        self.WriteFile.restype = wintypes.BOOL

        self.FlushFileBuffers = kernel32.FlushFileBuffers
        self.FlushFileBuffers.argtypes = [wintypes.HANDLE]
        self.FlushFileBuffers.restype = wintypes.BOOL

        self.SetFileInformationByHandle = kernel32.SetFileInformationByHandle
        self.SetFileInformationByHandle.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        self.SetFileInformationByHandle.restype = wintypes.BOOL

        self.CloseHandle = kernel32.CloseHandle
        self.CloseHandle.argtypes = [wintypes.HANDLE]
        self.CloseHandle.restype = wintypes.BOOL

        self.GetCurrentProcess = kernel32.GetCurrentProcess
        self.GetCurrentProcess.argtypes = []
        self.GetCurrentProcess.restype = wintypes.HANDLE

        self.NtCreateFile = ntdll.NtCreateFile
        self.NtCreateFile.argtypes = [
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.DWORD,
            ctypes.POINTER(_OBJECT_ATTRIBUTES),
            ctypes.POINTER(_IO_STATUS_BLOCK),
            ctypes.c_void_p,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            ctypes.c_void_p,
            wintypes.ULONG,
        ]
        self.NtCreateFile.restype = wintypes.LONG

        self.RtlNtStatusToDosError = ntdll.RtlNtStatusToDosError
        self.RtlNtStatusToDosError.argtypes = [wintypes.LONG]
        self.RtlNtStatusToDosError.restype = wintypes.ULONG

        self.NtSetInformationFile = ntdll.NtSetInformationFile
        self.NtSetInformationFile.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_IO_STATUS_BLOCK),
            wintypes.LPVOID,
            wintypes.ULONG,
            ctypes.c_int,
        ]
        self.NtSetInformationFile.restype = wintypes.LONG

        self.SetFilePointerEx = kernel32.SetFilePointerEx
        self.SetFilePointerEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_longlong,
            ctypes.POINTER(ctypes.c_longlong),
            wintypes.DWORD,
        ]
        self.SetFilePointerEx.restype = wintypes.BOOL

        self.SetEndOfFile = kernel32.SetEndOfFile
        self.SetEndOfFile.argtypes = [wintypes.HANDLE]
        self.SetEndOfFile.restype = wintypes.BOOL

        self.GetVolumePathNameW = kernel32.GetVolumePathNameW
        self.GetVolumePathNameW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        self.GetVolumePathNameW.restype = wintypes.BOOL

        self.GetDriveTypeW = kernel32.GetDriveTypeW
        self.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
        self.GetDriveTypeW.restype = wintypes.UINT

        self.GetVolumeInformationW = kernel32.GetVolumeInformationW
        self.GetVolumeInformationW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        self.GetVolumeInformationW.restype = wintypes.BOOL

        self.ConvertStringSecurityDescriptorToSecurityDescriptorW = (
            advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
        )
        self.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.ULONG),
        ]
        self.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

        self.OpenProcessToken = advapi32.OpenProcessToken
        self.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        self.OpenProcessToken.restype = wintypes.BOOL

        self.DuplicateToken = advapi32.DuplicateToken
        self.DuplicateToken.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        self.DuplicateToken.restype = wintypes.BOOL

        self.GetTokenInformation = advapi32.GetTokenInformation
        self.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.GetTokenInformation.restype = wintypes.BOOL

        self.EqualSid = advapi32.EqualSid
        self.EqualSid.argtypes = [wintypes.LPVOID, wintypes.LPVOID]
        self.EqualSid.restype = wintypes.BOOL

        self.GetSecurityInfo = advapi32.GetSecurityInfo
        self.GetSecurityInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.LPVOID),
        ]
        self.GetSecurityInfo.restype = wintypes.DWORD

        self.SetSecurityInfo = advapi32.SetSecurityInfo
        self.SetSecurityInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.LPVOID,
        ]
        self.SetSecurityInfo.restype = wintypes.DWORD

        self.GetSecurityDescriptorControl = advapi32.GetSecurityDescriptorControl
        self.GetSecurityDescriptorControl.argtypes = [
            wintypes.LPVOID,
            ctypes.POINTER(wintypes.USHORT),
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.GetSecurityDescriptorControl.restype = wintypes.BOOL

        self.GetSecurityDescriptorDacl = advapi32.GetSecurityDescriptorDacl
        self.GetSecurityDescriptorDacl.argtypes = [
            wintypes.LPVOID,
            ctypes.POINTER(wintypes.BOOL),
            ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.BOOL),
        ]
        self.GetSecurityDescriptorDacl.restype = wintypes.BOOL

        self.ConvertSecurityDescriptorToStringSecurityDescriptorW = (
            advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
        )
        self.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(wintypes.ULONG),
        ]
        self.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL

        self.MapGenericMask = advapi32.MapGenericMask
        self.MapGenericMask.argtypes = [
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(_GENERIC_MAPPING),
        ]
        self.MapGenericMask.restype = None

        self.AccessCheck = advapi32.AccessCheck
        self.AccessCheck.argtypes = [
            wintypes.LPVOID,
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(_GENERIC_MAPPING),
            wintypes.LPVOID,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.BOOL),
        ]
        self.AccessCheck.restype = wintypes.BOOL

        self.LocalFree = kernel32.LocalFree
        self.LocalFree.argtypes = [wintypes.HLOCAL]
        self.LocalFree.restype = wintypes.HLOCAL

    @staticmethod
    def _last_error(label: str) -> OSError:
        return OSError(ctypes.get_last_error(), label)

    @staticmethod
    def _extended_path(path: Path) -> str:
        value = os.path.abspath(str(path))
        if value.startswith("\\\\?\\"):
            return value
        if value.startswith("\\\\"):
            return "\\\\?\\UNC\\" + value[2:]
        return "\\\\?\\" + value

    def open_root(self, path: Path, *, desired_access: int) -> _NativeHandle:
        raw = self.CreateFileW(
            self._extended_path(path),
            desired_access,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        value = int(raw) if raw is not None else 0
        if value in {0, ctypes.c_void_p(-1).value}:
            raise self._last_error("workspace root open failed")
        return _NativeHandle(self, value)

    def open_relative(
        self,
        parent: _NativeHandle,
        name: str,
        *,
        desired_access: int,
        share_access: int,
        disposition: int,
        options: int,
        security_descriptor: int | None = None,
    ) -> _NativeHandle:
        name_buffer = ctypes.create_unicode_buffer(name)
        encoded_length = len(name.encode("utf-16-le", errors="strict"))
        object_name = _UNICODE_STRING(
            Length=encoded_length,
            MaximumLength=encoded_length + 2,
            Buffer=ctypes.cast(name_buffer, wintypes.LPWSTR),
        )
        attributes = _OBJECT_ATTRIBUTES(
            Length=ctypes.sizeof(_OBJECT_ATTRIBUTES),
            RootDirectory=wintypes.HANDLE(parent.value),
            ObjectName=ctypes.pointer(object_name),
            Attributes=OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE,
            SecurityDescriptor=(
                ctypes.c_void_p(security_descriptor) if security_descriptor else None
            ),
            SecurityQualityOfService=None,
        )
        io_status = _IO_STATUS_BLOCK()
        raw = wintypes.HANDLE()
        status = int(
            self.NtCreateFile(
                ctypes.byref(raw),
                desired_access,
                ctypes.byref(attributes),
                ctypes.byref(io_status),
                None,
                FILE_ATTRIBUTE_NORMAL,
                share_access,
                disposition,
                options | FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT,
                None,
                0,
            )
        )
        if status < 0:
            code = int(self.RtlNtStatusToDosError(status))
            raise OSError(code, "relative workspace open failed")
        return _NativeHandle(self, int(raw.value))

    def identity(self, handle: _NativeHandle) -> _FileIdentity:
        tag = _FILE_ATTRIBUTE_TAG_INFO()
        if not self.GetFileInformationByHandleEx(
            handle.value,
            FILE_ATTRIBUTE_TAG_INFO_CLASS,
            ctypes.byref(tag),
            ctypes.sizeof(tag),
        ):
            raise self._last_error("workspace attribute inspection failed")
        if tag.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT:
            raise WorkspaceMutationError(
                "Linked paths are not available to workspace mutations.",
                status=403,
                code="workspace_path_forbidden",
            )

        file_id = _FILE_ID_INFO()
        if not self.GetFileInformationByHandleEx(
            handle.value,
            FILE_ID_INFO_CLASS,
            ctypes.byref(file_id),
            ctypes.sizeof(file_id),
        ):
            raise self._last_error("workspace identity inspection failed")

        standard = _FILE_STANDARD_INFO()
        if not self.GetFileInformationByHandleEx(
            handle.value,
            FILE_STANDARD_INFO_CLASS,
            ctypes.byref(standard),
            ctypes.sizeof(standard),
        ):
            raise self._last_error("workspace kind inspection failed")
        return _FileIdentity(
            volume_serial=int(file_id.VolumeSerialNumber),
            file_id=bytes(file_id.FileId.Identifier),
            is_directory=bool(standard.Directory),
            number_of_links=int(standard.NumberOfLinks),
            size=int(standard.EndOfFile),
        )

    def seek_start(self, handle: _NativeHandle) -> None:
        if not self.SetFilePointerEx(handle.value, 0, None, 0):
            raise self._last_error("workspace seek failed")

    def iter_bytes(self, handle: _NativeHandle) -> Iterable[bytes]:
        self.seek_start(handle)
        while True:
            buffer = ctypes.create_string_buffer(64 * 1024)
            count = wintypes.DWORD()
            if not self.ReadFile(
                handle.value,
                buffer,
                len(buffer),
                ctypes.byref(count),
                None,
            ):
                raise self._last_error("workspace read failed")
            if count.value == 0:
                return
            yield bytes(buffer.raw[: count.value])

    def read_bytes(self, handle: _NativeHandle, *, maximum: int) -> bytes:
        chunks: list[bytes] = []
        size = 0
        for chunk in self.iter_bytes(handle):
            size += len(chunk)
            if size > maximum:
                raise WorkspaceMutationError(
                    "The file is too large for the text editor.",
                    status=413,
                    code="workspace_file_too_large",
                )
            chunks.append(chunk)
        return b"".join(chunks)

    def hash_and_size(self, handle: _NativeHandle, *, maximum: int) -> tuple[str, int]:
        digest = hashlib.sha256()
        size = 0
        for chunk in self.iter_bytes(handle):
            size += len(chunk)
            if size > maximum:
                raise WorkspaceMutationError(
                    "The staged file is too large.",
                    status=413,
                    code="workspace_import_too_large",
                )
            digest.update(chunk)
        return digest.hexdigest(), size

    def write_chunk(self, handle: _NativeHandle, chunk: bytes) -> None:
        offset = 0
        while offset < len(chunk):
            block = chunk[offset : offset + 64 * 1024]
            written = wintypes.DWORD()
            buffer = ctypes.create_string_buffer(block, len(block))
            if not self.WriteFile(
                handle.value,
                buffer,
                len(block),
                ctypes.byref(written),
                None,
            ):
                raise self._last_error("workspace write failed")
            if written.value <= 0:
                raise OSError(ERROR_INVALID_PARAMETER, "workspace write made no progress")
            offset += int(written.value)

    def truncate(self, handle: _NativeHandle) -> None:
        if not self.SetEndOfFile(handle.value):
            raise self._last_error("workspace truncate failed")

    def flush(self, handle: _NativeHandle) -> None:
        if not self.FlushFileBuffers(handle.value):
            raise self._last_error("workspace flush failed")

    def lock(self, handle: _NativeHandle) -> _OVERLAPPED:
        overlapped = _OVERLAPPED()
        if not self.LockFileEx(
            handle.value,
            LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY,
            0,
            0xFFFFFFFF,
            0xFFFFFFFF,
            ctypes.byref(overlapped),
        ):
            raise self._last_error("workspace byte lock failed")
        return overlapped

    def unlock(self, handle: _NativeHandle, overlapped: _OVERLAPPED) -> None:
        if not self.UnlockFileEx(
            handle.value,
            0,
            0xFFFFFFFF,
            0xFFFFFFFF,
            ctypes.byref(overlapped),
        ):
            raise self._last_error("workspace byte unlock failed")

    def rename_relative(
        self,
        handle: _NativeHandle,
        parent: _NativeHandle,
        name: str,
    ) -> None:
        encoded = name.encode("utf-16-le", errors="strict")
        offset = _FILE_RENAME_INFO.FileName.offset
        storage = ctypes.create_string_buffer(
            max(ctypes.sizeof(_FILE_RENAME_INFO), offset + len(encoded) + 2)
        )
        info = _FILE_RENAME_INFO.from_buffer(storage)
        info.ReplaceIfExists = False
        info.RootDirectory = wintypes.HANDLE(parent.value)
        info.FileNameLength = len(encoded)
        ctypes.memmove(ctypes.addressof(storage) + offset, encoded, len(encoded))
        if self.SetFileInformationByHandle(
            handle.value,
            FILE_RENAME_INFO_CLASS,
            storage,
            len(storage),
        ):
            return
        win32_error = ctypes.get_last_error()
        if win32_error != ERROR_INVALID_PARAMETER:
            raise OSError(win32_error, "workspace publish failed")

        # Windows' Win32 wrapper rejects a non-null RootDirectory on some
        # supported local builds even though FILE_RENAME_INFO documents it.
        # The native operation accepts the identical retained-handle buffer and
        # preserves the required no-path-reopen/no-replace semantics.
        io_status = _IO_STATUS_BLOCK()
        status = int(
            self.NtSetInformationFile(
                handle.value,
                ctypes.byref(io_status),
                storage,
                len(storage),
                10,  # FileRenameInformation
            )
        )
        if status < 0:
            raise OSError(
                int(self.RtlNtStatusToDosError(status)),
                "workspace publish failed",
            )

    def delete_on_close(self, handle: _NativeHandle) -> None:
        info = _FILE_DISPOSITION_INFO(DeleteFile=True)
        if not self.SetFileInformationByHandle(
            handle.value,
            FILE_DISPOSITION_INFO_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            raise self._last_error("workspace journal cleanup failed")

    def volume_kind(self, path: Path) -> tuple[bool, str]:
        volume_path = ctypes.create_unicode_buffer(32768)
        if not self.GetVolumePathNameW(str(path), volume_path, len(volume_path)):
            raise self._last_error("workspace volume resolution failed")
        local = int(self.GetDriveTypeW(volume_path.value)) == DRIVE_FIXED
        filesystem = ctypes.create_unicode_buffer(64)
        if not self.GetVolumeInformationW(
            volume_path.value,
            None,
            0,
            None,
            None,
            None,
            filesystem,
            len(filesystem),
        ):
            raise self._last_error("workspace filesystem inspection failed")
        return local, filesystem.value.upper()

    def access_check(self, handle: _NativeHandle, *, desired_access: int) -> None:
        descriptor = wintypes.LPVOID()
        status = int(
            self.GetSecurityInfo(
                handle.value,
                SE_FILE_OBJECT,
                OWNER_SECURITY_INFORMATION
                | GROUP_SECURITY_INFORMATION
                | DACL_SECURITY_INFORMATION,
                None,
                None,
                None,
                None,
                ctypes.byref(descriptor),
            )
        )
        if status != 0:
            raise OSError(status, "workspace journal access descriptor failed")

        process_token = wintypes.HANDLE()
        impersonation_token = wintypes.HANDLE()
        try:
            if not self.OpenProcessToken(
                self.GetCurrentProcess(),
                TOKEN_QUERY | TOKEN_DUPLICATE,
                ctypes.byref(process_token),
            ):
                raise self._last_error("workspace journal process token failed")
            if not self.DuplicateToken(
                process_token,
                SECURITY_IMPERSONATION,
                ctypes.byref(impersonation_token),
            ):
                raise self._last_error("workspace journal impersonation token failed")

            mapping = _GENERIC_MAPPING(
                GenericRead=0x00120089,
                GenericWrite=0x00120116,
                GenericExecute=0x001200A0,
                GenericAll=0x001F01FF,
            )
            requested = wintypes.DWORD(desired_access)
            self.MapGenericMask(ctypes.byref(requested), ctypes.byref(mapping))
            privilege_length = wintypes.DWORD(1024)
            privileges = ctypes.create_string_buffer(privilege_length.value)
            granted = wintypes.DWORD()
            access_status = wintypes.BOOL()

            checked = self.AccessCheck(
                descriptor,
                impersonation_token,
                requested,
                ctypes.byref(mapping),
                privileges,
                ctypes.byref(privilege_length),
                ctypes.byref(granted),
                ctypes.byref(access_status),
            )
            if not checked and ctypes.get_last_error() == ERROR_INSUFFICIENT_BUFFER:
                privileges = ctypes.create_string_buffer(privilege_length.value)
                checked = self.AccessCheck(
                    descriptor,
                    impersonation_token,
                    requested,
                    ctypes.byref(mapping),
                    privileges,
                    ctypes.byref(privilege_length),
                    ctypes.byref(granted),
                    ctypes.byref(access_status),
                )
            if not checked:
                raise self._last_error("workspace journal access check failed")
            if not access_status.value or (granted.value & requested.value) != requested.value:
                raise OSError(ERROR_ACCESS_DENIED, "workspace journal access denied")
        finally:
            if impersonation_token.value:
                self.CloseHandle(impersonation_token)
            if process_token.value:
                self.CloseHandle(process_token)
            if descriptor.value:
                self.LocalFree(descriptor)

    def _owner_is_current_process_user(self, owner: wintypes.LPVOID) -> bool:
        process_token = wintypes.HANDLE()
        try:
            if not self.OpenProcessToken(
                self.GetCurrentProcess(),
                TOKEN_QUERY,
                ctypes.byref(process_token),
            ):
                raise self._last_error("workspace journal process token failed")
            required = wintypes.DWORD()
            self.GetTokenInformation(
                process_token,
                TOKEN_USER,
                None,
                0,
                ctypes.byref(required),
            )
            if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER or not required.value:
                raise self._last_error("workspace journal token user sizing failed")
            buffer = ctypes.create_string_buffer(required.value)
            if not self.GetTokenInformation(
                process_token,
                TOKEN_USER,
                buffer,
                len(buffer),
                ctypes.byref(required),
            ):
                raise self._last_error("workspace journal token user failed")
            token_user = ctypes.cast(buffer, ctypes.POINTER(_TOKEN_USER)).contents
            return bool(self.EqualSid(owner, token_user.User.Sid))
        finally:
            if process_token.value:
                self.CloseHandle(process_token)

    def require_protected_owner_system_dacl(self, handle: _NativeHandle) -> None:
        owner = wintypes.LPVOID()
        descriptor = wintypes.LPVOID()
        string_descriptor = wintypes.LPWSTR()
        status = int(
            self.GetSecurityInfo(
                handle.value,
                SE_FILE_OBJECT,
                OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                ctypes.byref(owner),
                None,
                None,
                None,
                ctypes.byref(descriptor),
            )
        )
        if status != 0:
            raise OSError(status, "workspace journal security descriptor failed")
        try:
            control = wintypes.USHORT()
            revision = wintypes.DWORD()
            if not self.GetSecurityDescriptorControl(
                descriptor,
                ctypes.byref(control),
                ctypes.byref(revision),
            ):
                raise self._last_error("workspace journal DACL control failed")
            if not control.value & SE_DACL_PROTECTED:
                raise OSError(ERROR_ACCESS_DENIED, "workspace journal DACL is inherited")
            if not owner.value or not self._owner_is_current_process_user(owner):
                raise OSError(ERROR_ACCESS_DENIED, "workspace journal owner mismatch")
            if not self.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                descriptor,
                1,
                DACL_SECURITY_INFORMATION,
                ctypes.byref(string_descriptor),
                None,
            ):
                raise self._last_error("workspace journal DACL conversion failed")
            sddl = string_descriptor.value or ""
            allowed = {
                "D:P(A;;FA;;;OW)(A;;FA;;;SY)",
                "D:P(A;;FA;;;SY)(A;;FA;;;OW)",
                "D:PAI(A;;FA;;;OW)(A;;FA;;;SY)",
                "D:PAI(A;;FA;;;SY)(A;;FA;;;OW)",
            }
            if sddl not in allowed:
                raise OSError(ERROR_ACCESS_DENIED, "workspace journal DACL mismatch")
        finally:
            if ctypes.cast(string_descriptor, wintypes.LPVOID).value:
                self.LocalFree(ctypes.cast(string_descriptor, wintypes.HLOCAL))
            if descriptor.value:
                self.LocalFree(descriptor)

    def protect_owner_system_dacl(self, handle: _NativeHandle) -> None:
        with self.protected_security_descriptor() as descriptor:
            present = wintypes.BOOL()
            defaulted = wintypes.BOOL()
            dacl = wintypes.LPVOID()
            if not self.GetSecurityDescriptorDacl(
                descriptor,
                ctypes.byref(present),
                ctypes.byref(dacl),
                ctypes.byref(defaulted),
            ):
                raise self._last_error("workspace journal DACL extraction failed")
            if not present.value or not dacl.value:
                raise OSError(ERROR_ACCESS_DENIED, "workspace journal DACL is missing")
            status = int(
                self.SetSecurityInfo(
                    handle.value,
                    SE_FILE_OBJECT,
                    DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION,
                    None,
                    None,
                    dacl,
                    None,
                )
            )
            if status != 0:
                raise OSError(status, "workspace journal DACL protection failed")
        self.require_protected_owner_system_dacl(handle)

    @contextmanager
    def protected_security_descriptor(self):
        pointer = wintypes.LPVOID()
        if not self.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "D:P(A;;FA;;;OW)(A;;FA;;;SY)",
            1,
            ctypes.byref(pointer),
            None,
        ):
            raise self._last_error("workspace journal security descriptor failed")
        try:
            yield int(pointer.value)
        finally:
            self.LocalFree(pointer)


@dataclass
class _NativeHandle:
    native: WindowsNativeApi
    value: int
    closed: bool = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.native.CloseHandle(self.value)

    def __enter__(self) -> _NativeHandle:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def harden_workspace_runtime_boundary(path: str | Path) -> None:
    """Apply and verify the owner/SYSTEM-only DACL on `.pdo/runtime`."""

    native = WindowsNativeApi()
    handle = native.open_root(
        Path(path),
        desired_access=READ_CONTROL | WRITE_DAC | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
    )
    try:
        identity = native.identity(handle)
        if not identity.is_directory:
            raise OSError(ERROR_DIRECTORY, "workspace runtime boundary is not a directory")
        native.protect_owner_system_dacl(handle)
    finally:
        handle.close()


@dataclass
class _PinnedChain:
    native: WindowsNativeApi
    handles: list[_NativeHandle] = field(default_factory=list)
    identities: list[_FileIdentity] = field(default_factory=list)

    @property
    def final(self) -> _NativeHandle:
        return self.handles[-1]

    def append(self, handle: _NativeHandle, *, expect_directory: bool) -> None:
        identity = self.native.identity(handle)
        if identity.is_directory != expect_directory:
            handle.close()
            raise WorkspaceMutationError(
                "The workspace item has the wrong kind.",
                status=409,
                code="workspace_wrong_kind",
            )
        self.handles.append(handle)
        self.identities.append(identity)

    def recheck(self) -> None:
        for handle, expected in zip(self.handles, self.identities, strict=True):
            current = self.native.identity(handle)
            if current.token != expected.token or current.is_directory != expected.is_directory:
                raise WorkspaceMutationError(
                    "The workspace path changed during validation.",
                    status=409,
                    code="workspace_path_identity_changed",
                )

    def close(self) -> None:
        for handle in reversed(self.handles):
            handle.close()


@dataclass
class _TransactionHandles:
    chain: _PinnedChain
    directory: _NativeHandle
    recovery_id: str
    files: dict[str, _NativeHandle] = field(default_factory=dict)

    def close(self) -> None:
        for handle in tuple(self.files.values()):
            handle.close()
        self.files.clear()
        self.directory.close()
        self.chain.close()


def _error_code(error: OSError) -> int:
    return int(getattr(error, "winerror", None) or error.errno or 0)


def _safe_error(
    error: OSError,
    *,
    missing_code: str = "workspace_parent_not_found",
    busy_code: str = "workspace_parent_busy",
) -> WorkspaceMutationError:
    code = _error_code(error)
    if code in _MISSING_ERRORS:
        return WorkspaceMutationError(
            "The workspace item was not found.",
            status=404,
            code=missing_code,
        )
    if code in _EXISTS_ERRORS:
        return WorkspaceMutationError(
            "A file or folder already has that name.",
            status=409,
            code="workspace_path_exists",
        )
    if code in _BUSY_ERRORS:
        return WorkspaceMutationError(
            "The workspace item is busy.",
            status=423,
            code=busy_code,
        )
    if code in {ERROR_ACCESS_DENIED, ERROR_DIRECTORY, ERROR_NOT_A_REPARSE_POINT}:
        return WorkspaceMutationError(
            "The workspace path is not available for this operation.",
            status=403,
            code="workspace_path_forbidden",
        )
    return WorkspaceMutationError(
        "The workspace operation failed.",
        status=500,
        code="workspace_write_failed",
    )


def _strict_text(data: bytes) -> str:
    if len(data) > MAX_TEXT_BYTES:
        raise WorkspaceMutationError(
            "The file is too large for the text editor.",
            status=413,
            code="workspace_file_too_large",
        )
    try:
        content = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise WorkspaceMutationError(
            "The current file is not valid UTF-8 text.",
            status=415,
            code="workspace_invalid_utf8",
        ) from error
    if "\x00" in content:
        raise WorkspaceMutationError(
            "The current file contains binary data.",
            status=415,
            code="workspace_binary_file",
        )
    return content


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


class WindowsLocalWorkspaceMutationAdapter:
    adapter_name = "windows-local-v1"

    def __init__(
        self,
        *,
        native: WindowsNativeApi | None = None,
        faults: set[str] | None = None,
    ) -> None:
        self.native = native or WindowsNativeApi()
        self._faults = set(faults or ())

    def _fault(self, stage: str) -> None:
        if stage in self._faults:
            raise OSError(ERROR_INVALID_PARAMETER, f"injected {stage} failure")

    def _open_root(self, authority: ProjectWorkspaceAuthority, *, writable: bool) -> _PinnedChain:
        access = FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | FILE_READ_DATA | SYNCHRONIZE
        if writable:
            access |= FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY
        try:
            root = self.native.open_root(authority.root, desired_access=access)
            chain = _PinnedChain(self.native)
            chain.append(root, expect_directory=True)
            return chain
        except WorkspaceMutationError:
            raise
        except OSError as error:
            raise _safe_error(error, missing_code="workspace_authority_not_found") from error

    def _open_directory_relative(
        self,
        parent: _NativeHandle,
        name: str,
        *,
        writable: bool,
        delete_access: bool = False,
        read_control: bool = False,
    ) -> _NativeHandle:
        access = FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | FILE_READ_DATA | SYNCHRONIZE
        if writable:
            access |= FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY
        if delete_access:
            access |= DELETE
        if read_control:
            access |= READ_CONTROL
        return self.native.open_relative(
            parent,
            name,
            desired_access=access,
            share_access=FILE_SHARE_READ | FILE_SHARE_WRITE,
            disposition=FILE_OPEN,
            options=FILE_DIRECTORY_FILE,
        )

    def _pin_directory(
        self,
        authority: ProjectWorkspaceAuthority,
        relative: str,
        *,
        writable_final: bool,
    ) -> _PinnedChain:
        components = relative.split("/") if relative else []
        chain = self._open_root(authority, writable=writable_final and not components)
        try:
            for index, component in enumerate(components):
                handle = self._open_directory_relative(
                    chain.final,
                    component,
                    writable=writable_final and index == len(components) - 1,
                )
                chain.append(handle, expect_directory=True)
            return chain
        except WorkspaceMutationError:
            chain.close()
            raise
        except OSError as error:
            chain.close()
            raise _safe_error(error) from error

    def _open_target(
        self,
        authority: ProjectWorkspaceAuthority,
        path: str,
        *,
        write: bool,
    ) -> tuple[_PinnedChain, _NativeHandle, _FileIdentity]:
        parent, _, name = path.rpartition("/")
        chain = self._pin_directory(authority, parent, writable_final=False)
        access = FILE_READ_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE
        share = FILE_SHARE_READ | FILE_SHARE_WRITE
        if write:
            access |= FILE_WRITE_DATA | FILE_WRITE_ATTRIBUTES
            share = FILE_SHARE_READ
        try:
            target = self.native.open_relative(
                chain.final,
                name,
                desired_access=access,
                share_access=share,
                disposition=FILE_OPEN,
                options=FILE_NON_DIRECTORY_FILE,
            )
            identity = self.native.identity(target)
            if identity.is_directory:
                raise WorkspaceMutationError(
                    "The workspace item is a directory.",
                    status=409,
                    code="workspace_wrong_kind",
                )
            return chain, target, identity
        except WorkspaceMutationError:
            chain.close()
            raise
        except OSError as error:
            chain.close()
            raise _safe_error(
                error,
                missing_code="workspace_file_not_found",
                busy_code="workspace_file_busy" if write else "workspace_parent_busy",
            ) from error

    def _require_single_link_target(
        self,
        target: _NativeHandle,
        expected: _FileIdentity,
        *,
        recovery_id: str | None = None,
    ) -> _FileIdentity:
        current = self.native.identity(target)
        detail = {"recovery_id": recovery_id} if recovery_id else None
        if current.token != expected.token or current.is_directory:
            raise WorkspaceMutationError(
                "The file changed during validation.",
                status=409,
                code=(
                    "workspace_recovery_conflict"
                    if recovery_id
                    else "workspace_path_identity_changed"
                ),
                detail=detail,
            )
        if current.number_of_links != 1:
            raise WorkspaceMutationError(
                "Hard-linked files are not available to workspace mutations.",
                status=409,
                code="workspace_hard_link_unsupported",
                detail=detail,
            )
        return current

    def _boundary_chain(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        read_control_final: bool = False,
    ) -> _PinnedChain:
        chain = self._open_root(authority, writable=False)
        try:
            components = (".pdo", *self._journal_boundary_components(authority))
            for index, component in enumerate(components):
                handle = self._open_directory_relative(
                    chain.final,
                    component,
                    writable=False,
                    read_control=read_control_final and index == len(components) - 1,
                )
                chain.append(handle, expect_directory=True)
            return chain
        except Exception:
            chain.close()
            raise

    def _read_gitignore(self, authority: ProjectWorkspaceAuthority) -> bytes:
        chain = self._open_root(authority, writable=False)
        file_handle: _NativeHandle | None = None
        try:
            pdo = self._open_directory_relative(chain.final, ".pdo", writable=False)
            chain.append(pdo, expect_directory=True)
            file_handle = self.native.open_relative(
                chain.final,
                ".gitignore",
                desired_access=FILE_READ_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                share_access=FILE_SHARE_READ | FILE_SHARE_WRITE,
                disposition=FILE_OPEN,
                options=FILE_NON_DIRECTORY_FILE,
            )
            self.native.identity(file_handle)
            return self.native.read_bytes(file_handle, maximum=64 * 1024)
        finally:
            if file_handle is not None:
                file_handle.close()
            chain.close()

    def _journal_boundary_components(
        self,
        authority: ProjectWorkspaceAuthority,
    ) -> tuple[str, ...]:
        body = self._read_gitignore(authority).decode("utf-8", errors="strict")
        ignored = {
            line.strip().replace("\\", "/").casefold()
            for line in body.splitlines()
            if line.strip()
        }
        if ".control/" in ignored or ".control/*" in ignored:
            return _CURRENT_JOURNAL_BOUNDARY
        if "runtime/*" in ignored or "runtime/" in ignored:
            return _LEGACY_JOURNAL_BOUNDARY
        raise WorkspaceMutationError(
            "The PDO internal-control boundary is unavailable.",
            status=503,
            code="workspace_attachment_unavailable",
        )

    def _probe_pdo(self, authority: ProjectWorkspaceAuthority) -> None:
        components = self._journal_boundary_components(authority)
        boundary_path = authority.root / ".pdo"
        for component in components:
            boundary_path /= component
        if not boundary_path.exists() and components == _CURRENT_JOURNAL_BOUNDARY:
            parent_components = (".pdo", *components[:-1])
            chain = self._open_root(authority, writable=False)
            try:
                for index, component in enumerate(parent_components):
                    try:
                        handle = self._open_directory_relative(
                            chain.final,
                            component,
                            writable=index == len(parent_components) - 1,
                            read_control=True,
                        )
                    except OSError as error:
                        if _error_code(error) not in _MISSING_ERRORS or component != ".control":
                            raise
                        handle = chain.final
                        self.native.access_check(
                            handle,
                            desired_access=FILE_ADD_SUBDIRECTORY | WRITE_DAC,
                        )
                        with self.native.protected_security_descriptor():
                            pass
                        return
                    chain.append(handle, expect_directory=True)
                self.native.access_check(
                    chain.final,
                    desired_access=FILE_ADD_SUBDIRECTORY | WRITE_DAC,
                )
                with self.native.protected_security_descriptor():
                    pass
                return
            finally:
                chain.close()
        try:
            security_chain = self._boundary_chain(authority, read_control_final=True)
            try:
                self.native.require_protected_owner_system_dacl(security_chain.final)
                self.native.access_check(
                    security_chain.final,
                    desired_access=FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY | WRITE_DAC,
                )
                with self.native.protected_security_descriptor():
                    pass
            finally:
                security_chain.close()
        except (OSError, WorkspaceMutationError) as error:
            raise _JournalBoundaryUnavailable from error

    def capabilities(self, authority: ProjectWorkspaceAuthority) -> dict[str, Any]:
        try:
            local, filesystem = self.native.volume_kind(authority.root)
        except OSError:
            return {"state": "unavailable", "reason": "primitive_probe_failed", "recovery_items": []}
        if not local or filesystem not in {"NTFS", "REFS"}:
            return {"state": "unavailable", "reason": "unsupported_volume", "recovery_items": []}
        try:
            self._probe_pdo(authority)
        except _JournalBoundaryUnavailable:
            return {
                "state": "unavailable",
                "reason": "recovery_journal_unavailable",
                "recovery_items": [],
            }
        except (OSError, UnicodeError, WorkspaceMutationError):
            return {"state": "unavailable", "reason": "pdo_unavailable", "recovery_items": []}
        try:
            items = self._scan_recovery(authority)
        except (OSError, UnicodeError, ValueError, WorkspaceMutationError):
            return {
                "state": "unavailable",
                "reason": "recovery_journal_unavailable",
                "recovery_items": [],
            }
        if items:
            state = (
                "recovery_required"
                if any(item["state"] == "recovery_required" for item in items)
                else "cleanup_required"
            )
            return {"state": state, "adapter": self.adapter_name, "recovery_items": items}
        return {
            "state": "available",
            "adapter": self.adapter_name,
            "max_text_bytes": MAX_TEXT_BYTES,
            "max_import_bytes": MAX_IMPORT_BYTES,
            "max_import_files": MAX_IMPORT_FILES,
            "supports_rename": True,
            "supports_delete": True,
            "supports_recursive_delete": False,
            "recovery_items": [],
        }

    def _require_available(self, authority: ProjectWorkspaceAuthority) -> None:
        capability = self.capabilities(authority)
        if capability["state"] == "available":
            return
        reason = capability.get("reason")
        if reason in {"unsupported_volume", "primitive_probe_failed"}:
            raise WorkspaceMutationError(
                "Workspace mutations are not approved on this volume.",
                status=501,
                code="workspace_mutation_volume_unsupported",
            )
        if reason == "pdo_unavailable":
            raise WorkspaceMutationError(
                "The repository attachment is temporarily unavailable.",
                status=503,
                code="workspace_attachment_unavailable",
            )
        raise WorkspaceMutationError(
            "Workspace recovery must be resolved before another mutation.",
            status=409,
            code="workspace_recovery_required",
        )

    def _create_child(
        self,
        parent: _NativeHandle,
        name: str,
        *,
        directory: bool,
        delete_access: bool = False,
        write_through: bool = False,
        security_descriptor: int | None = None,
    ) -> _NativeHandle:
        access = FILE_READ_ATTRIBUTES | SYNCHRONIZE
        options = FILE_DIRECTORY_FILE if directory else FILE_NON_DIRECTORY_FILE
        if directory:
            access |= FILE_LIST_DIRECTORY | FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY
        else:
            access |= FILE_READ_DATA | FILE_WRITE_DATA | FILE_WRITE_ATTRIBUTES
        if delete_access:
            access |= DELETE
        if write_through:
            options |= FILE_WRITE_THROUGH
        if security_descriptor:
            access |= READ_CONTROL
        return self.native.open_relative(
            parent,
            name,
            desired_access=access,
            share_access=FILE_SHARE_READ | FILE_SHARE_WRITE,
            disposition=FILE_CREATE,
            options=options,
            security_descriptor=security_descriptor,
        )

    def create_file(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        parent: str,
        name: str,
    ) -> dict[str, Any]:
        self._require_available(authority)
        chain = self._pin_directory(authority, parent, writable_final=True)
        created: _NativeHandle | None = None
        try:
            chain.recheck()
            created = self._create_child(chain.final, name, directory=False)
            identity = self.native.identity(created)
            self.native.flush(created)
            chain.recheck()
            return {
                "path": f"{parent}/{name}" if parent else name,
                "kind": "file",
                "revision": hashlib.sha256(b"").hexdigest(),
                "size": identity.size,
                "recovery_cleanup_required": False,
            }
        except WorkspaceMutationError:
            raise
        except OSError as error:
            raise _safe_error(error) from error
        finally:
            if created is not None:
                created.close()
            chain.close()

    def create_directory(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        parent: str,
        name: str,
    ) -> dict[str, Any]:
        self._require_available(authority)
        chain = self._pin_directory(authority, parent, writable_final=True)
        created: _NativeHandle | None = None
        try:
            chain.recheck()
            created = self._create_child(chain.final, name, directory=True)
            self.native.identity(created)
            chain.recheck()
            return {
                "path": f"{parent}/{name}" if parent else name,
                "kind": "directory",
                "recovery_cleanup_required": False,
            }
        except WorkspaceMutationError:
            raise
        except OSError as error:
            raise _safe_error(error) from error
        finally:
            if created is not None:
                created.close()
            chain.close()

    def _open_mutation_target(
        self,
        parent: _NativeHandle,
        name: str,
        *,
        delete: bool,
    ) -> _NativeHandle:
        access = FILE_READ_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE
        if delete:
            access |= DELETE
        return self.native.open_relative(
            parent,
            name,
            desired_access=access,
            share_access=FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            disposition=FILE_OPEN,
            options=FILE_OPEN_REPARSE_POINT,
        )

    def rename_entry(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        new_name: str,
        expected_revision: str | None = None,
    ) -> dict[str, Any]:
        self._require_available(authority)
        parent, _, name = path.rpartition("/")
        new_path = f"{parent}/{new_name}" if parent else new_name
        destination_parent, _, _ = new_path.rpartition("/")
        source_chain = self._pin_directory(authority, parent, writable_final=True)
        destination_chain: _PinnedChain | None = None
        target: _NativeHandle | None = None
        try:
            source_chain.recheck()
            target = self._open_mutation_target(source_chain.final, name, delete=True)
            identity = self.native.identity(target)
            revision: str | None = None
            size: int | None = None
            if expected_revision is not None:
                if identity.is_directory:
                    raise WorkspaceMutationError(
                        "A directory cannot carry a file revision.",
                        status=409,
                        code="workspace_wrong_kind",
                    )
                revision, size = self.native.hash_and_size(target, maximum=MAX_IMPORT_BYTES)
                if revision != expected_revision:
                    raise WorkspaceMutationError(
                        "The file changed before the rename began.",
                        status=409,
                        code="workspace_revision_conflict",
                    )
            if destination_parent == parent:
                destination_chain = source_chain
            else:
                destination_chain = self._pin_directory(
                    authority,
                    destination_parent,
                    writable_final=True,
                )
            destination_chain.recheck()
            try:
                self.native.rename_relative(
                    target,
                    destination_chain.final,
                    new_name,
                )
            except OSError as error:
                code = _error_code(error)
                if code in _EXISTS_ERRORS | {ERROR_ACCESS_DENIED}:
                    raise WorkspaceMutationError(
                        "A file or folder already has that name.",
                        status=409,
                        code="workspace_path_exists",
                    ) from error
                raise
            source_chain.recheck()
            destination_chain.recheck()
            return {
                "path": new_path,
                "new_path": new_path,
                "kind": "directory" if identity.is_directory else "file",
                **({"revision": revision} if revision is not None else {}),
                **({"size": size} if size is not None else {}),
                "recovery_cleanup_required": False,
            }
        except WorkspaceMutationError:
            raise
        except OSError as error:
            raise _safe_error(error) from error
        finally:
            if target is not None:
                target.close()
            if destination_chain is not None and destination_chain is not source_chain:
                destination_chain.close()
            source_chain.close()

    def delete_entry(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        expected_revision: str | None = None,
    ) -> dict[str, Any]:
        self._require_available(authority)
        parent, _, name = path.rpartition("/")
        chain = self._pin_directory(authority, parent, writable_final=True)
        target: _NativeHandle | None = None
        try:
            chain.recheck()
            target = self._open_mutation_target(chain.final, name, delete=True)
            identity = self.native.identity(target)
            revision: str | None = None
            size: int | None = None
            if expected_revision is not None:
                if identity.is_directory:
                    raise WorkspaceMutationError(
                        "A directory cannot carry a file revision.",
                        status=409,
                        code="workspace_wrong_kind",
                    )
                revision, size = self.native.hash_and_size(target, maximum=MAX_IMPORT_BYTES)
                if revision != expected_revision:
                    raise WorkspaceMutationError(
                        "The file changed before the delete began.",
                        status=409,
                        code="workspace_revision_conflict",
                    )
            self.native.delete_on_close(target)
            target.close()
            target = None
            chain.recheck()
            return {
                "path": path,
                "kind": "directory" if identity.is_directory else "file",
                **({"revision": revision} if revision is not None else {}),
                **({"size": size} if size is not None else {}),
                "recovery_cleanup_required": False,
            }
        except WorkspaceMutationError:
            raise
        except OSError as error:
            if _error_code(error) == 145:  # ERROR_DIR_NOT_EMPTY
                raise WorkspaceMutationError(
                    "The folder is not empty. Recursive folder deletion is not supported.",
                    status=409,
                    code="workspace_directory_not_empty",
                ) from error
            raise _safe_error(error) from error
        finally:
            if target is not None:
                target.close()
            chain.close()

    def _open_or_create_internal_directory(
        self,
        parent: _NativeHandle,
        name: str,
        *,
        security_descriptor: int,
    ) -> _NativeHandle:
        try:
            handle = self._create_child(
                parent,
                name,
                directory=True,
                delete_access=True,
                security_descriptor=security_descriptor,
            )
            try:
                self.native.require_protected_owner_system_dacl(handle)
                return handle
            except Exception:
                handle.close()
                raise
        except OSError as error:
            if _error_code(error) not in _EXISTS_ERRORS:
                raise
        handle = self._open_directory_relative(
            parent,
            name,
            writable=True,
            delete_access=True,
            read_control=True,
        )
        try:
            self.native.require_protected_owner_system_dacl(handle)
            return handle
        except Exception:
            handle.close()
            raise

    def _open_or_create_shared_directory(
        self,
        parent: _NativeHandle,
        name: str,
    ) -> _NativeHandle:
        try:
            return self._create_child(parent, name, directory=True)
        except OSError as error:
            if _error_code(error) not in _EXISTS_ERRORS:
                raise
        return self._open_directory_relative(parent, name, writable=True)

    def _new_transaction(
        self,
        authority: ProjectWorkspaceAuthority,
        category: str,
    ) -> _TransactionHandles:
        with _JOURNAL_LOCK, self.native.protected_security_descriptor() as descriptor:
            chain = self._open_root(authority, writable=False)
            try:
                pdo = self._open_directory_relative(
                    chain.final,
                    ".pdo",
                    writable=True,
                )
                chain.append(pdo, expect_directory=True)
                boundary_components = self._journal_boundary_components(authority)
                for index, component in enumerate(boundary_components):
                    final = index == len(boundary_components) - 1
                    handle = (
                        self._open_or_create_internal_directory(
                            chain.final,
                            component,
                            security_descriptor=descriptor,
                        )
                        if final
                        else self._open_or_create_shared_directory(chain.final, component)
                    )
                    chain.append(handle, expect_directory=True)
                category_handle = self._open_or_create_internal_directory(
                    chain.final,
                    category,
                    security_descriptor=descriptor,
                )
                chain.append(category_handle, expect_directory=True)
                for _ in range(8):
                    recovery_id = secrets.token_hex(16)
                    try:
                        directory = self._create_child(
                            chain.final,
                            recovery_id,
                            directory=True,
                            delete_access=True,
                            security_descriptor=descriptor,
                        )
                        self.native.identity(directory)
                        self.native.require_protected_owner_system_dacl(directory)
                        return _TransactionHandles(chain, directory, recovery_id)
                    except OSError as error:
                        if _error_code(error) not in _EXISTS_ERRORS:
                            raise
                raise OSError(ERROR_ALREADY_EXISTS, "recovery identifier collision")
            except Exception:
                chain.close()
                raise

    def _create_transaction_file(
        self,
        transaction: _TransactionHandles,
        name: str,
    ) -> _NativeHandle:
        with self.native.protected_security_descriptor() as descriptor:
            handle = self._create_child(
                transaction.directory,
                name,
                directory=False,
                delete_access=True,
                write_through=True,
                security_descriptor=descriptor,
            )
        identity = self.native.identity(handle)
        if identity.is_directory or identity.number_of_links != 1:
            handle.close()
            raise OSError(ERROR_ACCESS_DENIED, "workspace journal file identity is unsafe")
        self.native.require_protected_owner_system_dacl(handle)
        transaction.files[name] = handle
        return handle

    def _write_replace(self, handle: _NativeHandle, data: bytes, *, prefix: str) -> None:
        self.native.seek_start(handle)
        self._fault(f"{prefix}_write")
        self.native.write_chunk(handle, data)
        self._fault(f"{prefix}_truncate")
        self.native.truncate(handle)
        self._fault(f"{prefix}_flush")
        self.native.flush(handle)

    def _write_verified_file(
        self,
        handle: _NativeHandle,
        data: bytes,
        *,
        prefix: str,
    ) -> None:
        self._write_replace(handle, data, prefix=prefix)
        self._fault(f"{prefix}_readback")
        observed = self.native.read_bytes(handle, maximum=len(data) + 1)
        if observed != data:
            raise OSError(ERROR_INVALID_PARAMETER, "workspace verification failed")

    def _cleanup_transaction(
        self,
        transaction: _TransactionHandles,
        *,
        retained_files: set[str] | None = None,
    ) -> bool:
        retained = retained_files or set()
        try:
            self._fault("cleanup")
            for name, handle in tuple(transaction.files.items()):
                if name in retained:
                    handle.close()
                else:
                    self.native.delete_on_close(handle)
                    handle.close()
                transaction.files.pop(name, None)
            self.native.delete_on_close(transaction.directory)
            transaction.directory.close()
            transaction.chain.close()
            return True
        except OSError:
            transaction.close()
            return False

    def _prepare_save_journal(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        target_identity: _FileIdentity,
        original: bytes,
        intended: bytes,
    ) -> tuple[_TransactionHandles, dict[str, Any]]:
        transaction: _TransactionHandles | None = None
        try:
            self._fault("journal_create")
            transaction = self._new_transaction(
                authority,
                _JOURNAL_CATEGORIES["save_transaction"],
            )
            original_handle = self._create_transaction_file(transaction, "original.bin")
            self._write_verified_file(original_handle, original, prefix="journal_original")
            manifest = {
                "schema_version": 1,
                "kind": "save_transaction",
                "recovery_id": transaction.recovery_id,
                "repository_public_id": authority.repository_public_id,
                "repository_attachment_public_id": authority.repository_attachment_public_id,
                "path": path,
                "target_file_id": target_identity.token,
                "original_revision": hashlib.sha256(original).hexdigest(),
                "original_size": len(original),
                "intended_revision": hashlib.sha256(intended).hexdigest(),
                "intended_size": len(intended),
                "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            }
            manifest_handle = self._create_transaction_file(transaction, "manifest.json")
            self._write_verified_file(
                manifest_handle,
                _json_bytes(manifest),
                prefix="journal_manifest",
            )
            return transaction, manifest
        except (OSError, WorkspaceMutationError) as error:
            if transaction is not None:
                self._cleanup_transaction(transaction)
            raise WorkspaceMutationError(
                "The recovery journal could not be prepared.",
                status=500,
                code="workspace_backup_failed",
            ) from error

    def save_file(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        content: str,
        expected_revision: str,
    ) -> dict[str, Any]:
        self._require_available(authority)
        intended = content.encode("utf-8", errors="strict")
        chain, target, target_identity = self._open_target(authority, path, write=True)
        lock: _OVERLAPPED | None = None
        transaction: _TransactionHandles | None = None
        try:
            self._require_single_link_target(target, target_identity)
            try:
                lock = self.native.lock(target)
            except OSError as error:
                raise WorkspaceMutationError(
                    "The file is busy.",
                    status=423,
                    code="workspace_file_busy",
                ) from error
            chain.recheck()
            self._require_single_link_target(target, target_identity)
            original = self.native.read_bytes(target, maximum=MAX_TEXT_BYTES + 1)
            _strict_text(original)
            current_revision = hashlib.sha256(original).hexdigest()
            if current_revision != expected_revision:
                raise WorkspaceMutationError(
                    "The file changed on disk.",
                    status=409,
                    code="workspace_revision_conflict",
                    detail={"current_revision": current_revision},
                )
            transaction, manifest = self._prepare_save_journal(
                authority,
                path=path,
                target_identity=target_identity,
                original=original,
                intended=intended,
            )
            intended_revision = str(manifest["intended_revision"])
            try:
                self._require_single_link_target(target, target_identity)
                self._write_replace(target, intended, prefix="target")
                self._fault("target_readback")
                observed = self.native.read_bytes(target, maximum=MAX_TEXT_BYTES + 1)
                if hashlib.sha256(observed).hexdigest() != intended_revision or observed != intended:
                    raise OSError(ERROR_INVALID_PARAMETER, "target verification failed")
                self._require_single_link_target(target, target_identity)
            except (OSError, WorkspaceMutationError) as write_error:
                restored = False
                try:
                    self._write_replace(target, original, prefix="restoration")
                    self._fault("restoration_readback")
                    restored = self.native.read_bytes(
                        target,
                        maximum=MAX_TEXT_BYTES + 1,
                    ) == original
                except (OSError, WorkspaceMutationError):
                    restored = False
                if restored:
                    cleanup_ok = self._cleanup_transaction(transaction)
                    transaction = None
                    detail: dict[str, object] = {"original_preserved": True}
                    if not cleanup_ok:
                        detail.update(
                            recovery_id=manifest["recovery_id"],
                            recovery_cleanup_required=True,
                        )
                    raise WorkspaceMutationError(
                        "The file could not be saved; the original was restored.",
                        status=500,
                        code="workspace_write_failed",
                        detail=detail,
                    ) from write_error
                transaction.close()
                transaction = None
                raise WorkspaceMutationError(
                    "The file requires operator recovery.",
                    status=500,
                    code="workspace_recovery_required",
                    detail={"recovery_id": manifest["recovery_id"]},
                ) from write_error

            cleanup_ok = self._cleanup_transaction(transaction)
            transaction = None
            return {
                "path": path,
                "kind": "file",
                "revision": intended_revision,
                "size": len(intended),
                "content": content,
                "recovery_cleanup_required": not cleanup_ok,
                **(
                    {"recovery_id": manifest["recovery_id"]}
                    if not cleanup_ok
                    else {}
                ),
            }
        finally:
            if transaction is not None:
                transaction.close()
            if lock is not None:
                try:
                    self.native.unlock(target, lock)
                except OSError:
                    pass
            target.close()
            chain.close()

    def begin_import(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        parent: str,
        name: str,
        declared_size: int | None,
    ) -> _WindowsImportTransaction:
        self._require_available(authority)
        parent_chain = self._pin_directory(authority, parent, writable_final=True)
        transaction: _TransactionHandles | None = None
        try:
            parent_chain.recheck()
            transaction = self._new_transaction(
                authority,
                _JOURNAL_CATEGORIES["import_staging"],
            )
            payload = self._create_transaction_file(transaction, "payload.bin")
            identity = self.native.identity(payload)
            return _WindowsImportTransaction(
                adapter=self,
                authority=authority,
                parent=parent,
                name=name,
                declared_size=declared_size,
                parent_chain=parent_chain,
                transaction=transaction,
                payload_identity=identity,
            )
        except Exception:
            if transaction is not None:
                self._cleanup_transaction(transaction)
            parent_chain.close()
            raise

    def _category_path(self, authority: ProjectWorkspaceAuthority, category: str) -> Path:
        path = authority.root / ".pdo"
        for component in self._journal_boundary_components(authority):
            path /= component
        return path / category

    def _require_protected_internal_directory(self, handle: _NativeHandle) -> None:
        identity = self.native.identity(handle)
        if not identity.is_directory:
            raise OSError(ERROR_DIRECTORY, "workspace journal item is not a directory")
        self.native.require_protected_owner_system_dacl(handle)

    def _require_protected_internal_file(self, handle: _NativeHandle) -> None:
        identity = self.native.identity(handle)
        if identity.is_directory or identity.number_of_links != 1:
            raise OSError(ERROR_ACCESS_DENIED, "workspace journal file identity is unsafe")
        self.native.require_protected_owner_system_dacl(handle)

    def _read_manifest_for_id(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        kind: str,
        recovery_id: str,
    ) -> dict[str, Any]:
        category = _JOURNAL_CATEGORIES[kind]
        chain = self._boundary_chain(authority)
        transaction_directory: _NativeHandle | None = None
        manifest_handle: _NativeHandle | None = None
        try:
            category_handle = self._open_directory_relative(
                chain.final,
                category,
                writable=False,
                read_control=True,
            )
            self._require_protected_internal_directory(category_handle)
            chain.append(category_handle, expect_directory=True)
            transaction_directory = self._open_directory_relative(
                chain.final,
                recovery_id,
                writable=False,
                read_control=True,
            )
            self._require_protected_internal_directory(transaction_directory)
            manifest_handle = self.native.open_relative(
                transaction_directory,
                "manifest.json",
                desired_access=(
                    FILE_READ_DATA | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE
                ),
                share_access=FILE_SHARE_READ | FILE_SHARE_WRITE,
                disposition=FILE_OPEN,
                options=FILE_NON_DIRECTORY_FILE,
            )
            self._require_protected_internal_file(manifest_handle)
            raw = self.native.read_bytes(manifest_handle, maximum=64 * 1024)
            payload = json.loads(raw.decode("utf-8", errors="strict"))
            if not isinstance(payload, dict):
                raise ValueError("manifest must be an object")
            return payload
        finally:
            if manifest_handle is not None:
                manifest_handle.close()
            if transaction_directory is not None:
                transaction_directory.close()
            chain.close()

    def _current_target(
        self,
        authority: ProjectWorkspaceAuthority,
        path: str,
    ) -> tuple[str | None, str | None]:
        try:
            chain, target, identity = self._open_target(authority, path, write=False)
        except WorkspaceMutationError as error:
            if error.code == "workspace_file_not_found":
                return None, None
            raise
        try:
            revision, _ = self.native.hash_and_size(target, maximum=MAX_IMPORT_BYTES)
            return revision, identity.token
        finally:
            target.close()
            chain.close()

    @contextmanager
    def _locked_current_target(
        self,
        authority: ProjectWorkspaceAuthority,
        path: str,
        *,
        recovery_id: str,
    ):
        chain, target, identity = self._open_target(authority, path, write=True)
        lock: _OVERLAPPED | None = None
        try:
            self._require_single_link_target(
                target,
                identity,
                recovery_id=recovery_id,
            )
            try:
                lock = self.native.lock(target)
            except OSError as error:
                raise WorkspaceMutationError(
                    "The recovery target is busy.",
                    status=423,
                    code="workspace_file_busy",
                    detail={"recovery_id": recovery_id},
                ) from error
            chain.recheck()
            current = self._require_single_link_target(
                target,
                identity,
                recovery_id=recovery_id,
            )
            revision, _ = self.native.hash_and_size(target, maximum=MAX_IMPORT_BYTES)
            yield revision, current, target
        finally:
            if lock is not None:
                try:
                    self.native.unlock(target, lock)
                except OSError:
                    pass
            target.close()
            chain.close()

    def _validate_manifest(
        self,
        authority: ProjectWorkspaceAuthority,
        payload: dict[str, Any],
        *,
        expected_kind: str,
        recovery_id: str,
    ) -> dict[str, Any]:
        if (
            payload.get("schema_version") != 1
            or payload.get("kind") != expected_kind
            or payload.get("recovery_id") != recovery_id
            or payload.get("repository_public_id") != authority.repository_public_id
            or payload.get("repository_attachment_public_id")
            != authority.repository_attachment_public_id
        ):
            raise ValueError("journal authority mismatch")
        path = validate_workspace_path(str(payload.get("path") or ""))
        payload["path"] = path
        for field_name in ("intended_revision",):
            value = payload.get(field_name)
            if not isinstance(value, str) or not _SHA256.fullmatch(value):
                raise ValueError("journal revision invalid")
        if expected_kind == "save_transaction":
            if not isinstance(payload.get("original_revision"), str) or not _SHA256.fullmatch(
                payload["original_revision"]
            ):
                raise ValueError("journal revision invalid")
            if not isinstance(payload.get("target_file_id"), str):
                raise ValueError("journal target identity invalid")
        return payload

    def _recovery_item(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        kind: str,
        recovery_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        current_revision, _ = self._current_target(authority, payload["path"])
        state = "cleanup_required"
        if kind == "save_transaction" and current_revision not in {
            payload["original_revision"],
            payload["intended_revision"],
        }:
            state = "recovery_required"
        item = {
            "kind": kind,
            "recovery_id": recovery_id,
            "path": payload["path"],
            "state": state,
            "intended_revision": payload["intended_revision"],
            "current_revision": current_revision,
        }
        if kind == "save_transaction":
            item["original_revision"] = payload["original_revision"]
        return item

    def _scan_recovery(self, authority: ProjectWorkspaceAuthority) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for kind, category in _JOURNAL_CATEGORIES.items():
            category_path = self._category_path(authority, category)
            if not category_path.exists():
                continue
            chain = self._boundary_chain(authority)
            try:
                category_handle = self._open_directory_relative(
                    chain.final,
                    category,
                    writable=False,
                    read_control=True,
                )
                self._require_protected_internal_directory(category_handle)
                chain.append(category_handle, expect_directory=True)
                names = sorted(entry.name for entry in os.scandir(category_path))
                for recovery_id in names:
                    if not _RECOVERY_ID.fullmatch(recovery_id):
                        raise ValueError("invalid recovery entry")
                    payload = self._read_manifest_for_id(
                        authority,
                        kind=kind,
                        recovery_id=recovery_id,
                    )
                    payload = self._validate_manifest(
                        authority,
                        payload,
                        expected_kind=kind,
                        recovery_id=recovery_id,
                    )
                    items.append(self._recovery_item(
                        authority,
                        kind=kind,
                        recovery_id=recovery_id,
                        payload=payload,
                    ))
            finally:
                chain.close()
        return sorted(items, key=lambda item: (item["recovery_id"], item["kind"]))

    def _find_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        recovery_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        found: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for kind in _JOURNAL_CATEGORIES:
            try:
                payload = self._read_manifest_for_id(
                    authority,
                    kind=kind,
                    recovery_id=recovery_id,
                )
            except OSError as error:
                if _error_code(error) in _MISSING_ERRORS:
                    continue
                raise
            payload = self._validate_manifest(
                authority,
                payload,
                expected_kind=kind,
                recovery_id=recovery_id,
            )
            found.append((
                self._recovery_item(
                    authority,
                    kind=kind,
                    recovery_id=recovery_id,
                    payload=payload,
                ),
                payload,
            ))
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise WorkspaceMutationError(
                "The recovery identifier is ambiguous.",
                status=500,
                code="workspace_recovery_failed",
                detail={"recovery_id": recovery_id},
            )
        raise WorkspaceMutationError(
            "The recovery record was not found.",
            status=404,
            code="workspace_recovery_not_found",
        )

    def inspect_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
    ) -> dict[str, Any]:
        item, manifest = self._find_recovery(authority, recovery_id)
        result = dict(item)
        if item["kind"] != "save_transaction":
            return result

        chain: _PinnedChain | None = None
        target: _NativeHandle | None = None
        try:
            chain, target, identity = self._open_target(
                authority,
                manifest["path"],
                write=False,
            )
            if identity.token != manifest["target_file_id"]:
                raise WorkspaceMutationError(
                    "The recovery target changed identity.",
                    status=409,
                    code="workspace_recovery_conflict",
                    detail={"recovery_id": recovery_id},
                )
            current = self.native.read_bytes(target, maximum=MAX_TEXT_BYTES + 1)
            content = _strict_text(current)
            revision = hashlib.sha256(current).hexdigest()
            result["current"] = {
                "repository_public_id": authority.repository_public_id,
                "repository_attachment_public_id": (
                    authority.repository_attachment_public_id
                ),
                "path": manifest["path"],
                "content": content,
                "revision": revision,
                "size": len(current),
            }
        except WorkspaceMutationError as error:
            result["current"] = None
            result["current_error"] = error.code
        finally:
            if target is not None:
                target.close()
            if chain is not None:
                chain.close()
        return result

    def _open_original(
        self,
        authority: ProjectWorkspaceAuthority,
        recovery_id: str,
    ) -> bytes:
        chain = self._boundary_chain(authority)
        directory: _NativeHandle | None = None
        original: _NativeHandle | None = None
        try:
            category = self._open_directory_relative(
                chain.final,
                _JOURNAL_CATEGORIES["save_transaction"],
                writable=False,
                read_control=True,
            )
            self._require_protected_internal_directory(category)
            chain.append(category, expect_directory=True)
            directory = self._open_directory_relative(
                chain.final,
                recovery_id,
                writable=False,
                read_control=True,
            )
            self._require_protected_internal_directory(directory)
            original = self.native.open_relative(
                directory,
                "original.bin",
                desired_access=(
                    FILE_READ_DATA | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE
                ),
                share_access=FILE_SHARE_READ,
                disposition=FILE_OPEN,
                options=FILE_NON_DIRECTORY_FILE,
            )
            self._require_protected_internal_file(original)
            return self.native.read_bytes(original, maximum=MAX_TEXT_BYTES + 1)
        finally:
            if original is not None:
                original.close()
            if directory is not None:
                directory.close()
            chain.close()

    def _delete_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        kind: str,
        recovery_id: str,
    ) -> bool:
        chain = self._boundary_chain(authority)
        directory: _NativeHandle | None = None
        files: list[_NativeHandle] = []
        try:
            category = self._open_directory_relative(
                chain.final,
                _JOURNAL_CATEGORIES[kind],
                writable=True,
                delete_access=True,
                read_control=True,
            )
            self._require_protected_internal_directory(category)
            chain.append(category, expect_directory=True)
            directory = self._open_directory_relative(
                chain.final,
                recovery_id,
                writable=True,
                delete_access=True,
                read_control=True,
            )
            self._require_protected_internal_directory(directory)
            for name in ("manifest.json", "original.bin", "payload.bin"):
                try:
                    handle = self.native.open_relative(
                        directory,
                        name,
                        desired_access=(
                            DELETE | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE
                        ),
                        share_access=FILE_SHARE_READ | FILE_SHARE_WRITE,
                        disposition=FILE_OPEN,
                        options=FILE_NON_DIRECTORY_FILE,
                    )
                except OSError as error:
                    if _error_code(error) in _MISSING_ERRORS:
                        continue
                    raise
                self._require_protected_internal_file(handle)
                files.append(handle)
            self._fault("cleanup")
            for handle in files:
                self.native.delete_on_close(handle)
                handle.close()
            files.clear()
            self.native.delete_on_close(directory)
            directory.close()
            directory = None
            return True
        except OSError:
            return False
        finally:
            for handle in files:
                handle.close()
            if directory is not None:
                directory.close()
            chain.close()

    def restore_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
    ) -> dict[str, Any]:
        with _JOURNAL_LOCK:
            return self._restore_recovery_locked(
                authority,
                recovery_id=recovery_id,
            )

    def _restore_recovery_locked(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
    ) -> dict[str, Any]:
        item, manifest = self._find_recovery(authority, recovery_id)
        if item["kind"] != "save_transaction":
            raise WorkspaceMutationError(
                "This recovery action does not apply to an import staging record.",
                status=409,
                code="workspace_recovery_wrong_kind",
            )
        original = self._open_original(authority, recovery_id)
        if hashlib.sha256(original).hexdigest() != manifest["original_revision"]:
            raise WorkspaceMutationError(
                "The recovery record failed integrity validation.",
                status=500,
                code="workspace_recovery_failed",
                detail={"recovery_id": recovery_id},
            )
        with self._locked_current_target(
            authority,
            manifest["path"],
            recovery_id=recovery_id,
        ) as (current_revision, identity, target):
            if identity.token != manifest["target_file_id"]:
                raise WorkspaceMutationError(
                    "The recovery target changed identity.",
                    status=409,
                    code="workspace_recovery_conflict",
                    detail={"recovery_id": recovery_id},
                )
            if current_revision in {
                manifest["original_revision"],
                manifest["intended_revision"],
            }:
                raise WorkspaceMutationError(
                    "The recovery target no longer requires restoration.",
                    status=409,
                    code="workspace_recovery_conflict",
                    detail={"recovery_id": recovery_id, "current_revision": current_revision},
                )
            try:
                self._require_single_link_target(
                    target,
                    identity,
                    recovery_id=recovery_id,
                )
                self._write_replace(target, original, prefix="restoration")
                restored = self.native.read_bytes(target, maximum=MAX_TEXT_BYTES + 1)
                if restored != original:
                    raise OSError(ERROR_INVALID_PARAMETER, "recovery verification failed")
                self._require_single_link_target(
                    target,
                    identity,
                    recovery_id=recovery_id,
                )
            except (OSError, WorkspaceMutationError) as error:
                raise WorkspaceMutationError(
                    "The recovery restore failed and remains quarantined.",
                    status=500,
                    code="workspace_recovery_failed",
                    detail={"recovery_id": recovery_id},
                ) from error
            if not self._delete_recovery(
                authority,
                kind="save_transaction",
                recovery_id=recovery_id,
            ):
                raise WorkspaceMutationError(
                    "The restored recovery record still requires cleanup.",
                    status=500,
                    code="workspace_recovery_failed",
                    detail={"recovery_id": recovery_id},
                )
        return {
            "path": manifest["path"],
            "kind": "file",
            "revision": manifest["original_revision"],
            "size": manifest["original_size"],
            "recovery_id": recovery_id,
            "recovery_resolved": True,
        }

    def keep_current(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
        expected_current_revision: str,
    ) -> dict[str, Any]:
        with _JOURNAL_LOCK:
            return self._keep_current_locked(
                authority,
                recovery_id=recovery_id,
                expected_current_revision=expected_current_revision,
            )

    def _keep_current_locked(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
        expected_current_revision: str,
    ) -> dict[str, Any]:
        item, manifest = self._find_recovery(authority, recovery_id)
        if item["kind"] != "save_transaction":
            raise WorkspaceMutationError(
                "This recovery action does not apply to an import staging record.",
                status=409,
                code="workspace_recovery_wrong_kind",
            )
        with self._locked_current_target(
            authority,
            manifest["path"],
            recovery_id=recovery_id,
        ) as (current_revision, identity, _target):
            if (
                current_revision != expected_current_revision
                or identity.token != manifest["target_file_id"]
            ):
                raise WorkspaceMutationError(
                    "The recovery target changed after review.",
                    status=409,
                    code="workspace_recovery_conflict",
                    detail={"recovery_id": recovery_id, "current_revision": current_revision},
                )
            if not self._delete_recovery(
                authority,
                kind="save_transaction",
                recovery_id=recovery_id,
            ):
                raise WorkspaceMutationError(
                    "The recovery record could not be cleaned.",
                    status=500,
                    code="workspace_recovery_failed",
                    detail={"recovery_id": recovery_id},
                )
        return {
            "path": manifest["path"],
            "kind": "file",
            "revision": current_revision,
            "recovery_id": recovery_id,
            "recovery_resolved": True,
        }

    def cleanup_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
        expected_current_revision: str | None,
    ) -> dict[str, Any]:
        with _JOURNAL_LOCK:
            return self._cleanup_recovery_locked(
                authority,
                recovery_id=recovery_id,
                expected_current_revision=expected_current_revision,
            )

    def _cleanup_recovery_locked(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
        expected_current_revision: str | None,
    ) -> dict[str, Any]:
        item, manifest = self._find_recovery(authority, recovery_id)
        if item["kind"] == "save_transaction":
            if expected_current_revision is None:
                raise WorkspaceMutationError(
                    "The reviewed current revision is required for save cleanup.",
                    status=422,
                    code="workspace_revision_required",
                    detail={"recovery_id": recovery_id},
                )
            with self._locked_current_target(
                authority,
                manifest["path"],
                recovery_id=recovery_id,
            ) as (current_revision, identity, _target):
                if (
                    current_revision != expected_current_revision
                    or identity.token != manifest["target_file_id"]
                ):
                    raise WorkspaceMutationError(
                        "The recovery target changed after review.",
                        status=409,
                        code="workspace_recovery_conflict",
                        detail={
                            "recovery_id": recovery_id,
                            "current_revision": current_revision,
                        },
                    )
                if not self._delete_recovery(
                    authority,
                    kind=item["kind"],
                    recovery_id=recovery_id,
                ):
                    raise WorkspaceMutationError(
                        "The recovery record could not be cleaned.",
                        status=500,
                        code="workspace_recovery_failed",
                        detail={"recovery_id": recovery_id},
                    )
        elif not self._delete_recovery(
            authority,
            kind=item["kind"],
            recovery_id=recovery_id,
        ):
            raise WorkspaceMutationError(
                "The recovery record could not be cleaned.",
                status=500,
                code="workspace_recovery_failed",
                detail={"recovery_id": recovery_id},
            )
        return {
            "path": manifest["path"],
            "recovery_id": recovery_id,
            "recovery_resolved": True,
        }


class _WindowsImportTransaction:
    def __init__(
        self,
        *,
        adapter: WindowsLocalWorkspaceMutationAdapter,
        authority: ProjectWorkspaceAuthority,
        parent: str,
        name: str,
        declared_size: int | None,
        parent_chain: _PinnedChain,
        transaction: _TransactionHandles,
        payload_identity: _FileIdentity,
    ) -> None:
        self._adapter = adapter
        self._authority = authority
        self._parent = parent
        self._name = name
        self._declared_size = declared_size
        self._parent_chain = parent_chain
        self._transaction = transaction
        self._payload_identity = payload_identity
        self._digest = hashlib.sha256()
        self._size = 0
        self._closed = False
        self._published = False

    @property
    def _payload(self) -> _NativeHandle:
        return self._transaction.files["payload.bin"]

    def write(self, chunk: bytes) -> None:
        if self._closed:
            raise WorkspaceMutationError(
                "The import transaction is closed.",
                status=409,
                code="workspace_import_failed",
            )
        if self._size + len(chunk) > MAX_IMPORT_BYTES:
            self.abort()
            raise WorkspaceMutationError(
                "The imported file is too large.",
                status=413,
                code="workspace_import_too_large",
            )
        try:
            self._adapter._fault("import_write")
            self._adapter.native.write_chunk(self._payload, chunk)
        except OSError as error:
            self.abort()
            raise WorkspaceMutationError(
                "The imported file could not be staged.",
                status=500,
                code="workspace_import_failed",
                detail={"target_preserved": True},
            ) from error
        self._digest.update(chunk)
        self._size += len(chunk)

    def _close(self, *, preserve_transaction: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        if preserve_transaction:
            self._transaction.close()
        self._parent_chain.close()

    def commit(self) -> dict[str, Any]:
        if self._closed:
            raise WorkspaceMutationError(
                "The import transaction is closed.",
                status=409,
                code="workspace_import_failed",
            )
        target_path = f"{self._parent}/{self._name}" if self._parent else self._name
        try:
            if self._declared_size is not None and self._declared_size != self._size:
                raise WorkspaceMutationError(
                    "The import body ended at an unexpected size.",
                    status=400,
                    code="workspace_import_failed",
                )
            self._adapter._fault("import_flush")
            self._adapter.native.flush(self._payload)
            self._adapter._fault("import_readback")
            revision, size = self._adapter.native.hash_and_size(
                self._payload,
                maximum=MAX_IMPORT_BYTES,
            )
            if revision != self._digest.hexdigest() or size != self._size:
                raise OSError(ERROR_INVALID_PARAMETER, "staged import verification failed")
            manifest = {
                "schema_version": 1,
                "kind": "import_staging",
                "recovery_id": self._transaction.recovery_id,
                "repository_public_id": self._authority.repository_public_id,
                "repository_attachment_public_id": (
                    self._authority.repository_attachment_public_id
                ),
                "path": target_path,
                "intended_revision": revision,
                "intended_size": size,
                "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            }
            self._adapter._fault("import_manifest")
            manifest_handle = self._adapter._create_transaction_file(
                self._transaction,
                "manifest.json",
            )
            self._adapter._write_verified_file(
                manifest_handle,
                _json_bytes(manifest),
                prefix="import_manifest",
            )
            self._parent_chain.recheck()
            if self._adapter.native.identity(self._payload).token != self._payload_identity.token:
                raise WorkspaceMutationError(
                    "The staged file changed identity.",
                    status=409,
                    code="workspace_path_identity_changed",
                )
            self._adapter._fault("import_publish")
            try:
                self._adapter.native.rename_relative(
                    self._payload,
                    self._parent_chain.final,
                    self._name,
                )
            except OSError as error:
                if _error_code(error) in _EXISTS_ERRORS | {ERROR_ACCESS_DENIED}:
                    raise WorkspaceMutationError(
                        "A file or folder already has that name.",
                        status=409,
                        code="workspace_path_exists",
                    ) from error
                raise
            self._published = True
            self._adapter._fault("import_publish_readback")
            published_revision, published_size = self._adapter.native.hash_and_size(
                self._payload,
                maximum=MAX_IMPORT_BYTES,
            )
            if (
                self._adapter.native.identity(self._payload).token
                != self._payload_identity.token
                or published_revision != revision
                or published_size != size
            ):
                raise WorkspaceMutationError(
                    "The published file failed identity verification.",
                    status=500,
                    code="workspace_import_failed",
                    detail={"target_preserved": False},
                )
            self._payload.close()
            self._transaction.files.pop("payload.bin", None)
            cleanup_ok = self._adapter._cleanup_transaction(self._transaction)
            self._closed = True
            self._parent_chain.close()
            return {
                "path": target_path,
                "kind": "file",
                "revision": revision,
                "size": size,
                "recovery_cleanup_required": not cleanup_ok,
                **(
                    {"recovery_id": self._transaction.recovery_id}
                    if not cleanup_ok
                    else {}
                ),
            }
        except WorkspaceMutationError:
            if not self._published:
                self.abort()
            else:
                self._close(preserve_transaction=True)
            raise
        except OSError as error:
            recovery_id = self._transaction.recovery_id
            if not self._published:
                cleanup_ok = self._adapter._cleanup_transaction(self._transaction)
                self._closed = True
                self._parent_chain.close()
            else:
                cleanup_ok = False
                self._close(preserve_transaction=True)
            raise WorkspaceMutationError(
                "The imported file could not be published.",
                status=500,
                code="workspace_import_failed",
                detail={
                    "target_preserved": not self._published,
                    **(
                        {"recovery_id": recovery_id}
                        if not cleanup_ok
                        else {}
                    ),
                },
            ) from error

    def abort(self) -> None:
        if self._closed:
            return
        self._adapter._cleanup_transaction(self._transaction)
        self._closed = True
        self._parent_chain.close()
