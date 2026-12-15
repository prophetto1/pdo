"""Event-driven live voice-session ownership and one-time WebRTC offers."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import secrets
from typing import Any, Literal

from pipecat.transports.smallwebrtc.request_handler import (
    ConnectionMode,
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)

from app.agent_execution import AgentExecutionContext, AgentExecutionFacade
from app.provider_resolution import ResolverContext
from app.schemas.organization_voice import VoiceProfileBehaviorV1
from app.stores.voice_sessions_db import (
    DurableVoiceOffer,
    DurableVoiceOfferError,
    DurableVoiceSession,
    DurableVoiceSessionConflictError,
    DurableVoiceSessionError,
    DurableVoiceSessionVersionError,
    VoiceSessionState,
    VoiceSessionStore,
)
from app.voice_runtime.agent_bridge import AsyncEventCallback, AsyncTextCallback, PdoAgentBridge
from app.voice_runtime.pipeline import run_voice_pipeline
from app.voice_runtime.soniox_stt import SonioxSttFactory
from app.voice_runtime.tts_factory import PipecatTtsFactory
from app.voice_runtime.contracts import (
    add_voice_counter,
    add_voice_resource_delta,
    record_voice_histogram,
    set_voice_span_result,
    voice_span,
)


OFFER_TTL_SECONDS = 60
RECONNECT_WINDOW_SECONDS = 30
_STALE_AUTHORITY_CODES = frozenset(
    {
        "voice.profile_not_found",
        "voice.profile_version_conflict",
        "voice.profile_ineligible",
        "provider.service_role_unassigned",
    }
)

class VoiceSessionError(RuntimeError):
    def __init__(self, code: str, *, status_code: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class VoiceSessionScope:
    user_id: str
    organization_id: str
    organization_public_id: str
    project_id: str
    project_public_id: str
    chat_session_id: str
    session_hash: str


@dataclass(frozen=True, slots=True)
class PreparedVoiceAuthority:
    facade: AgentExecutionFacade
    execution_context: AgentExecutionContext
    stt_factory: SonioxSttFactory
    tts_factory: PipecatTtsFactory
    transcription_assignment_version: int
    response_assignment_version: int
    synthesis_assignment_version: int
    persist_user_turn: AsyncTextCallback
    persist_assistant_turn: AsyncTextCallback
    emit_room_event: AsyncEventCallback
    voice_profile: PreparedVoiceProfileAuthority

    def __post_init__(self) -> None:
        profile = self.voice_profile
        if (
            self.transcription_assignment_version != profile.transcription_assignment_revision
            or self.response_assignment_version != profile.response_assignment_revision
            or self.synthesis_assignment_version != profile.synthesis_assignment_revision
        ):
            raise ValueError("Voice Profile and runtime assignment revisions must match")


@dataclass(frozen=True, slots=True)
class PreparedVoiceProfileAuthority:
    public_id: str
    revision: int
    behavior: VoiceProfileBehaviorV1
    transcription_assignment_revision: int
    response_assignment_revision: int
    synthesis_assignment_revision: int
    transcription_readiness_revision: str
    response_readiness_revision: str
    synthesis_readiness_revision: str
    catalog_composition_revision: str
    runtime_revision: str

    def __post_init__(self) -> None:
        if self.revision <= 0:
            raise ValueError("Voice Profile revision must be positive")
        if (
            min(
                self.transcription_assignment_revision,
                self.response_assignment_revision,
                self.synthesis_assignment_revision,
            )
            <= 0
        ):
            raise ValueError("Voice Profile assignment revisions must be positive")
        for value in (
            self.transcription_readiness_revision,
            self.response_readiness_revision,
            self.synthesis_readiness_revision,
            self.catalog_composition_revision,
            self.runtime_revision,
        ):
            if not value.strip() or len(value) > 256:
                raise ValueError("Voice Profile authority revision is invalid")


PrepareVoiceAuthority = Callable[
    [VoiceSessionScope, str, str, str, str | None, int | None],
    Awaitable[PreparedVoiceAuthority],
]


@dataclass(slots=True)
class _VoiceSession:
    public_id: str
    scope: VoiceSessionScope
    runtime_session_public_id: str
    agent_public_id: str
    authority: PreparedVoiceAuthority
    profile: PreparedVoiceProfileAuthority
    durable: DurableVoiceSession
    offer_token_digest: bytes
    offer_expires_at: datetime
    request_handler: SmallWebRTCRequestHandler
    client_revision: int
    status: Literal[
        "awaiting_offer",
        "connecting",
        "active",
        "reconnecting",
        "stopped",
        "failed",
    ]
    offer_consumed: bool = False
    peer_connection_id: str | None = None
    pipeline_task: asyncio.Task[None] | None = None
    expiry_handle: asyncio.TimerHandle | None = None
    reconnect_deadline: datetime | None = None
    reconnect_deadline_handle: asyncio.TimerHandle | None = None
    telemetry_active: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def public_view(self) -> dict[str, object]:
        return {
            "schema_version": "pdo.voice-session.v1",
            "voice_session_public_id": self.public_id,
            "runtime_session_public_id": self.runtime_session_public_id,
            "agent_public_id": self.agent_public_id,
            "status": self.status,
            "voice_profile": {
                "public_id": self.profile.public_id,
                "revision": self.profile.revision,
                "behavior": self.profile.behavior.model_dump(mode="json"),
            },
            "service_role_assignment_versions": {
                "voice.transcription": self.authority.transcription_assignment_version,
                "voice.response": self.authority.response_assignment_version,
                "voice.synthesis": self.authority.synthesis_assignment_version,
            },
            "session_revision": self.client_revision,
            "reconnect_episode_count": self.durable.reconnect_episode_count,
            "offer_expires_at": self.offer_expires_at.isoformat(),
        }


class VoiceSessionManager:
    """Own live in-process sessions without scanners, polling, or fallback providers."""

    def __init__(
        self,
        prepare_authority: PrepareVoiceAuthority,
        session_store: VoiceSessionStore,
    ) -> None:
        self._prepare_authority = prepare_authority
        self._session_store = session_store
        self._sessions: dict[str, _VoiceSession] = {}
        self._runtime_index: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def create(
        self,
        *,
        scope: VoiceSessionScope,
        runtime_session_public_id: str,
        agent_public_id: str,
        voice_profile_public_id: str | None = None,
        expected_voice_profile_revision: int | None = None,
    ) -> tuple[dict[str, object], str]:
        with voice_span(
            "voice.session.create",
            {
                "voice.capability": "voice",
                "voice.transport": "smallwebrtc",
                "voice.profile_revision_present": (expected_voice_profile_revision is not None),
            },
        ) as span:
            try:
                view, token = await self._create(
                    scope=scope,
                    runtime_session_public_id=runtime_session_public_id,
                    agent_public_id=agent_public_id,
                    voice_profile_public_id=voice_profile_public_id,
                    expected_voice_profile_revision=expected_voice_profile_revision,
                )
            except asyncio.CancelledError:
                set_voice_span_result(
                    span,
                    result="cancelled",
                    reason_code="voice.action_cancelled",
                )
                add_voice_counter(
                    "pdo.voice.sessions",
                    attrs={
                        "voice.transport": "smallwebrtc",
                        "voice.result": "cancelled",
                        "voice.reason_code": "voice.action_cancelled",
                    },
                )
                raise
            except VoiceSessionError as error:
                set_voice_span_result(span, result="rejected", reason_code=error.code)
                add_voice_counter(
                    "pdo.voice.sessions",
                    attrs={
                        "voice.transport": "smallwebrtc",
                        "voice.result": "rejected",
                        "voice.reason_code": error.code,
                    },
                )
                raise
            except BaseException:
                reason = "voice.session_create_failed"
                set_voice_span_result(span, result="failed", reason_code=reason)
                add_voice_counter(
                    "pdo.voice.sessions",
                    attrs={
                        "voice.transport": "smallwebrtc",
                        "voice.result": "failed",
                        "voice.reason_code": reason,
                    },
                )
                raise
            session = self._sessions[str(view["voice_session_public_id"])]
            session.telemetry_active = True
            add_voice_counter(
                "pdo.voice.sessions",
                attrs={"voice.transport": "smallwebrtc", "voice.result": "created"},
            )
            add_voice_resource_delta(
                "pdo.voice.sessions.active",
                1,
                attrs={"voice.transport": "smallwebrtc"},
            )
            set_voice_span_result(span, result="created")
            return view, token

    async def _create(
        self,
        *,
        scope: VoiceSessionScope,
        runtime_session_public_id: str,
        agent_public_id: str,
        voice_profile_public_id: str | None = None,
        expected_voice_profile_revision: int | None = None,
    ) -> tuple[dict[str, object], str]:
        runtime_id = runtime_session_public_id.strip()
        agent_id = agent_public_id.strip()
        if not runtime_id or not agent_id:
            raise VoiceSessionError("voice.session_scope_invalid", status_code=422)
        async with self._lock:
            existing_id = self._runtime_index.get(runtime_id)
            if existing_id is not None:
                existing = self._sessions.get(existing_id)
                if existing is not None and existing.status not in {"stopped", "failed"}:
                    raise VoiceSessionError("voice.session_already_active")

        public_id = f"vs_{secrets.token_hex(16)}"
        authority = await self._prepare_authority(
            scope,
            runtime_id,
            agent_id,
            public_id,
            voice_profile_public_id,
            expected_voice_profile_revision,
        )
        profile = authority.voice_profile
        if (
            voice_profile_public_id is not None
            and voice_profile_public_id.strip() != profile.public_id
        ):
            raise VoiceSessionError("voice.profile_not_found", status_code=404)
        if (
            expected_voice_profile_revision is not None
            and expected_voice_profile_revision != profile.revision
        ):
            raise VoiceSessionError("voice.profile_version_conflict")
        token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        digest = sha256(token.encode("utf-8")).digest()
        durable = DurableVoiceSession(
            public_id=public_id,
            organization_id=scope.organization_id,
            project_id=scope.project_id,
            agent_public_id=agent_id,
            parent_chat_session_id=scope.chat_session_id,
            room_session_hash=scope.session_hash,
            runtime_session_public_id=runtime_id,
            profile_public_id=profile.public_id,
            profile_revision=profile.revision,
            transcription_assignment_revision=authority.transcription_assignment_version,
            response_assignment_revision=authority.response_assignment_version,
            synthesis_assignment_revision=authority.synthesis_assignment_version,
            transcription_readiness_revision=profile.transcription_readiness_revision,
            response_readiness_revision=profile.response_readiness_revision,
            synthesis_readiness_revision=profile.synthesis_readiness_revision,
            catalog_composition_revision=profile.catalog_composition_revision,
            runtime_revision=profile.runtime_revision,
            revision=1,
            state="awaiting_offer",
            reconnect_episode_count=0,
            safe_terminal_reason=None,
            created_by_user_id=scope.user_id,
            created_at=now,
            updated_at=now,
        )
        offer_expires_at = now + timedelta(seconds=OFFER_TTL_SECONDS)
        try:
            durable = self._session_store.create_with_offer(
                durable,
                DurableVoiceOffer(
                    voice_session_public_id=public_id,
                    voice_session_revision=durable.revision,
                    token_digest=digest,
                    authenticated_user_id=scope.user_id,
                    session_hash=scope.session_hash,
                    expires_at=offer_expires_at,
                    created_at=now,
                ),
            )
        except DurableVoiceSessionConflictError as error:
            raise VoiceSessionError("voice.session_already_active") from error
        except DurableVoiceSessionError as error:
            raise VoiceSessionError("voice.session_persistence_failed") from error
        session = _VoiceSession(
            public_id=public_id,
            scope=scope,
            runtime_session_public_id=runtime_id,
            agent_public_id=agent_id,
            authority=authority,
            profile=profile,
            durable=durable,
            offer_token_digest=digest,
            offer_expires_at=offer_expires_at,
            request_handler=SmallWebRTCRequestHandler(connection_mode=ConnectionMode.SINGLE),
            client_revision=durable.revision,
            status="awaiting_offer",
        )
        loop = asyncio.get_running_loop()
        session.expiry_handle = loop.call_later(
            OFFER_TTL_SECONDS,
            lambda: asyncio.create_task(
                self._expire_unoffered(public_id),
                name=f"pdo-voice-offer-expiry-{public_id}",
            ),
        )
        async with self._lock:
            if runtime_id in self._runtime_index:
                session.expiry_handle.cancel()
                await session.request_handler.close()
                raise VoiceSessionError("voice.session_already_active")
            self._sessions[public_id] = session
            self._runtime_index[runtime_id] = public_id
        return session.public_view(), token

    async def handle_offer(
        self,
        *,
        public_id: str,
        scope: VoiceSessionScope,
        offer_token: str | None,
        request: SmallWebRTCRequest,
    ) -> dict[str, str]:
        with voice_span(
            "voice.session.offer",
            {
                "voice.capability": "voice",
                "voice.transport": "smallwebrtc",
                "voice.phase": "offer",
            },
        ) as span:
            try:
                answer = await self._handle_offer(
                    public_id=public_id,
                    scope=scope,
                    offer_token=offer_token,
                    request=request,
                )
            except asyncio.CancelledError:
                set_voice_span_result(
                    span,
                    result="cancelled",
                    reason_code="voice.action_cancelled",
                )
                raise
            except VoiceSessionError as error:
                set_voice_span_result(span, result="rejected", reason_code=error.code)
                raise
            except BaseException:
                set_voice_span_result(
                    span,
                    result="failed",
                    reason_code="voice.offer_failed",
                )
                raise
            set_voice_span_result(span, result="accepted")
            return answer

    async def _handle_offer(
        self,
        *,
        public_id: str,
        scope: VoiceSessionScope,
        offer_token: str | None,
        request: SmallWebRTCRequest,
    ) -> dict[str, str]:
        session = await self._owned(public_id, scope)
        async with session.lock:
            if session.status in {"stopped", "failed"}:
                raise VoiceSessionError("voice.session_not_active", status_code=404)
            if session.offer_consumed:
                if not request.pc_id or request.pc_id != session.peer_connection_id:
                    raise VoiceSessionError("voice.offer_already_consumed", status_code=401)
            else:
                if datetime.now(UTC) >= session.offer_expires_at:
                    raise VoiceSessionError("voice.offer_expired", status_code=401)
                supplied = sha256((offer_token or "").encode("utf-8")).digest()
                try:
                    self._session_store.consume_offer(
                        session.public_id,
                        voice_session_revision=session.durable.revision,
                        supplied_token_digest=supplied,
                        authenticated_user_id=scope.user_id,
                        session_hash=scope.session_hash,
                        consumed_at=datetime.now(UTC),
                    )
                except DurableVoiceOfferError as error:
                    raise VoiceSessionError("voice.offer_invalid", status_code=401) from error
                session.durable = self._transition(session, "connecting")
                if session.reconnect_deadline_handle is not None:
                    session.reconnect_deadline_handle.cancel()
                    session.reconnect_deadline_handle = None
                    session.reconnect_deadline = None
                session.offer_consumed = True
                session.offer_token_digest = b""
                session.status = "connecting"
                if session.expiry_handle is not None:
                    session.expiry_handle.cancel()
                    session.expiry_handle = None

            async def launch(connection: Any) -> None:
                session.peer_connection_id = str(connection.pc_id)
                session.durable = self._transition(session, "active")
                session.pipeline_task = asyncio.create_task(
                    self._run_pipeline(session, connection),
                    name=f"pdo-voice-pipeline-{session.public_id}",
                )
                session.status = "active"

            try:
                answer = await session.request_handler.handle_web_request(request, launch)
            except asyncio.CancelledError:
                self._mark_terminal(session, "stopped", "voice.action_cancelled")
                await self._close_runtime_locked(session)
                await self._release_session(session)
                raise
            except BaseException:
                self._mark_terminal(session, "failed", "voice.offer_failed")
                await self._close_runtime_locked(session)
                await self._release_session(session)
                raise
            if answer is None:
                self._mark_terminal(session, "failed", "voice.offer_answer_unavailable")
                await self._close_runtime_locked(session)
                await self._release_session(session)
                raise VoiceSessionError("voice.offer_answer_unavailable")
            return answer

    async def handle_patch(
        self,
        *,
        public_id: str,
        scope: VoiceSessionScope,
        request: SmallWebRTCPatchRequest,
    ) -> None:
        with voice_span(
            "voice.session.offer",
            {
                "voice.capability": "voice",
                "voice.transport": "smallwebrtc",
                "voice.phase": "ice",
            },
        ) as span:
            try:
                session = await self._owned(public_id, scope)
                if session.status not in {"connecting", "active"}:
                    raise VoiceSessionError("voice.session_not_active", status_code=404)
                if request.pc_id != session.peer_connection_id:
                    raise VoiceSessionError("voice.peer_not_found", status_code=404)
                await session.request_handler.handle_patch_request(request)
            except VoiceSessionError as error:
                set_voice_span_result(span, result="rejected", reason_code=error.code)
                raise
            set_voice_span_result(span, result="accepted")

    async def stop(self, *, public_id: str, scope: VoiceSessionScope) -> dict[str, object]:
        try:
            session = await self._owned(public_id, scope, allow_stopped=True)
        except VoiceSessionError as error:
            if error.code != "voice.session_not_found":
                raise
            durable = self._session_store.get(
                scope.organization_id,
                scope.project_id,
                scope.chat_session_id,
                public_id,
            )
            if (
                durable is None
                or durable.created_by_user_id != scope.user_id
                or durable.room_session_hash != scope.session_hash
                or durable.state not in {"stopped", "failed"}
            ):
                raise
            return self._terminal_public_view(durable)
        await self._stop_session(session, reason="voice.session_stopped")
        return self._terminal_public_view(session.durable)

    async def reconnect(
        self,
        *,
        public_id: str,
        scope: VoiceSessionScope,
        expected_session_revision: int,
        last_acknowledged_room_cursor: str,
    ) -> tuple[dict[str, object], str]:
        with voice_span(
            "voice.session.offer",
            {
                "voice.capability": "voice",
                "voice.transport": "smallwebrtc",
                "voice.phase": "reconnect",
                "voice.session_revision_present": expected_session_revision > 0,
            },
        ) as span:
            try:
                result = await self._reconnect(
                    public_id=public_id,
                    scope=scope,
                    expected_session_revision=expected_session_revision,
                    last_acknowledged_room_cursor=last_acknowledged_room_cursor,
                )
            except asyncio.CancelledError:
                set_voice_span_result(
                    span,
                    result="cancelled",
                    reason_code="voice.action_cancelled",
                )
                raise
            except VoiceSessionError as error:
                set_voice_span_result(span, result="rejected", reason_code=error.code)
                raise
            set_voice_span_result(span, result="accepted")
            span.set_attribute("voice.reconnect_episode_count", 1)
            return result

    async def _reconnect(
        self,
        *,
        public_id: str,
        scope: VoiceSessionScope,
        expected_session_revision: int,
        last_acknowledged_room_cursor: str,
    ) -> tuple[dict[str, object], str]:
        cursor = last_acknowledged_room_cursor.strip()
        if not 1 <= len(cursor) <= 160:
            raise VoiceSessionError("voice.room_cursor_invalid", status_code=422)
        session = await self._owned(public_id, scope)
        async with session.lock:
            if session.client_revision != expected_session_revision:
                raise VoiceSessionError("voice.session_revision_conflict")
            if session.status == "active":
                if session.durable.reconnect_episode_count >= 1:
                    raise VoiceSessionError("voice.reconnect_limit_reached")
                self._open_reconnect_window_locked(session)
            elif session.status != "reconnecting":
                code = (
                    "voice.reconnect_limit_reached"
                    if session.durable.reconnect_episode_count >= 1
                    else "voice.reconnect_not_available"
                )
                raise VoiceSessionError(code)
            elif session.durable.reconnect_episode_count >= 1:
                raise VoiceSessionError("voice.reconnect_limit_reached")
            deadline = session.reconnect_deadline
            if deadline is None or datetime.now(UTC) >= deadline:
                await self._terminate_reconnect_locked(session, "voice.reconnect_expired")
                raise VoiceSessionError("voice.reconnect_expired", status_code=410)

            try:
                authority = await self._prepare_authority(
                    scope,
                    session.runtime_session_public_id,
                    session.agent_public_id,
                    session.public_id,
                    session.profile.public_id,
                    session.profile.revision,
                )
            except asyncio.CancelledError:
                await self._terminate_reconnect_locked(session, "voice.action_cancelled")
                raise
            except VoiceSessionError as error:
                reason = (
                    "voice.session_binding_stale"
                    if error.code in _STALE_AUTHORITY_CODES
                    else "voice.reconnect_setup_failed"
                )
                await self._terminate_reconnect_locked(session, reason)
                raise VoiceSessionError(reason) from error
            except BaseException as error:
                await self._terminate_reconnect_locked(session, "voice.reconnect_setup_failed")
                raise VoiceSessionError("voice.reconnect_setup_failed") from error
            profile = authority.voice_profile
            if not self._authority_matches(session, authority, profile):
                await self._terminate_reconnect_locked(session, "voice.session_binding_stale")
                raise VoiceSessionError("voice.session_binding_stale")
            if datetime.now(UTC) >= deadline:
                await self._terminate_reconnect_locked(session, "voice.reconnect_expired")
                raise VoiceSessionError("voice.reconnect_expired", status_code=410)

            try:
                session.durable = self._transition(
                    session,
                    "reconnecting",
                    reconnect_episode_count=session.durable.reconnect_episode_count + 1,
                    last_acknowledged_room_cursor=cursor,
                    reconnect_deadline_at=deadline,
                )
                token = secrets.token_urlsafe(32)
                digest = sha256(token.encode("utf-8")).digest()
                now = datetime.now(UTC)
                self._session_store.replace_offer(
                    session.public_id,
                    DurableVoiceOffer(
                        voice_session_public_id=session.public_id,
                        voice_session_revision=session.durable.revision,
                        token_digest=digest,
                        authenticated_user_id=scope.user_id,
                        session_hash=scope.session_hash,
                        expires_at=deadline,
                        created_at=now,
                    ),
                    replaced_at=now,
                )
                await self._cancel_pipeline_task(session)
                await session.request_handler.close()
            except asyncio.CancelledError:
                await self._terminate_reconnect_locked(session, "voice.action_cancelled")
                raise
            except BaseException as error:
                await self._terminate_reconnect_locked(session, "voice.reconnect_setup_failed")
                raise VoiceSessionError("voice.reconnect_setup_failed") from error
            session.request_handler = SmallWebRTCRequestHandler(
                connection_mode=ConnectionMode.SINGLE
            )
            session.authority = authority
            session.profile = profile
            session.offer_token_digest = digest
            session.offer_expires_at = deadline
            session.offer_consumed = False
            session.peer_connection_id = None
            session.pipeline_task = None
            session.status = "reconnecting"
            session.client_revision = session.durable.revision
            return session.public_view(), token

    async def shutdown(self) -> None:
        async with self._lock:
            sessions = tuple(self._sessions.values())
        await asyncio.gather(
            *(self._stop_session(session, reason="voice.runtime_shutdown") for session in sessions),
            return_exceptions=True,
        )

    async def _run_pipeline(self, session: _VoiceSession, connection: Any) -> None:
        authority = session.authority
        stt_context = ResolverContext(
            organization_id=session.scope.organization_id,
            user_id=session.scope.user_id,
            project_id=session.scope.project_id,
            agent_public_id=session.agent_public_id,
            session_public_id=session.runtime_session_public_id,
            purpose="speech.construct",
            harness_id="pipecat-stt",
            expected_service_role_assignment_version=(authority.transcription_assignment_version),
        )
        tts_context = ResolverContext(
            organization_id=session.scope.organization_id,
            user_id=session.scope.user_id,
            project_id=session.scope.project_id,
            agent_public_id=session.agent_public_id,
            session_public_id=session.runtime_session_public_id,
            purpose="speech.construct",
            harness_id="pipecat-tts",
            expected_service_role_assignment_version=authority.synthesis_assignment_version,
        )
        bridge = PdoAgentBridge(
            facade=authority.facade,
            execution_context=authority.execution_context,
            voice_session_public_id=session.public_id,
            agent_public_id=session.agent_public_id,
            session_public_id=session.runtime_session_public_id,
            persist_user_turn=authority.persist_user_turn,
            persist_assistant_turn=authority.persist_assistant_turn,
            emit_room_event=authority.emit_room_event,
        )

        async def with_stt(stt_service: object, _stt_binding: object) -> None:
            async def with_tts(tts_service: object, _tts_binding: object) -> None:
                await run_voice_pipeline(
                    connection=connection,
                    stt_service=stt_service,
                    tts_service=tts_service,
                    bridge=bridge,
                    behavior=session.profile.behavior,
                    on_disconnected=lambda: self._begin_reconnect(session),
                    on_finished=lambda: self._pipeline_finished(session),
                )

            await authority.tts_factory.with_service(tts_context, with_tts)

        add_voice_resource_delta(
            "pdo.voice.local_workers.active",
            1,
            attrs={"voice.capability": "voice", "voice.transport": "smallwebrtc"},
        )
        try:
            await authority.stt_factory.with_service(stt_context, with_stt)
        except asyncio.CancelledError:
            raise
        except BaseException:
            self._mark_terminal(session, "failed", "voice.pipeline_failed")
            await bridge.close()
        finally:
            await self._pipeline_finished(session)
            add_voice_resource_delta(
                "pdo.voice.local_workers.active",
                -1,
                attrs={"voice.capability": "voice", "voice.transport": "smallwebrtc"},
            )

    async def _pipeline_finished(self, session: _VoiceSession) -> None:
        if session.pipeline_task is asyncio.current_task():
            session.pipeline_task = None
        if session.status == "reconnecting":
            return
        if session.status not in {"failed", "stopped"}:
            self._mark_terminal(session, "stopped", "voice.pipeline_finished")
        await self._close_runtime_locked(session)
        await self._release_session(session)

    async def _expire_unoffered(self, public_id: str) -> None:
        async with self._lock:
            session = self._sessions.get(public_id)
        if session is None or session.offer_consumed:
            return
        await self._stop_session(session, reason="voice.offer_expired")

    async def _begin_reconnect(self, session: _VoiceSession) -> None:
        terminal = False
        async with session.lock:
            if session.status != "active":
                return
            if session.durable.reconnect_episode_count >= 1:
                self._mark_terminal(session, "failed", "voice.reconnect_limit_reached")
                await self._cancel_pipeline_task(session)
                await session.request_handler.close()
                terminal = True
            else:
                self._open_reconnect_window_locked(session)
        if terminal:
            await self._release_session(session)

    def _open_reconnect_window_locked(self, session: _VoiceSession) -> None:
        session.status = "reconnecting"
        deadline = datetime.now(UTC) + timedelta(seconds=RECONNECT_WINDOW_SECONDS)
        session.reconnect_deadline = deadline
        if session.reconnect_deadline_handle is not None:
            session.reconnect_deadline_handle.cancel()
        loop = asyncio.get_running_loop()
        session.reconnect_deadline_handle = loop.call_later(
            RECONNECT_WINDOW_SECONDS,
            lambda: asyncio.create_task(
                self._expire_reconnect(session.public_id),
                name=f"pdo-voice-reconnect-expiry-{session.public_id}",
            ),
        )

    async def _expire_reconnect(self, public_id: str) -> None:
        async with self._lock:
            session = self._sessions.get(public_id)
        if session is None:
            return
        async with session.lock:
            if session.status not in {"reconnecting", "connecting"}:
                return
            self._mark_terminal(session, "failed", "voice.reconnect_expired")
            await self._cancel_pipeline_task(session)
            await session.request_handler.close()
        await self._release_session(session)

    async def _owned(
        self,
        public_id: str,
        scope: VoiceSessionScope,
        *,
        allow_stopped: bool = False,
    ) -> _VoiceSession:
        async with self._lock:
            session = self._sessions.get(public_id)
        if (
            session is None
            or session.scope.user_id != scope.user_id
            or session.scope.organization_id != scope.organization_id
            or session.scope.project_id != scope.project_id
            or session.scope.chat_session_id != scope.chat_session_id
            or (not allow_stopped and session.status in {"stopped", "failed"})
        ):
            raise VoiceSessionError("voice.session_not_found", status_code=404)
        return session

    async def _stop_session(self, session: _VoiceSession, *, reason: str) -> None:
        async with session.lock:
            if session.status not in {"stopped", "failed"}:
                self._mark_terminal(session, "stopped", reason)
            await self._close_runtime_locked(session)
        await self._release_session(session)

    async def _close_runtime_locked(self, session: _VoiceSession) -> None:
        if session.expiry_handle is not None:
            session.expiry_handle.cancel()
            session.expiry_handle = None
        if session.reconnect_deadline_handle is not None:
            session.reconnect_deadline_handle.cancel()
            session.reconnect_deadline_handle = None
            session.reconnect_deadline = None
        await self._cancel_pipeline_task(session)
        await session.request_handler.close()

    @staticmethod
    async def _cancel_pipeline_task(session: _VoiceSession) -> None:
        task = session.pipeline_task
        if task is None or task.done() or task is asyncio.current_task():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        finally:
            session.pipeline_task = None

    async def _release_session(self, session: _VoiceSession) -> None:
        async with self._lock:
            if self._runtime_index.get(session.runtime_session_public_id) == session.public_id:
                self._runtime_index.pop(session.runtime_session_public_id, None)
            if self._sessions.get(session.public_id) is session:
                self._sessions.pop(session.public_id, None)

    async def _terminate_reconnect_locked(
        self,
        session: _VoiceSession,
        reason: str,
    ) -> None:
        self._mark_terminal(session, "failed", reason)
        await self._close_runtime_locked(session)
        await self._release_session(session)

    def _transition(
        self,
        session: _VoiceSession,
        state: VoiceSessionState,
        *,
        safe_terminal_reason: str | None = None,
        reconnect_episode_count: int | None = None,
        last_acknowledged_room_cursor: str | None = None,
        reconnect_deadline_at: datetime | None = None,
    ) -> DurableVoiceSession:
        try:
            return self._session_store.transition(
                session.public_id,
                expected_revision=session.durable.revision,
                state=state,
                safe_terminal_reason=safe_terminal_reason,
                reconnect_episode_count=reconnect_episode_count,
                last_acknowledged_room_cursor=last_acknowledged_room_cursor,
                reconnect_deadline_at=reconnect_deadline_at,
            )
        except DurableVoiceSessionVersionError as error:
            raise VoiceSessionError("voice.session_revision_conflict") from error
        except DurableVoiceSessionError as error:
            raise VoiceSessionError("voice.session_persistence_failed") from error

    def _mark_terminal(
        self,
        session: _VoiceSession,
        state: Literal["stopped", "failed"],
        reason: str,
    ) -> None:
        if session.reconnect_deadline_handle is not None:
            session.reconnect_deadline_handle.cancel()
            session.reconnect_deadline_handle = None
            session.reconnect_deadline = None
        if session.durable.state not in {"stopped", "failed"}:
            session.durable = self._transition(
                session,
                state,
                safe_terminal_reason=reason,
            )
        session.status = state
        if session.telemetry_active:
            attrs = {
                "voice.transport": "smallwebrtc",
                "voice.result": state,
                "voice.reason_code": reason,
            }
            with voice_span(
                "voice.session.stop",
                {
                    "voice.capability": "voice",
                    "voice.transport": "smallwebrtc",
                    "voice.phase": "terminal",
                },
            ) as span:
                set_voice_span_result(span, result=state, reason_code=reason)
            add_voice_counter("pdo.voice.sessions", attrs=attrs)
            add_voice_resource_delta(
                "pdo.voice.sessions.active",
                -1,
                attrs={"voice.transport": "smallwebrtc"},
            )
            record_voice_histogram(
                "pdo.voice.session.duration_ms",
                max(0.0, (datetime.now(UTC) - session.durable.created_at).total_seconds() * 1000),
                attrs=attrs,
            )
            session.telemetry_active = False

    @staticmethod
    def _terminal_public_view(session: DurableVoiceSession) -> dict[str, object]:
        """Return terminal facts without retaining live media or provider authority."""

        return {
            "schema_version": "pdo.voice-session-stop.v1",
            "voice_session_public_id": session.public_id,
            "runtime_session_public_id": session.runtime_session_public_id,
            "agent_public_id": session.agent_public_id,
            "status": session.state,
            "voice_profile": {
                "public_id": session.profile_public_id,
                "revision": session.profile_revision,
            },
            "service_role_assignment_versions": {
                "voice.transcription": session.transcription_assignment_revision,
                "voice.response": session.response_assignment_revision,
                "voice.synthesis": session.synthesis_assignment_revision,
            },
            "session_revision": session.revision,
            "reconnect_episode_count": session.reconnect_episode_count,
            "safe_terminal_reason": session.safe_terminal_reason,
        }

    @staticmethod
    def _authority_matches(
        session: _VoiceSession,
        authority: PreparedVoiceAuthority,
        profile: PreparedVoiceProfileAuthority,
    ) -> bool:
        return (
            profile == session.profile
            and authority.transcription_assignment_version
            == session.authority.transcription_assignment_version
            and authority.response_assignment_version
            == session.authority.response_assignment_version
            and authority.synthesis_assignment_version
            == session.authority.synthesis_assignment_version
        )
