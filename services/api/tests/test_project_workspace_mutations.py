from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.routes.project_workspace as project_workspace_routes
from app.auth.local_runtime import require_local_runtime_session
from app.routes.project_workspace import (
    MAX_MUTATION_JSON_BYTES,
    router as project_workspace_router,
)
from app.schemas.project_workspace import ProjectWorkspaceAuthority
from app.session_scope import resolve_session_scope
from app.workspace_mutations import (
    MAX_IMPORT_BYTES,
    MAX_TEXT_BYTES,
    WorkspaceMutationError,
    WorkspaceMutationService,
    _OperationLocks,
    validate_workspace_name,
    validate_workspace_path,
)


class _ImportTransaction:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.aborted = False

    def write(self, chunk: bytes) -> None:
        self.chunks.append(chunk)

    def commit(self) -> dict:
        return {"path": "docs/import.bin", "size": sum(map(len, self.chunks))}

    def abort(self) -> None:
        self.aborted = True


class _Adapter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.transactions: list[_ImportTransaction] = []

    def capabilities(self, authority: ProjectWorkspaceAuthority) -> dict:
        self.calls.append(("capabilities", {"authority": authority}))
        return {"state": "available", "recovery_items": []}

    def create_file(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("create_file", kwargs))
        return {"path": "docs/example.txt", "kind": "file"}

    def create_directory(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("create_directory", kwargs))
        return {"path": "docs/examples", "kind": "directory"}

    def save_file(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("save_file", kwargs))
        return {"path": kwargs["path"], "content": kwargs["content"]}

    def begin_import(self, authority: ProjectWorkspaceAuthority, **kwargs):
        self.calls.append(("begin_import", kwargs))
        transaction = _ImportTransaction()
        self.transactions.append(transaction)
        return transaction

    def inspect_recovery(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("inspect_recovery", kwargs))
        return {"recovery_id": kwargs["recovery_id"], "kind": "save_transaction"}

    def restore_recovery(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("restore_recovery", kwargs))
        return {"recovery_id": kwargs["recovery_id"], "recovery_resolved": True}

    def keep_current(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("keep_current", kwargs))
        return {"recovery_id": kwargs["recovery_id"], "recovery_resolved": True}

    def cleanup_recovery(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("cleanup_recovery", kwargs))
        return {"recovery_id": kwargs["recovery_id"], "recovery_resolved": True}


@pytest.fixture
def authority(tmp_path: Path) -> ProjectWorkspaceAuthority:
    return ProjectWorkspaceAuthority(
        root=tmp_path,
        repository_public_id="repository-public",
        repository_attachment_public_id="attachment-public",
    )


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        ".git",
        "CON",
        "con.txt",
        "COM1.js",
        "LPT².log",
        "bad:name.txt",
        "bad/name.txt",
        "bad\\name.txt",
        "trailing. ",
        "control\x01.txt",
        "e\u0301.txt",
        "x" * 256,
    ],
)
def test_name_validation_rejects_unsafe_windows_names(name: str) -> None:
    with pytest.raises(WorkspaceMutationError) as raised:
        validate_workspace_name(name)
    assert raised.value.code == "workspace_invalid_name"


def test_operation_locks_release_unused_path_entries(
    authority: ProjectWorkspaceAuthority,
) -> None:
    locks = _OperationLocks()
    first = locks.acquire_for(authority, "docs/example.txt")
    second = locks.acquire_for(authority, "DOCS/EXAMPLE.TXT")

    assert locks.active_count == 1
    second.release()
    assert locks.active_count == 1
    first.release()
    assert locks.active_count == 0


@pytest.mark.parametrize(
    "path",
    [
        "/absolute.txt",
        "C:/Windows/win.ini",
        "C:relative.txt",
        "//server/share.txt",
        "\\\\?\\C:\\device.txt",
        "../outside.txt",
        "docs/../outside.txt",
        "docs//file.txt",
        "docs/./file.txt",
        ".git/config",
        "docs/.GIT/config",
        ".pdo/.control/workspace-files/workspace-file-transactions/id/original.bin",
        ".pdo/runtime/workspace-file-transactions/id/original.bin",
        ".pdo/runtime/workspace-file-imports/id/payload.bin",
        "e\u0301/file.txt",
    ],
)
def test_path_validation_rejects_escape_and_internal_paths(path: str) -> None:
    with pytest.raises(WorkspaceMutationError) as raised:
        validate_workspace_path(path)
    assert raised.value.code in {"workspace_invalid_path", "workspace_path_forbidden"}


def test_path_and_name_validation_accept_safe_nfc_values() -> None:
    assert validate_workspace_name("Résumé 2.md") == "Résumé 2.md"
    assert validate_workspace_path("docs/Résumé 2.md") == "docs/Résumé 2.md"
    assert validate_workspace_path("", allow_root=True) == ""


def test_create_save_and_import_validate_before_adapter_call(
    authority: ProjectWorkspaceAuthority,
) -> None:
    adapter = _Adapter()
    service = WorkspaceMutationService(adapter)

    service.create_file(authority, parent="docs", name="example.txt")
    service.create_directory(authority, parent="docs", name="examples")
    service.save_file(
        authority,
        path="docs/example.txt",
        content="updated",
        expected_revision="a" * 64,
    )
    transaction = service.begin_import(
        authority,
        parent="docs",
        name="import.bin",
        declared_size=10,
    )
    transaction.write(b"0123456789")
    assert transaction.commit()["size"] == 10

    assert [call[0] for call in adapter.calls] == [
        "create_file",
        "create_directory",
        "save_file",
        "begin_import",
    ]


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("\x00", "workspace_binary_file"),
        ("\ud800", "workspace_content_not_utf8"),
        ("x" * (MAX_TEXT_BYTES + 1), "workspace_file_too_large"),
    ],
    ids=("nul", "invalid-unicode", "too-large"),
)
def test_save_rejects_invalid_content_before_adapter_call(
    authority: ProjectWorkspaceAuthority,
    content: str,
    code: str,
) -> None:
    adapter = _Adapter()
    service = WorkspaceMutationService(adapter)

    with pytest.raises(WorkspaceMutationError) as raised:
        service.save_file(
            authority,
            path="docs/example.txt",
            content=content,
            expected_revision="a" * 64,
        )

    assert raised.value.code == code
    assert adapter.calls == []


def test_revision_and_import_size_are_enforced_before_adapter_call(
    authority: ProjectWorkspaceAuthority,
) -> None:
    adapter = _Adapter()
    service = WorkspaceMutationService(adapter)

    with pytest.raises(WorkspaceMutationError) as revision:
        service.save_file(
            authority,
            path="docs/example.txt",
            content="text",
            expected_revision="A" * 64,
        )
    assert revision.value.code == "workspace_invalid_revision"

    with pytest.raises(WorkspaceMutationError) as size:
        service.begin_import(
            authority,
            parent="docs",
            name="large.bin",
            declared_size=MAX_IMPORT_BYTES + 1,
        )
    assert size.value.code == "workspace_import_too_large"
    assert adapter.calls == []


def test_import_transaction_enforces_stream_limit_and_aborts_adapter(
    authority: ProjectWorkspaceAuthority,
) -> None:
    adapter = _Adapter()
    service = WorkspaceMutationService(adapter)
    transaction = service.begin_import(
        authority,
        parent="",
        name="large.bin",
        declared_size=None,
    )

    transaction.write(b"x" * MAX_IMPORT_BYTES)
    with pytest.raises(WorkspaceMutationError) as raised:
        transaction.write(b"x")

    assert raised.value.code == "workspace_import_too_large"
    assert adapter.transactions[0].aborted


def test_same_target_operations_are_serialized(
    authority: ProjectWorkspaceAuthority,
) -> None:
    active = 0
    maximum_active = 0
    guard = threading.Lock()

    class SlowAdapter(_Adapter):
        def create_file(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
            nonlocal active, maximum_active
            with guard:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.04)
            with guard:
                active -= 1
            return {"path": kwargs["name"], "kind": "file"}

    service = WorkspaceMutationService(SlowAdapter())
    threads = [
        threading.Thread(
            target=service.create_file,
            args=(authority,),
            kwargs={"parent": "docs", "name": "same.txt"},
        )
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert maximum_active == 1


def test_different_target_operations_can_run_independently(
    authority: ProjectWorkspaceAuthority,
) -> None:
    barrier = threading.Barrier(2)
    completed: list[str] = []

    class ParallelAdapter(_Adapter):
        def create_file(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
            barrier.wait(timeout=1)
            completed.append(kwargs["name"])
            return {"path": kwargs["name"], "kind": "file"}

    service = WorkspaceMutationService(ParallelAdapter())
    threads = [
        threading.Thread(
            target=service.create_file,
            args=(authority,),
            kwargs={"parent": "docs", "name": name},
        )
        for name in ("one.txt", "two.txt")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(completed) == ["one.txt", "two.txt"]


def test_recovery_ids_and_kinds_dispatch_without_path_authority(
    authority: ProjectWorkspaceAuthority,
) -> None:
    adapter = _Adapter()
    service = WorkspaceMutationService(adapter)
    recovery_id = "b" * 32

    service.inspect_recovery(authority, recovery_id=recovery_id)
    service.restore_recovery(authority, recovery_id=recovery_id)
    service.keep_current(
        authority,
        recovery_id=recovery_id,
        expected_current_revision="c" * 64,
    )
    service.cleanup_recovery(
        authority,
        recovery_id=recovery_id,
        expected_current_revision=None,
    )

    assert [call[0] for call in adapter.calls] == [
        "inspect_recovery",
        "restore_recovery",
        "keep_current",
        "cleanup_recovery",
    ]
    with pytest.raises(WorkspaceMutationError) as invalid:
        service.inspect_recovery(authority, recovery_id="../journal")
    assert invalid.value.code == "workspace_invalid_recovery_id"


def test_operation_log_never_contains_content_or_paths(
    authority: ProjectWorkspaceAuthority,
    caplog: pytest.LogCaptureFixture,
) -> None:
    service = WorkspaceMutationService(_Adapter())
    caplog.set_level(logging.INFO, logger="pdo.workspace.mutations")

    service.save_file(
        authority,
        path="private/secret-name.txt",
        content="secret-content-marker",
        expected_revision="d" * 64,
    )

    rendered = "\n".join(record.getMessage() for record in caplog.records)
    assert "secret-content-marker" not in rendered
    assert "secret-name.txt" not in rendered
    assert str(authority.root) not in rendered


class _RouteRepositoryStore:
    def __init__(self, roots: dict[str, Path]) -> None:
        self.roots = roots

    def resolve_attached_repository(
        self,
        *,
        organization_id: str,
        project_id: str,
        chat_session_id: str,
    ) -> dict:
        try:
            root = self.roots[chat_session_id]
        except KeyError as error:
            raise LookupError("missing attachment") from error
        return {
            "organization_id": organization_id,
            "project_id": project_id,
            "chat_session_id": chat_session_id,
            "repository_id": f"repository-internal-{chat_session_id}",
            "repository_public_id": f"repository-{chat_session_id}",
            "project_repository_binding_id": f"binding-{project_id}",
            "repository_attachment_id": f"attachment-internal-{chat_session_id}",
            "repository_attachment_public_id": f"attachment-{chat_session_id}",
            "repository_root": str(root),
            "is_git": (root / ".git").exists(),
        }


class _RouteImportTransaction:
    def __init__(self, calls: list[tuple[str, dict]]) -> None:
        self.calls = calls
        self.body = bytearray()
        self.aborted = False

    def write(self, chunk: bytes) -> None:
        self.body.extend(chunk)

    def commit(self) -> dict:
        self.calls.append(("import_commit", {"body": bytes(self.body)}))
        return {
            "path": "docs/asset.bin",
            "kind": "file",
            "revision": "e" * 64,
            "size": len(self.body),
            "recovery_cleanup_required": False,
        }

    def abort(self) -> None:
        self.aborted = True


class _RouteMutationService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def capabilities(self, authority: ProjectWorkspaceAuthority) -> dict:
        self.calls.append(("capabilities", {"authority": authority}))
        return {
            "state": "available",
            "adapter": "windows-local-v1",
            "max_text_bytes": MAX_TEXT_BYTES,
            "max_import_bytes": MAX_IMPORT_BYTES,
            "max_import_files": 100,
            "recovery_items": [],
        }

    def create_file(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("create_file", {"authority": authority, **kwargs}))
        return {
            "path": f"{kwargs['parent']}/{kwargs['name']}",
            "kind": "file",
            "revision": "0" * 64,
            "size": 0,
            "recovery_cleanup_required": False,
        }

    def create_directory(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("create_directory", {"authority": authority, **kwargs}))
        return {"path": f"{kwargs['parent']}/{kwargs['name']}", "kind": "directory"}

    def save_file(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("save_file", {"authority": authority, **kwargs}))
        encoded = kwargs["content"].encode()
        return {
            "path": kwargs["path"],
            "kind": "file",
            "content": kwargs["content"],
            "revision": "f" * 64,
            "size": len(encoded),
            "recovery_cleanup_required": False,
        }

    def begin_import(self, authority: ProjectWorkspaceAuthority, **kwargs):
        self.calls.append(("begin_import", {"authority": authority, **kwargs}))
        return _RouteImportTransaction(self.calls)

    def inspect_recovery(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("inspect_recovery", {"authority": authority, **kwargs}))
        return {
            "recovery_id": kwargs["recovery_id"],
            "path": "docs/example.txt",
            "kind": "save_transaction",
            "state": "recovery_required",
            "intended_revision": "f" * 64,
        }

    def restore_recovery(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("restore_recovery", {"authority": authority, **kwargs}))
        return {
            "recovery_id": kwargs["recovery_id"],
            "path": "docs/example.txt",
            "kind": "file",
            "revision": "a" * 64,
            "size": 4,
            "content": "base",
            "recovery_resolved": True,
        }

    def keep_current(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("keep_current", {"authority": authority, **kwargs}))
        return {
            "recovery_id": kwargs["recovery_id"],
            "path": "docs/example.txt",
            "kind": "file",
            "revision": kwargs["expected_current_revision"],
            "recovery_resolved": True,
        }

    def cleanup_recovery(self, authority: ProjectWorkspaceAuthority, **kwargs) -> dict:
        self.calls.append(("cleanup_recovery", {"authority": authority, **kwargs}))
        return {"recovery_id": kwargs["recovery_id"], "recovery_resolved": True}


def _route_client(
    roots: dict[str, Path],
) -> tuple[TestClient, _RouteMutationService]:
    app = FastAPI()
    app.state.repository_catalog_store = _RouteRepositoryStore(roots)
    service = _RouteMutationService()
    app.state.workspace_mutation_service = service
    app.include_router(project_workspace_router)

    def scope(
        organization_public_id: str,
        project_public_id: str,
        session_hash: str,
    ):
        del session_hash
        suffix = project_public_id.rsplit("-", 1)[-1]
        return SimpleNamespace(
            organization_id="organization-id",
            organization_public_id=organization_public_id,
            project_id=f"project-id-{suffix}",
            project_public_id=project_public_id,
            chat_session_id=f"chat-{suffix}",
            session_hash=f"session-{suffix}",
        )

    app.dependency_overrides[resolve_session_scope] = scope
    app.dependency_overrides[require_local_runtime_session] = lambda: {"user_id": "operator"}
    return TestClient(app), service


def _route_base(project: str = "project-a") -> str:
    suffix = project.rsplit("-", 1)[-1]
    return f"/api/o/org/projects/{project}/conversations/session-{suffix}/workspace"


def _route_authority(chat: str = "chat-a") -> dict[str, str]:
    return {
        "repository_attachment_public_id": f"attachment-{chat}",
        "repository_public_id": f"repository-{chat}",
    }


def test_scoped_mutation_routes_dispatch_typed_bodies_and_raw_stream(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository-a"
    repository.mkdir()
    client, service = _route_client({"chat-a": repository})
    recovery_id = "b" * 32
    try:
        capability = client.get(f"{_route_base()}/capabilities")
        create_file = client.post(
            f"{_route_base()}/file",
            json={"parent": "docs", "name": "example.txt", **_route_authority()},
        )
        save_file = client.put(
            f"{_route_base()}/file",
            json={
                "path": "docs/example.txt",
                "content": "updated",
                "expected_revision": "a" * 64,
                **_route_authority(),
            },
        )
        create_directory = client.post(
            f"{_route_base()}/directory",
            json={"parent": "docs", "name": "examples", **_route_authority()},
        )
        imported = client.post(
            f"{_route_base()}/import",
            params={"parent": "docs", "name": "asset.bin", **_route_authority()},
            content=b"\x00binary\xff",
            headers={"content-type": "application/octet-stream"},
        )
        inspected = client.get(f"{_route_base()}/recovery/{recovery_id}")
        restored = client.post(
            f"{_route_base()}/recovery/{recovery_id}/restore",
            params=_route_authority(),
        )
        kept = client.post(
            f"{_route_base()}/recovery/{recovery_id}/keep-current",
            json={"expected_current_revision": "c" * 64, **_route_authority()},
        )
        cleaned = client.post(
            f"{_route_base()}/recovery/{recovery_id}/cleanup",
            json={"expected_current_revision": "d" * 64, **_route_authority()},
        )
    finally:
        client.close()

    assert capability.status_code == 200, capability.text
    assert capability.json()["mutation"]["adapter"] == "windows-local-v1"
    assert create_file.status_code == 201, create_file.text
    assert save_file.status_code == 200, save_file.text
    assert create_directory.status_code == 201, create_directory.text
    assert imported.status_code == 201, imported.text
    assert imported.json()["size"] == len(b"\x00binary\xff")
    assert inspected.status_code == 200, inspected.text
    assert restored.json()["recovery_resolved"] is True
    assert kept.json()["revision"] == "c" * 64
    assert cleaned.json()["recovery_resolved"] is True
    for response in (
        capability,
        create_file,
        save_file,
        create_directory,
        imported,
        inspected,
        restored,
        kept,
        cleaned,
    ):
        assert response.json()["repository_public_id"] == "repository-chat-a"
        assert response.json()["repository_attachment_public_id"] == "attachment-chat-a"
    assert ("import_commit", {"body": b"\x00binary\xff"}) in service.calls


def test_import_staging_and_commit_run_off_the_async_route_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repository-a"
    repository.mkdir()
    client, service = _route_client({"chat-a": repository})
    offloaded: list[str] = []
    original_to_thread = project_workspace_routes.asyncio.to_thread

    async def recording_to_thread(function, /, *args, **kwargs):
        offloaded.append(function.__name__)
        return await original_to_thread(function, *args, **kwargs)

    monkeypatch.setattr(project_workspace_routes.asyncio, "to_thread", recording_to_thread)
    try:
        response = client.post(
            f"{_route_base()}/import",
            params={"parent": "docs", "name": "asset.bin", **_route_authority()},
            content=b"one streamed payload",
            headers={"content-type": "application/octet-stream"},
        )
    finally:
        client.close()

    assert response.status_code == 201, response.text
    assert offloaded == ["begin_import", "write", "commit"]
    assert ("import_commit", {"body": b"one streamed payload"}) in service.calls


def test_import_rejects_wrong_content_type_and_declared_oversize_before_staging(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository-a"
    repository.mkdir()
    client, service = _route_client({"chat-a": repository})
    try:
        wrong_type = client.post(
            f"{_route_base()}/import",
            params={"name": "asset.bin", **_route_authority()},
            content=b"payload",
            headers={"content-type": "multipart/form-data"},
        )
        too_large = client.post(
            f"{_route_base()}/import",
            params={"name": "asset.bin", **_route_authority()},
            content=b"",
            headers={
                "content-type": "application/octet-stream",
                "content-length": str(MAX_IMPORT_BYTES + 1),
            },
        )
    finally:
        client.close()

    assert wrong_type.status_code == 415
    assert wrong_type.json()["detail"]["code"] == "workspace_import_content_type"
    assert too_large.status_code == 413
    assert too_large.json()["detail"]["code"] == "workspace_import_too_large"
    assert all(call[0] != "begin_import" for call in service.calls)


def test_json_mutations_reject_declared_and_streamed_oversize_before_dispatch(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository-a"
    repository.mkdir()
    client, service = _route_client({"chat-a": repository})

    def oversized_chunks():
        chunk = b"x" * (64 * 1024)
        remaining = MAX_MUTATION_JSON_BYTES + 1
        while remaining:
            payload = chunk[:remaining]
            remaining -= len(payload)
            yield payload

    try:
        declared = client.put(
            f"{_route_base()}/file",
            content=b"",
            headers={
                "content-type": "application/json",
                "content-length": str(MAX_MUTATION_JSON_BYTES + 1),
            },
        )
        streamed = client.put(
            f"{_route_base()}/file",
            content=oversized_chunks(),
            headers={"content-type": "application/json"},
        )
        field_limit = client.put(
            f"{_route_base()}/file",
            json={
                "path": "docs/example.txt",
                "content": "x" * (MAX_TEXT_BYTES + 1),
                "expected_revision": "a" * 64,
                **_route_authority(),
            },
        )
    finally:
        client.close()

    for response in (declared, streamed):
        assert response.status_code == 413, response.text
        assert response.json()["detail"]["code"] == "workspace_request_too_large"
    assert field_limit.status_code == 422, field_limit.text
    assert service.calls == []


def test_mutation_route_shape_errors_remain_422_and_foreign_attachment_is_404(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository-a"
    repository.mkdir()
    client, service = _route_client({"chat-a": repository})
    try:
        shape = client.put(
            f"{_route_base()}/file",
            json={"path": "docs/example.txt", "content": "missing revision"},
        )
        foreign = client.post(
            f"{_route_base('project-b')}/file",
            json={"parent": "", "name": "example.txt", **_route_authority("chat-b")},
        )
    finally:
        client.close()

    assert shape.status_code == 422
    assert foreign.status_code == 404
    assert foreign.json()["detail"]["code"] == "workspace_authority_not_found"
    assert service.calls == []


def test_mutation_rejects_stale_attachment_authority_before_dispatch(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository-a"
    repository.mkdir()
    client, service = _route_client({"chat-a": repository})
    try:
        response = client.put(
            f"{_route_base()}/file",
            json={
                "path": "docs/example.txt",
                "content": "must not cross attachments",
                "expected_revision": "a" * 64,
                "repository_public_id": "repository-old",
                "repository_attachment_public_id": "attachment-old",
            },
        )
    finally:
        client.close()

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "workspace_authority_changed"
    assert service.calls == []
