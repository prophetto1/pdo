"""Stable local-directory identity and cross-process lifecycle locking.

PDO folder review is authorization for one concrete directory object, not only
for a path string.  On Windows an open directory handle also denies delete/
rename sharing while a lifecycle mutation is in flight, closing the
same-path-replacement window for the supported local runtime.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import stat
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


class LocalDirectoryIdentityError(ValueError):
    """A selected folder cannot provide a stable local object identity."""


_PROCESS_LOCKS: dict[str, threading.RLock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


def _process_lock(identity: str) -> threading.RLock:
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(identity)
        if lock is None:
            lock = threading.RLock()
            _PROCESS_LOCKS[identity] = lock
        return lock


def _reject_unsupported_windows_path(path: Path) -> None:
    if os.name != "nt":
        return
    raw = str(path).replace("/", "\\")
    if raw.startswith(("\\\\", "\\\\?\\", "\\\\.\\")):
        raise LocalDirectoryIdentityError(
            "working folder must be a local drive path; UNC and device paths are unsupported"
        )


def _reject_link_or_reparse(metadata: os.stat_result) -> None:
    if stat.S_ISLNK(metadata.st_mode):
        raise LocalDirectoryIdentityError(
            "working folder must be a real directory, not a symbolic link"
        )
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse_flag and int(getattr(metadata, "st_file_attributes", 0)) & reparse_flag:
        raise LocalDirectoryIdentityError(
            "working folder must be a real directory, not a junction or reparse point"
        )


def resolve_stable_local_directory(raw_path: str | Path) -> Path:
    """Resolve one absolute local directory without accepting a linked root."""

    cleaned = str(raw_path or "").strip()
    if not cleaned:
        raise LocalDirectoryIdentityError("working folder path is required")
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        raise LocalDirectoryIdentityError("working folder path must be absolute")
    _reject_unsupported_windows_path(candidate)
    try:
        candidate_metadata = candidate.lstat()
        _reject_link_or_reparse(candidate_metadata)
        resolved = candidate.resolve(strict=True)
        _reject_unsupported_windows_path(resolved)
        resolved_metadata = resolved.lstat()
        _reject_link_or_reparse(resolved_metadata)
    except LocalDirectoryIdentityError:
        raise
    except OSError as exc:
        raise LocalDirectoryIdentityError("working folder path does not exist") from exc
    if not stat.S_ISDIR(resolved_metadata.st_mode):
        raise LocalDirectoryIdentityError("working folder path must be a directory")
    return resolved


if os.name == "nt":
    from ctypes import wintypes

    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _FILE_READ_ATTRIBUTES = 0x0080
    _FILE_SHARE_READ = 0x00000001
    _FILE_SHARE_WRITE = 0x00000002
    _OPEN_EXISTING = 3
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_ABANDONED = 0x00000080
    _WAIT_TIMEOUT = 0x00000102

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_ByHandleFileInformation),
    ]
    _kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    _kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.CreateMutexW.restype = wintypes.HANDLE
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    _kernel32.ReleaseMutex.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


def _windows_directory_handle(path: Path):
    handle = _kernel32.CreateFileW(  # type: ignore[name-defined]
        str(path),
        _FILE_READ_ATTRIBUTES,  # type: ignore[name-defined]
        _FILE_SHARE_READ | _FILE_SHARE_WRITE,  # type: ignore[name-defined]
        None,
        _OPEN_EXISTING,  # type: ignore[name-defined]
        _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,  # type: ignore[name-defined]
        None,
    )
    if not handle or handle == _INVALID_HANDLE_VALUE:  # type: ignore[name-defined]
        raise LocalDirectoryIdentityError(
            "working folder identity could not be opened safely"
        )
    return handle


def _windows_handle_identity(handle) -> str:
    information = _ByHandleFileInformation()  # type: ignore[name-defined]
    if not _kernel32.GetFileInformationByHandle(  # type: ignore[name-defined]
        handle, ctypes.byref(information)
    ):
        raise LocalDirectoryIdentityError(
            "working folder identity could not be inspected safely"
        )
    if information.dwFileAttributes & _FILE_ATTRIBUTE_REPARSE_POINT:  # type: ignore[name-defined]
        raise LocalDirectoryIdentityError(
            "working folder must not be a junction or reparse point"
        )
    file_index = (int(information.nFileIndexHigh) << 32) | int(
        information.nFileIndexLow
    )
    if not information.dwVolumeSerialNumber or not file_index:
        raise LocalDirectoryIdentityError(
            "working folder does not expose a stable local object identity"
        )
    return f"win-v1:{int(information.dwVolumeSerialNumber):08x}:{file_index:016x}"


def _posix_fd_identity(fd: int) -> str:
    metadata = os.fstat(fd)
    if not stat.S_ISDIR(metadata.st_mode) or not metadata.st_dev or not metadata.st_ino:
        raise LocalDirectoryIdentityError(
            "working folder does not expose a stable local object identity"
        )
    return f"posix-v1:{int(metadata.st_dev):x}:{int(metadata.st_ino):x}"


@contextmanager
def _opened_directory(path: Path) -> Iterator[tuple[object, str]]:
    if os.name == "nt":
        handle = _windows_directory_handle(path)
        try:
            yield handle, _windows_handle_identity(handle)
        finally:
            _kernel32.CloseHandle(handle)  # type: ignore[name-defined]
        return

    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise LocalDirectoryIdentityError(
            "working folder identity could not be opened safely"
        ) from exc
    try:
        yield fd, _posix_fd_identity(fd)
    finally:
        os.close(fd)


def directory_object_identity(path: str | Path) -> str:
    resolved = resolve_stable_local_directory(path)
    with _opened_directory(resolved) as (_handle, identity):
        return identity


@contextmanager
def _interprocess_lock(identity: str, *, timeout_seconds: float) -> Iterator[None]:
    lock_name = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    if os.name == "nt":
        mutex = _kernel32.CreateMutexW(  # type: ignore[name-defined]
            None,
            False,
            f"Local\\PDO.ProjectFolderLifecycle.{lock_name}",
        )
        if not mutex:
            raise LocalDirectoryIdentityError(
                "project folder lifecycle lock could not be created"
            )
        try:
            wait_result = _kernel32.WaitForSingleObject(  # type: ignore[name-defined]
                mutex,
                max(1, int(timeout_seconds * 1000)),
            )
            if wait_result == _WAIT_TIMEOUT:  # type: ignore[name-defined]
                raise LocalDirectoryIdentityError(
                    "project folder is busy with another lifecycle operation"
                )
            if wait_result not in {  # type: ignore[name-defined]
                _WAIT_OBJECT_0,
                _WAIT_ABANDONED,
            }:
                raise LocalDirectoryIdentityError(
                    "project folder lifecycle lock could not be acquired"
                )
            try:
                yield
            finally:
                _kernel32.ReleaseMutex(mutex)  # type: ignore[name-defined]
        finally:
            _kernel32.CloseHandle(mutex)  # type: ignore[name-defined]
        return

    import fcntl

    lock_root = Path(tempfile.gettempdir()) / "pdo-project-folder-locks"
    lock_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = lock_root / f"{lock_name}.lock"
    with lock_path.open("a+b") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@dataclass(frozen=True)
class DirectoryIdentityGuard:
    path: Path
    expected_identity: str
    opened_identity: str

    def verify(self) -> None:
        if self.opened_identity != self.expected_identity:
            raise LocalDirectoryIdentityError(
                "working folder object changed after review; review the folder again"
            )
        if os.name != "nt" and directory_object_identity(self.path) != self.expected_identity:
            raise LocalDirectoryIdentityError(
                "working folder object changed during the lifecycle operation"
            )


@contextmanager
def lock_directory_object(
    path: str | Path,
    *,
    expected_identity: str,
    timeout_seconds: float = 30.0,
) -> Iterator[DirectoryIdentityGuard]:
    """Lock and hold the exact reviewed directory object for a mutation."""

    resolved = resolve_stable_local_directory(path)
    expected = str(expected_identity or "").strip()
    if not expected:
        raise LocalDirectoryIdentityError(
            "working folder review did not include a stable object identity"
        )
    with _process_lock(expected):
        with _interprocess_lock(expected, timeout_seconds=timeout_seconds):
            with _opened_directory(resolved) as (_handle, opened_identity):
                guard = DirectoryIdentityGuard(
                    path=resolved,
                    expected_identity=expected,
                    opened_identity=opened_identity,
                )
                guard.verify()
                yield guard
                guard.verify()


__all__ = [
    "DirectoryIdentityGuard",
    "LocalDirectoryIdentityError",
    "directory_object_identity",
    "lock_directory_object",
    "resolve_stable_local_directory",
]
