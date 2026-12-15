"""Strict ordinary-message wire types; no client-supplied authority metadata."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

SUBMISSION_SCHEMA = "pdo.message-submission.v1"
RECEIPT_SCHEMA = "pdo.message-receipt.v1"
CAPABILITY_SCHEMA = "pdo.message-submission-capability.v1"
DELIVERY_NAMESPACE = uuid.UUID("4f5e067f-eef8-4dc8-a563-8246d12205f0")


class SubmissionError(ValueError):
    def __init__(self, code: str, *, retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(code)


class SubmissionCommitUnknown(SubmissionError):
    def __init__(self):
        super().__init__("message.commit_unknown", retryable=True)


class SubmissionOrigin(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    organization_public_id: str = Field(min_length=1, max_length=160)
    project_public_id: str = Field(min_length=1, max_length=160)
    session_hash: str = Field(min_length=1, max_length=80)
    chat_hash: str = Field(min_length=1, max_length=80)

    @field_validator("organization_public_id", "project_public_id", "session_hash", "chat_hash")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("blank origin")
        return value.strip()

    def origin(self) -> dict[str, str]:
        return {key: getattr(self, key) for key in SubmissionOrigin.model_fields}


class SubmissionCorrelation(SubmissionOrigin):
    schema_version: Literal[SUBMISSION_SCHEMA] = SUBMISSION_SCHEMA
    submission_id: str

    @field_validator("submission_id")
    @classmethod
    def canonical_uuid(cls, value: str) -> str:
        return str(uuid.UUID(value))


class MessageSubmission(SubmissionCorrelation):
    type: Literal["message.submit"]
    text: str = Field(max_length=65536)
    channel: str = Field(default="general", min_length=1, max_length=80)
    msg_type: Literal["chat", "plan"] = "chat"
    reply_to: StrictInt | None = Field(default=None, ge=0, le=2147483647)
    attachments: list[Any] = Field(default_factory=list, max_length=20)

    @field_validator("text", "channel", mode="before")
    @classmethod
    def trim_strings(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class MessageSubmissionStatusRequest(SubmissionCorrelation):
    type: Literal["message.submission.status.request"]
    request_id: str

    @field_validator("request_id")
    @classmethod
    def request_uuid(cls, value: str) -> str:
        return str(uuid.UUID(value))


@dataclass(frozen=True)
class SubmissionScope:
    user_id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    parent_chat_session_id: uuid.UUID
    chat_session_id: uuid.UUID
    public_origin: SubmissionOrigin


@dataclass(frozen=True)
class NormalizedSubmission:
    request: MessageSubmission
    payload_sha256: str


@dataclass(frozen=True)
class CommittedSubmission:
    receipt: dict[str, Any]
    source_message_db_id: str | None
    projected_message: dict[str, Any] | None
    deliveries: tuple[dict[str, Any], ...]
    replayed: bool


def normalize_submission(request: MessageSubmission, scope: SubmissionScope) -> NormalizedSubmission:
    if request.origin() != scope.public_origin.origin():
        raise SubmissionError("message.scope_not_found")
    if request.attachments:
        raise SubmissionError("message.attachments_not_supported")
    if not request.text:
        raise SubmissionError("message.invalid_request")
    payload = {**scope.public_origin.origin(), "author_user_id": str(scope.user_id),
               **{key: getattr(request, key) for key in ("text", "channel", "msg_type", "reply_to", "attachments")}}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return NormalizedSubmission(request, hashlib.sha256(canonical.encode("utf-8")).hexdigest())


def delivery_id(receipt_id: uuid.UUID, agent_public_id: str) -> uuid.UUID:
    return uuid.uuid5(DELIVERY_NAMESPACE, f"{receipt_id}:{agent_public_id}")
