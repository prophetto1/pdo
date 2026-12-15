"""Request contracts for the cloud inbox and local-runtime REST protocol."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RuntimeEnrollRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enrollment_secret: str = Field(min_length=40, max_length=128)
    installation_id: str = Field(min_length=36, max_length=36)
    machine_label: str = Field(min_length=1, max_length=160)
    runtime_version: str = Field(min_length=1, max_length=64)
    platform: Literal["windows"]
    capabilities: list[str] | None = None


class RuntimeRegistrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_public_id: str = Field(min_length=1, max_length=80)
    project_public_id: str = Field(min_length=1, max_length=80)
    agent_public_id: str = Field(min_length=1, max_length=80)
    room_session_id: str = Field(min_length=36, max_length=36)
    harness_profile_id: str = Field(default="", max_length=120)
    model_profile_id: str | None = Field(default=None, max_length=120)
    capabilities: list[str] | None = None


class RuntimeRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=20, max_length=256)


class RuntimeClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lease_seconds: int = Field(default=120, ge=30, le=900)


class RuntimeFenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fence: int = Field(ge=0)


class RuntimeInboxReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fence: int = Field(ge=0)
    after_cursor: str | None = None
    limit: int = Field(default=50, ge=1, le=100)


class RuntimePeerMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fence: int = Field(ge=0)
    recipient_agent_public_id: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=100_000)
    ams_message_id: str | None = Field(default=None, max_length=160)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RuntimeReceiptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fence: int = Field(ge=0)
    message_id: str = Field(min_length=36, max_length=36)
    basis: Literal["runtime_confirm", "turn_evidence"]
    proof_ref: str = Field(min_length=1, max_length=4000)
    context: dict[str, Any]
    recipient_agent_public_id: str | None = Field(default=None, max_length=80)


class RuntimeActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fence: int = Field(ge=0)
    action_id: str = Field(min_length=1, max_length=160)
    kind: str = Field(min_length=1, max_length=80)
    tool_call_id: str | None = Field(default=None, max_length=200)
    outcome: Literal["succeeded", "failed", "denied", "cancelled"]
    result_ref: str | None = Field(default=None, max_length=4000)
    failure_reason: str | None = Field(default=None, max_length=4000)
    input_message_ids: list[str] = Field(default_factory=list)
    provenance: Literal["verified_host_product", "reported_agent"] = "reported_agent"
    evidence: dict[str, Any] = Field(default_factory=dict)


class RuntimeFailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fence: int = Field(ge=0)
    code: str = Field(min_length=1, max_length=80)
    message: str = Field(default="", max_length=4000)


class RuntimeReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fence: int = Field(ge=0)
    reason: str = Field(default="", max_length=400)


class RuntimeCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fence: int = Field(ge=0)
    content: str = Field(max_length=2_000_000)
