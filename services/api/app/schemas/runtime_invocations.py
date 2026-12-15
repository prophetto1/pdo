from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class RoomInvocationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    organization_public_id: str = Field(min_length=1, max_length=160)
    project_public_id: str = Field(min_length=1, max_length=160)
    session_hash: str = Field(min_length=1, max_length=240)
    chat_hash: str | None = Field(default=None, min_length=1, max_length=240)
    actor_id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=160)
    harness_profile_id: str = Field(
        pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
        max_length=160,
    )
    model_profile_id: str | None = Field(default=None, max_length=200)
    headless: bool = True


class RoomInvocationStopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    organization_public_id: str = Field(min_length=1, max_length=160)
    project_public_id: str = Field(min_length=1, max_length=160)
    session_hash: str = Field(min_length=1, max_length=240)
    chat_hash: str | None = Field(default=None, min_length=1, max_length=240)
