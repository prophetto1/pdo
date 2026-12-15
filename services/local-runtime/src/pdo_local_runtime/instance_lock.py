"""Held operating-system lock for one local-runtime daemon per user."""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, Self


class AlreadyRunningError(RuntimeError):
    code = "already_running"

    def __init__(self) -> None:
        super().__init__("the PDO local runtime is already running")


class ProcessInstanceLock:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.handle: BinaryIO | None = None
        self.acquired = False

    def _try_lock(self, handle: BinaryIO) -> None:
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(self, handle: BinaryIO) -> None:
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def acquire(self) -> None:
        if self.acquired:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            self._try_lock(handle)
        except (OSError, BlockingIOError):
            handle.close()
            raise AlreadyRunningError() from None
        metadata = (
            f"pid={os.getpid()} started_at={datetime.now(UTC).isoformat()}\n".encode("ascii")
        )
        handle.seek(0)
        handle.truncate()
        handle.write(metadata)
        handle.flush()
        os.fsync(handle.fileno())
        self.handle = handle
        self.acquired = True

    def release(self) -> None:
        handle = self.handle
        if handle is None:
            self.acquired = False
            return
        try:
            if self.acquired:
                self._unlock(handle)
        finally:
            handle.close()
            self.handle = None
            self.acquired = False

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, *_args) -> None:
        self.release()
