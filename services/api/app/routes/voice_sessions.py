"""Authenticated SmallWebRTC voice-session routes."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pipecat.transports.smallwebrtc.request_handler import (
    IceCandidate,
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
)

from app.session_scope import SessionScope, resolve_session_scope
from app.voice_runtime.session_manager import (
    VoiceSessionError,
    VoiceSessionManager,
    VoiceSessionScope,
)


router = APIRouter(tags=["voice-sessions"])


class VoiceSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    runtime_session_public_id: str = Field(min_length=1, max_length=255)
    agent_public_id: str = Field(min_length=1, max_length=255)
    voice_profile_public_id: str | None = Field(default=None, min_length=1, max_length=160)
    expected_voice_profile_revision: int = Field(gt=0)


class VoiceSessionCreateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["pdo.voice-session.v1"]
    voice_session_public_id: str
    runtime_session_public_id: str
    agent_public_id: str
    status: str
    session_revision: int
    reconnect_episode_count: int = Field(ge=0, le=1)
    voice_profile: dict[str, object]
    service_role_assignment_versions: dict[str, int]
    offer_expires_at: str
    offer_endpoint: str
    offer_token: str


class VoiceSessionStopProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    public_id: str
    revision: int = Field(gt=0)


class VoiceSessionStopResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["pdo.voice-session-stop.v1"]
    voice_session_public_id: str
    runtime_session_public_id: str
    agent_public_id: str
    status: Literal["stopped", "failed"]
    voice_profile: VoiceSessionStopProfile
    service_role_assignment_versions: dict[str, int]
    session_revision: int = Field(gt=0)
    reconnect_episode_count: int = Field(ge=0, le=1)
    safe_terminal_reason: str


class VoiceSessionReconnect(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_session_revision: int = Field(gt=0)
    last_acknowledged_room_cursor: str = Field(min_length=1, max_length=160)


class _VoiceOfferPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sdp: str = Field(min_length=1, max_length=262_144)
    type: Literal["offer"]
    pc_id: str | None = Field(default=None, min_length=1, max_length=160)
    restart_pc: bool | None = None
    request_data: None = None


class _IceCandidatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate: str = Field(min_length=1, max_length=4_096)
    sdp_mid: str = Field(min_length=1, max_length=256)
    sdp_mline_index: int = Field(ge=0, le=65_535)


class _VoicePatchPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    pc_id: str = Field(min_length=1, max_length=160)
    candidates: list[_IceCandidatePayload] = Field(max_length=256)


def _parse_offer(value: object) -> SmallWebRTCRequest:
    payload = _VoiceOfferPayload.model_validate(value)
    return SmallWebRTCRequest(
        sdp=payload.sdp,
        type=payload.type,
        pc_id=payload.pc_id,
        restart_pc=payload.restart_pc,
        request_data=payload.request_data,
    )


def _parse_patch(value: object) -> SmallWebRTCPatchRequest:
    payload = _VoicePatchPayload.model_validate(value)
    return SmallWebRTCPatchRequest(
        pc_id=payload.pc_id,
        candidates=[
            IceCandidate(
                candidate=candidate.candidate,
                sdp_mid=candidate.sdp_mid,
                sdp_mline_index=candidate.sdp_mline_index,
            )
            for candidate in payload.candidates
        ],
    )


def _manager(request: Request) -> VoiceSessionManager:
    manager = getattr(request.app.state, "voice_session_manager", None)
    if not isinstance(manager, VoiceSessionManager):
        raise HTTPException(status_code=503, detail="voice runtime is unavailable")
    return manager


def _scope(value: SessionScope) -> VoiceSessionScope:
    return VoiceSessionScope(
        user_id=value.user_id,
        organization_id=value.organization_id,
        organization_public_id=value.organization_public_id,
        project_id=value.project_id,
        project_public_id=value.project_public_id,
        chat_session_id=value.chat_session_id,
        session_hash=value.session_hash,
    )


def _raise_safe(error: VoiceSessionError) -> None:
    raise HTTPException(status_code=error.status_code, detail=error.code) from error


@router.post(
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions",
    response_model=VoiceSessionCreateResponse,
    status_code=201,
)
async def create_voice_session(
    body: VoiceSessionCreate,
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
):
    manager = _manager(request)
    try:
        view, token = await manager.create(
            scope=_scope(scope),
            runtime_session_public_id=body.runtime_session_public_id,
            agent_public_id=body.agent_public_id,
            voice_profile_public_id=body.voice_profile_public_id,
            expected_voice_profile_revision=body.expected_voice_profile_revision,
        )
    except VoiceSessionError as error:
        _raise_safe(error)
    public_id = str(view["voice_session_public_id"])
    offer_endpoint = (
        f"/api/organizations/{scope.organization_public_id}/projects/{scope.project_public_id}"
        f"/sessions/{scope.session_hash}/voice-sessions/{public_id}/offer"
    )
    return {**view, "offer_endpoint": offer_endpoint, "offer_token": token}


@router.post(
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions/{voice_session_public_id}/reconnect",
    response_model=VoiceSessionCreateResponse,
)
async def reconnect_voice_session(
    voice_session_public_id: str,
    body: VoiceSessionReconnect,
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
):
    manager = _manager(request)
    try:
        view, token = await manager.reconnect(
            public_id=voice_session_public_id,
            scope=_scope(scope),
            expected_session_revision=body.expected_session_revision,
            last_acknowledged_room_cursor=body.last_acknowledged_room_cursor,
        )
    except VoiceSessionError as error:
        _raise_safe(error)
    offer_endpoint = (
        f"/api/organizations/{scope.organization_public_id}/projects/{scope.project_public_id}"
        f"/sessions/{scope.session_hash}/voice-sessions/{voice_session_public_id}/offer"
    )
    return {**view, "offer_endpoint": offer_endpoint, "offer_token": token}


@router.post(
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions/{voice_session_public_id}/offer"
)
async def offer_voice_session(
    voice_session_public_id: str,
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
    offer_token: Annotated[str | None, Header(alias="X-PDO-Voice-Offer-Token")] = None,
):
    manager = _manager(request)
    try:
        payload = _parse_offer(await request.json())
        return await manager.handle_offer(
            public_id=voice_session_public_id,
            scope=_scope(scope),
            offer_token=offer_token,
            request=payload,
        )
    except ValidationError as error:
        raise HTTPException(status_code=422, detail="invalid WebRTC offer") from error
    except VoiceSessionError as error:
        _raise_safe(error)


@router.patch(
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions/{voice_session_public_id}/offer",
    status_code=204,
)
async def patch_voice_session(
    voice_session_public_id: str,
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
) -> Response:
    manager = _manager(request)
    try:
        payload = _parse_patch(await request.json())
        await manager.handle_patch(
            public_id=voice_session_public_id,
            scope=_scope(scope),
            request=payload,
        )
    except ValidationError as error:
        raise HTTPException(status_code=422, detail="invalid ICE candidate update") from error
    except VoiceSessionError as error:
        _raise_safe(error)
    return Response(status_code=204)


@router.delete(
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions/{voice_session_public_id}",
    response_model=VoiceSessionStopResponse,
)
async def stop_voice_session(
    voice_session_public_id: str,
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
):
    manager = _manager(request)
    try:
        return await manager.stop(public_id=voice_session_public_id, scope=_scope(scope))
    except VoiceSessionError as error:
        _raise_safe(error)
