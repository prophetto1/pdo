"""Strict public schemas for project-scoped local-runtime administration."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class LocalRuntimeEnrollmentResponse(_StrictModel):
    enrollment_id: str
    enrollment_secret: SecretStr
    expires_at: datetime
    grpc_target: str | None = None
    protocol_version: Literal[1] | None = None
    runtime_base_url: str | None = None
    runtime_protocol_version: Literal[2] | None = None

    @model_validator(mode="after")
    def _complete_pairing_modes(self) -> "LocalRuntimeEnrollmentResponse":
        grpc_half = (self.grpc_target is None) != (self.protocol_version is None)
        rest_half = (self.runtime_base_url is None) != (self.runtime_protocol_version is None)
        if grpc_half or rest_half:
            raise ValueError("pairing target mode fields must be complete")
        if self.grpc_target is None and self.runtime_base_url is None:
            raise ValueError("at least one pairing target is required")
        return self


class LocalRuntimeBindingResponse(_StrictModel):
    binding_id: str
    installation_id: str
    machine_label: str
    runtime_platform: Literal["windows"]
    runtime_version: str
    protocol_version: Literal[1]
    capabilities: tuple[str, ...]
    status: Literal["active", "revoked"]
    last_connected_at: datetime | None
    last_seen_at: datetime | None
    last_disconnected_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class LocalRuntimeBindingListResponse(_StrictModel):
    items: tuple[LocalRuntimeBindingResponse, ...]
    can_manage: bool
    enrollment_available: bool
    allow_insecure_loopback: bool
    observed_at: datetime
    stale_after_seconds: int


class LocalRuntimeRevokeRequest(_StrictModel):
    reason: str = Field(default="owner_revoked", min_length=1, max_length=400)
