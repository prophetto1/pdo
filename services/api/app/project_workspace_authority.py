"""Shared exact-session attachment and durable project-custody authority."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException, Request

from app.repository_paths import RepositoryPathError, resolve_repository_root


AuthorityFailure = Literal["not_found", "unavailable", "changed"]


@dataclass(frozen=True)
class ProjectRepositoryCustody:
    root: Path
    repository_id: str
    repository_public_id: str
    project_repository_binding_id: str
    organization_id: str
    organization_public_id: str
    project_id: str
    project_public_id: str
    is_git: bool


@dataclass(frozen=True)
class ProjectWorkspaceAuthority:
    # Keep the original three-field construction contract for workspace
    # mutation adapters while shared resolution fills the complete authority.
    root: Path
    repository_public_id: str
    repository_attachment_public_id: str
    repository_id: str = ""
    project_repository_binding_id: str = ""
    organization_id: str = ""
    organization_public_id: str = ""
    project_id: str = ""
    project_public_id: str = ""
    is_git: bool = False
    repository_attachment_id: str = ""
    chat_session_id: str = ""
    session_hash: str = ""


class ProjectWorkspaceAuthorityError(Exception):
    """A stable domain failure that each API surface maps to its vocabulary."""

    def __init__(self, reason: AuthorityFailure, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class AuthorityHttpFailure:
    status: int
    code: str
    message: str


@dataclass(frozen=True)
class AuthorityHttpErrorMapping:
    not_found: AuthorityHttpFailure
    unavailable: AuthorityHttpFailure
    changed: AuthorityHttpFailure
    store_unavailable_message: str | None = None


WORKSPACE_AUTHORITY_HTTP_ERRORS = AuthorityHttpErrorMapping(
    not_found=AuthorityHttpFailure(
        status=404,
        code="workspace_authority_not_found",
        message="The requested room has no available repository attachment.",
    ),
    unavailable=AuthorityHttpFailure(
        status=503,
        code="workspace_attachment_unavailable",
        message="The repository attachment is temporarily unavailable.",
    ),
    changed=AuthorityHttpFailure(
        status=409,
        code="workspace_authority_changed",
        message="The repository attachment changed before the mutation began.",
    ),
    store_unavailable_message="Repository attachment authority is unavailable.",
)


def _required(record: dict[str, Any], name: str) -> str:
    value = str(record.get(name) or "").strip()
    if not value:
        raise ProjectWorkspaceAuthorityError(
            "not_found",
            f"repository authority is missing {name}",
        )
    return value


def _validated_root(record: dict[str, Any]) -> Path:
    try:
        return resolve_repository_root(_required(record, "repository_root"))
    except RepositoryPathError as exc:
        raise ProjectWorkspaceAuthorityError(
            "unavailable",
            "repository attachment root is unavailable",
        ) from exc


def resolve_project_repository_custody(
    store: Any,
    *,
    organization_id: str,
    project_id: str,
) -> ProjectRepositoryCustody:
    """Resolve durable project custody independently of any conversation."""

    try:
        record = store.resolve_project_repository_custody(
            organization_id=organization_id,
            project_id=project_id,
        )
    except LookupError as exc:
        raise ProjectWorkspaceAuthorityError("not_found", str(exc)) from exc
    except ValueError as exc:
        raise ProjectWorkspaceAuthorityError("unavailable", str(exc)) from exc
    if str(record.get("organization_id") or "") != str(organization_id) or str(
        record.get("project_id") or ""
    ) != str(project_id):
        raise ProjectWorkspaceAuthorityError("not_found", "project custody scope mismatch")
    return ProjectRepositoryCustody(
        root=_validated_root(record),
        repository_id=_required(record, "repository_id"),
        repository_public_id=_required(record, "repository_public_id"),
        project_repository_binding_id=_required(
            record, "project_repository_binding_id"
        ),
        organization_id=_required(record, "organization_id"),
        organization_public_id=_required(record, "organization_public_id"),
        project_id=_required(record, "project_id"),
        project_public_id=_required(record, "project_public_id"),
        is_git=bool(record.get("is_git")),
    )


def resolve_project_workspace_authority(
    store: Any,
    scope: Any,
) -> ProjectWorkspaceAuthority:
    """Resolve and prove one exact session attachment and current binding."""

    try:
        record = store.resolve_attached_repository(
            organization_id=scope.organization_id,
            project_id=scope.project_id,
            chat_session_id=scope.chat_session_id,
        )
    except LookupError as exc:
        raise ProjectWorkspaceAuthorityError("not_found", str(exc)) from exc
    except ValueError as exc:
        raise ProjectWorkspaceAuthorityError("unavailable", str(exc)) from exc

    expected = (
        str(scope.organization_id),
        str(scope.project_id),
        str(scope.chat_session_id),
    )
    actual = (
        str(record.get("organization_id") or ""),
        str(record.get("project_id") or ""),
        str(record.get("chat_session_id") or ""),
    )
    if actual != expected:
        raise ProjectWorkspaceAuthorityError(
            "not_found",
            "repository attachment scope mismatch",
        )

    return ProjectWorkspaceAuthority(
        root=_validated_root(record),
        repository_id=_required(record, "repository_id"),
        repository_public_id=_required(record, "repository_public_id"),
        project_repository_binding_id=_required(
            record, "project_repository_binding_id"
        ),
        organization_id=_required(record, "organization_id"),
        organization_public_id=str(
            getattr(scope, "organization_public_id", "") or ""
        ).strip(),
        project_id=_required(record, "project_id"),
        project_public_id=str(getattr(scope, "project_public_id", "") or "").strip(),
        is_git=bool(record.get("is_git")),
        repository_attachment_id=_required(record, "repository_attachment_id"),
        repository_attachment_public_id=_required(
            record, "repository_attachment_public_id"
        ),
        chat_session_id=_required(record, "chat_session_id"),
        session_hash=str(getattr(scope, "session_hash", "") or "").strip(),
    )


def authority_http_exception(
    error: ProjectWorkspaceAuthorityError,
    mapping: AuthorityHttpErrorMapping,
) -> HTTPException:
    failure = getattr(mapping, error.reason)
    return HTTPException(
        status_code=failure.status,
        detail={"code": failure.code, "message": failure.message},
    )


def resolve_request_project_workspace_authority(
    request: Request,
    scope: Any,
    *,
    errors: AuthorityHttpErrorMapping = WORKSPACE_AUTHORITY_HTTP_ERRORS,
) -> ProjectWorkspaceAuthority:
    store = getattr(request.app.state, "repository_catalog_store", None)
    if store is None:
        failure = errors.unavailable
        raise HTTPException(
            status_code=failure.status,
            detail={
                "code": failure.code,
                "message": errors.store_unavailable_message or failure.message,
            },
        )
    try:
        return resolve_project_workspace_authority(store, scope)
    except ProjectWorkspaceAuthorityError as exc:
        raise authority_http_exception(exc, errors) from exc


def assert_project_workspace_authority(
    authority: ProjectWorkspaceAuthority,
    *,
    repository_public_id: str,
    repository_attachment_public_id: str,
    errors: AuthorityHttpErrorMapping = WORKSPACE_AUTHORITY_HTTP_ERRORS,
) -> None:
    if (
        repository_public_id != authority.repository_public_id
        or repository_attachment_public_id
        != authority.repository_attachment_public_id
    ):
        error = ProjectWorkspaceAuthorityError(
            "changed",
            "repository attachment authority changed",
        )
        raise authority_http_exception(error, errors)
