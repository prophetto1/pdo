"""Typed contracts for one exact project-conversation workspace."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.project_workspace_authority import (
    ProjectWorkspaceAuthority as ProjectWorkspaceAuthority,
)


MAX_WORKSPACE_TEXT_CHARACTERS = 512 * 1024


class WorkspaceDomainError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status: int = 400,
        code: str = "workspace_invalid_path",
        detail: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = dict(detail or {})

    def safe_detail(self) -> dict[str, object]:
        return {"code": self.code, "message": self.message, **self.detail}


class WorkspaceAuthorityResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_public_id: str
    repository_attachment_public_id: str


class WorkspaceTreeResponse(WorkspaceAuthorityResponse):
    root: str
    files: list[str]
    directories: list[str]
    truncated: bool


class WorkspaceTreeStreamFrame(WorkspaceAuthorityResponse):
    protocol: Literal["pdo.workspace.tree.v1"]
    sequence: int = Field(ge=0)
    kind: Literal["page", "complete", "error"]
    root: str
    files: list[str] = Field(max_length=128)
    directories: list[str] = Field(max_length=128)
    file_count: int = Field(ge=0)
    directory_count: int = Field(ge=0)
    sort_keys: dict[str, str] = Field(default_factory=dict, max_length=128)
    error: dict[str, str] | None = None


class WorkspaceChange(BaseModel):
    path: str
    status: Literal["added", "modified", "deleted"]
    additions: int = Field(ge=0)
    deletions: int = Field(ge=0)


class WorkspaceChangesResponse(WorkspaceAuthorityResponse):
    root: str
    changes: list[WorkspaceChange]


class WorkspaceFileResponse(WorkspaceAuthorityResponse):
    path: str
    content: str
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)


class WorkspaceDiffResponse(WorkspaceAuthorityResponse):
    path: str
    original: str
    modified: str
    status: str


class ProjectWorkspaceAuthorityResponse(BaseModel):
    """Project-scoped read authority: durable binding, not a conversation attachment."""

    model_config = ConfigDict(extra="forbid")

    repository_public_id: str
    project_repository_binding_id: str
    repository_attachment_public_id: str | None = None


class ProjectWorkspaceTreeResponse(ProjectWorkspaceAuthorityResponse):
    root: str
    files: list[str]
    directories: list[str]
    truncated: bool


class ProjectWorkspaceChangesResponse(ProjectWorkspaceAuthorityResponse):
    root: str
    changes: list[WorkspaceChange]


class ProjectWorkspaceFileResponse(ProjectWorkspaceAuthorityResponse):
    path: str
    content: str
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)


class ProjectWorkspaceDiffResponse(ProjectWorkspaceAuthorityResponse):
    path: str
    original: str
    modified: str
    status: str


class ProjectWorkspaceCapabilitiesResponse(ProjectWorkspaceAuthorityResponse):
    mutation: dict[str, Any] = Field(default_factory=dict)


class ProjectWorkspaceMutationResponse(ProjectWorkspaceAuthorityResponse):
    model_config = ConfigDict(extra="allow")

    path: str | None = None
    new_path: str | None = None
    kind: str | None = None
    revision: str | None = None
    size: int | None = None
    recovery_cleanup_required: bool | None = None
    recovery_id: str | None = None


class ProjectWorkspaceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent: str = ""
    name: str
    repository_public_id: str
    project_repository_binding_id: str


class ProjectWorkspaceSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    content: str = Field(max_length=MAX_WORKSPACE_TEXT_CHARACTERS)
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    repository_public_id: str
    project_repository_binding_id: str


class ProjectWorkspaceRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    new_name: str
    repository_public_id: str
    project_repository_binding_id: str
    expected_revision: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )


class ProjectWorkspaceDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    repository_public_id: str
    project_repository_binding_id: str
    expected_revision: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )


class WorkspaceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent: str = ""
    name: str
    repository_public_id: str
    repository_attachment_public_id: str


class WorkspaceSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    content: str = Field(max_length=MAX_WORKSPACE_TEXT_CHARACTERS)
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    repository_public_id: str
    repository_attachment_public_id: str


class WorkspaceKeepCurrentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_current_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    repository_public_id: str
    repository_attachment_public_id: str


class WorkspaceCleanupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_current_revision: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    repository_public_id: str
    repository_attachment_public_id: str


class WorkspaceMutationResponse(WorkspaceAuthorityResponse):
    model_config = ConfigDict(extra="allow")

    path: str | None = None
    kind: str | None = None
    revision: str | None = None
    size: int | None = None
    recovery_cleanup_required: bool | None = None
    recovery_id: str | None = None


class WorkspaceCapabilitiesResponse(WorkspaceAuthorityResponse):
    mutation: dict[str, Any] = Field(default_factory=dict)
