"""Main-room file inspection. Only the owned queue transaction can issue or use a ticket."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime
import json
import math
import threading
import time
from types import SimpleNamespace
import uuid

from sqlalchemy import desc, func, select, text, tuple_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app import tool_observability as diagnostics
from app.project_workspace_authority import resolve_project_workspace_authority
from app.runtime.tool_deadlines import (
    ADMISSION_LOCK, MAX_ACTIVE, ToolConnectionOwner, ToolMaintenanceBusy, ToolOwnershipError, ToolState, advance,
    assert_admission_capacity,
)
from app.schemas.chat_submissions import SubmissionError
from app.schemas.tool_results import (
    FileInspectionAccepted, FileInspectionCancel, FileInspectionRequest, FileReadArguments, FileReference,
    FileToolCapability, FileToolIssuance, ProjectionMarker, ResultIdentity, RuntimeToolRequest, ToolEventFrame,
    ToolSnapshot, ToolSnapshotRequest,
)
from app.stores.agent_queue import AgentRuntimeQueueItem as QueueRow, TOOL_ACTIVE, TOOL_PENDING
from app.stores.identity_db import ChatMessage
from app.stores.messages_db import FileProjectionCollision, _project_message_row
from app.tool_read_authorization import FileToolError, ToolViewer, normalize_inspection_for_lookup
from app.workspace_files import read_file

_TERMINAL = {"completed", "cancelled", "failed"}


class _RequestKeyWon(Exception):
    """A named unique violation requires an independently authorized readback."""


@dataclass(frozen=True)
class ReadTicket:
    delivery: str
    call: str
    epoch: str
    lease: str
    version: int
    deadline: float


def _now(db):
    return float(db.scalar(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")))


def _id_fields(event):
    return {key: getattr(event, key) for key in ResultIdentity.model_fields}


def _matches_projection(message, marker, event, row):
    try:
        meta = json.loads(message.metadata_json)
    except (TypeError, ValueError):
        return False
    sentence = f"File inspection {event.status}."
    return bool(isinstance(meta, dict) and message.chat_session_id == row.chat_session_id and str(message.id) == marker.message_db_id
        and message.sequence == marker.message_sequence and message.role == "system"
        and message.content == sentence and meta.get("text") == sentence
        and meta.get("sender") == meta.get("type") == "system" and meta.get("uid") == marker.message_uid
        and meta.get("channel") == row.channel and not meta.get("deleted") and not meta.get("attachments")
        and meta.get("reply_to") is None and meta.get("metadata") == {
            "inspection_request_id":event.inspection_request_id, "tool_call_id":event.tool_call_id,
            "delivery_id":event.delivery_id, "event_id":event.event_id})


def _viewer(row, envelope):
    return ToolViewer(row.file_tool_original_issuer_user_id, row.organization_id, uuid.UUID(envelope.issuance.project_id),
                      row.chat_session_id, envelope.issuance.origin)


def _instance_matches(instance, viewer, agent, runtime_id):
    return bool(isinstance(instance, dict) and instance.get("runtime_session_id") == runtime_id
                and instance.get("actor_id") == agent and instance.get("organization_id") == str(viewer.organization_id)
                and instance.get("project_id") == str(viewer.project_id) and instance.get("chat_session_id") == str(viewer.chat_session_id))


def _reauthenticated(instance, resolve):
    if resolve is None:
        return instance
    current = resolve()
    keys = ("identity_id", "epoch", "actor_id", "runtime_session_id", "organization_id", "project_id", "chat_session_id")
    if (not isinstance(current, dict) or not isinstance(instance, dict)
            or any(not current.get(key) or current[key] != instance.get(key) for key in keys)):
        raise FileToolError("tool.actor_unavailable")
    return current


def _page_token(origin, upper, after):
    body = {"schema": "pdo.tool-snapshot-cursor.v1", "origin": origin.origin(), "upper": upper, "after": after}
    return base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":"), allow_nan=False).encode()).decode().rstrip("=")


def _parse_page_token(token, origin):
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        record = json.loads(raw)
        if (set(record) != {"schema", "origin", "upper", "after"} or record["schema"] != "pdo.tool-snapshot-cursor.v1"
                or record["origin"] != origin.origin()):
            raise ValueError()
        def key(values):
            if (type(values) is not list or len(values) != 2 or type(values[0]) not in (int, float)
                    or not math.isfinite(values[0]) or values[0] < 0 or str(uuid.UUID(values[1])) != values[1]):
                raise ValueError()
            return values[0], uuid.UUID(values[1])
        upper, after = key(record["upper"]), key(record["after"])
        if after > upper:
            raise ValueError()
        return upper, after
    except (TypeError, KeyError, ValueError, OverflowError, AttributeError):
        raise FileToolError("tool.invalid_request") from None


class ScopedFileToolService:
    def __init__(self, *, queue, messages, authority, repository_store, instances, publish=None, clock=_now):
        self.queue, self.messages = queue, messages
        self.engine = queue.transaction_engine
        if messages.transaction_engine is not self.engine:
            raise ValueError("queue and messages require one Engine")
        self.owner = ToolConnectionOwner(self.engine)
        self.authority, self.repository, self.instances = authority, repository_store, instances
        self.publish = publish
        self.clock = clock
        self.schema_ready = False
        self.stopping = True
        self.fault = None
        self.supervisor = None
        self.executor = ThreadPoolExecutor(max_workers=MAX_ACTIVE, thread_name_prefix="pdo-file-read")
        self.slots = threading.BoundedSemaphore(MAX_ACTIVE)
        self._last_observed = None
        self._contended_observations = set()

    def _fault(self, reason):
        self.fault = reason
        diagnostics.health(reason)

    @property
    def ready(self):
        return self.schema_ready and self.owner.ready and not self.stopping and self.fault is None

    def _require_ready(self):
        if not self.ready:
            raise FileToolError("tool.owner_unavailable")

    def capability(self, kind, viewer=None):
        main = kind == "main"
        permitted = main and viewer is not None and self.schema_ready
        if permitted:
            try:
                with Session(self.engine) as db, db.begin():
                    self.authority.viewer_allowed(db, viewer)
            except Exception:
                permitted = False
        return FileToolCapability(schema_version="pdo.file-tool-capability.v1", request_supported=permitted and self.ready,
                                  lookup_supported=permitted, snapshot_supported=permitted,
                                  cancel_supported=permitted and self.owner.ready and not self.stopping,
                                  event_schema="pdo.tool-result-event.v1", scope_kind=kind, child_supported=False,
                                  tool_name="workspace_read_file", reason=None if permitted and self.ready else "tool.disabled",
                                  max_snapshot_limit=50)

    def _find_request(self, db, viewer, request):
        return db.scalar(self.queue.tool_query().where(
            QueueRow.organization_id == viewer.organization_id, QueueRow.chat_session_id == viewer.chat_session_id,
            QueueRow.file_tool_original_issuer_user_id == viewer.issuer_id, QueueRow.file_tool_request_id == uuid.UUID(request.request_id)))

    def _decode(self, row):
        try:
            return self.queue.decode_file_tool(row)
        except (TypeError, ValueError, KeyError):
            self._fault("projection_integrity")
            raise FileToolError("tool.owner_unavailable") from None

    def _receipt(self, row, viewer, request, digest):
        envelope = self._decode(row)
        if (envelope.issuance.origin != viewer.origin or row.file_tool_original_issuer_user_id != viewer.issuer_id
                or row.file_tool_request_digest != digest):
            raise FileToolError("tool.request_conflict")
        latest = envelope.events[-1].event
        return (FileInspectionAccepted(type="tool.inspect_file.accepted", request_id=request.request_id, status="queued",
                                       **_id_fields(latest)), ToolEventFrame(type="tool.event", data=latest))

    def issue(self, viewer, request):
        request = FileInspectionRequest.model_validate(request.model_dump())
        if not self.schema_ready:
            raise FileToolError("tool.disabled")
        if request.channel not in self.authority.channels():
            raise FileToolError("tool.scope_not_found")
        digest = normalize_inspection_for_lookup(request, str(viewer.issuer_id), viewer.origin)
        def lookup():
            with Session(self.engine) as db, db.begin():
                self.authority.viewer_allowed(db, viewer)
                try:
                    existing = self._find_request(db, viewer, request)
                except SQLAlchemyError:
                    raise FileToolError("tool.commit_unknown") from None
                return self._receipt(existing, viewer, request, digest) if existing is not None else None
        prior = lookup()
        if prior is not None:
            return prior
        self._require_ready()
        self.authority.policy.validate(request.resource)
        matches = [item for item in self.instances(viewer, request.recipient_agent_public_id)
                   if _instance_matches(item, viewer, request.recipient_agent_public_id, item.get("runtime_session_id"))]
        if len(matches) != 1:
            raise FileToolError("tool.actor_unavailable")
        runtime_id = matches[0]["runtime_session_id"]
        entered_commit = False
        try:
            with self.owner.transaction() as (db, owned):
                db.execute(text("SELECT pg_advisory_xact_lock(:a,:b)"), {"a": ADMISSION_LOCK[0], "b": ADMISSION_LOCK[1]})
                current = self.authority.observe(db, viewer, request, runtime_id)
                existing = self._find_request(db, viewer, request)
                if existing is not None:
                    if not current.account_active or current.scope is None:
                        raise FileToolError("tool.scope_not_found")
                    return self._receipt(existing, viewer, request, digest)
                if current.denied():
                    raise FileToolError(current.denied())
                if current.capability is False:
                    raise FileToolError("tool.unavailable")
                self._require_ready()
                active = tuple(db.scalars(select(QueueRow.file_tool_runtime_session_id).where(text(TOOL_ACTIVE))))
                assert_admission_capacity(active, runtime_id)
                now, source_id, source_uid = self.clock(db), uuid.uuid4(), uuid.uuid4()
                issuance = FileToolIssuance(tool_call_id=str(uuid.uuid4()), project_id=str(viewer.project_id),
                                            project_session_id=current.scope.project_session_id, origin=viewer.origin, request=request,
                                            repository_id=str(current.repository.id), repository_attachment_id=str(current.attachment.id))
                source = self.messages.append_file_inspection_source_in_transaction(
                    db, owned, viewer=viewer, request=request, source_id=source_id, source_uid=source_uid, now=now)
                try:
                    row, envelope = self.queue.enqueue_file_tool_in_transaction(
                        db, owned, viewer=viewer, issuance=issuance, source=source, source_uid=source_uid,
                        runtime_id=runtime_id, digest=digest, delivery_id=uuid.uuid4(), now=now)
                except IntegrityError as error:
                    # Both indexes are immediate. A statement-level unique error
                    # proves this transaction has not committed. Our owning
                    # context rolls back its source and sequence before lookup.
                    if getattr(error.orig, "pgcode", None) == "23505":
                        name = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
                        if name == "uq_ft_request":
                            raise _RequestKeyWon() from None
                        if name == "uq_ft_active_runtime":
                            raise FileToolError("tool.capacity_exceeded") from None
                    raise
                receipt = self._receipt(row, viewer, request, digest)
                entered_commit = True
        except ToolOwnershipError as error:
            raise FileToolError("tool.commit_unknown" if entered_commit else error.code) from None
        except _RequestKeyWon:
            winner = lookup()
            if winner is None:
                raise FileToolError("tool.commit_unknown") from None
            return winner
        except SubmissionError as exc:
            if exc.code == "message.sequence_exhausted":
                diagnostics.health("sequence_exhausted")
            raise FileToolError("tool.owner_unavailable") from None
        event = envelope.events[0].event
        diagnostics.diagnostic("accepted", event)
        self._notify(event, str(source_id), dispatch=True)
        return receipt

    def _notify(self, event, message_id=None, *, dispatch=False):
        if self.publish:
            try:
                self.publish(event, message_id, dispatch)
            except Exception:
                # A committed entry remains retrievable through current-scope snapshots.
                diagnostics.health("projection_backlog")

    def snapshot(self, viewer, request):
        request = ToolSnapshotRequest.model_validate(request.model_dump())
        if not self.schema_ready:
            raise FileToolError("tool.disabled")
        channels = tuple(self.authority.channels())
        with Session(self.engine) as db, db.begin():
            self.authority.viewer_allowed(db, viewer)
            scoped = (QueueRow.file_tool_version == 1, QueueRow.organization_id == viewer.organization_id,
                      QueueRow.chat_session_id == viewer.chat_session_id, QueueRow.channel.in_(channels),
                      QueueRow.payload["pdo_file_tool_v1"]["issuance"]["origin"] == viewer.origin.origin())
            key = tuple_(QueueRow.created_at, QueueRow.id)
            if request.cursor:
                upper, after = _parse_page_token(request.cursor, viewer.origin)
            else:
                upper = db.execute(select(QueueRow.created_at, QueueRow.id).where(*scoped)
                                   .order_by(desc(QueueRow.created_at), desc(QueueRow.id)).limit(1)).first()
                after = None
            page = []
            if upper is not None:
                statement = self.queue.tool_query().where(*scoped, key <= tuple(upper))
                if after:
                    statement = statement.where(key > tuple(after))
                page = list(db.scalars(statement.order_by(QueueRow.created_at, QueueRow.id).limit(request.limit + 1)))
            more = len(page) > request.limit
            page = page[:request.limit]
            events = [self._decode(row).events[-1].event for row in page]
            token = (_page_token(viewer.origin, [upper[0], str(upper[1])], [page[-1].created_at, str(page[-1].id)]) if more else None)
            return ToolSnapshot(type="tool.snapshot", request_id=request.request_id, **viewer.origin.origin(),
                                events=events, complete=not more, next_cursor=token)

    def _load_current(self, db, delivery, *, actor=None, call=None, cancel=None):
        query = self.queue.tool_query().where(QueueRow.id == uuid.UUID(delivery))
        first = db.scalar(query)
        if first is None:
            raise FileToolError("tool.scope_not_found")
        original = self._decode(first)
        viewer = _viewer(first, original)
        if call and original.issuance.tool_call_id != call:
            raise FileToolError("tool.scope_not_found")
        if actor is not None and not _instance_matches(actor, viewer, first.agent_name, first.file_tool_runtime_session_id):
            raise FileToolError("tool.actor_unavailable")
        if cancel is not None and cancel != viewer:
            raise FileToolError("tool.scope_not_found")
        current = self.authority.observe(db, viewer, original.issuance.request, first.file_tool_runtime_session_id,
                                         existing=first, issuance=original.issuance)
        row = db.scalar(query.with_for_update().execution_options(populate_existing=True))
        if row is None:
            raise FileToolError("tool.scope_not_found")
        envelope = self._decode(row)
        if envelope.issuance != original.issuance:
            self._fault("projection_integrity")
            raise FileToolError("tool.owner_unavailable")
        return row, envelope, current

    def _advance(self, db, owned, row, envelope, current, *, action, expected=None, resource=None):
        state = ToolState(**envelope.state)
        event = envelope.events[-1].event
        now = self.clock(db)
        if now < datetime.fromisoformat(event.occurred_at.replace("Z", "+00:00")).timestamp():
            self._fault("clock_regression")
            raise FileToolError("tool.owner_unavailable")
        if expected is not None and (expected.version != state.state_version or expected.lease != state.lease_id
                                     or expected.epoch != self.owner.epoch):
            raise FileToolError("tool.execution_interrupted")
        if state.phase == "terminal":
            return event, None
        authorized = bool(current.account_active and current.scope and current.source_matches and current.resource_allowed
                          and current.definition_active and row.file_tool_issuer_user_id and row.file_tool_source_message_db_id)
        if not current.runtime_eligible and action not in ("stop", "cancel", "recover"):
            action = "runtime_exit"
        if action == "recover" and state.phase == "pre_lease" and not current.runtime_eligible:
            action = "runtime_exit"
        next_state = advance(state, action=action, now=now, epoch=self.owner.epoch, expected_version=state.state_version,
                             lease_id=expected.lease if expected else None, authority_current=authorized,
                             capability=current.capability)
        if next_state == state:
            return event, None
        committed = self.queue.change_file_tool(db, owned, row, envelope, next_state, now, resource if next_state.status == "completed" else None)
        ticket = None
        if action in ("begin", "start") and next_state.phase == "active_lease":
            ticket = ReadTicket(str(row.id), envelope.issuance.tool_call_id, self.owner.epoch, next_state.lease_id,
                                next_state.state_version, next_state.lease_expires_at)
        return committed, ticket

    def _step(self, delivery, action, *, call=None, instance=None, cancel=None, expected=None, resource=None, reauthenticate=None):
        if action in ("begin","start","complete"):
            self._require_ready()
        changed = False
        try:
            with self.owner.transaction() as (db, owned):
                row, envelope, current = self._load_current(db, delivery, actor=instance, call=call, cancel=cancel)
                if action in ("begin", "start", "complete"):
                    self._require_ready()
                    _reauthenticated(instance, reauthenticate)
                if action == "begin" and envelope.state["phase"] == "terminal" and current.denied():
                    # A historical completed reference is visible to this MCP
                    # caller only while its captured principal still qualifies.
                    # Sender reconciliation and authorized viewer snapshots have
                    # separate current-account and origin checks.
                    raise FileToolError(current.denied())
                if cancel and (not current.account_active or not current.scope):
                    raise FileToolError("tool.operator_required")
                previous = envelope.events[-1].event
                event, ticket = self._advance(db, owned, row, envelope, current, action=action, expected=expected, resource=resource)
                changed = previous != event
        except ToolOwnershipError as exc:
            raise FileToolError("tool.commit_unknown" if changed else exc.code) from None
        if changed:
            if event.status in _TERMINAL:
                diagnostics.diagnostic("terminal", event)
            elif event.status == "starting":
                diagnostics.diagnostic("call_observed", event)
            self._notify(event)
            if event.status in _TERMINAL and self.supervisor:
                self.supervisor.wake()
        return event, ticket, envelope.issuance, _viewer(row, envelope)

    def cancel(self, viewer, request):
        request = FileInspectionCancel.model_validate(request.model_dump())
        event, *_ = self._step(request.delivery_id, "cancel", call=request.tool_call_id, cancel=viewer)
        return ToolEventFrame(type="tool.event", data=event)

    def _start_and_read(self, ticket, instance, reauthenticate=None):
        def current_instance():
            return _reauthenticated(instance, reauthenticate)
        event, running, issuance, viewer = self._step(ticket.delivery, "start", call=ticket.call, instance=current_instance(),
                                                     expected=ticket, reauthenticate=reauthenticate)
        if running is None:
            raise FileToolError(event.error.code if event.error else "tool.execution_interrupted")
        request = issuance.request.resource
        self._require_ready()
        current_instance()
        try:
            scope = SimpleNamespace(organization_id=str(viewer.organization_id), project_id=str(viewer.project_id),
                                    chat_session_id=str(viewer.chat_session_id), **viewer.origin.origin())
            authorized = resolve_project_workspace_authority(self.repository, scope)
            if (authorized.repository_id != issuance.repository_id or authorized.repository_attachment_id != issuance.repository_attachment_id
                    or authorized.repository_public_id != request.repository_public_id
                    or authorized.repository_attachment_public_id != request.repository_attachment_public_id):
                raise FileToolError("tool.resource_denied")
            result = read_file(request.path, root=authorized.root)
            if result["revision"] != request.expected_revision or result["path"] != request.path:
                raise FileToolError("tool.resource_stale")
            reference = FileReference(kind="file_ref", repository_public_id=request.repository_public_id,
                                      repository_attachment_public_id=request.repository_attachment_public_id,
                                      path=result["path"], revision=result["revision"], size=result["size"])
        except Exception:
            event, *_ = self._step(ticket.delivery, "fail", call=ticket.call, instance=current_instance(), expected=running)
            return {"event": event.model_dump()}
        event, *_ = self._step(ticket.delivery, "complete", call=ticket.call, instance=current_instance(), expected=running,
                               resource=reference, reauthenticate=reauthenticate)
        if event.status != "completed":
            return {"event": event.model_dump()}
        self._require_ready()
        current_instance()
        return {"event": event.model_dump(), "content": result["content"]}

    def read(self, arguments, instance, reauthenticate=None):
        arguments = FileReadArguments.model_validate(arguments)
        if not instance:
            raise FileToolError("tool.actor_unavailable")
        instance = _reauthenticated(instance, reauthenticate)
        self._require_ready()
        if not self.slots.acquire(blocking=False):
            raise FileToolError("tool.capacity_exceeded")
        future = None
        try:
            event, ticket, _, _ = self._step(arguments.delivery_id, "begin", call=arguments.tool_call_id, instance=instance,
                                            reauthenticate=reauthenticate)
            if ticket is None:
                return {"event": event.model_dump()}
            # The worker holds the slot until any actual OS read returns. Timeout
            # can discard the response without claiming that OS I/O stopped.
            future = self.executor.submit(self._start_and_read, ticket, instance, reauthenticate)
            future.add_done_callback(lambda _: self.slots.release())
            return future.result(timeout=5)
        except FutureTimeout:
            if self.supervisor:
                self.supervisor.wake()
            raise FileToolError("tool.execution_interrupted") from None
        finally:
            if future is None:
                self.slots.release()

    def project(self, delivery):
        with self.owner.transaction(maintenance=True) as (db, owned):
            row, envelope, current = self._load_current(db, delivery)
            stored = envelope.events[-1]
            if stored.projection.status == "written":
                existing = db.get(ChatMessage, uuid.UUID(stored.projection.message_db_id), with_for_update=True)
                if existing is not None and not _matches_projection(existing, stored.projection, stored.event, row):
                    self._fault("projection_integrity")
                    raise FileProjectionCollision()
                return
            if stored.projection.status != "pending":
                return
            reason = None
            if current.source is None:
                reason = "source_unlinked"
            elif current.scope is None:
                reason = "scope_unavailable"
            elif not (current.source_matches and current.account_active and current.resource_allowed and current.definition_active):
                reason = "authority_revoked"
            message = None
            if reason is None:
                try:
                    message = self.messages.append_tool_projection_in_transaction(db, owned, row=row, event=stored.event,
                                                                                  channel=row.channel, now=self.clock(db))
                except FileProjectionCollision:
                    self._fault("projection_integrity")
                    raise
                except SubmissionError as error:
                    if error.code != "message.sequence_exhausted":
                        raise
                    reason = "sequence_exhausted"
            marker = (ProjectionMarker(status="written", reason=None, message_db_id=str(message.id),
                                       message_uid=stored.event.event_id, message_sequence=message.sequence)
                      if message else ProjectionMarker.empty(reason))
            self.queue.set_file_tool_projection(db, owned, row, envelope, marker)
        if message:
            self._notify(stored.event, str(message.id))

    def authorized_publication(self, viewer, delivery, message_id=None):
        """Read fresh canonical state and recheck the viewer immediately before sending."""
        with Session(self.engine) as db, db.begin():
            self.authority.viewer_allowed(db, viewer)
            row = db.scalar(self.queue.tool_query().where(QueueRow.organization_id == viewer.organization_id,
                            QueueRow.chat_session_id == viewer.chat_session_id, QueueRow.id == uuid.UUID(delivery),
                            QueueRow.channel.in_(tuple(self.authority.channels()))))
            if row is None:
                return None
            envelope = self._decode(row)
            if envelope.issuance.origin != viewer.origin:
                return None
            stored = envelope.events[-1]
            if message_id is None:
                return ToolEventFrame(type="tool.event", data=stored.event).model_dump()
            message = db.get(ChatMessage, uuid.UUID(message_id))
            if message is None:
                return None
            if stored.projection.status == "written" and message_id == stored.projection.message_db_id:
                if not _matches_projection(message, stored.projection, stored.event, row):
                    self._fault("projection_integrity")
                    return None
                return {"type": "message", "data": _project_message_row(message)}
            if message.id != row.file_tool_source_message_db_id or message.chat_session_id != row.chat_session_id:
                return None
            try:
                meta = json.loads(message.metadata_json)
            except (TypeError, ValueError):
                return None
            if not isinstance(meta, dict):
                return None
            if (message.sequence != row.file_tool_source_message_sequence or message.author_user_id != row.file_tool_original_issuer_user_id
                    or message.role != "user" or meta.get("uid") != str(row.file_tool_source_message_uid)
                    or meta.get("sender") != "user" or meta.get("attachments") or meta.get("metadata")
                    or meta.get("reply_to") is not None or meta.get("type") != "message"
                    or message.content != "Inspect " + envelope.issuance.request.resource.path
                    or meta.get("deleted") or meta.get("text") != message.content or meta.get("channel") != row.channel):
                return None
            return {"type": "message", "data": _project_message_row(message)}

    def delivery(self, delivery, runtime, *, transport=None, pending_only=False):
        """Project only the whitelisted runtime envelope or mutate transport under the owner."""
        if not self.ready:
            return None
        try:
            with self.owner.transaction() as (db, owned):
                row, envelope, current = self._load_current(db, delivery)
                if (row.file_tool_runtime_session_id != runtime.get("public_id") or row.agent_name != runtime.get("actor_id")
                        or str(row.organization_id) != runtime.get("organization_id") or str(row.chat_session_id) != runtime.get("chat_session_id")
                        or envelope.issuance.project_id != runtime.get("project_id") or current.denied() or current.capability is False):
                    return None
                if transport:
                    if transport == "ack":
                        if row.status != "acked":
                            row.status, row.acked_at = "acked", self.clock(db)
                    elif transport == "delivered" and row.status == "pending":
                        row.status, row.delivered_at = "delivered", self.clock(db)
                    return True
                if (row.status == "acked" or pending_only and row.status != "pending"
                        or envelope.state["phase"] != "pre_lease" or self.clock(db) >= envelope.state["next_deadline_at"]):
                    return None
                event = envelope.events[-1].event
                tool = RuntimeToolRequest(schema_version=1, inspection_request_id=event.inspection_request_id,
                                          tool_name="workspace_read_file", resource=envelope.issuance.request.resource,
                                          **_id_fields(event))
                # This envelope is built exclusively from a typed row. An ordinary
                # message with matching prose/metadata cannot supply this field.
                return {"id": str(row.id), "agent_name": row.agent_name, "organization_id": str(row.organization_id),
                        "chat_session_id": str(row.chat_session_id), "channel": row.channel,
                        "payload": {"sender": "user", "text": "Inspect the selected project file.", "channel": row.channel},
                        "file_tool_request": tool.model_dump()}
        except (FileToolError, ToolOwnershipError, ValueError):
            return None

    def pending_deliveries(self, runtime):
        if not self.ready:
            return []
        with Session(self.engine) as db:
            ids = db.scalars(select(QueueRow.id).where(QueueRow.file_tool_version == 1,
                             QueueRow.file_tool_runtime_session_id == runtime["public_id"], QueueRow.status.in_(("pending","delivered")),
                             text(TOOL_ACTIVE)).limit(1)).all()
        return [{"id": str(key)} for key in ids]

    def active_candidates(self, db, *, after_deadline=None):
        deadline = "(payload->'pdo_file_tool_v1'->'state'->>'next_deadline_at')::numeric"
        query = select(QueueRow.id).where(text(TOOL_ACTIVE))
        if after_deadline is not None:
            query = query.where(text(deadline + " > :cutoff")).params(cutoff=after_deadline)
        return [str(key) for key in db.scalars(query.order_by(text(deadline), QueueRow.id).limit(MAX_ACTIVE + 1))]

    def repair_candidates(self, db, after=None, upper=None):
        key = tuple_(QueueRow.created_at, QueueRow.id)
        base = select(QueueRow.created_at, QueueRow.id).where(text(TOOL_PENDING))
        if upper is None:
            upper = db.execute(base.order_by(desc(QueueRow.created_at), desc(QueueRow.id)).limit(1)).first()
        if upper is None:
            return None, []
        page = base.where(key <= tuple(upper))
        if after is not None:
            page = page.where(key > tuple(after))
        return upper, db.execute(page.order_by(QueueRow.created_at, QueueRow.id).limit(50)).all()


    def _expire_batch(self, transaction, recovery=False):
        """Only elapsed deadlines use this batch. No positive grant or projection is issued."""
        from app.stores.identity_db import User, Organization, Project, OrganizationMembership, ProjectMembership, ChatSession
        from app.stores.repository_catalog_db import PlatformRepository, ProjectRepositoryBinding, RepositoryAttachment
        from app.stores.session_chats_db import ProjectSession, ProjectSessionChat
        from app.stores.agent_definitions_db import AgentDefinition
        from app.stores.runtime_invocations_db import AgentRuntimeSession
        results = []
        with transaction() as (db, owned):
            cutoff = self.clock(db)
            clock_sample = time.monotonic()
            deadline = "(payload->'pdo_file_tool_v1'->'state'->>'next_deadline_at')::numeric"
            due = self.queue.tool_query().where(text(TOOL_ACTIVE), text(deadline+" <= :cutoff")).params(cutoff=cutoff)
            candidates = {row.id:(row, self._decode(row)) for row in db.scalars(due.order_by(text(deadline), QueueRow.id).limit(MAX_ACTIVE))}
            if not candidates:
                return
            def lock_keys(columns, key_for, *, exclusive=False):
                """Distinguish unavailable locks from nonexistent, revoked entities."""
                keys_by_row = {rid:key_for(row, env.issuance) for rid,(row,env) in candidates.items()}
                keys = {key for key in keys_by_row.values() if None not in key}
                if not keys:
                    return
                # Both reads share a statement snapshot. The difference contains
                # only existing rows locked by a peer. A legitimately deleted
                # parent cannot keep an already-expired row alive indefinitely.
                target = select(*columns).where(tuple_(*columns).in_(keys))
                primary_keys = columns[0].class_.__mapper__.primary_key
                locked = target.order_by(*primary_keys).with_for_update(read=not exclusive, skip_locked=True).cte("locked_tool_parents")
                blocked = set(map(tuple, db.execute(target.except_(select(*locked.c))).all()))
                for rid,key in keys_by_row.items():
                    if key in blocked:
                        candidates.pop(rid)
            lock_keys((User.id,), lambda row,i:(row.file_tool_issuer_user_id,))
            lock_keys((Organization.id,), lambda row,i:(row.organization_id,))
            lock_keys((Project.id,), lambda row,i:(uuid.UUID(i.project_id),))
            lock_keys((OrganizationMembership.organization_id,OrganizationMembership.user_id),
                      lambda row,i:(row.organization_id,row.file_tool_issuer_user_id))
            lock_keys((ProjectMembership.organization_id,ProjectMembership.project_id,ProjectMembership.user_id),
                      lambda row,i:(row.organization_id,uuid.UUID(i.project_id),row.file_tool_issuer_user_id))
            lock_keys((PlatformRepository.id,),lambda row,i:(uuid.UUID(i.repository_id),))
            lock_keys((ProjectRepositoryBinding.organization_id,ProjectRepositoryBinding.project_id,ProjectRepositoryBinding.repository_id),
                      lambda row,i:(row.organization_id,uuid.UUID(i.project_id),uuid.UUID(i.repository_id)))
            lock_keys((ChatSession.id,),lambda row,i:(row.chat_session_id,),exclusive=True)
            lock_keys((ProjectSession.id,),lambda row,i:(uuid.UUID(i.project_session_id),),exclusive=True)
            lock_keys((ProjectSessionChat.project_session_id,ProjectSessionChat.chat_session_id),
                      lambda row,i:(uuid.UUID(i.project_session_id),row.chat_session_id),exclusive=True)
            lock_keys((RepositoryAttachment.id,),lambda row,i:(uuid.UUID(i.repository_attachment_id),))
            lock_keys((AgentDefinition.organization_id,AgentDefinition.project_id,AgentDefinition.public_id),
                      lambda row,i:(row.organization_id,uuid.UUID(i.project_id),row.agent_name))
            lock_keys((AgentRuntimeSession.public_id,),lambda row,i:(row.file_tool_runtime_session_id,))
            lock_keys((ChatMessage.id,),lambda row,i:(row.file_tool_source_message_db_id,),exclusive=True)
            if not candidates:
                return
            rows = db.scalars(self.queue.tool_query().where(QueueRow.id.in_(tuple(candidates))).order_by(QueueRow.id)
                              .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all()
            now = self.clock(db)
            changes = []
            for row in rows:
                env = self._decode(row)
                if env.issuance != candidates[row.id][1].issuance:
                    raise FileToolError("tool.owner_unavailable")
                state = ToolState(**env.state)
                if state.phase == "terminal" or state.next_deadline_at > now:
                    continue
                end = advance(state,action="recover" if recovery else "tick",now=now,epoch=self.owner.epoch,
                              expected_version=state.state_version)
                if end.status != "failed" or end.terminal_reason not in ("tool.authorization_expired","tool.execution_interrupted"):
                    raise FileToolError("tool.owner_unavailable")
                changes.append((row, env, end, state.next_deadline_at))
            results = self.queue.change_due_file_tools(db, owned, changes, now)
        published_at = max(now, cutoff + time.monotonic() - clock_sample)
        for event, deadline_at in results:
            diagnostics.diagnostic("terminal",event)
            if not recovery and published_at > deadline_at + 5:
                self._fault("projection_backlog")
                diagnostics.diagnostic("deadline_late", event)
            self._notify(event)

    def _observe_candidate(self, transaction, delivery, *, recovery, shutdown):
        try:
            with transaction(maintenance=True) as (db, owned):
                row, envelope, current = self._load_current(db, delivery)
                before = envelope.events[-1].event
                action = "recover" if recovery else "tick"
                if shutdown and envelope.state["phase"] == "active_lease":
                    action = "runtime_exit"
                deadline = envelope.state["next_deadline_at"]
                event, _ = self._advance(db, owned, row, envelope, current, action=action)
        except FileToolError as exc:
            if exc.code == "tool.scope_not_found":
                return True
            raise
        except ToolMaintenanceBusy:
            diagnostics.health("projection_backlog")
            if delivery in self._contended_observations:
                self._fault("projection_backlog")
            self._contended_observations.add(delivery)
            return False
        self._contended_observations.discard(delivery)
        if before != event:
            diagnostics.diagnostic("recovered" if recovery else "terminal", event)
            if deadline is not None and not recovery and datetime.fromisoformat(event.occurred_at.replace("Z", "+00:00")).timestamp() > deadline + 5:
                self._fault("projection_backlog")
                diagnostics.diagnostic("deadline_late", event)
            self._notify(event)
        return True

    def reconcile(self, transaction, *, recovery=False, shutdown=False):
        if recovery or shutdown:
            with transaction() as (db, _):
                high = db.execute(select(QueueRow.id, func.count().over()).where(text(TOOL_ACTIVE))
                                  .order_by(desc(QueueRow.id)).limit(1)).first()
            if high and high[1] > MAX_ACTIVE:
                self._fault("projection_integrity")
        self._expire_batch(transaction, recovery=recovery)
        if recovery or shutdown:
            after = None
            busy = False
            while high:
                query = select(QueueRow.id).where(text(TOOL_ACTIVE), QueueRow.id <= high[0])
                if after is not None:
                    query = query.where(QueueRow.id > after)
                with transaction() as (db, _):
                    page = db.scalars(query.order_by(QueueRow.id).limit(MAX_ACTIVE)).all()
                if not page:
                    break
                for key in page:
                    if not self._observe_candidate(transaction, str(key), recovery=recovery, shutdown=shutdown):
                        busy = True
                after = page[-1]
            if busy:
                raise ToolMaintenanceBusy()
            return
        with transaction() as (db, _):
            candidates = self.active_candidates(db, after_deadline=self.clock(db))
        if len(candidates) > MAX_ACTIVE:
            self._fault("projection_integrity")
        if candidates:
            ordered = sorted(candidates)
            self._contended_observations.intersection_update(ordered)
            key = next((key for key in ordered if self._last_observed is None or key > self._last_observed), ordered[0])
            self._last_observed = key
            self._observe_candidate(transaction, key, recovery=False, shutdown=False)

    def start(self):
        from app.runtime.tool_deadlines import ToolDeadlineSupervisor
        self.schema_ready = self.queue.file_tool_schema_ready()
        if not self.schema_ready:
            self._fault("schema_unready")
            return False
        try:
            acquired = self.owner.acquire(lambda *_: None, recovery_transactions=lambda transaction: self.reconcile(transaction, recovery=True))
        except ToolOwnershipError:
            acquired = False
        if not acquired:
            self._fault("ownership_lost")
            return False
        self.supervisor = ToolDeadlineSupervisor(self)
        try:
            self.supervisor.initial_repair()
        except ToolMaintenanceBusy:
            self._fault("projection_backlog")
        except Exception:
            self._fault("projection_backlog")
            self.owner.release()
            return False
        self.stopping = False
        self.supervisor.start()
        return self.ready

    def stop(self):
        self.stopping = True
        if self.supervisor:
            self.supervisor.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)

    def runtime_ended(self, runtime_id, action):
        if not self.schema_ready or not self.owner.ready or action not in ("stop", "runtime_exit"):
            return
        try:
            with Session(self.engine) as db:
                ids = list(db.scalars(select(QueueRow.id).where(QueueRow.file_tool_runtime_session_id == runtime_id, text(TOOL_ACTIVE))))
            for key in ids:
                self._step(str(key), action)
        except Exception:
            if self.supervisor:
                self.supervisor.wake()
