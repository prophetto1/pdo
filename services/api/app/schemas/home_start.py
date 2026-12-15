"""Pydantic contracts for the home start surface."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _strip(value):
    return value.strip() if isinstance(value, str) else value


class RepositorySummary(BaseModel):
    id: str
    full_name: str
    git_provider: str = "github"
    is_public: bool = True
    main_branch: str | None = None


class RepositoryPage(BaseModel):
    items: list[RepositorySummary] = Field(default_factory=list)
    next_page_id: str | None = None


class LocalRepositorySummary(BaseModel):
    id: str
    name: str
    path: str
    branch: str | None = None
    is_git: bool = False
    continuity_initialized: bool = False
    continuity_status: str = "uninitialized"
    continuity_agent_count: int = Field(default=0, ge=0)
    continuity_error_code: str | None = None
    available: bool = True
    registered: bool = True
    status: str = "ready"


class LocalRepositoryPage(BaseModel):
    items: list[LocalRepositorySummary] = Field(default_factory=list)
    next_page_id: str | None = None


class LocalRepositoryRegisterRequest(BaseModel):
    path: str = Field(min_length=1, max_length=1024)

    _strip_path = field_validator("path", mode="before")(_strip)


class LocalFolderPickResponse(BaseModel):
    path: str | None = None
    cancelled: bool = False


class BranchSummary(BaseModel):
    name: str
    commit_sha: str = ""
    protected: bool = False
    last_push_date: str | None = None


class BranchPage(BaseModel):
    items: list[BranchSummary] = Field(default_factory=list)
    next_page_id: str | None = None


class SuggestedTask(BaseModel):
    id: str
    title: str
    repo: str | None = None
    git_provider: str | None = None
    task_type: str = "manual"
    issue_number: int | None = None


class SuggestedTaskPage(BaseModel):
    items: list[SuggestedTask] = Field(default_factory=list)
    next_page_id: str | None = None


class ConversationRepositoryInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=240)
    branch: str | None = Field(default=None, max_length=160)
    git_provider: str = Field(default="github", alias="gitProvider", max_length=40)

    _strip_name = field_validator("name", mode="before")(_strip)
    _strip_branch = field_validator("branch", mode="before")(_strip)
    _strip_git_provider = field_validator("git_provider", mode="before")(_strip)


class ConversationCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    repository: ConversationRepositoryInput | None = None
    initial_message: str | None = Field(default=None, max_length=4000)
    organization_public_id: str | None = Field(default=None, alias="organizationPublicId", min_length=1, max_length=80)
    require_project_binding: bool = Field(default=False, strict=True)
    project_id: str | None = Field(default=None, alias="projectId", min_length=1, max_length=80)
    suggested_task: dict[str, Any] | None = None

    _strip_organization = field_validator("organization_public_id", mode="before")(_strip)
    _strip_initial_message = field_validator("initial_message", mode="before")(_strip)
    _strip_project_id = field_validator("project_id", mode="before")(_strip)


class ConversationSummary(BaseModel):
    id: str
    title: str
    project_id: str | None = None
    selected_repository: str | None = None
    selected_branch: str | None = None
    git_provider: str | None = None
    status: str = "ready"
    url: str
    created_at: str
    updated_at: str


class ConversationPage(BaseModel):
    items: list[ConversationSummary] = Field(default_factory=list)
    next_page_id: str | None = None


class ConversationCreateResponse(BaseModel):
    conversation_id: str
    status: str = "ready"
    url: str
    conversation: ConversationSummary


class ConversationUpdateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    title: str | None = Field(default=None, min_length=1, max_length=160)
    archived: bool | None = None
    project_id: str | None = Field(default=None, alias="projectId", min_length=1, max_length=80)

    _strip_title = field_validator("title", mode="before")(_strip)
    _strip_project_id = field_validator("project_id", mode="before")(_strip)

    @model_validator(mode="after")
    def require_at_least_one_field(self):
        if self.title is None and self.archived is None and "project_id" not in self.model_fields_set:
            raise ValueError("at least one field is required")
        return self
