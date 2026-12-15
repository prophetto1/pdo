"""Project-scoped workspace mutation policy and adapter boundary."""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
import unicodedata
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from typing import Any, Protocol, TypeVar

from app.observability import get_tracer
from app.schemas.project_workspace import ProjectWorkspaceAuthority, WorkspaceDomainError


MAX_TEXT_BYTES = 512 * 1024
MAX_IMPORT_BYTES = 50 * 1024 * 1024
MAX_IMPORT_FILES = 100
MAX_COMPONENT_UTF16_UNITS = 255
MAX_RELATIVE_PATH_UTF16_UNITS = 8192

_REVISION = re.compile(r"^[0-9a-f]{64}$")
_RECOVERY_ID = re.compile(r"^[0-9a-f]{32}$")
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_INVALID_NAME_CHARACTERS = frozenset('<>:"/\\|?*')
_DEVICE_STEMS = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{index}" for index in range(1, 10)),
    *(f"lpt{index}" for index in range(1, 10)),
    "com¹",
    "com²",
    "com³",
    "lpt¹",
    "lpt²",
    "lpt³",
}
_TRANSACTION_PREFIXES = (
    ".pdo/.control",
    ".pdo/runtime/workspace-file-transactions",
    ".pdo/runtime/workspace-file-imports",
)

logger = logging.getLogger("pdo.workspace.mutations")
T = TypeVar("T")


class WorkspaceMutationError(WorkspaceDomainError):
    pass


class WorkspaceImportTransaction(Protocol):
    def write(self, chunk: bytes) -> None: ...

    def commit(self) -> dict[str, Any]: ...

    def abort(self) -> None: ...


class WorkspaceMutationAdapter(Protocol):
    def capabilities(self, authority: ProjectWorkspaceAuthority) -> dict[str, Any]: ...

    def create_file(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        parent: str,
        name: str,
    ) -> dict[str, Any]: ...

    def create_directory(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        parent: str,
        name: str,
    ) -> dict[str, Any]: ...

    def save_file(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        content: str,
        expected_revision: str,
    ) -> dict[str, Any]: ...

    def rename_entry(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        new_name: str,
        expected_revision: str | None = None,
    ) -> dict[str, Any]: ...

    def delete_entry(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        expected_revision: str | None = None,
    ) -> dict[str, Any]: ...

    def begin_import(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        parent: str,
        name: str,
        declared_size: int | None,
    ) -> WorkspaceImportTransaction: ...

    def inspect_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
    ) -> dict[str, Any]: ...

    def restore_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
    ) -> dict[str, Any]: ...

    def keep_current(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
        expected_current_revision: str,
    ) -> dict[str, Any]: ...

    def cleanup_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
        expected_current_revision: str | None,
    ) -> dict[str, Any]: ...


def _utf16_units(value: str) -> int:
    try:
        return len(value.encode("utf-16-le", errors="strict")) // 2
    except UnicodeEncodeError as error:
        raise WorkspaceMutationError(
            "The name contains invalid Unicode.",
            status=400,
            code="workspace_invalid_name",
        ) from error


def validate_workspace_name(name: str) -> str:
    if not isinstance(name, str) or not name:
        raise WorkspaceMutationError(
            "A file or folder name is required.",
            status=400,
            code="workspace_invalid_name",
        )
    if unicodedata.normalize("NFC", name) != name:
        raise WorkspaceMutationError(
            "The name must already use Unicode NFC.",
            status=400,
            code="workspace_invalid_name",
        )
    if _utf16_units(name) > MAX_COMPONENT_UTF16_UNITS:
        raise WorkspaceMutationError(
            "The file or folder name is too long.",
            status=400,
            code="workspace_invalid_name",
        )
    if name in {".", ".."} or name.endswith((" ", ".")):
        raise WorkspaceMutationError(
            "The file or folder name is not valid on Windows.",
            status=400,
            code="workspace_invalid_name",
        )
    if any(ord(character) <= 0x1F for character in name) or any(
        character in _INVALID_NAME_CHARACTERS for character in name
    ):
        raise WorkspaceMutationError(
            "The file or folder name contains a forbidden character.",
            status=400,
            code="workspace_invalid_name",
        )
    folded = name.casefold()
    if folded == ".git":
        raise WorkspaceMutationError(
            "The file or folder name is reserved by the workspace.",
            status=400,
            code="workspace_invalid_name",
        )
    if folded.split(".", 1)[0] in _DEVICE_STEMS:
        raise WorkspaceMutationError(
            "The file or folder name is reserved by Windows.",
            status=400,
            code="workspace_invalid_name",
        )
    return name


def validate_workspace_path(path: str, *, allow_root: bool = False) -> str:
    if not isinstance(path, str):
        raise WorkspaceMutationError(
            "The workspace path is invalid.",
            status=400,
            code="workspace_invalid_path",
        )
    if path == "" and allow_root:
        return ""
    if (
        not path
        or unicodedata.normalize("NFC", path) != path
        or path.startswith(("/", "\\"))
        or _DRIVE_PREFIX.match(path)
        or "\\" in path
        or _utf16_path_units(path) > MAX_RELATIVE_PATH_UTF16_UNITS
    ):
        raise WorkspaceMutationError(
            "The workspace path must be a normalized repository-relative path.",
            status=400,
            code="workspace_invalid_path",
        )
    components = path.split("/")
    if any(component in {"", ".", ".."} for component in components):
        raise WorkspaceMutationError(
            "The workspace path contains an invalid component.",
            status=400,
            code="workspace_invalid_path",
        )
    if any(component.casefold() == ".git" for component in components):
        raise WorkspaceMutationError(
            "The .git directory is not available to workspace mutations.",
            status=403,
            code="workspace_path_forbidden",
        )
    if components[0].casefold() == ".pdo":
        raise WorkspaceMutationError(
            "The PDO control directory is not available to workspace mutations.",
            status=403,
            code="workspace_path_forbidden",
        )
    for component in components:
        try:
            validate_workspace_name(component)
        except WorkspaceMutationError as error:
            if error.code == "workspace_path_forbidden":
                raise
            raise WorkspaceMutationError(
                "The workspace path contains an invalid component.",
                status=400,
                code="workspace_invalid_path",
            ) from error
    folded = path.casefold()
    if any(
        folded == prefix or folded.startswith(f"{prefix}/")
        for prefix in _TRANSACTION_PREFIXES
    ):
        raise WorkspaceMutationError(
            "The workspace path is reserved for protected transactions.",
            status=403,
            code="workspace_path_forbidden",
        )
    return path


def _utf16_path_units(path: str) -> int:
    try:
        return len(path.encode("utf-16-le", errors="strict")) // 2
    except UnicodeEncodeError as error:
        raise WorkspaceMutationError(
            "The workspace path contains invalid Unicode.",
            status=400,
            code="workspace_invalid_path",
        ) from error


def validate_revision(revision: str, *, field: str = "revision") -> str:
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        raise WorkspaceMutationError(
            f"The {field.replace('_', ' ')} is invalid.",
            status=400,
            code="workspace_invalid_revision",
        )
    return revision


def validate_recovery_id(recovery_id: str) -> str:
    if not isinstance(recovery_id, str) or not _RECOVERY_ID.fullmatch(recovery_id):
        raise WorkspaceMutationError(
            "The recovery identifier is invalid.",
            status=400,
            code="workspace_invalid_recovery_id",
        )
    return recovery_id


def validate_text_content(content: str) -> bytes:
    if not isinstance(content, str):
        raise WorkspaceMutationError(
            "The submitted content must be text.",
            status=400,
            code="workspace_content_not_utf8",
        )
    try:
        encoded = content.encode("utf-8", errors="strict")
    except UnicodeEncodeError as error:
        raise WorkspaceMutationError(
            "The submitted content is not valid UTF-8 text.",
            status=400,
            code="workspace_content_not_utf8",
        ) from error
    if "\x00" in content:
        raise WorkspaceMutationError(
            "The submitted content contains binary data.",
            status=415,
            code="workspace_binary_file",
        )
    if len(encoded) > MAX_TEXT_BYTES:
        raise WorkspaceMutationError(
            "The submitted text is too large.",
            status=413,
            code="workspace_file_too_large",
        )
    return encoded


class _OperationLockLease:
    def __init__(
        self,
        owner: "_OperationLocks",
        key: tuple[str, str, str],
        lock: threading.RLock,
    ) -> None:
        self._owner = owner
        self._key = key
        self._lock = lock
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._lock.release()
        self._owner._release(self._key, self._lock)


class _OperationLocks:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[tuple[str, str, str], tuple[threading.RLock, int]] = {}

    @property
    def active_count(self) -> int:
        with self._guard:
            return len(self._locks)

    def acquire_for(
        self,
        authority: ProjectWorkspaceAuthority,
        relative_target: str,
    ) -> _OperationLockLease:
        key = (
            authority.repository_public_id,
            authority.repository_attachment_public_id,
            relative_target.casefold(),
        )
        with self._guard:
            current = self._locks.get(key)
            lock, users = current if current is not None else (threading.RLock(), 0)
            self._locks[key] = (lock, users + 1)
        try:
            lock.acquire()
        except BaseException:
            self._release(key, lock)
            raise
        return _OperationLockLease(self, key, lock)

    def _release(
        self,
        key: tuple[str, str, str],
        lock: threading.RLock,
    ) -> None:
        with self._guard:
            current = self._locks.get(key)
            if current is None or current[0] is not lock:
                return
            users = current[1] - 1
            if users <= 0:
                self._locks.pop(key, None)
            else:
                self._locks[key] = (lock, users)


_LOCKS = _OperationLocks()


def _target_path(parent: str, name: str) -> str:
    return f"{parent}/{name}" if parent else name


class _BoundedImportTransaction:
    def __init__(
        self,
        transaction: WorkspaceImportTransaction,
        *,
        declared_size: int | None,
        target_lock: _OperationLockLease,
    ) -> None:
        self._transaction = transaction
        self._declared_size = declared_size
        self._lock = target_lock
        self._size = 0
        self._closed = False

    def _release(self) -> None:
        if not self._closed:
            self._closed = True
            self._lock.release()

    def write(self, chunk: bytes) -> None:
        if self._closed:
            raise WorkspaceMutationError(
                "The import transaction is closed.",
                status=409,
                code="workspace_import_failed",
            )
        if not isinstance(chunk, bytes):
            self.abort()
            raise WorkspaceMutationError(
                "The import body is invalid.",
                status=400,
                code="workspace_import_failed",
            )
        if self._size + len(chunk) > MAX_IMPORT_BYTES:
            self.abort()
            raise WorkspaceMutationError(
                "The imported file is too large.",
                status=413,
                code="workspace_import_too_large",
            )
        self._transaction.write(chunk)
        self._size += len(chunk)

    def commit(self) -> dict[str, Any]:
        if self._closed:
            raise WorkspaceMutationError(
                "The import transaction is closed.",
                status=409,
                code="workspace_import_failed",
            )
        try:
            if self._declared_size is not None and self._size != self._declared_size:
                self._transaction.abort()
                raise WorkspaceMutationError(
                    "The import body ended at an unexpected size.",
                    status=400,
                    code="workspace_import_failed",
                )
            return self._transaction.commit()
        finally:
            self._release()

    def abort(self) -> None:
        if self._closed:
            return
        try:
            self._transaction.abort()
        finally:
            self._release()


class WorkspaceMutationService:
    def __init__(self, adapter: WorkspaceMutationAdapter | None = None) -> None:
        self._adapter = adapter or default_workspace_mutation_adapter()

    def _run(
        self,
        operation: str,
        action: Callable[[], T],
        *,
        byte_count: int = 0,
    ) -> T:
        started = time.perf_counter()
        status = 200
        outcome = "success"
        tracer = get_tracer()
        with tracer.start_as_current_span(operation) as span:
            try:
                return action()
            except WorkspaceDomainError as error:
                status = error.status
                outcome = "conflict" if error.status in {409, 423} else "error"
                raise
            except Exception:
                status = 500
                outcome = "error"
                raise
            finally:
                duration_ms = round((time.perf_counter() - started) * 1000, 3)
                for name, value in {
                    "operation": operation,
                    "outcome": outcome,
                    "http.status_code": status,
                    "byte_count": byte_count,
                    "duration_ms": duration_ms,
                }.items():
                    span.set_attribute(name, value)
                logger.info(
                    "workspace mutation operation=%s outcome=%s status=%s bytes=%s duration_ms=%s",
                    operation,
                    outcome,
                    status,
                    byte_count,
                    duration_ms,
                )

    @contextmanager
    def _target_lock(
        self,
        authority: ProjectWorkspaceAuthority,
        target: str,
    ):
        lock = _LOCKS.acquire_for(authority, target)
        try:
            yield lock
        finally:
            lock.release()

    def capabilities(self, authority: ProjectWorkspaceAuthority) -> dict[str, Any]:
        return self._run(
            "pdo.workspace.capabilities",
            lambda: self._adapter.capabilities(authority),
        )

    def create_file(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        parent: str,
        name: str,
    ) -> dict[str, Any]:
        parent = validate_workspace_path(parent, allow_root=True)
        name = validate_workspace_name(name)
        target = _target_path(parent, name)
        with self._target_lock(authority, target):
            return self._run(
                "pdo.workspace.file.create",
                lambda: self._adapter.create_file(authority, parent=parent, name=name),
            )

    def create_directory(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        parent: str,
        name: str,
    ) -> dict[str, Any]:
        parent = validate_workspace_path(parent, allow_root=True)
        name = validate_workspace_name(name)
        target = _target_path(parent, name)
        with self._target_lock(authority, target):
            return self._run(
                "pdo.workspace.directory.create",
                lambda: self._adapter.create_directory(authority, parent=parent, name=name),
            )

    def save_file(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        content: str,
        expected_revision: str,
    ) -> dict[str, Any]:
        path = validate_workspace_path(path)
        encoded = validate_text_content(content)
        expected_revision = validate_revision(expected_revision, field="expected_revision")
        with self._target_lock(authority, path):
            return self._run(
                "pdo.workspace.file.save",
                lambda: self._adapter.save_file(
                    authority,
                    path=path,
                    content=content,
                    expected_revision=expected_revision,
                ),
                byte_count=len(encoded),
            )

    def rename_entry(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        new_name: str,
        expected_revision: str | None = None,
    ) -> dict[str, Any]:
        path = validate_workspace_path(path)
        new_name = validate_workspace_name(new_name)
        parent = path.rpartition("/")[0]
        new_path = _target_path(parent, new_name)
        new_path = validate_workspace_path(new_path)
        if new_path == path:
            raise WorkspaceMutationError(
                "The new name matches the current name.",
                status=409,
                code="workspace_path_unchanged",
            )
        if expected_revision is not None:
            expected_revision = validate_revision(
                expected_revision,
                field="expected_revision",
            )
        with ExitStack() as stack:
            for target in sorted({path, new_path}, key=str.casefold):
                stack.enter_context(self._target_lock(authority, target))
            return self._run(
                "pdo.workspace.entry.rename",
                lambda: self._adapter.rename_entry(
                    authority,
                    path=path,
                    new_name=new_name,
                    expected_revision=expected_revision,
                ),
            )

    def delete_entry(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        path: str,
        expected_revision: str | None = None,
    ) -> dict[str, Any]:
        path = validate_workspace_path(path)
        if expected_revision is not None:
            expected_revision = validate_revision(
                expected_revision,
                field="expected_revision",
            )
        with self._target_lock(authority, path):
            return self._run(
                "pdo.workspace.entry.delete",
                lambda: self._adapter.delete_entry(
                    authority,
                    path=path,
                    expected_revision=expected_revision,
                ),
            )

    def begin_import(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        parent: str,
        name: str,
        declared_size: int | None,
    ) -> WorkspaceImportTransaction:
        parent = validate_workspace_path(parent, allow_root=True)
        name = validate_workspace_name(name)
        if declared_size is not None and (declared_size < 0 or declared_size > MAX_IMPORT_BYTES):
            raise WorkspaceMutationError(
                "The imported file is too large.",
                status=413,
                code="workspace_import_too_large",
            )
        target = _target_path(parent, name)
        lock = _LOCKS.acquire_for(authority, target)
        try:
            transaction = self._run(
                "pdo.workspace.file.import",
                lambda: self._adapter.begin_import(
                    authority,
                    parent=parent,
                    name=name,
                    declared_size=declared_size,
                ),
                byte_count=declared_size or 0,
            )
        except Exception:
            lock.release()
            raise
        return _BoundedImportTransaction(
            transaction,
            declared_size=declared_size,
            target_lock=lock,
        )

    def inspect_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
    ) -> dict[str, Any]:
        recovery_id = validate_recovery_id(recovery_id)
        with self._target_lock(authority, f"recovery:{recovery_id}"):
            return self._run(
                "pdo.workspace.recovery.inspect",
                lambda: self._adapter.inspect_recovery(
                    authority,
                    recovery_id=recovery_id,
                ),
            )

    def restore_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
    ) -> dict[str, Any]:
        recovery_id = validate_recovery_id(recovery_id)
        with self._target_lock(authority, f"recovery:{recovery_id}"):
            return self._run(
                "pdo.workspace.recovery.restore",
                lambda: self._adapter.restore_recovery(
                    authority,
                    recovery_id=recovery_id,
                ),
            )

    def keep_current(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
        expected_current_revision: str,
    ) -> dict[str, Any]:
        recovery_id = validate_recovery_id(recovery_id)
        expected_current_revision = validate_revision(
            expected_current_revision,
            field="expected_current_revision",
        )
        with self._target_lock(authority, f"recovery:{recovery_id}"):
            return self._run(
                "pdo.workspace.recovery.keep_current",
                lambda: self._adapter.keep_current(
                    authority,
                    recovery_id=recovery_id,
                    expected_current_revision=expected_current_revision,
                ),
            )

    def cleanup_recovery(
        self,
        authority: ProjectWorkspaceAuthority,
        *,
        recovery_id: str,
        expected_current_revision: str | None,
    ) -> dict[str, Any]:
        recovery_id = validate_recovery_id(recovery_id)
        if expected_current_revision is not None:
            expected_current_revision = validate_revision(
                expected_current_revision,
                field="expected_current_revision",
            )
        with self._target_lock(authority, f"recovery:{recovery_id}"):
            return self._run(
                "pdo.workspace.recovery.cleanup",
                lambda: self._adapter.cleanup_recovery(
                    authority,
                    recovery_id=recovery_id,
                    expected_current_revision=expected_current_revision,
                ),
            )


class UnsupportedWorkspaceMutationAdapter:
    def capabilities(self, authority: ProjectWorkspaceAuthority) -> dict[str, Any]:
        del authority
        return {
            "state": "unavailable",
            "reason": "unsupported_host",
            "recovery_items": [],
        }

    @staticmethod
    def _unsupported() -> None:
        raise WorkspaceMutationError(
            "Workspace mutations are not supported on this host.",
            status=501,
            code="workspace_mutation_host_unsupported",
        )

    def create_file(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()

    def create_directory(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()

    def save_file(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()

    def rename_entry(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()

    def delete_entry(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()

    def begin_import(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()

    def inspect_recovery(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()

    def restore_recovery(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()

    def keep_current(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()

    def cleanup_recovery(self, authority, **kwargs):
        del authority, kwargs
        self._unsupported()


def default_workspace_mutation_adapter() -> WorkspaceMutationAdapter:
    if sys.platform != "win32":
        return UnsupportedWorkspaceMutationAdapter()
    from app.workspace_mutations_windows import WindowsLocalWorkspaceMutationAdapter

    return WindowsLocalWorkspaceMutationAdapter()
