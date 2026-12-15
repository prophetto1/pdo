"""Request contracts for project-scoped routines."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RoutineScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["interval", "daily"]
    interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)
    days: list[int] = Field(default_factory=list, max_length=7)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)


class ProjectRoutineCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    instructions: str = Field(min_length=1, max_length=20_000)
    agent_public_id: str = Field(min_length=1, max_length=80)
    target_chat_session_id: str | None = None
    schedule: RoutineScheduleInput
    runtime_dispatch_mode: Literal["legacy_room", "cloud_inbox"] = "legacy_room"
    team_id: str | None = None
    phases: list[dict[str, Any]] | None = None
    overlap_policy: Literal["queue", "skip", "allow"] = "queue"
    completion_rule: Literal["terminal_stage", "lead_signoff"] = "terminal_stage"


class ProjectRoutineUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=160)
    instructions: str | None = Field(default=None, min_length=1, max_length=20_000)
    agent_public_id: str | None = Field(default=None, min_length=1, max_length=80)
    target_chat_session_id: str | None = None
    schedule: RoutineScheduleInput | None = None
    status: Literal["active", "paused"] | None = None
    runtime_dispatch_mode: Literal["legacy_room", "cloud_inbox"] | None = None
    team_id: str | None = None
    phases: list[dict[str, Any]] | None = None
    overlap_policy: Literal["queue", "skip", "allow"] | None = None
    completion_rule: Literal["terminal_stage", "lead_signoff"] | None = None


class ProjectRoutineDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str = Field(min_length=1, max_length=4000)
    basis_refs: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    supersedes_id: str | None = None
