"""Request contracts for project-scoped issue boards and issues."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


IssueStatus = Literal["open", "in_progress", "paused", "closed"]


class ProjectIssueCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=50_000)
    status: IssueStatus = "open"
    assignee_user_id: str | None = None
    due_date: date | None = None
    board_id: str | None = None
    labels: list[str] = Field(default_factory=list, max_length=100)


class ProjectIssueUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=50_000)
    status: IssueStatus | None = None
    assignee_user_id: str | None = None
    due_date: date | None = None
    board_id: str | None = None
    labels: list[str] | None = Field(default=None, max_length=100)


class ProjectIssueCommentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=50_000)


class ProjectIssueBoardCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)


class ProjectIssueBoardUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
