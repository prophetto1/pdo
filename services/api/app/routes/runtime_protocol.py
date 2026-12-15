"""Cloud runtime protocol REST and SSE routes.

Authoritative mutations are idempotent REST calls. SSE only wakes clients with
opaque ids/types; it never carries message bodies or credentials and never
mutates state.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ValidationError

from app.schemas.runtime_protocol import (
    RuntimeActionRequest,
    RuntimeClaimRequest,
    RuntimeCompleteRequest,
    RuntimeEnrollRequest,
    RuntimeFailRequest,
    RuntimeFenceRequest,
    RuntimeInboxReadRequest,
    RuntimePeerMessageRequest,
    RuntimeReceiptRequest,
    RuntimeRefreshRequest,
    RuntimeRegistrationRequest,
    RuntimeReleaseRequest,
)
from app.stores.runtime_protocol_db import (
    RuntimeProtocolError,
    SqlAlchemyRuntimeProtocolStore,
)


router = APIRouter(prefix="/api/runtime/v1", tags=["runtime-protocol"])


def _store(request: Request) -> SqlAlchemyRuntimeProtocolStore:
    store = getattr(request.app.state, "runtime_protocol_store", None)
    if isinstance(store, SqlAlchemyRuntimeProtocolStore):
        return store
    routine_store = getattr(request.app.state, "routine_store", None)
    engine = getattr(routine_store, "_engine", None)
    if engine is None:
        raise RuntimeProtocolError("store_unavailable", "Runtime protocol store is not configured", 503, retryable=True)
    store = SqlAlchemyRuntimeProtocolStore(engine)
    request.app.state.runtime_protocol_store = store
    return store


def _bearer(request: Request) -> str:
    raw = str(request.headers.get("authorization") or "").strip()
    if not raw.lower().startswith("bearer "):
        raise RuntimeProtocolError("scope_denied", "Runtime bearer credential is required", 401)
    token = raw[7:].strip()
    if not token:
        raise RuntimeProtocolError("scope_denied", "Runtime bearer credential is required", 401)
    return token


def _idempotency_key(request: Request) -> str:
    key = str(request.headers.get("idempotency-key") or "").strip()
    if not key or len(key) > 200:
        raise RuntimeProtocolError("invalid_request", "Idempotency-Key header is required", 400)
    return key


def _error(exc: RuntimeProtocolError) -> JSONResponse:
    return JSONResponse(
        exc.error_body(),
        status_code=exc.status_code,
        headers={"Cache-Control": "private, no-store"},
    )


async def _validated_body(request: Request, model: type[BaseModel]) -> Any:
    """Parse a sensitive request body without echoing credential values in 422s."""
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeProtocolError("validation_error", "Request body is invalid", 422) from exc
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        fields = [
            {"loc": [str(part) for part in error.get("loc", ())], "type": error.get("type", "invalid"), "msg": error.get("msg", "invalid")}
            for error in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        raise RuntimeProtocolError(
            "validation_error",
            "Request body is invalid",
            422,
            details={"fields": fields},
        ) from exc


@router.post("/hosts/enroll", status_code=status.HTTP_201_CREATED)
async def enroll_runtime_host(request: Request) -> Any:
    try:
        body = await _validated_body(request, RuntimeEnrollRequest)
        return JSONResponse(
            await asyncio.to_thread(
                _store(request).enroll_host,
                enrollment_secret=body.enrollment_secret,
                installation_id=body.installation_id,
                machine_label=body.machine_label,
                runtime_version=body.runtime_version,
                platform=body.platform,
                capabilities=body.capabilities,
                idempotency_key=_idempotency_key(request),
            ),
            status_code=201,
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/hosts/runtime-registrations", status_code=status.HTTP_201_CREATED)
def register_runtime(request: Request, body: RuntimeRegistrationRequest) -> Any:
    try:
        token = _bearer(request)
        return JSONResponse(
            _store(request).register_runtime(
                host_credential=token,
                organization_public_id=body.organization_public_id,
                project_public_id=body.project_public_id,
                agent_public_id=body.agent_public_id,
                room_session_id=body.room_session_id,
                harness_profile_id=body.harness_profile_id,
                model_profile_id=body.model_profile_id,
                capabilities=body.capabilities,
                idempotency_key=_idempotency_key(request),
            ),
            status_code=201,
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/runtime-registrations/{runtime_registration_id}/refresh")
async def refresh_runtime_registration(
    runtime_registration_id: str,
    request: Request,
) -> Any:
    try:
        body = await _validated_body(request, RuntimeRefreshRequest)
        return JSONResponse(
            await asyncio.to_thread(
                _store(request).refresh_registration,
                runtime_registration_id=runtime_registration_id,
                refresh_token=body.refresh_token,
                idempotency_key=_idempotency_key(request),
            ),
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.delete("/runtime-registrations/{runtime_registration_id}")
def deregister_runtime(runtime_registration_id: str, request: Request) -> Any:
    try:
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        if auth.registration_id != runtime_registration_id:
            raise RuntimeProtocolError("scope_denied", "Registration does not match the access token", 403)
        store.revoke_registration(runtime_registration_id=runtime_registration_id)
        return JSONResponse(
            {"runtime_registration_id": runtime_registration_id, "status": "revoked"},
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/runtime-registrations/{runtime_registration_id}/stage-attempts/claim")
def claim_stage_attempt(runtime_registration_id: str, request: Request, body: RuntimeClaimRequest) -> Any:
    try:
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        if auth.registration_id != runtime_registration_id:
            raise RuntimeProtocolError("scope_denied", "Registration does not match the access token", 403)
        envelope = store.claim_attempt(
            runtime_registration_id=runtime_registration_id,
            lease_seconds=body.lease_seconds,
            idempotency_key=_idempotency_key(request),
        )
        if envelope is None:
            return Response(status_code=204, headers={"Retry-After": "5", "Cache-Control": "private, no-store"})
        return JSONResponse(envelope, headers={"Cache-Control": "private, no-store"})
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/stage-attempts/{attempt_id}/heartbeat")
def heartbeat_stage_attempt(attempt_id: str, request: Request, body: RuntimeFenceRequest) -> Any:
    try:
        _idempotency_key(request)
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        return JSONResponse(
            store.heartbeat_attempt(auth=auth, attempt_id=attempt_id, fence=body.fence),
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/stage-attempts/{attempt_id}/inbox/read")
def read_stage_inbox(attempt_id: str, request: Request, body: RuntimeInboxReadRequest) -> Any:
    try:
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        return JSONResponse(
            store.read_inbox(
                auth=auth,
                attempt_id=attempt_id,
                fence=body.fence,
                idempotency_key=_idempotency_key(request),
                after_cursor=body.after_cursor,
                limit=body.limit,
            ),
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/stage-attempts/{attempt_id}/messages", status_code=status.HTTP_201_CREATED)
def send_stage_message(attempt_id: str, request: Request, body: RuntimePeerMessageRequest) -> Any:
    try:
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        return JSONResponse(
            store.send_peer_message(
                auth=auth,
                attempt_id=attempt_id,
                fence=body.fence,
                idempotency_key=_idempotency_key(request),
                recipient_agent_public_id=body.recipient_agent_public_id,
                content=body.content,
                ams_message_id=body.ams_message_id,
                metadata=body.metadata,
            ),
            status_code=201,
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/stage-attempts/{attempt_id}/receipts", status_code=status.HTTP_201_CREATED)
def confirm_stage_receipt(attempt_id: str, request: Request, body: RuntimeReceiptRequest) -> Any:
    try:
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        return JSONResponse(
            store.confirm_receipt(
                auth=auth,
                attempt_id=attempt_id,
                fence=body.fence,
                idempotency_key=_idempotency_key(request),
                message_id=body.message_id,
                basis=body.basis,
                proof_ref=body.proof_ref,
                context=body.context,
                recipient_agent_public_id=body.recipient_agent_public_id,
            ),
            status_code=201,
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/stage-attempts/{attempt_id}/actions", status_code=status.HTTP_201_CREATED)
def record_stage_action(attempt_id: str, request: Request, body: RuntimeActionRequest) -> Any:
    try:
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        return JSONResponse(
            store.record_action(
                auth=auth,
                attempt_id=attempt_id,
                fence=body.fence,
                idempotency_key=_idempotency_key(request),
                action_id=body.action_id,
                kind=body.kind,
                tool_call_id=body.tool_call_id,
                outcome=body.outcome,
                result_ref=body.result_ref,
                failure_reason=body.failure_reason,
                input_message_ids=body.input_message_ids,
                provenance=body.provenance,
                evidence=body.evidence,
            ),
            status_code=201,
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/stage-attempts/{attempt_id}/complete")
def complete_stage_attempt(attempt_id: str, request: Request, body: RuntimeCompleteRequest) -> Any:
    try:
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        return JSONResponse(
            store.complete_attempt(
                auth=auth,
                attempt_id=attempt_id,
                fence=body.fence,
                idempotency_key=_idempotency_key(request),
                content=body.content,
            ),
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/stage-attempts/{attempt_id}/fail")
def fail_stage_attempt(attempt_id: str, request: Request, body: RuntimeFailRequest) -> Any:
    try:
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        return JSONResponse(
            store.fail_attempt(
                auth=auth,
                attempt_id=attempt_id,
                fence=body.fence,
                idempotency_key=_idempotency_key(request),
                code=body.code,
                message=body.message,
            ),
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.post("/stage-attempts/{attempt_id}/release")
def release_stage_attempt(attempt_id: str, request: Request, body: RuntimeReleaseRequest) -> Any:
    try:
        store = _store(request)
        auth = store.authenticate_access_token(access_token=_bearer(request))
        return JSONResponse(
            store.release_attempt(
                auth=auth,
                attempt_id=attempt_id,
                fence=body.fence,
                idempotency_key=_idempotency_key(request),
                reason=body.reason,
            ),
            headers={"Cache-Control": "private, no-store"},
        )
    except RuntimeProtocolError as exc:
        return _error(exc)


@router.get("/runtime-registrations/{runtime_registration_id}/events")
async def stream_runtime_events(
    runtime_registration_id: str,
    request: Request,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    once: bool = Query(default=False),
) -> Any:
    try:
        access_token = _bearer(request)
        store = _store(request)
        auth = await asyncio.to_thread(
            store.authenticate_access_token, access_token=access_token, now=time.time()
        )
        if auth.registration_id != runtime_registration_id:
            raise RuntimeProtocolError("scope_denied", "Registration does not match the access token", 403)
        try:
            cursor = max(0, int(last_event_id or 0))
        except ValueError as exc:
            raise RuntimeProtocolError("invalid_request", "Last-Event-ID must be an integer cursor", 400) from exc
    except RuntimeProtocolError as exc:
        return _error(exc)

    async def _events():
        position = cursor
        while True:
            try:
                events = await asyncio.to_thread(
                    store.poll_stream_events,
                    registration_id=runtime_registration_id,
                    access_token=access_token,
                    after_id=position,
                    limit=100,
                    now=time.time(),
                )
            except RuntimeProtocolError:
                return
            for event in events:
                payload = json.dumps(
                    {
                        "event": event["event"],
                        "resource_type": event["resource_type"],
                        "resource_id": event["resource_id"],
                        "payload_ids": event["payload_ids"],
                    },
                    separators=(",", ":"),
                )
                yield f"id: {event['id']}\nevent: {event['event']}\ndata: {payload}\n\n"
                position = int(event["id"])
            if once:
                return
            if len(events) >= 100:
                continue
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.25)

    return StreamingResponse(
        _events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
