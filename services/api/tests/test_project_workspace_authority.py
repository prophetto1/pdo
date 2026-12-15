from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.project_workspace_authority import (
    AuthorityHttpErrorMapping,
    AuthorityHttpFailure,
    ProjectWorkspaceAuthority,
    ProjectWorkspaceAuthorityError,
    assert_project_workspace_authority,
    resolve_project_repository_custody,
    resolve_project_workspace_authority,
)
from app.repository_paths import RepositoryPathError, resolve_repository_relative_path


def _scope() -> SimpleNamespace:
    return SimpleNamespace(
        organization_id="organization-internal",
        organization_public_id="organization-public",
        project_id="project-internal",
        project_public_id="project-public",
        chat_session_id="chat-internal",
        session_hash="session-public",
    )


def _attachment(root: Path) -> dict[str, object]:
    return {
        "organization_id": "organization-internal",
        "organization_public_id": "organization-public",
        "project_id": "project-internal",
        "project_public_id": "project-public",
        "chat_session_id": "chat-internal",
        "repository_id": "repository-internal",
        "repository_public_id": "repository-public",
        "project_repository_binding_id": "binding-internal",
        "repository_attachment_id": "attachment-internal",
        "repository_attachment_public_id": "attachment-public",
        "repository_root": str(root),
        "is_git": True,
    }


class _Store:
    def __init__(self, record: dict[str, object]) -> None:
        self.record = record

    def resolve_attached_repository(self, **_scope: str) -> dict[str, object]:
        return dict(self.record)

    def resolve_project_repository_custody(self, **_scope: str) -> dict[str, object]:
        return dict(self.record)


def test_exact_session_authority_contains_attachment_and_durable_custody(
    tmp_path: Path,
) -> None:
    authority = resolve_project_workspace_authority(
        _Store(_attachment(tmp_path)),
        _scope(),
    )

    assert authority.root == tmp_path.resolve()
    assert authority.repository_id == "repository-internal"
    assert authority.repository_public_id == "repository-public"
    assert authority.project_repository_binding_id == "binding-internal"
    assert authority.repository_attachment_id == "attachment-internal"
    assert authority.repository_attachment_public_id == "attachment-public"
    assert authority.organization_public_id == "organization-public"
    assert authority.project_public_id == "project-public"
    assert authority.session_hash == "session-public"
    assert authority.is_git is True


@pytest.mark.parametrize(
    ("field", "other"),
    [
        ("organization_id", "another-organization"),
        ("project_id", "another-project"),
        ("chat_session_id", "another-chat"),
    ],
)
def test_exact_session_authority_rejects_cross_scope_records(
    tmp_path: Path,
    field: str,
    other: str,
) -> None:
    record = _attachment(tmp_path)
    record[field] = other

    with pytest.raises(ProjectWorkspaceAuthorityError) as failure:
        resolve_project_workspace_authority(_Store(record), _scope())

    assert failure.value.reason == "not_found"


def test_exact_session_authority_rejects_unavailable_root(tmp_path: Path) -> None:
    record = _attachment(tmp_path)
    record["repository_root"] = str(tmp_path / "missing")

    with pytest.raises(ProjectWorkspaceAuthorityError) as failure:
        resolve_project_workspace_authority(_Store(record), _scope())

    assert failure.value.reason == "unavailable"


def test_project_custody_is_conversation_independent_and_exact(tmp_path: Path) -> None:
    custody = resolve_project_repository_custody(
        _Store(_attachment(tmp_path)),
        organization_id="organization-internal",
        project_id="project-internal",
    )

    assert custody.project_repository_binding_id == "binding-internal"
    assert custody.repository_id == "repository-internal"
    assert custody.repository_public_id == "repository-public"
    assert custody.root == tmp_path.resolve()


def test_authority_change_uses_the_callers_error_vocabulary(tmp_path: Path) -> None:
    mapping = AuthorityHttpErrorMapping(
        not_found=AuthorityHttpFailure(404, "inspector_not_found", "not found"),
        unavailable=AuthorityHttpFailure(503, "inspector_unavailable", "unavailable"),
        changed=AuthorityHttpFailure(409, "inspector_authority_changed", "changed"),
    )
    authority = ProjectWorkspaceAuthority(
        root=tmp_path,
        repository_public_id="repository-current",
        repository_attachment_public_id="attachment-current",
    )

    with pytest.raises(HTTPException) as failure:
        assert_project_workspace_authority(
            authority,
            repository_public_id="repository-old",
            repository_attachment_public_id="attachment-old",
            errors=mapping,
        )

    assert getattr(failure.value, "status_code", None) == 409
    assert failure.value.detail["code"] == "inspector_authority_changed"


@pytest.mark.parametrize(
    "unsafe",
    [
        "../escape.ts",
        "/absolute.ts",
        "C:/escape.ts",
        "folder/file.txt:alternate-stream",
        "//server/share.ts",
        ".git/config",
        ".pdo/runtime/workspace-file-transactions/tx/original.bin",
    ],
)
def test_shared_path_authority_rejects_workspace_denials(
    tmp_path: Path,
    unsafe: str,
) -> None:
    with pytest.raises(RepositoryPathError):
        resolve_repository_relative_path(
            tmp_path,
            unsafe,
            deny_git=True,
            deny_prefixes=(".pdo/runtime/workspace-file-transactions",),
        )


def test_shared_path_authority_accepts_a_valid_repository_path(tmp_path: Path) -> None:
    source = tmp_path / "apps" / "web" / "src" / "App.tsx"
    source.parent.mkdir(parents=True)
    source.write_text("export {}\n", encoding="utf-8")

    assert resolve_repository_relative_path(
        tmp_path,
        "apps/web/src/App.tsx",
        deny_git=True,
        deny_prefixes=(),
    ) == source.resolve()


def test_catalog_custody_proves_current_binding_and_root_identity() -> None:
    from tests.test_project_session_scope import _active_workspace, _headers, _make_client

    client, temporary_directory, app_module = _make_client()
    repository_path = Path(temporary_directory.name) / "custody-repository"
    relocated_path = Path(temporary_directory.name) / "custody-repository-relocated"
    try:
        workspace, user = _active_workspace(app_module)
        repository_path.mkdir()
        registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(repository_path.resolve())},
            headers=_headers(),
        )
        assert registered.status_code == 201, registered.text
        opened = client.post(
            (
                "/api/local-runtime/local-repositories/"
                f"{registered.json()['id']}/conversations"
            ),
            headers=_headers(),
        )
        assert opened.status_code == 200, opened.text

        conversation = opened.json()["conversation"]
        identity_store = app_module.app.state.identity_store
        chat = identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=conversation["id"],
        )
        project = identity_store.get_project_by_public_id(
            organization_id=workspace["id"],
            project_public_id=conversation["project_id"],
        )
        assert chat is not None and project is not None

        store = app_module.app.state.repository_catalog_store
        attachment = store.resolve_attached_repository(
            organization_id=workspace["id"],
            project_id=project["id"],
            chat_session_id=chat["id"],
        )
        custody = store.resolve_project_repository_custody(
            organization_id=workspace["id"],
            project_id=project["id"],
        )
        assert attachment["project_repository_binding_id"] == custody[
            "project_repository_binding_id"
        ]
        assert attachment["repository_id"] == custody["repository_id"]
        assert attachment["organization_public_id"] == workspace["public_id"]
        assert attachment["project_public_id"] == project["project_public_id"]
        assert custody["repository_root"] == str(repository_path.resolve())
        assert [
            item
            for item in store.list_local_project_repository_custodies()
            if item["project_repository_binding_id"]
            == custody["project_repository_binding_id"]
        ] == [custody]

        other_project = identity_store.create_project(
            organization_id=workspace["id"],
            created_by_user_id=user["id"],
            name="Unbound Custody Project",
            description="",
            goals="",
        )
        with pytest.raises(LookupError):
            store.resolve_project_repository_custody(
                organization_id=workspace["id"],
                project_id=other_project["id"],
            )

        from sqlalchemy.orm import Session

        from app.stores.repository_catalog_db import PlatformRepository

        repository_path.rename(relocated_path)
        with Session(store._engine) as database_session:
            repository = database_session.get(
                PlatformRepository,
                uuid.UUID(attachment["repository_id"]),
            )
            assert repository is not None
            repository.canonical_root = str(relocated_path.resolve())
            database_session.commit()
        try:
            with pytest.raises(ValueError):
                store.resolve_project_repository_custody(
                    organization_id=workspace["id"],
                    project_id=project["id"],
                )
            with pytest.raises(ValueError):
                store.resolve_attached_repository(
                    organization_id=workspace["id"],
                    project_id=project["id"],
                    chat_session_id=chat["id"],
                )
        finally:
            with Session(store._engine) as database_session:
                repository = database_session.get(
                    PlatformRepository,
                    uuid.UUID(attachment["repository_id"]),
                )
                assert repository is not None
                repository.canonical_root = str(repository_path.resolve())
                database_session.commit()
            relocated_path.rename(repository_path)
    finally:
        if not repository_path.exists() and relocated_path.is_dir():
            relocated_path.rename(repository_path)
        client.close()
        temporary_directory.cleanup()
