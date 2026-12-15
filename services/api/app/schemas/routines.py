"""Request contracts for project-scoped routines."""

from __future__ import annotations

from typing import Literal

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


class ProjectRoutineUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=160)
    instructions: str | None = Field(default=None, min_length=1, max_length=20_000)
    agent_public_id: str | None = Field(default=None, min_length=1, max_length=80)
    target_chat_session_id: str | None = None
    schedule: RoutineScheduleInput | None = None
    status: Literal["active", "paused"] | None = None
