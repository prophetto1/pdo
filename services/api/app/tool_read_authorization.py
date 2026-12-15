"""Inactive, injected validation core; no grant issuance, durable writes or file I/O.

Adapters are installed only by trusted server composition, never selected from a
request. Session/Origin checks remain with their current owners. Validation is a
point-in-time prerequisite, not a durable authorization or an ordinary receipt.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Callable, Protocol
import uuid

from pydantic import TypeAdapter
from app.session_scope import build_session_scope, SessionScopeError
from app.schemas.tool_results import FileInspectionRequest, ToolOrigin, RuntimeId, RequestedFile


class FileToolError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class AttachmentMetadataReader(Protocol):
    """Future server adapter over repository_catalog_db's existing metadata.

    Its owners are RepositoryAttachment, ProjectRepositoryBinding and
    PlatformRepository, joined to the exact active organization/project/chat.
    Return internal/public repository + attachment IDs and organization/project/
    chat IDs only after validating their active/current binding. This method must
    not resolve a root or touch the filesystem. It is deliberately NOT the
    existing resolve_attached_repository(), which performs hidden filesystem I/O.
    No live implementation or new authority store is installed by this slice.
    """
    def read_attachment_metadata(self, *, organization_id: str, project_id: str,
                                 chat_session_id: str) -> dict | None: ...


@dataclass(frozen=True)
class InspectionContext:
    """Server-only transport context. Not a wire DTO or an authorization flag."""
    session_token: str = field(repr=False)
    client_host: str
    origin: ToolOrigin | dict
    runtime_session_id: str
    allowed_channels: frozenset[str]

    def __post_init__(self):
        object.__setattr__(self, "origin", ToolOrigin.model_validate(self.origin))
        TypeAdapter(RuntimeId).validate_python(self.runtime_session_id)
        if type(self.session_token) is not str or not self.session_token:
            raise FileToolError("tool.operator_required")
        if type(self.allowed_channels) is not frozenset:
            raise FileToolError("tool.invalid_request")


@dataclass(frozen=True)
class ControlledFilePolicy:
    """Explicit server fixture allowlist. Default deny; never discovers a root.

    The first slice accepts only bounded disposable README entries. Revision is
    an injected, controlled fixture pin; checking a real file is a later adapter.
    """
    entries: frozenset[tuple[str, str, str, str]] = frozenset()

    def __post_init__(self):
        if type(self.entries) is not frozenset or len(self.entries) > 32:
            raise FileToolError("tool.resource_denied")
        for entry in self.entries:
            if type(entry) is not tuple or len(entry) != 4 or entry[2] != "README.md":
                raise FileToolError("tool.resource_denied")
            RequestedFile(kind="file_ref", repository_public_id=entry[0],
                          repository_attachment_public_id=entry[1], path=entry[2], expected_revision=entry[3])

    def validate(self, resource: RequestedFile) -> None:
        triple = (resource.repository_public_id, resource.repository_attachment_public_id, resource.path)
        if resource.path != "README.md" or not any(entry[:3] == triple for entry in self.entries):
            raise FileToolError("tool.resource_denied")
        if (*triple, resource.expected_revision) not in self.entries:
            raise FileToolError("tool.resource_stale")


@dataclass(frozen=True)
class ValidatedInspection:
    """Normalized identity only. No read permission, queue row or bearer token."""
    request: FileInspectionRequest
    issuer_user_id: str
    organization_id: str
    project_id: str
    parent_chat_session_id: str
    chat_session_id: str
    runtime_session_id: str
    repository_id: str
    repository_attachment_id: str
    payload_sha256: str


def _exact_uuid(value) -> str:
    if type(value) is not str or value != str(uuid.UUID(value)):
        raise FileToolError("tool.scope_not_found")
    return value


class FileAuthorityValidator:
    def __init__(self, *, identity_store, cfg, session_chat_store, runtime_store,
                 definition_store, attachment_metadata: AttachmentMetadataReader,
                 transport_validator: Callable[[InspectionContext], None],
                 policy: ControlledFilePolicy | None = None):
        self.identity = identity_store
        self.cfg = cfg
        self.catalog = session_chat_store
        self.runtimes = runtime_store
        self.definitions = definition_store
        self.attachment_metadata = attachment_metadata
        self.transport_validator = transport_validator
        self.policy = policy if policy is not None else ControlledFilePolicy()

    def validate(self, request: FileInspectionRequest, context: InspectionContext) -> ValidatedInspection:
        if type(request) is not FileInspectionRequest or type(context) is not InspectionContext:
            raise FileToolError("tool.invalid_request")
        # Revalidate even constructed/mutated models before any authority adapter.
        try:
            request = FileInspectionRequest.model_validate(request.model_dump())
            origin = ToolOrigin.model_validate(context.origin.model_dump())
            self.policy.validate(request.resource)
            if context.client_host not in ("127.0.0.1", "::1", "localhost"):
                raise FileToolError("tool.local_runtime_required")
            if request.channel not in context.allowed_channels:
                raise FileToolError("tool.scope_not_found")
            # Existing Origin/session transport adapter must raise on denial.
            # A caller-supplied true/false value is not an accepted grant.
            if self.transport_validator(context) is not None:
                raise FileToolError("tool.operator_required")
            session = self.identity.validate_session(context.session_token)
            if not isinstance(session, dict):
                raise FileToolError("tool.operator_required")
            user = _exact_uuid(session.get("user_id"))
            scope = build_session_scope(self.identity, user_id=user,
                organization_public_id=origin.organization_public_id, project_public_id=origin.project_public_id,
                session_hash=origin.session_hash, channel=request.channel)
            if {k: getattr(scope, k) for k in ("organization_public_id", "project_public_id", "session_hash")} != {
                    k: getattr(origin, k) for k in ("organization_public_id", "project_public_id", "session_hash")}:
                raise FileToolError("tool.scope_not_found")
            for value in (scope.organization_id, scope.project_id, scope.chat_session_id):
                _exact_uuid(value)
            # Read-only existing catalog owner. resolve_chat() is intentionally not
            # used: it can ensure/adopt a catalog, which this validator cannot do.
            catalog = self.catalog.bundle_catalog_for_chat_session(scope.chat_session_id)
            if not isinstance(catalog, dict) or any(catalog.get(k) != v for k, v in {
                    "organization_id": scope.organization_id, "project_id": scope.project_id,
                    "chat_session_id": scope.chat_session_id, "session_hash": origin.session_hash,
                    "chat_hash": origin.chat_hash, "status": "active", "archived_at": None}.items()):
                raise FileToolError("tool.scope_not_found")
            catalog_id = _exact_uuid(catalog.get("project_session_id"))
            matches = [item for item in catalog.get("items", []) if item.get("chat_hash") == origin.chat_hash]
            if len(matches) != 1 or any(matches[0].get(k) != v for k, v in {
                    "chat_session_id": scope.chat_session_id, "project_session_id": catalog_id,
                    "status": "active", "archived_at": None}.items()) or matches[0].get("is_main") is not True or matches[0].get("is_open") is not True:
                raise FileToolError("tool.scope_not_found")
            agent = self.definitions.get_by_public_id(organization_id=scope.organization_id, project_id=scope.project_id,
                                                      public_id=request.recipient_agent_public_id)
            if not isinstance(agent, dict) or any(agent.get(k) != v for k, v in {
                    "public_id": request.recipient_agent_public_id, "organization_id": scope.organization_id,
                    "project_id": scope.project_id, "lifecycle_state": "published"}.items()):
                raise FileToolError("tool.actor_unavailable")
            runtime = self.runtimes.get_by_public_id(context.runtime_session_id)
            if not isinstance(runtime, dict) or any(runtime.get(k) != v for k, v in {
                    "public_id": context.runtime_session_id, "actor_id": request.recipient_agent_public_id,
                    "organization_id": scope.organization_id, "project_id": scope.project_id,
                    "chat_session_id": scope.chat_session_id}.items()) or runtime.get("status") not in ("launching", "online", "reconnecting"):
                raise FileToolError("tool.actor_unavailable")
            paired = (runtime.get("project_session_id"), runtime.get("selected_chat_session_id"))
            if paired not in ((None, None), (catalog_id, scope.chat_session_id)):
                raise FileToolError("tool.actor_unavailable")
            # Metadata-only repository owner. Never call root resolution/stat or
            # read_file here, including for an otherwise valid request.
            attachment = self.attachment_metadata.read_attachment_metadata(organization_id=scope.organization_id,
                project_id=scope.project_id, chat_session_id=scope.chat_session_id)
            expected = dict(organization_id=scope.organization_id, project_id=scope.project_id,
                chat_session_id=scope.chat_session_id, repository_id=runtime.get("repository_id"),
                repository_attachment_id=runtime.get("repository_attachment_id"),
                repository_public_id=request.resource.repository_public_id,
                repository_attachment_public_id=request.resource.repository_attachment_public_id)
            if not isinstance(attachment, dict) or any(attachment.get(k) != v for k, v in expected.items()):
                raise FileToolError("tool.resource_denied")
            repository_id = _exact_uuid(attachment.get("repository_id"))
            attachment_id = _exact_uuid(attachment.get("repository_attachment_id"))
            # Domain separation is explicit; ordinary receipt hashes/IDs are not
            # consumed and request_id is a correlation key, not request content.
            digest = normalize_inspection_for_lookup(request, user, origin)
            return ValidatedInspection(request, user, scope.organization_id, scope.project_id,
                scope.chat_session_id, scope.chat_session_id, context.runtime_session_id, repository_id, attachment_id, digest)
        except FileToolError:
            raise
        except SessionScopeError:
            raise FileToolError("tool.scope_not_found") from None
        except Exception:
            # Store/adapter failures never leak raw paths, tokens, SQL or content.
            raise FileToolError("tool.owner_unavailable") from None

def normalize_inspection_for_lookup(request, issuer_uuid, origin):
    canonical = dict(schema="pdo.file-tool-normalized-request.v1", issuer_user_id=_exact_uuid(issuer_uuid),
                     origin=origin.origin(), recipient_agent_public_id=request.recipient_agent_public_id,
                     channel=request.channel, resource=request.resource.model_dump())
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class ToolViewer:
    """Current server-bound account and main room. Tokens never enter a queue row."""
    issuer_id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    chat_session_id: uuid.UUID
    origin: ToolOrigin


@dataclass(frozen=True)
class CurrentToolAuthority:
    scope: object
    account_active: bool
    resource_allowed: bool
    definition_active: bool
    runtime_eligible: bool
    source: object | None
    source_matches: bool
    repository: object | None
    attachment: object | None
    capability: bool | None = None

    def denied(self):
        if self.scope is None:
            return "tool.scope_not_found"
        if not self.account_active:
            return "tool.operator_required"
        if not self.resource_allowed:
            return "tool.resource_denied"
        if not self.definition_active or not self.runtime_eligible:
            return "tool.actor_unavailable"
        if not self.source_matches:
            return "tool.authorization_revoked"
        return None


def _current_row(db, model, *conditions, lock=True, exclusive=False):
    from sqlalchemy import select
    statement = select(model).where(*conditions).execution_options(populate_existing=True)
    if lock:
        statement = statement.with_for_update(read=not exclusive)
    return db.scalars(statement).one_or_none()


def current_account(db, viewer, config, *, lock=True):
    from app.stores.identity_db import User, Organization, Project, OrganizationMembership, ProjectMembership
    u, oid, pid = viewer.issuer_id, viewer.organization_id, viewer.project_id
    user = _current_row(db, User, User.id == u, lock=lock)
    org = _current_row(db, Organization, Organization.id == oid, lock=lock)
    project = _current_row(db, Project, Project.id == pid, Project.organization_id == oid, lock=lock)
    member = _current_row(db, OrganizationMembership, OrganizationMembership.user_id == u,
                          OrganizationMembership.organization_id == oid, lock=lock)
    project_member = _current_row(db, ProjectMembership, ProjectMembership.user_id == u,
                                  ProjectMembership.organization_id == oid, ProjectMembership.project_id == pid, lock=lock)
    return bool(user and user.status == "active"
                and org and org.status == "active" and org.public_id == viewer.origin.organization_public_id
                and project and project.status == "active" and project.archived_at is None
                and project.project_public_id == viewer.origin.project_public_id and member and member.status == "active"
                and project_member and project_member.status == "active" and project_member.disabled_at is None)


def current_main_scope(db, viewer):
    from app.stores.session_chats_db import lock_runtime_chat_scope, runtime_scope_from_locked, RuntimeChatScopeError
    try:
        locked = lock_runtime_chat_scope(db, organization_id=viewer.organization_id, project_id=viewer.project_id,
                                         parent_chat_session_id=viewer.chat_session_id, selected_chat_session_id=viewer.chat_session_id)
        current = runtime_scope_from_locked(locked)
        if (current is not None and current.is_main is True and current.project_session_id
                and current.session_hash == viewer.origin.session_hash and current.chat_hash == viewer.origin.chat_hash
                and current.delivery_chat_session_id == str(viewer.chat_session_id)):
            return current
    except RuntimeChatScopeError:
        pass
    return None


class LockedFileAuthority:
    """Metadata-only checks in the same Session as the queue transaction.

    Lock repository before its binding and attachment before runtime. Source and
    typed queue are acquired last. Missing parents remain observable to recovery.
    """
    def __init__(self, *, config, policy, channels, sessions, host_key, capability=None):
        self.config = config
        self.capability = capability
        self.policy = policy
        self.channels = channels
        self.sessions = sessions
        self.host_key = host_key

    def viewer_allowed(self, db, viewer):
        if not current_account(db, viewer, self.config):
            raise FileToolError("tool.operator_required")
        main = current_main_scope(db, viewer)
        if main is None:
            raise FileToolError("tool.scope_not_found")
        return main

    def observe(self, db, viewer, request, runtime_id, *, existing=None, issuance=None):
        from app.stores.repository_catalog_db import PlatformRepository, ProjectRepositoryBinding, RepositoryAttachment
        from app.stores.agent_definitions_db import AgentDefinition
        from app.stores.runtime_invocations_db import AgentRuntimeSession
        from app.stores.identity_db import ChatMessage
        oid, pid, chat = viewer.organization_id, viewer.project_id, viewer.chat_session_id
        allowed = current_account(db, viewer, self.config) and request.channel in self.channels()
        resource = request.resource
        repo = _current_row(db, PlatformRepository, PlatformRepository.organization_id == oid,
                            PlatformRepository.public_id == resource.repository_public_id)
        binding = _current_row(db, ProjectRepositoryBinding, ProjectRepositoryBinding.organization_id == oid,
                               ProjectRepositoryBinding.project_id == pid,
                               ProjectRepositoryBinding.repository_id == repo.id) if repo else None
        main = current_main_scope(db, viewer)
        attachment = _current_row(db, RepositoryAttachment, RepositoryAttachment.organization_id == oid,
                                  RepositoryAttachment.project_id == pid, RepositoryAttachment.chat_session_id == chat,
                                  RepositoryAttachment.public_id == resource.repository_attachment_public_id)
        definition = _current_row(db, AgentDefinition, AgentDefinition.organization_id == oid,
                                  AgentDefinition.project_id == pid, AgentDefinition.public_id == request.recipient_agent_public_id)
        runtime = _current_row(db, AgentRuntimeSession, AgentRuntimeSession.public_id == runtime_id,
                               AgentRuntimeSession.organization_id == oid, AgentRuntimeSession.project_id == pid,
                               AgentRuntimeSession.chat_session_id == chat, AgentRuntimeSession.actor_id == request.recipient_agent_public_id)
        resource_ok = bool(repo and repo.status == "ready" and repo.host_key == self.host_key and binding and attachment
                           and attachment.repository_id == repo.id and attachment.state == "active" and attachment.detached_at is None)
        if issuance is not None:
            resource_ok = bool(resource_ok and str(repo.id) == issuance.repository_id and str(attachment.id) == issuance.repository_attachment_id)
            if main is not None and main.project_session_id != issuance.project_session_id:
                main = None
        try:
            self.policy.validate(resource)
        except FileToolError:
            resource_ok = False
        runtime_ok = bool(main and runtime and runtime.status in ("launching","online","reconnecting")
                          and resource_ok and runtime.repository_id == repo.id and runtime.repository_attachment_id == attachment.id
                          and ((runtime.project_session_id is None and runtime.selected_chat_session_id is None)
                               or (str(runtime.project_session_id) == main.project_session_id and runtime.selected_chat_session_id == chat))
                          and self.sessions(viewer, request.recipient_agent_public_id, runtime_id))
        source, matches = None, True
        if existing is not None:
            source = _current_row(db, ChatMessage, ChatMessage.id == existing.file_tool_original_source_message_db_id,
                                  ChatMessage.chat_session_id == chat, exclusive=True)
            matches = False
            if source and source.role == "user" and source.author_user_id == viewer.issuer_id:
                try:
                    meta = json.loads(source.metadata_json)
                    matches = (isinstance(meta, dict) and source.id == existing.file_tool_source_message_db_id
                               and viewer.issuer_id == existing.file_tool_issuer_user_id
                               and source.sequence == existing.file_tool_source_message_sequence
                               and meta.get("uid") == str(existing.file_tool_source_message_uid)
                               and meta.get("channel") == request.channel and meta.get("type") == "message"
                               and meta.get("sender") == "user" and not meta.get("attachments") and not meta.get("metadata")
                               and meta.get("reply_to") is None
                               and meta.get("text") == source.content == "Inspect " + resource.path and not meta.get("deleted"))
                except (TypeError, ValueError):
                    pass
        capability = self.capability(viewer, request.recipient_agent_public_id, runtime_id) if runtime_ok and self.capability else None
        return CurrentToolAuthority(main, allowed, resource_ok, bool(definition and definition.lifecycle_state == "published"),
                                    runtime_ok, source, matches, repo, attachment, capability)
