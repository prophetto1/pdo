from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.organization_voice import VoiceProfileBehaviorV1
from app.voice_runtime.session_manager import (
    PreparedVoiceAuthority,
    PreparedVoiceProfileAuthority,
    VoiceSessionError,
    VoiceSessionManager,
    VoiceSessionScope,
)
from app.stores.voice_sessions_db import (
    DurableVoiceOffer,
    DurableVoiceOfferError,
    DurableVoiceSession,
    DurableVoiceSessionConflictError,
    DurableVoiceSessionVersionError,
    InMemoryVoiceSessionStore,
)


def _scope(*, user_id: str = "user-1") -> VoiceSessionScope:
    return VoiceSessionScope(
        user_id=user_id,
        organization_id="organization-1",
        organization_public_id="org_public",
        project_id="project-1",
        project_public_id="project_public",
        chat_session_id="chat-session-1",
        session_hash="session_hash",
    )


async def _ignore_text(_text: str) -> None:
    return None


async def _ignore_event(_event: object) -> None:
    return None


def _authority() -> PreparedVoiceAuthority:
    return PreparedVoiceAuthority(
        facade=object(),  # type: ignore[arg-type]
        execution_context=object(),  # type: ignore[arg-type]
        stt_factory=object(),  # type: ignore[arg-type]
        tts_factory=object(),  # type: ignore[arg-type]
        transcription_assignment_version=3,
        response_assignment_version=5,
        synthesis_assignment_version=7,
        persist_user_turn=_ignore_text,
        persist_assistant_turn=_ignore_text,
        emit_room_event=_ignore_event,  # type: ignore[arg-type]
        voice_profile=PreparedVoiceProfileAuthority(
            public_id="vp_test",
            revision=11,
            behavior=VoiceProfileBehaviorV1(),
            transcription_assignment_revision=3,
            response_assignment_revision=5,
            synthesis_assignment_revision=7,
            transcription_readiness_revision="readiness:stt:v1",
            response_readiness_revision="readiness:llm:v1",
            synthesis_readiness_revision="readiness:tts:v1",
            catalog_composition_revision="catalog:v1",
            runtime_revision="runtime:v1",
        ),
    )


class _Connection:
    pc_id = "pc_voice_test"


class _RequestHandler:
    instances: list["_RequestHandler"] = []

    def __init__(self, *, connection_mode: object) -> None:
        self.connection_mode = connection_mode
        self.closed = False
        self.started = False
        self.__class__.instances.append(self)

    async def handle_web_request(self, request: object, callback: Any):
        pc_id = getattr(request, "pc_id", None)
        if not pc_id:
            self.started = True
            await callback(_Connection())
        return {"sdp": "answer-sdp", "type": "answer", "pc_id": _Connection.pc_id}

    async def handle_patch_request(self, _request: object) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


def test_voice_session_lifecycle_is_scoped_one_time_and_event_driven(monkeypatch) -> None:
    from app.voice_runtime import session_manager as module
    from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequest

    _RequestHandler.instances.clear()
    monkeypatch.setattr(module, "SmallWebRTCRequestHandler", _RequestHandler)

    prepared: list[tuple[str, str, str, str | None, int | None]] = []

    async def prepare(
        _scope_value: VoiceSessionScope,
        runtime_id: str,
        agent_id: str,
        voice_session_id: str,
        voice_profile_public_id: str | None,
        expected_voice_profile_revision: int | None,
    ) -> PreparedVoiceAuthority:
        prepared.append(
            (
                runtime_id,
                agent_id,
                voice_session_id,
                voice_profile_public_id,
                expected_voice_profile_revision,
            )
        )
        return _authority()

    async def hold_pipeline(
        _self: VoiceSessionManager,
        _session: object,
        _connection: object,
    ) -> None:
        await asyncio.Future()

    monkeypatch.setattr(VoiceSessionManager, "_run_pipeline", hold_pipeline)

    async def scenario() -> None:
        store = InMemoryVoiceSessionStore()
        manager = VoiceSessionManager(prepare, store)
        view, token = await manager.create(
            scope=_scope(),
            runtime_session_public_id="runtime-1",
            agent_public_id="agent-1",
        )

        assert view["status"] == "awaiting_offer"
        assert view["voice_profile"] == {
            "public_id": "vp_test",
            "revision": 11,
            "behavior": VoiceProfileBehaviorV1().model_dump(mode="json"),
        }
        assert view["session_revision"] == 1
        assert view["service_role_assignment_versions"] == {
            "voice.transcription": 3,
            "voice.response": 5,
            "voice.synthesis": 7,
        }
        assert token not in repr(manager._sessions)  # noqa: SLF001 - security contract
        assert prepared[0][:2] == ("runtime-1", "agent-1")
        assert prepared[0][3:] == (None, None)

        with pytest.raises(VoiceSessionError, match="voice.session_already_active"):
            await manager.create(
                scope=_scope(),
                runtime_session_public_id="runtime-1",
                agent_public_id="agent-1",
            )

        offer = SmallWebRTCRequest(sdp="offer-sdp", type="offer")
        with pytest.raises(VoiceSessionError, match="voice.offer_invalid") as invalid:
            await manager.handle_offer(
                public_id=str(view["voice_session_public_id"]),
                scope=_scope(),
                offer_token="wrong-token",
                request=offer,
            )
        assert invalid.value.status_code == 401

        answer = await manager.handle_offer(
            public_id=str(view["voice_session_public_id"]),
            scope=_scope(),
            offer_token=token,
            request=offer,
        )
        assert answer == {
            "sdp": "answer-sdp",
            "type": "answer",
            "pc_id": "pc_voice_test",
        }
        public_id = str(view["voice_session_public_id"])
        session = manager._sessions[public_id]  # noqa: SLF001 - cleanup contract
        pipeline = session.pipeline_task
        assert pipeline is not None

        with pytest.raises(VoiceSessionError, match="voice.offer_already_consumed"):
            await manager.handle_offer(
                public_id=public_id,
                scope=_scope(),
                offer_token=token,
                request=offer,
            )

        renegotiated = await manager.handle_offer(
            public_id=str(view["voice_session_public_id"]),
            scope=_scope(),
            offer_token=None,
            request=SmallWebRTCRequest(
                sdp="renewed-offer",
                type="offer",
                pc_id="pc_voice_test",
            ),
        )
        assert renegotiated["pc_id"] == "pc_voice_test"

        with pytest.raises(VoiceSessionError, match="voice.session_not_found"):
            await manager.stop(
                public_id=public_id,
                scope=_scope(user_id="different-user"),
            )

        stopped = await manager.stop(
            public_id=public_id,
            scope=_scope(),
        )
        assert stopped["status"] == "stopped"
        assert _RequestHandler.instances[0].closed is True
        assert pipeline.done() is True
        assert session.expiry_handle is None
        assert "runtime-1" not in manager._runtime_index  # noqa: SLF001
        durable = store.get("organization-1", "project-1", "chat-session-1", public_id)
        assert durable is not None
        assert durable.state == "stopped"
        assert durable.safe_terminal_reason == "voice.session_stopped"
        assert store.has_active_profile("organization-1", "vp_test") is False
        assert public_id not in manager._sessions  # noqa: SLF001 - no retained media owner

        stopped_again = await manager.stop(public_id=public_id, scope=_scope())
        assert stopped_again["voice_session_public_id"] == public_id
        assert stopped_again["status"] == "stopped"

        replacement, _replacement_token = await manager.create(
            scope=_scope(),
            runtime_session_public_id="runtime-1",
            agent_public_id="agent-1",
        )
        assert replacement["voice_session_public_id"] != view["voice_session_public_id"]
        replacement_public_id = str(replacement["voice_session_public_id"])
        replacement_session = manager._sessions[replacement_public_id]  # noqa: SLF001
        assert replacement_session.expiry_handle is not None
        await manager.shutdown()
        assert replacement_session.status == "stopped"
        assert replacement_session.expiry_handle is None
        assert replacement_session.request_handler.closed is True
        assert "runtime-1" not in manager._runtime_index  # noqa: SLF001
        durable = store.get(
            "organization-1",
            "project-1",
            "chat-session-1",
            replacement_public_id,
        )
        assert durable is not None
        assert durable.state == "stopped"
        assert durable.safe_terminal_reason == "voice.runtime_shutdown"
        assert store.has_active_profile("organization-1", "vp_test") is False
        assert replacement_public_id not in manager._sessions  # noqa: SLF001
        assert not {
            task.get_name()
            for task in asyncio.all_tasks()
            if task is not asyncio.current_task()
            and not task.done()
            and task.get_name().startswith("pdo-voice-")
        }

    asyncio.run(scenario())


def test_voice_offer_failure_closes_and_releases_the_terminal_session(monkeypatch) -> None:
    from app.voice_runtime import session_manager as module
    from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequest

    class FailingRequestHandler(_RequestHandler):
        async def handle_web_request(self, _request: object, _callback: Any):
            raise RuntimeError("bounded test transport failure")

    FailingRequestHandler.instances.clear()
    monkeypatch.setattr(module, "SmallWebRTCRequestHandler", FailingRequestHandler)

    async def prepare(
        _scope_value: VoiceSessionScope,
        _runtime_id: str,
        _agent_id: str,
        _voice_session_id: str,
        _voice_profile_public_id: str | None,
        _expected_voice_profile_revision: int | None,
    ) -> PreparedVoiceAuthority:
        return _authority()

    async def scenario() -> None:
        store = InMemoryVoiceSessionStore()
        manager = VoiceSessionManager(prepare, store)
        view, token = await manager.create(
            scope=_scope(),
            runtime_session_public_id="runtime-failed-offer",
            agent_public_id="agent-1",
        )
        public_id = str(view["voice_session_public_id"])

        with pytest.raises(RuntimeError, match="bounded test transport failure"):
            await manager.handle_offer(
                public_id=public_id,
                scope=_scope(),
                offer_token=token,
                request=SmallWebRTCRequest(sdp="offer-sdp", type="offer"),
            )

        assert FailingRequestHandler.instances[0].closed is True
        assert public_id not in manager._sessions  # noqa: SLF001 - no retained media owner
        assert "runtime-failed-offer" not in manager._runtime_index  # noqa: SLF001
        durable = store.get("organization-1", "project-1", "chat-session-1", public_id)
        assert durable is not None
        assert durable.state == "failed"
        assert durable.safe_terminal_reason == "voice.offer_failed"

        replacement, _ = await manager.create(
            scope=_scope(),
            runtime_session_public_id="runtime-failed-offer",
            agent_public_id="agent-1",
        )
        await manager.stop(
            public_id=str(replacement["voice_session_public_id"]),
            scope=_scope(),
        )

    asyncio.run(scenario())


def test_webrtc_payloads_are_closed_and_convert_ice_candidates() -> None:
    from app.routes.voice_sessions import (
        VoiceSessionCreate,
        VoiceSessionReconnect,
        _parse_offer,
        _parse_patch,
    )
    from pipecat.transports.smallwebrtc.request_handler import IceCandidate

    offer = _parse_offer(
        {
            "sdp": "offer-sdp",
            "type": "offer",
            "pc_id": None,
            "restart_pc": False,
        }
    )
    assert offer.sdp == "offer-sdp"
    assert offer.type == "offer"

    patch = _parse_patch(
        {
            "pc_id": "pc_voice_test",
            "candidates": [
                {
                    "candidate": "candidate:1 1 UDP 1 127.0.0.1 9999 typ host",
                    "sdp_mid": "0",
                    "sdp_mline_index": 0,
                }
            ],
        }
    )
    assert patch.pc_id == "pc_voice_test"
    assert patch.candidates == [
        IceCandidate(
            candidate="candidate:1 1 UDP 1 127.0.0.1 9999 typ host",
            sdp_mid="0",
            sdp_mline_index=0,
        )
    ]

    with pytest.raises(ValidationError):
        _parse_offer({"sdp": "offer-sdp", "type": "answer"})
    with pytest.raises(ValidationError):
        _parse_offer(
            {
                "sdp": "offer-sdp",
                "type": "offer",
                "request_data": {"provider": "soniox"},
            }
        )
    with pytest.raises(ValidationError):
        _parse_offer({"sdp": "x" * 262_145, "type": "offer"})
    with pytest.raises(ValidationError):
        _parse_patch(
            {
                "pc_id": "pc_voice_test",
                "candidates": [],
                "unbounded_provider_options": {"endpoint": "https://invalid.example"},
            }
        )

    created = VoiceSessionCreate(
        runtime_session_public_id="runtime-1",
        agent_public_id="agent-1",
        voice_profile_public_id="vp_test",
        expected_voice_profile_revision=11,
    )
    assert created.expected_voice_profile_revision == 11
    with pytest.raises(ValidationError):
        VoiceSessionCreate.model_validate(
            {
                "runtime_session_public_id": "runtime-1",
                "agent_public_id": "agent-1",
                "expected_voice_profile_revision": 11,
                "provider_id": "soniox",
            }
        )

    reconnect = VoiceSessionReconnect(
        expected_session_revision=3,
        last_acknowledged_room_cursor="room-event:17",
    )
    assert reconnect.last_acknowledged_room_cursor == "room-event:17"
    with pytest.raises(ValidationError):
        VoiceSessionReconnect.model_validate(
            {
                "expected_session_revision": 3,
                "last_acknowledged_room_cursor": "room-event:17",
                "provider_id": "soniox",
            }
        )


def test_authenticated_reconnect_route_returns_one_scoped_replacement_offer(
    monkeypatch,
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routes.voice_sessions import router
    from app.session_scope import SessionScope, resolve_session_scope

    captured: dict[str, object] = {}

    async def unused_prepare(
        _scope_value: VoiceSessionScope,
        _runtime_id: str,
        _agent_id: str,
        _voice_session_id: str,
        _voice_profile_public_id: str | None,
        _expected_voice_profile_revision: int | None,
    ) -> PreparedVoiceAuthority:
        raise AssertionError("route test must not prepare live authority")

    manager = VoiceSessionManager(unused_prepare, InMemoryVoiceSessionStore())

    async def reconnect(**kwargs):
        captured.update(kwargs)
        return (
            {
                "schema_version": "pdo.voice-session.v1",
                "voice_session_public_id": "vs_route_test",
                "runtime_session_public_id": "runtime-1",
                "agent_public_id": "agent-1",
                "status": "reconnecting",
                "session_revision": 4,
                "reconnect_episode_count": 1,
                "voice_profile": {
                    "public_id": "vp_test",
                    "revision": 11,
                    "behavior": VoiceProfileBehaviorV1().model_dump(mode="json"),
                },
                "service_role_assignment_versions": {
                    "voice.transcription": 3,
                    "voice.response": 5,
                    "voice.synthesis": 7,
                },
                "offer_expires_at": "2026-08-15T20:00:30+00:00",
            },
            "replacement-token",
        )

    monkeypatch.setattr(manager, "reconnect", reconnect)
    app = FastAPI()
    app.include_router(router)
    app.state.voice_session_manager = manager
    app.dependency_overrides[resolve_session_scope] = lambda: SessionScope(
        user_id="user-1",
        organization_id="organization-1",
        organization_public_id="org_public",
        membership_role="owner",
        project_id="project-1",
        project_public_id="project_public",
        project_membership_role="owner",
        chat_session_id="chat-session-1",
        session_hash="session_hash",
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/organizations/org_public/projects/project_public/sessions/session_hash/"
            "voice-sessions/vs_route_test/reconnect",
            json={
                "expected_session_revision": 3,
                "last_acknowledged_room_cursor": "room-event:17",
            },
        )

    assert response.status_code == 200
    assert response.json()["offer_endpoint"] == (
        "/api/organizations/org_public/projects/project_public/sessions/session_hash/"
        "voice-sessions/vs_route_test/offer"
    )
    assert response.json()["offer_token"] == "replacement-token"
    assert captured["public_id"] == "vs_route_test"
    assert captured["expected_session_revision"] == 3
    assert captured["last_acknowledged_room_cursor"] == "room-event:17"
    assert isinstance(captured["scope"], VoiceSessionScope)


def _durable_session(*, public_id: str = "vs_durable") -> DurableVoiceSession:
    now = datetime.now(UTC)
    return DurableVoiceSession(
        public_id=public_id,
        organization_id="organization-1",
        project_id="project-1",
        agent_public_id="agent-1",
        parent_chat_session_id="chat-session-1",
        room_session_hash="session_hash",
        runtime_session_public_id="runtime-1",
        profile_public_id="vp_primary",
        profile_revision=11,
        transcription_assignment_revision=3,
        response_assignment_revision=5,
        synthesis_assignment_revision=7,
        transcription_readiness_revision="readiness:stt:v1",
        response_readiness_revision="readiness:llm:v1",
        synthesis_readiness_revision="readiness:tts:v1",
        catalog_composition_revision="catalog:v1",
        runtime_revision="runtime:v1",
        revision=1,
        state="awaiting_offer",
        reconnect_episode_count=0,
        safe_terminal_reason=None,
        created_by_user_id="user-1",
        created_at=now,
        updated_at=now,
    )


def _durable_offer(
    *,
    token: str = "one-time-token",
    revision: int = 1,
    expires_delta: timedelta = timedelta(seconds=60),
) -> DurableVoiceOffer:
    now = datetime.now(UTC)
    return DurableVoiceOffer(
        voice_session_public_id="vs_durable",
        voice_session_revision=revision,
        token_digest=sha256(token.encode()).digest(),
        authenticated_user_id="user-1",
        session_hash="session_hash",
        expires_at=now + expires_delta,
        created_at=now,
    )


def test_durable_session_offer_is_digest_only_scoped_and_single_use() -> None:
    store = InMemoryVoiceSessionStore()
    session = _durable_session()
    offer = _durable_offer()
    store.create_with_offer(session, offer)

    assert "one-time-token" not in repr(store.offers_for(session.public_id))
    assert store.has_active_profile("organization-1", "vp_primary") is True

    with pytest.raises(DurableVoiceOfferError):
        store.consume_offer(
            session.public_id,
            voice_session_revision=1,
            supplied_token_digest=sha256(b"wrong-token").digest(),
            authenticated_user_id="user-1",
            session_hash="session_hash",
            consumed_at=datetime.now(UTC),
        )
    with pytest.raises(DurableVoiceOfferError):
        store.consume_offer(
            session.public_id,
            voice_session_revision=1,
            supplied_token_digest=offer.token_digest,
            authenticated_user_id="other-user",
            session_hash="session_hash",
            consumed_at=datetime.now(UTC),
        )

    consumed = store.consume_offer(
        session.public_id,
        voice_session_revision=1,
        supplied_token_digest=offer.token_digest,
        authenticated_user_id="user-1",
        session_hash="session_hash",
        consumed_at=datetime.now(UTC),
    )
    assert consumed.consumed_at is not None
    with pytest.raises(DurableVoiceOfferError):
        store.consume_offer(
            session.public_id,
            voice_session_revision=1,
            supplied_token_digest=offer.token_digest,
            authenticated_user_id="user-1",
            session_hash="session_hash",
            consumed_at=datetime.now(UTC),
        )


def test_durable_session_enforces_one_active_runtime_and_optimistic_state() -> None:
    store = InMemoryVoiceSessionStore()
    store.create_with_offer(_durable_session(), _durable_offer())
    with pytest.raises(DurableVoiceSessionConflictError):
        store.create_with_offer(
            _durable_session(public_id="vs_second"),
            DurableVoiceOffer(
                voice_session_public_id="vs_second",
                voice_session_revision=1,
                token_digest=sha256(b"second-token").digest(),
                authenticated_user_id="user-1",
                session_hash="session_hash",
                expires_at=datetime.now(UTC) + timedelta(seconds=60),
                created_at=datetime.now(UTC),
            ),
        )

    connecting = store.transition(
        "vs_durable",
        expected_revision=1,
        state="connecting",
    )
    assert connecting.revision == 2
    with pytest.raises(DurableVoiceSessionVersionError):
        store.transition("vs_durable", expected_revision=1, state="active")
    active = store.transition("vs_durable", expected_revision=2, state="active")
    assert active.revision == 3
    stopped = store.transition(
        "vs_durable",
        expected_revision=3,
        state="stopped",
        safe_terminal_reason="voice.session_stopped",
    )
    assert stopped.stopped_at is not None
    assert store.has_active_profile("organization-1", "vp_primary") is False


def test_startup_recovery_terminalizes_orphans_and_invalidates_live_offers() -> None:
    store = InMemoryVoiceSessionStore()
    store.create_with_offer(_durable_session(), _durable_offer())

    assert store.terminalize_orphaned_sessions() == 1

    recovered = store.get(
        "organization-1",
        "project-1",
        "chat-session-1",
        "vs_durable",
    )
    assert recovered is not None
    assert recovered.state == "failed"
    assert recovered.revision == 2
    assert recovered.safe_terminal_reason == "voice.runtime_restarted"
    assert recovered.failed_at is not None
    assert store.offers_for("vs_durable")[0].replaced_at is not None
    assert store.has_active_profile("organization-1", "vp_primary") is False
    assert store.terminalize_orphaned_sessions() == 0

    replacement = _durable_session(public_id="vs_replacement")
    store.create_with_offer(
        replacement,
        DurableVoiceOffer(
            voice_session_public_id=replacement.public_id,
            voice_session_revision=replacement.revision,
            token_digest=sha256(b"replacement-token").digest(),
            authenticated_user_id="user-1",
            session_hash="session_hash",
            expires_at=datetime.now(UTC) + timedelta(seconds=60),
            created_at=datetime.now(UTC),
        ),
    )


def test_replacement_offer_invalidates_prior_live_offer_without_plaintext() -> None:
    store = InMemoryVoiceSessionStore()
    store.create_with_offer(_durable_session(), _durable_offer())
    connecting = store.transition("vs_durable", expected_revision=1, state="connecting")
    active = store.transition("vs_durable", expected_revision=connecting.revision, state="active")
    reconnecting = store.transition(
        "vs_durable",
        expected_revision=active.revision,
        state="reconnecting",
        reconnect_episode_count=1,
        last_acknowledged_room_cursor="room-event:17",
        reconnect_deadline_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    replacement = _durable_offer(token="replacement", revision=reconnecting.revision)
    store.replace_offer("vs_durable", replacement, replaced_at=datetime.now(UTC))

    offers = store.offers_for("vs_durable")
    assert len(offers) == 2
    assert offers[0].replaced_at is not None
    assert offers[1].replaced_at is None
    assert "replacement" not in repr(offers)

    with pytest.raises(DurableVoiceOfferError):
        store.consume_offer(
            "vs_durable",
            voice_session_revision=1,
            supplied_token_digest=sha256(b"one-time-token").digest(),
            authenticated_user_id="user-1",
            session_hash="session_hash",
            consumed_at=datetime.now(UTC),
        )
    with pytest.raises(DurableVoiceOfferError):
        store.replace_offer(
            "vs_durable",
            _durable_offer(token="stale", revision=1),
            replaced_at=datetime.now(UTC),
        )


def test_voice_session_reconnect_is_single_episode_cursor_bound_and_digest_only(
    monkeypatch,
) -> None:
    from app.voice_runtime import session_manager as module
    from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequest

    _RequestHandler.instances.clear()
    monkeypatch.setattr(module, "SmallWebRTCRequestHandler", _RequestHandler)

    prepared_profiles: list[tuple[str | None, int | None]] = []

    async def prepare(
        _scope_value: VoiceSessionScope,
        _runtime_id: str,
        _agent_id: str,
        _voice_session_id: str,
        voice_profile_public_id: str | None,
        expected_voice_profile_revision: int | None,
    ) -> PreparedVoiceAuthority:
        prepared_profiles.append((voice_profile_public_id, expected_voice_profile_revision))
        return _authority()

    async def hold_pipeline(
        _self: VoiceSessionManager,
        _session: object,
        _connection: object,
    ) -> None:
        await asyncio.Future()

    monkeypatch.setattr(VoiceSessionManager, "_run_pipeline", hold_pipeline)

    async def scenario() -> None:
        store = InMemoryVoiceSessionStore()
        manager = VoiceSessionManager(prepare, store)
        view, original_token = await manager.create(
            scope=_scope(),
            runtime_session_public_id="runtime-1",
            agent_public_id="agent-1",
            voice_profile_public_id="vp_test",
            expected_voice_profile_revision=11,
        )
        assert view["session_revision"] == 1
        public_id = str(view["voice_session_public_id"])
        offer = SmallWebRTCRequest(sdp="offer-sdp", type="offer")
        await manager.handle_offer(
            public_id=public_id,
            scope=_scope(),
            offer_token=original_token,
            request=offer,
        )
        session = manager._sessions[public_id]  # noqa: SLF001 - reconnect contract
        initial_handler = session.request_handler
        initial_pipeline = session.pipeline_task
        assert initial_pipeline is not None

        assert session.status == "active"
        with pytest.raises(VoiceSessionError, match="voice.session_revision_conflict"):
            await manager.reconnect(
                public_id=public_id,
                scope=_scope(),
                expected_session_revision=2,
                last_acknowledged_room_cursor="room-event:17",
            )
        assert session.status == "active"
        reconnecting, replacement_token = await manager.reconnect(
            public_id=public_id,
            scope=_scope(),
            expected_session_revision=1,
            last_acknowledged_room_cursor="room-event:17",
        )

        # The browser callback may win the race. A later server disconnect callback
        # must observe the already-open episode without changing its state.
        await manager._begin_reconnect(session)  # noqa: SLF001 - disconnect race contract

        assert replacement_token != original_token
        assert original_token not in repr(store.offers_for(public_id))
        assert replacement_token not in repr(store.offers_for(public_id))
        assert reconnecting["status"] == "reconnecting"
        assert reconnecting["session_revision"] == 4
        assert reconnecting["reconnect_episode_count"] == 1
        assert initial_handler.closed is True
        assert initial_pipeline.done() is True
        durable = store.get("organization-1", "project-1", "chat-session-1", public_id)
        assert durable is not None
        assert durable.state == "reconnecting"
        assert durable.last_acknowledged_room_cursor == "room-event:17"
        assert durable.reconnect_deadline_at is not None
        assert prepared_profiles == [("vp_test", 11), ("vp_test", 11)]

        with pytest.raises(VoiceSessionError, match="voice.offer_invalid"):
            await manager.handle_offer(
                public_id=public_id,
                scope=_scope(),
                offer_token=original_token,
                request=offer,
            )

        await manager.handle_offer(
            public_id=public_id,
            scope=_scope(),
            offer_token=replacement_token,
            request=offer,
        )
        durable = store.get("organization-1", "project-1", "chat-session-1", public_id)
        assert durable is not None
        assert durable.state == "active"
        assert durable.revision == 6
        assert durable.reconnect_episode_count == 1
        assert durable.last_acknowledged_room_cursor == "room-event:17"
        assert durable.reconnect_deadline_at is None

        replacement_handler = session.request_handler
        replacement_pipeline = session.pipeline_task
        assert replacement_pipeline is not None
        await manager._begin_reconnect(session)  # noqa: SLF001 - second disconnect contract
        assert session.status == "failed"
        assert replacement_handler.closed is True
        assert replacement_pipeline.done() is True
        assert "runtime-1" not in manager._runtime_index  # noqa: SLF001 - cleanup contract
        durable = store.get("organization-1", "project-1", "chat-session-1", public_id)
        assert durable is not None
        assert durable.state == "failed"
        assert durable.safe_terminal_reason == "voice.reconnect_limit_reached"
        assert store.has_active_profile("organization-1", "vp_test") is False
        await manager.shutdown()

    asyncio.run(scenario())


def test_voice_session_reconnect_rejects_stale_profile_or_role_authority(monkeypatch) -> None:
    from app.voice_runtime import session_manager as module
    from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequest

    _RequestHandler.instances.clear()
    monkeypatch.setattr(module, "SmallWebRTCRequestHandler", _RequestHandler)
    authority_stale = [False]

    async def prepare(
        _scope_value: VoiceSessionScope,
        _runtime_id: str,
        _agent_id: str,
        _voice_session_id: str,
        _voice_profile_public_id: str | None,
        _expected_voice_profile_revision: int | None,
    ) -> PreparedVoiceAuthority:
        if authority_stale[0]:
            raise VoiceSessionError("voice.profile_ineligible")
        return _authority()

    async def hold_pipeline(
        _self: VoiceSessionManager,
        _session: object,
        _connection: object,
    ) -> None:
        await asyncio.Future()

    monkeypatch.setattr(VoiceSessionManager, "_run_pipeline", hold_pipeline)

    async def scenario() -> None:
        store = InMemoryVoiceSessionStore()
        manager = VoiceSessionManager(prepare, store)
        view, token = await manager.create(
            scope=_scope(),
            runtime_session_public_id="runtime-stale",
            agent_public_id="agent-1",
            expected_voice_profile_revision=11,
        )
        public_id = str(view["voice_session_public_id"])
        await manager.handle_offer(
            public_id=public_id,
            scope=_scope(),
            offer_token=token,
            request=SmallWebRTCRequest(sdp="offer-sdp", type="offer"),
        )
        session = manager._sessions[public_id]  # noqa: SLF001 - stale binding contract
        await manager._begin_reconnect(session)  # noqa: SLF001 - disconnect callback contract
        authority_stale[0] = True

        with pytest.raises(VoiceSessionError, match="voice.session_binding_stale"):
            await manager.reconnect(
                public_id=public_id,
                scope=_scope(),
                expected_session_revision=1,
                last_acknowledged_room_cursor="room-event:19",
            )

        durable = store.get("organization-1", "project-1", "chat-session-1", public_id)
        assert durable is not None
        assert durable.state == "failed"
        assert durable.reconnect_episode_count == 0
        assert durable.safe_terminal_reason == "voice.session_binding_stale"
        assert session.request_handler.closed is True
        assert "runtime-stale" not in manager._runtime_index  # noqa: SLF001
        assert store.has_active_profile("organization-1", "vp_test") is False
        await manager.shutdown()

    asyncio.run(scenario())


def test_prepared_voice_authority_rejects_mixed_assignment_snapshots() -> None:
    with pytest.raises(
        ValueError,
        match="Voice Profile and runtime assignment revisions must match",
    ):
        replace(_authority(), synthesis_assignment_version=8)


def test_voice_session_reconnect_deadline_fails_and_cleans_resources(monkeypatch) -> None:
    from app.voice_runtime import session_manager as module
    from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequest

    assert module.RECONNECT_WINDOW_SECONDS == 30
    _RequestHandler.instances.clear()
    monkeypatch.setattr(module, "SmallWebRTCRequestHandler", _RequestHandler)
    monkeypatch.setattr(module, "RECONNECT_WINDOW_SECONDS", 0.01)

    async def prepare(
        _scope_value: VoiceSessionScope,
        _runtime_id: str,
        _agent_id: str,
        _voice_session_id: str,
        _voice_profile_public_id: str | None,
        _expected_voice_profile_revision: int | None,
    ) -> PreparedVoiceAuthority:
        return _authority()

    async def hold_pipeline(
        _self: VoiceSessionManager,
        _session: object,
        _connection: object,
    ) -> None:
        await asyncio.Future()

    monkeypatch.setattr(VoiceSessionManager, "_run_pipeline", hold_pipeline)

    async def scenario() -> None:
        store = InMemoryVoiceSessionStore()
        manager = VoiceSessionManager(prepare, store)
        view, token = await manager.create(
            scope=_scope(),
            runtime_session_public_id="runtime-deadline",
            agent_public_id="agent-1",
            expected_voice_profile_revision=11,
        )
        public_id = str(view["voice_session_public_id"])
        await manager.handle_offer(
            public_id=public_id,
            scope=_scope(),
            offer_token=token,
            request=SmallWebRTCRequest(sdp="offer-sdp", type="offer"),
        )
        session = manager._sessions[public_id]  # noqa: SLF001 - deadline contract
        pipeline = session.pipeline_task
        assert pipeline is not None
        await manager._begin_reconnect(session)  # noqa: SLF001 - disconnect callback contract
        await asyncio.sleep(0.05)

        durable = store.get("organization-1", "project-1", "chat-session-1", public_id)
        assert durable is not None
        assert durable.state == "failed"
        assert durable.safe_terminal_reason == "voice.reconnect_expired"
        assert session.request_handler.closed is True
        assert pipeline.done() is True
        assert "runtime-deadline" not in manager._runtime_index  # noqa: SLF001
        assert store.has_active_profile("organization-1", "vp_test") is False
        await manager.shutdown()

    asyncio.run(scenario())
