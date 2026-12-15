"""File-inspection wire contracts and the queue-backed producer's stored envelope."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Annotated, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, AfterValidator, model_validator


def _uuid(value: str) -> str:
    parsed = uuid.UUID(value)
    if value.lower() != str(parsed):
        raise ValueError("canonical UUID required")
    return str(parsed)


def _relative_path(value: str) -> str:
    if (value != value.strip() or any(ord(c) < 32 for c in value)
            or any(c in value for c in ("\\", ":", "%")) or value.startswith("/")
            or any(p in ("", ".", "..") for p in value.split("/"))):
        raise ValueError("canonical relative path required")
    return value


def _utc(value: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value):
        raise ValueError("UTC timestamp required")
    datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value


UUIDText = Annotated[str, Field(strict=True), AfterValidator(_uuid)]
PublicId = Annotated[str, Field(strict=True, min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
AgentId = Annotated[str, Field(strict=True, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
RuntimeId = Annotated[str, Field(strict=True, pattern=r"^rt_[0-9a-f]{32}$")]
Revision = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]
RelativePath = Annotated[str, Field(strict=True, min_length=1, max_length=1024), AfterValidator(_relative_path)]
Cursor = Annotated[str, Field(strict=True, min_length=1, max_length=2048, pattern=r"^[A-Za-z0-9_.-]+$")]
SourceSequence = Annotated[StrictInt, Field(ge=0, le=2147483647)]
ToolSequence = Annotated[StrictInt, Field(ge=1, le=2147483647)]

ERROR_MESSAGES = {
    "tool.invalid_request": "The file inspection request is invalid.",
    "tool.operator_required": "A current platform operator is required.",
    "tool.local_runtime_required": "The local runtime is required.",
    "tool.scope_not_found": "The requested conversation is unavailable.",
    "tool.actor_unavailable": "The selected agent runtime is unavailable.",
    "tool.resource_denied": "The selected resource is not permitted.",
    "tool.resource_stale": "The selected resource has changed.",
    "tool.request_conflict": "The request identity was already used for different input.",
    "tool.commit_unknown": "The request outcome is unknown; retain its identity for reconciliation.",
    "tool.owner_unavailable": "The tool owner is unavailable.",
    "tool.capacity_exceeded": "The file inspection capacity is full.",
    "tool.authorization_expired": "The file inspection authorization expired.",
    "tool.authorization_revoked": "The file inspection authorization is no longer valid.",
    "tool.execution_interrupted": "The file inspection was interrupted.",
    "tool.unavailable": "The selected runtime does not support this tool.",
    "tool.cancelled": "The file inspection was cancelled.",
    "tool.read_failed": "The file inspection could not be completed.",
    "tool.disabled": "File inspection is disabled.",
}
RETRYABLE_CODES = frozenset({"tool.commit_unknown", "tool.owner_unavailable", "tool.capacity_exceeded"})


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, revalidate_instances="always")


class ToolError(StrictModel):
    code: str
    message: str
    retryable: StrictBool

    @model_validator(mode="after")
    def finite_safe_error(self):
        if (self.code not in ERROR_MESSAGES or self.message != ERROR_MESSAGES[self.code]
                or self.retryable != (self.code in RETRYABLE_CODES)):
            raise ValueError("finite safe error required")
        return self


def safe_error(code: str) -> ToolError:
    return ToolError(code=code, message=ERROR_MESSAGES[code], retryable=code in RETRYABLE_CODES)


class ToolOrigin(StrictModel):
    organization_public_id: PublicId
    project_public_id: PublicId
    session_hash: Annotated[PublicId, Field(max_length=80)]
    chat_hash: Annotated[PublicId, Field(max_length=80)]

    def origin(self) -> dict[str, str]:
        return {key: getattr(self, key) for key in ToolOrigin.model_fields}


class RequestedFile(StrictModel):
    kind: Literal["file_ref"]
    repository_public_id: PublicId
    repository_attachment_public_id: PublicId
    path: RelativePath
    expected_revision: Revision


class FileReference(StrictModel):
    kind: Literal["file_ref"]
    repository_public_id: PublicId
    repository_attachment_public_id: PublicId
    path: RelativePath
    revision: Revision
    size: Annotated[StrictInt, Field(ge=0, le=512 * 1024)]


class FileInspectionRequest(StrictModel):
    type: Literal["tool.inspect_file.request"]
    request_id: UUIDText
    recipient_agent_public_id: AgentId
    channel: Annotated[PublicId, Field(max_length=80)]
    resource: RequestedFile


class FileInspectionCancel(StrictModel):
    type: Literal["tool.inspect_file.cancel"]
    request_id: UUIDText
    delivery_id: UUIDText
    tool_call_id: UUIDText


class ResultIdentity(ToolOrigin):
    source_message_id: SourceSequence
    source_message_uid: UUIDText
    agent_public_id: AgentId
    runtime_session_id: RuntimeId
    delivery_id: UUIDText
    run_id: str
    tool_call_id: UUIDText

    @model_validator(mode="after")
    def delivery_run(self):
        if self.run_id != "delivery:" + self.delivery_id:
            raise ValueError("run identity must match delivery")
        return self


class FileInspectionAccepted(ResultIdentity):
    type: Literal["tool.inspect_file.accepted"]
    request_id: UUIDText
    status: Literal["queued"]


class FileInspectionRejected(ToolOrigin):
    type: Literal["tool.inspect_file.rejected"]
    request_id: UUIDText | None
    error: ToolError

    @model_validator(mode="after")
    def rejection_is_not_unknown(self):
        if self.error.code == "tool.commit_unknown" or (self.request_id is None and self.error.code != "tool.invalid_request"):
            raise ValueError("rejection correlation/error mismatch")
        return self


class FileInspectionUnknown(ToolOrigin):
    type: Literal["tool.inspect_file.unknown"]
    request_id: UUIDText
    error: ToolError

    @model_validator(mode="after")
    def unknown_only(self):
        if self.error.code != "tool.commit_unknown":
            raise ValueError("unknown outcome requires commit_unknown")
        return self


class FileToolCapability(StrictModel):
    schema_version: Literal["pdo.file-tool-capability.v1"]
    request_supported: StrictBool
    lookup_supported: StrictBool
    snapshot_supported: StrictBool
    cancel_supported: StrictBool
    event_schema: Literal["pdo.tool-result-event.v1"]
    scope_kind: Literal["main", "child", "unavailable"]
    child_supported: StrictBool
    tool_name: Literal["workspace_read_file"]
    reason: str | None
    max_snapshot_limit: StrictInt

    @model_validator(mode="after")
    def bounded_capability(self):
        if self.child_supported or self.max_snapshot_limit != 50 or (self.reason is not None and self.reason not in ERROR_MESSAGES):
            raise ValueError("invalid file capability")
        if self.scope_kind != "main" and any((self.request_supported, self.lookup_supported, self.snapshot_supported, self.cancel_supported)):
            raise ValueError("only authoritative main scope is supported")
        return self


class ToolEvent(ResultIdentity):
    schema_version: Literal["pdo.tool-result-event.v1"]
    event_id: UUIDText
    inspection_request_id: UUIDText
    sequence: ToolSequence
    tool_name: Literal["workspace_read_file"]
    status: Literal["queued", "starting", "running", "completed", "failed", "cancelled"]
    occurred_at: Annotated[str, AfterValidator(_utc)]
    resource: FileReference | None
    error: ToolError | None

    @model_validator(mode="after")
    def result_shape(self):
        if self.status == "completed":
            valid = self.resource is not None and self.error is None
        elif self.status in ("failed", "cancelled"):
            valid = self.resource is None and self.error is not None and self.error.code not in ("tool.commit_unknown", "tool.disabled")
            if self.status == "cancelled":
                valid = valid and self.error.code == "tool.cancelled"
            elif self.error is not None and self.error.code == "tool.cancelled":
                valid = False
        else:
            valid = self.resource is None and self.error is None
        if not valid:
            raise ValueError("inconsistent tool outcome")
        return self


class ToolEventFrame(StrictModel):
    type: Literal["tool.event"]
    data: ToolEvent


class ToolSnapshotRequest(StrictModel):
    type: Literal["tool.snapshot.request"]
    request_id: UUIDText
    cursor: Cursor | None
    limit: Annotated[StrictInt, Field(ge=1, le=50)]


class ToolSnapshot(ToolOrigin):
    type: Literal["tool.snapshot"]
    request_id: UUIDText
    events: Annotated[list[ToolEvent], Field(max_length=50)]
    complete: StrictBool
    next_cursor: Cursor | None

    @model_validator(mode="after")
    def scoped_latest_events(self):
        if self.complete != (self.next_cursor is None):
            raise ValueError("snapshot cursor/completeness mismatch")
        calls = set()
        for event in self.events:
            call = (event.delivery_id, event.tool_call_id)
            if event.origin() != self.origin() or call in calls:
                raise ValueError("snapshot scope or duplicate call mismatch")
            calls.add(call)
        return self


class ToolSnapshotRejected(ToolOrigin):
    type: Literal["tool.snapshot.rejected"]
    request_id: UUIDText | None
    error: ToolError

    @model_validator(mode="after")
    def correlated_error(self):
        if self.request_id is None and self.error.code != "tool.invalid_request":
            raise ValueError("invalid snapshot correlation")
        return self


class FileToolIssuance(StrictModel):
    tool_call_id: UUIDText
    project_id: UUIDText
    project_session_id: UUIDText
    origin: ToolOrigin
    request: FileInspectionRequest
    repository_id: UUIDText
    repository_attachment_id: UUIDText


class ProjectionMarker(StrictModel):
    status: Literal["pending", "written", "suppressed"]
    reason: Literal["nonterminal", "source_unlinked", "authority_revoked", "scope_unavailable", "sequence_exhausted"] | None
    message_db_id: UUIDText | None
    message_uid: UUIDText | None
    message_sequence: SourceSequence | None

    @model_validator(mode="after")
    def shape(self):
        refs = (self.message_db_id, self.message_uid, self.message_sequence)
        if self.status == "written":
            if self.reason is not None or None in refs:
                raise ValueError("written projection requires its persisted relation")
        elif any(ref is not None for ref in refs) or ((self.status == "pending") != (self.reason is None)):
            raise ValueError("invalid projection marker")
        return self

    @classmethod
    def empty(cls, reason=None):
        return cls(status="suppressed" if reason else "pending", reason=reason,
                   message_db_id=None, message_uid=None, message_sequence=None)


class StoredToolEvent(StrictModel):
    event: ToolEvent
    projection: ProjectionMarker


def event_uuid(delivery_id, call_id, version):
    return str(uuid.uuid5(uuid.UUID(delivery_id), f"pdo.tool-result-event.v1:{call_id}:{version}"))


def projection_uuid(event_id):
    return uuid.uuid5(uuid.UUID(event_id), "pdo.tool-projection.v1")


class FileToolEnvelope(StrictModel):
    version_schema: Literal["pdo.file-tool-state.v1"] = Field(alias="schema")
    issuance: FileToolIssuance
    state: dict
    events: Annotated[list[StoredToolEvent], Field(min_length=1, max_length=4)]

    @model_validator(mode="after")
    def validate_history(self):
        from app.runtime.tool_deadlines import ToolState
        from dataclasses import fields
        if set(self.state) != {f.name for f in fields(ToolState)}:
            raise ValueError("invalid stored state")
        state = ToolState(**self.state)
        if state.state_version != len(self.events) or state.status != self.events[-1].event.status:
            raise ValueError("invalid state history")
        initial = self.events[0].event
        identity = {key: getattr(initial, key) for key in ResultIdentity.model_fields}
        statuses = [item.event.status for item in self.events]
        terminal = statuses[-1] in ("completed", "failed", "cancelled")
        phases = statuses[:-1] if terminal else statuses
        if phases != ["queued", "starting", "running"][:len(phases)] or not phases:
            raise ValueError("invalid transition history")
        if statuses[-1] == "completed" and phases != ["queued", "starting", "running"]:
            raise ValueError("completion requires a started executor")
        prev_time = datetime.fromtimestamp(state.accepted_at, timezone.utc)
        if initial.occurred_at != prev_time.isoformat(timespec="microseconds").replace("+00:00", "Z"):
            if datetime.fromisoformat(initial.occurred_at.replace("Z", "+00:00")) != prev_time:
                raise ValueError("queued event differs from acceptance time")
        if ("starting" in statuses) != (state.lease_id is not None):
            raise ValueError("stored lease differs from observed starting event")
        for index, item in enumerate(self.events, start=1):
            event, marker = item.event, item.projection
            timestamp = datetime.fromisoformat(event.occurred_at.replace("Z", "+00:00"))
            if (any(getattr(event, k) != v for k, v in identity.items())
                    or event.sequence != index or timestamp < prev_time
                    or event.event_id != event_uuid(event.delivery_id, event.tool_call_id, index)
                    or event.inspection_request_id != self.issuance.request.request_id
                    or event.origin() != self.issuance.origin.origin()
                    or event.agent_public_id != self.issuance.request.recipient_agent_public_id
                    or event.tool_call_id != self.issuance.tool_call_id):
                raise ValueError("inconsistent stored event identity")
            prev_time = timestamp
            if event.status not in ("failed", "cancelled", "completed") and marker.reason != "nonterminal":
                raise ValueError("nonterminal projection")
            if event.status in ("failed", "cancelled", "completed") and marker.reason == "nonterminal":
                raise ValueError("terminal projection cannot be suppressed as nonterminal")
            if event.status == "starting" and timestamp != datetime.fromtimestamp(state.lease_started_at, timezone.utc):
                raise ValueError("starting event differs from lease time")
            if marker.status == "written" and (marker.message_uid != event.event_id
                    or marker.message_db_id != str(projection_uuid(event.event_id))):
                raise ValueError("invalid projection relation")
            if event.resource is not None:
                selected = self.issuance.request.resource
                if (event.resource.repository_public_id, event.resource.repository_attachment_public_id,
                        event.resource.path, event.resource.revision) != (selected.repository_public_id,
                        selected.repository_attachment_public_id, selected.path, selected.expected_revision):
                    raise ValueError("result differs from issued resource")
        last = self.events[-1].event
        if (last.error.code if last.error else None) != state.terminal_reason:
            raise ValueError("stored terminal reason differs")
        return self


class RuntimeToolRequest(ResultIdentity):
    schema_version: Literal[1]
    inspection_request_id: UUIDText
    tool_name: Literal["workspace_read_file"]
    resource: RequestedFile


class FileReadArguments(StrictModel):
    delivery_id: UUIDText
    tool_call_id: UUIDText
