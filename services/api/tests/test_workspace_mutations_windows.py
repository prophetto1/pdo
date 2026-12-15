from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import pytest

from app.schemas.project_workspace import ProjectWorkspaceAuthority
from app.workspace_mutations import (
    MAX_IMPORT_BYTES,
    WorkspaceMutationError,
    WorkspaceMutationService,
)


pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="windows-local-v1 is available only on Windows",
)


@pytest.fixture
def authority(tmp_path: Path) -> ProjectWorkspaceAuthority:
    runtime = tmp_path / ".pdo" / "runtime"
    runtime.mkdir(parents=True)
    (tmp_path / ".pdo" / ".gitignore").write_text("runtime/*\n", encoding="utf-8")
    from app.workspace_mutations_windows import harden_workspace_runtime_boundary

    harden_workspace_runtime_boundary(runtime)
    return ProjectWorkspaceAuthority(
        root=tmp_path,
        repository_public_id="repository-public",
        repository_attachment_public_id="attachment-public",
    )


def _adapter(*, faults: set[str] | None = None):
    from app.workspace_mutations_windows import WindowsLocalWorkspaceMutationAdapter

    return WindowsLocalWorkspaceMutationAdapter(faults=faults)


def _revision(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def test_native_boundary_declares_explicit_function_signatures() -> None:
    adapter = _adapter()
    for name in (
        "CreateFileW",
        "GetFileInformationByHandleEx",
        "LockFileEx",
        "UnlockFileEx",
        "ReadFile",
        "WriteFile",
        "FlushFileBuffers",
        "SetFileInformationByHandle",
        "CloseHandle",
        "GetCurrentProcess",
        "OpenProcessToken",
        "DuplicateToken",
        "GetTokenInformation",
        "EqualSid",
        "GetSecurityInfo",
        "SetSecurityInfo",
        "GetSecurityDescriptorControl",
        "GetSecurityDescriptorDacl",
        "ConvertSecurityDescriptorToStringSecurityDescriptorW",
        "MapGenericMask",
        "AccessCheck",
        "NtCreateFile",
        "RtlNtStatusToDosError",
    ):
        function = getattr(adapter.native, name)
        assert function.argtypes is not None
        if name == "MapGenericMask":
            assert function.restype is None
        else:
            assert function.restype is not None


def test_capability_probe_is_read_only_and_reports_windows_adapter(
    authority: ProjectWorkspaceAuthority,
) -> None:
    adapter = _adapter()

    capability = adapter.capabilities(authority)

    assert capability == {
        "state": "available",
        "adapter": "windows-local-v1",
        "max_text_bytes": 524288,
        "max_import_bytes": 52428800,
        "max_import_files": 100,
        "supports_rename": True,
        "supports_delete": True,
        "supports_recursive_delete": False,
        "recovery_items": [],
    }
    assert not (authority.root / ".pdo" / "runtime" / "workspace-file-transactions").exists()
    assert not (authority.root / ".pdo" / "runtime" / "workspace-file-imports").exists()


def test_current_control_layout_is_lazy_and_supports_journaled_save(tmp_path: Path) -> None:
    pdo = tmp_path / ".pdo"
    pdo.mkdir()
    (pdo / ".gitignore").write_text(".control/\n", encoding="utf-8")
    target = tmp_path / "note.txt"
    target.write_bytes(b"before")
    authority = ProjectWorkspaceAuthority(
        root=tmp_path,
        repository_public_id="repository-public",
        repository_attachment_public_id="attachment-public",
    )
    service = WorkspaceMutationService(_adapter())

    assert service.capabilities(authority)["state"] == "available"
    assert not (pdo / ".control").exists()
    result = service.save_file(
        authority,
        path="note.txt",
        content="after",
        expected_revision=_revision(b"before"),
    )

    assert target.read_bytes() == b"after"
    assert result["revision"] == _revision(b"after")
    assert (pdo / ".control" / "workspace-files").is_dir()
    assert not (pdo / "runtime").exists()
    assert service.capabilities(authority)["state"] == "available"


def test_current_control_layout_rejects_unprotected_workspace_boundary(
    tmp_path: Path,
) -> None:
    workspace_boundary = tmp_path / ".pdo" / ".control" / "workspace-files"
    workspace_boundary.mkdir(parents=True)
    (tmp_path / ".pdo" / ".gitignore").write_text(".control/\n", encoding="utf-8")
    authority = ProjectWorkspaceAuthority(
        root=tmp_path,
        repository_public_id="repository-public",
        repository_attachment_public_id="attachment-public",
    )

    assert _adapter().capabilities(authority) == {
        "state": "unavailable",
        "reason": "recovery_journal_unavailable",
        "recovery_items": [],
    }


def test_capability_probe_access_checks_the_validated_runtime_parent(
    authority: ProjectWorkspaceAuthority,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter()
    original = adapter.native.access_check
    checked: list[tuple[bool, int]] = []

    def track_access(handle, *, desired_access: int) -> None:
        checked.append((adapter.native.identity(handle).is_directory, desired_access))
        original(handle, desired_access=desired_access)

    monkeypatch.setattr(adapter.native, "access_check", track_access)

    assert adapter.capabilities(authority)["state"] == "available"
    assert checked == [(True, 0x00040006)]


def test_capability_probe_fails_closed_when_runtime_acl_rights_are_missing(
    authority: ProjectWorkspaceAuthority,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter()

    def deny_access(_handle, *, desired_access: int) -> None:
        assert desired_access == 0x00040006
        raise OSError(5, "denied")

    monkeypatch.setattr(adapter.native, "access_check", deny_access)

    assert adapter.capabilities(authority) == {
        "state": "unavailable",
        "reason": "recovery_journal_unavailable",
        "recovery_items": [],
    }


def test_capability_probe_rejects_unprotected_runtime_boundary(tmp_path: Path) -> None:
    runtime = tmp_path / ".pdo" / "runtime"
    runtime.mkdir(parents=True)
    (tmp_path / ".pdo" / ".gitignore").write_text("runtime/*\n", encoding="utf-8")
    authority = ProjectWorkspaceAuthority(
        root=tmp_path,
        repository_public_id="repository-public",
        repository_attachment_public_id="attachment-public",
    )

    assert _adapter().capabilities(authority) == {
        "state": "unavailable",
        "reason": "recovery_journal_unavailable",
        "recovery_items": [],
    }


def test_capability_probe_rejects_unprotected_existing_journal_category(
    authority: ProjectWorkspaceAuthority,
) -> None:
    (authority.root / ".pdo" / "runtime" / "workspace-file-transactions").mkdir()

    assert _adapter().capabilities(authority) == {
        "state": "unavailable",
        "reason": "recovery_journal_unavailable",
        "recovery_items": [],
    }


def test_capability_is_unavailable_without_validated_pdo_boundary(tmp_path: Path) -> None:
    authority = ProjectWorkspaceAuthority(
        root=tmp_path,
        repository_public_id="repository-public",
        repository_attachment_public_id="attachment-public",
    )

    assert _adapter().capabilities(authority) == {
        "state": "unavailable",
        "reason": "pdo_unavailable",
        "recovery_items": [],
    }


def test_create_file_and_empty_directory_are_exclusive(
    authority: ProjectWorkspaceAuthority,
) -> None:
    service = WorkspaceMutationService(_adapter())
    (authority.root / "docs").mkdir()

    created_directory = service.create_directory(
        authority,
        parent="docs",
        name="empty",
    )
    created_file = service.create_file(
        authority,
        parent="docs",
        name="example.txt",
    )

    assert created_directory["path"] == "docs/empty"
    assert created_directory["kind"] == "directory"
    assert (authority.root / "docs" / "empty").is_dir()
    assert created_file == {
        "path": "docs/example.txt",
        "kind": "file",
        "revision": _revision(b""),
        "size": 0,
        "recovery_cleanup_required": False,
    }
    with pytest.raises(WorkspaceMutationError) as collision:
        service.create_file(authority, parent="docs", name="EXAMPLE.txt")
    assert collision.value.code == "workspace_path_exists"
    assert (authority.root / "docs" / "example.txt").read_bytes() == b""


def test_create_rejects_reparse_ancestor(
    authority: ProjectWorkspaceAuthority,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    outside = tmp_path_factory.mktemp("workspace-outside")
    link = authority.root / "linked"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"directory symlink creation is unavailable: {error}")

    with pytest.raises(WorkspaceMutationError) as raised:
        WorkspaceMutationService(_adapter()).create_file(
            authority,
            parent="linked",
            name="escape.txt",
        )

    assert raised.value.code == "workspace_path_forbidden"
    assert not (outside / "escape.txt").exists()


def test_save_compares_revision_and_writes_exact_utf8(
    authority: ProjectWorkspaceAuthority,
) -> None:
    target = authority.root / "note.txt"
    original = "before\r\n".encode()
    intended = "after\nRÃ©sumÃ©".encode()
    target.write_bytes(original)
    service = WorkspaceMutationService(_adapter())

    with pytest.raises(WorkspaceMutationError) as conflict:
        service.save_file(
            authority,
            path="note.txt",
            content="after",
            expected_revision="0" * 64,
        )
    assert conflict.value.code == "workspace_revision_conflict"
    assert target.read_bytes() == original

    result = service.save_file(
        authority,
        path="note.txt",
        content="after\nRÃ©sumÃ©",
        expected_revision=_revision(original),
    )
    assert target.read_bytes() == intended
    assert result["revision"] == _revision(intended)
    assert result["size"] == len(intended)
    transaction_root = (
        authority.root / ".pdo" / "runtime" / "workspace-file-transactions"
    )
    assert not transaction_root.exists() or not any(transaction_root.iterdir())


def test_save_rejects_hard_linked_target(authority: ProjectWorkspaceAuthority) -> None:
    target = authority.root / "shared.txt"
    target.write_text("shared", encoding="utf-8")
    os.link(target, authority.root / "second-name.txt")

    with pytest.raises(WorkspaceMutationError) as raised:
        WorkspaceMutationService(_adapter()).save_file(
            authority,
            path="shared.txt",
            content="changed",
            expected_revision=_revision(b"shared"),
        )

    assert raised.value.code == "workspace_hard_link_unsupported"
    assert target.read_bytes() == b"shared"


def test_save_fault_restores_original_and_removes_verified_journal(
    authority: ProjectWorkspaceAuthority,
) -> None:
    target = authority.root / "note.txt"
    target.write_bytes(b"before")

    with pytest.raises(WorkspaceMutationError) as raised:
        WorkspaceMutationService(_adapter(faults={"target_flush"})).save_file(
            authority,
            path="note.txt",
            content="after",
            expected_revision=_revision(b"before"),
        )

    assert raised.value.code == "workspace_write_failed"
    assert target.read_bytes() == b"before"
    assert _adapter().capabilities(authority)["state"] == "available"


def test_failed_restore_retains_opaque_recovery_record(
    authority: ProjectWorkspaceAuthority,
) -> None:
    target = authority.root / "note.txt"
    target.write_bytes(b"before")

    with pytest.raises(WorkspaceMutationError) as raised:
        WorkspaceMutationService(
            _adapter(faults={"target_flush", "restoration_write"})
        ).save_file(
            authority,
            path="note.txt",
            content="after",
            expected_revision=_revision(b"before"),
        )

    assert raised.value.code == "workspace_recovery_required"
    recovery_id = str(raised.value.detail["recovery_id"])
    assert len(recovery_id) == 32
    capability = _adapter().capabilities(authority)
    # Once all handles close, a fresh scan can verify the intended revision
    # and narrow the opaque quarantine to cleanup-only state.
    assert capability["state"] == "cleanup_required"
    assert capability["recovery_items"][0]["recovery_id"] == recovery_id
    assert "original" not in capability["recovery_items"][0]

    recovery_service = WorkspaceMutationService(_adapter())
    inspection = recovery_service.inspect_recovery(
        authority,
        recovery_id=recovery_id,
    )
    assert inspection["current"]["content"] == "after"
    assert inspection["current"]["revision"] == _revision(b"after")

    with pytest.raises(WorkspaceMutationError) as missing_revision:
        recovery_service.cleanup_recovery(
            authority,
            recovery_id=recovery_id,
            expected_current_revision=None,
        )
    assert missing_revision.value.code == "workspace_revision_required"

    cleaned = recovery_service.cleanup_recovery(
        authority,
        recovery_id=recovery_id,
        expected_current_revision=_revision(b"after"),
    )
    assert cleaned["recovery_resolved"] is True
    assert _adapter().capabilities(authority)["state"] == "available"


def test_recovery_cleanup_deletes_journal_before_unlocking_target(
    authority: ProjectWorkspaceAuthority,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = authority.root / "note.txt"
    target.write_bytes(b"before")
    with pytest.raises(WorkspaceMutationError) as failed_save:
        WorkspaceMutationService(
            _adapter(faults={"target_flush", "restoration_write"})
        ).save_file(
            authority,
            path="note.txt",
            content="after",
            expected_revision=_revision(b"before"),
        )
    recovery_id = str(failed_save.value.detail["recovery_id"])
    adapter = _adapter()
    events: list[str] = []
    original_delete = adapter._delete_recovery
    original_unlock = adapter.native.unlock

    def track_delete(*args, **kwargs):
        events.append("delete")
        return original_delete(*args, **kwargs)

    def track_unlock(*args, **kwargs):
        events.append("unlock")
        return original_unlock(*args, **kwargs)

    monkeypatch.setattr(adapter, "_delete_recovery", track_delete)
    monkeypatch.setattr(adapter.native, "unlock", track_unlock)

    WorkspaceMutationService(adapter).cleanup_recovery(
        authority,
        recovery_id=recovery_id,
        expected_current_revision=_revision(b"after"),
    )

    assert events == ["delete", "unlock"]


def test_recovery_restore_rejects_hard_linked_target_without_writing(
    authority: ProjectWorkspaceAuthority,
) -> None:
    target = authority.root / "note.txt"
    target.write_bytes(b"before")

    with pytest.raises(WorkspaceMutationError) as failed_save:
        WorkspaceMutationService(
            _adapter(faults={"target_flush", "restoration_write"})
        ).save_file(
            authority,
            path="note.txt",
            content="after",
            expected_revision=_revision(b"before"),
        )

    recovery_id = str(failed_save.value.detail["recovery_id"])
    target.write_bytes(b"external")
    os.link(target, authority.root / "second-name.txt")

    with pytest.raises(WorkspaceMutationError) as restore_error:
        WorkspaceMutationService(_adapter()).restore_recovery(
            authority,
            recovery_id=recovery_id,
        )

    assert restore_error.value.code == "workspace_hard_link_unsupported"
    assert target.read_bytes() == b"external"
    assert _adapter().capabilities(authority)["state"] == "recovery_required"


def test_import_streams_binary_and_zero_byte_files_without_overwrite(
    authority: ProjectWorkspaceAuthority,
) -> None:
    service = WorkspaceMutationService(_adapter())
    payload = b"\x00\x01image-bytes\xff"

    transaction = service.begin_import(
        authority,
        parent="",
        name="asset.bin",
        declared_size=len(payload),
    )
    transaction.write(payload[:4])
    transaction.write(payload[4:])
    result = transaction.commit()
    assert (authority.root / "asset.bin").read_bytes() == payload
    assert result["revision"] == _revision(payload)

    empty = service.begin_import(
        authority,
        parent="",
        name="empty.bin",
        declared_size=0,
    )
    empty_result = empty.commit()
    assert empty_result["size"] == 0

    collision = service.begin_import(
        authority,
        parent="",
        name="asset.bin",
        declared_size=3,
    )
    collision.write(b"new")
    with pytest.raises(WorkspaceMutationError) as raised:
        collision.commit()
    assert raised.value.code == "workspace_path_exists"
    assert (authority.root / "asset.bin").read_bytes() == payload


def test_native_import_accepts_exact_limit_and_aborts_plus_one(
    authority: ProjectWorkspaceAuthority,
) -> None:
    service = WorkspaceMutationService(_adapter())
    chunk = b"x" * (1024 * 1024)
    assert MAX_IMPORT_BYTES % len(chunk) == 0

    exact = service.begin_import(
        authority,
        parent="",
        name="exact-limit.bin",
        declared_size=MAX_IMPORT_BYTES,
    )
    digest = hashlib.sha256()
    for _ in range(MAX_IMPORT_BYTES // len(chunk)):
        exact.write(chunk)
        digest.update(chunk)
    result = exact.commit()
    assert result["size"] == MAX_IMPORT_BYTES
    assert result["revision"] == digest.hexdigest()
    assert (authority.root / "exact-limit.bin").stat().st_size == MAX_IMPORT_BYTES

    oversized = service.begin_import(
        authority,
        parent="",
        name="plus-one.bin",
        declared_size=None,
    )
    for _ in range(MAX_IMPORT_BYTES // len(chunk)):
        oversized.write(chunk)
    with pytest.raises(WorkspaceMutationError) as raised:
        oversized.write(b"!")
    assert raised.value.code == "workspace_import_too_large"
    assert not (authority.root / "plus-one.bin").exists()
    assert _adapter().capabilities(authority)["state"] == "available"


def test_aborted_import_deletes_only_its_staging_transaction(
    authority: ProjectWorkspaceAuthority,
) -> None:
    keep = authority.root / "keep.txt"
    keep.write_bytes(b"keep")
    transaction = WorkspaceMutationService(_adapter()).begin_import(
        authority,
        parent="",
        name="never-published.bin",
        declared_size=None,
    )
    transaction.write(b"partial")

    transaction.abort()

    assert keep.read_bytes() == b"keep"
    assert not (authority.root / "never-published.bin").exists()
    assert _adapter().capabilities(authority)["state"] == "available"


def test_rename_and_delete_entry_preserve_repository_boundary(
    authority: ProjectWorkspaceAuthority,
) -> None:
    service = WorkspaceMutationService(_adapter())
    service.create_file(authority, parent="", name="note.txt")
    (authority.root / "note.txt").write_text("content", encoding="utf-8")
    revision = _revision(b"content")

    renamed = service.rename_entry(
        authority,
        path="note.txt",
        new_name="renamed.txt",
        expected_revision=revision,
    )
    assert renamed["new_path"] == "renamed.txt"
    assert not (authority.root / "note.txt").exists()
    assert (authority.root / "renamed.txt").read_text(encoding="utf-8") == "content"

    deleted = service.delete_entry(
        authority,
        path="renamed.txt",
        expected_revision=revision,
    )
    assert deleted["path"] == "renamed.txt"
    assert not (authority.root / "renamed.txt").exists()

    with pytest.raises(WorkspaceMutationError) as raised:
        service.rename_entry(authority, path=".pdo/.gitignore", new_name="escape.txt")
    assert raised.value.code == "workspace_path_forbidden"
