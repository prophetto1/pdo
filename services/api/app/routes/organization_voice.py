"""Owner-only organization voice catalog routes."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.auth.tenancy import OrganizationContext, resolve_organization_context
from app.provider_catalog import CatalogCursorError
from app.schemas.organization_voice import (
    VoiceDefaultResponse,
    VoiceDefaultUpdateRequest,
    VoiceProfileCreateRequest,
    VoiceProfilePage,
    VoiceProfilePatchRequest,
    VoiceProfileResponse,
    VoiceProfileVerifyRequest,
)
from app.voice_catalog import VoiceCatalogProjection
from app.voice_profiles import (
    VoiceDefaultVersionError,
    VoiceProfileConflictError,
    VoiceProfileIneligibleError,
    VoiceProfileInUseError,
    VoiceProfileNotFoundError,
    VoiceProfileService,
    VoiceProfileVersionError,
    VoiceProfileView,
)


router = APIRouter(tags=["organization-voice"])
_PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Authorization"}


def _error(
    status: int,
    code: str,
    message: str,
    *,
    current_revision: int | None = None,
) -> JSONResponse:
    payload: dict[str, object] = {"code": code, "message": message, "retryable": False}
    if current_revision is not None:
        payload["current_revision"] = current_revision
    return JSONResponse(
        payload,
        status_code=status,
        headers=_PRIVATE_HEADERS,
    )


def _can_manage(request: Request, ctx: OrganizationContext) -> bool:
    return ctx.membership_role in ("owner", "admin")


def _manage(request: Request, ctx: OrganizationContext) -> JSONResponse | None:
    if _can_manage(request, ctx):
        return None
    return _error(
        403,
        "voice.owner_or_admin_required",
        "Only an organization owner or admin can manage Voice Profiles.",
    )


def _profile_service(request: Request) -> VoiceProfileService | JSONResponse:
    service = getattr(request.app.state, "voice_profile_service", None)
    if not isinstance(service, VoiceProfileService):
        return _error(
            503,
            "voice.profiles_unavailable",
            "Voice Profiles are unavailable.",
        )
    return service


def _profile_response(view: VoiceProfileView) -> dict[str, object]:
    profile = view.profile
    return VoiceProfileResponse.model_validate(
        {
            "public_id": profile.public_id,
            "organization_id": profile.organization_id,
            "name": profile.name,
            "enabled": profile.enabled,
            "behavior": profile.behavior,
            "assignment_versions": dict(profile.assignment_versions),
            "revision": profile.revision,
            "verified": view.verified,
            "default": view.default,
            "created_at": profile.created_at,
            "updated_at": profile.updated_at,
        }
    ).model_dump(mode="json", by_alias=True)


def _domain_error(error: Exception) -> JSONResponse:
    if isinstance(error, VoiceProfileNotFoundError):
        return _error(404, error.code, "Not found.")
    if isinstance(error, VoiceProfileVersionError):
        return _error(
            409,
            error.code,
            "The Voice Profile changed before this operation.",
            current_revision=error.current_revision,
        )
    if isinstance(error, VoiceDefaultVersionError):
        return _error(
            409,
            error.code,
            "The default Voice Profile changed before this operation.",
            current_revision=error.current_revision,
        )
    if isinstance(error, VoiceProfileConflictError):
        return _error(409, error.code, "The Voice Profile conflicts with current state.")
    if isinstance(error, VoiceProfileInUseError):
        return _error(409, error.code, "The Voice Profile is currently in use.")
    if isinstance(error, VoiceProfileIneligibleError):
        return _error(422, error.code, "The Voice Profile is not current and verified.")
    raise error


def _projection(request: Request) -> VoiceCatalogProjection | JSONResponse:
    catalog = getattr(request.app.state, "provider_catalog_service", None)
    connections = getattr(request.app.state, "provider_connection_store", None)
    policies = getattr(request.app.state, "provider_target_policy_store", None)
    readiness = getattr(request.app.state, "provider_readiness_projection", None)
    if catalog is None or connections is None or policies is None or readiness is None:
        return _error(503, "voice.catalog_unavailable", "The voice catalog is unavailable.")
    return VoiceCatalogProjection(
        catalog=catalog,
        list_connections=connections.list,
        load_policy=policies.get,
        load_readiness=readiness,
    )


@router.get("/api/organizations/{organization_public_id}/voice/catalog/{capability}")
def list_voice_catalog(
    capability: Literal["stt", "tts"],
    request: Request,
    query: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    show_unavailable: bool = False,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _manage(request, ctx)
    if denied is not None:
        return denied
    projection = _projection(request)
    if isinstance(projection, JSONResponse):
        return projection
    try:
        page = projection.list(
            organization_id=ctx.organization_id,
            capability=capability,
            query=query,
            cursor=cursor,
            limit=limit,
            show_unavailable=show_unavailable,
        )
    except (CatalogCursorError, ValueError):
        return _error(400, "voice.catalog_cursor_invalid", "The voice catalog cursor is invalid.")
    return JSONResponse(
        {
            "items": list(page.items),
            "next_cursor": page.next_cursor,
            "composition_revision": page.composition_revision,
            "component_revisions": page.component_revisions,
        },
        headers=_PRIVATE_HEADERS,
    )


@router.get(
    "/api/organizations/{organization_public_id}/voice/profiles",
    response_model=VoiceProfilePage,
)
def list_voice_profiles(
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _manage(request, ctx)
    if denied is not None:
        return denied
    service = _profile_service(request)
    if isinstance(service, JSONResponse):
        return service
    values = service.list(organization_id=ctx.organization_id)
    default = service.get_default(organization_id=ctx.organization_id)
    payload = VoiceProfilePage.model_validate(
        {
            "items": [_profile_response(value) for value in values],
            "default_revision": default.revision if default is not None else None,
        }
    ).model_dump(mode="json", by_alias=True)
    return JSONResponse(payload, headers=_PRIVATE_HEADERS)


@router.post(
    "/api/organizations/{organization_public_id}/voice/profiles",
    response_model=VoiceProfileResponse,
    status_code=201,
)
def create_voice_profile(
    body: VoiceProfileCreateRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _manage(request, ctx)
    if denied is not None:
        return denied
    service = _profile_service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        value = service.create(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            request=body,
        )
    except Exception as error:
        return _domain_error(error)
    return JSONResponse(_profile_response(value), status_code=201, headers=_PRIVATE_HEADERS)


@router.patch(
    "/api/organizations/{organization_public_id}/voice/profiles/{profile_public_id}",
    response_model=VoiceProfileResponse,
)
def patch_voice_profile(
    profile_public_id: str,
    body: VoiceProfilePatchRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _manage(request, ctx)
    if denied is not None:
        return denied
    service = _profile_service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        value = service.patch(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            public_id=profile_public_id,
            request=body,
        )
    except Exception as error:
        return _domain_error(error)
    return JSONResponse(_profile_response(value), headers=_PRIVATE_HEADERS)


@router.delete(
    "/api/organizations/{organization_public_id}/voice/profiles/{profile_public_id}",
    status_code=204,
)
def delete_voice_profile(
    profile_public_id: str,
    request: Request,
    expected_revision: Annotated[int, Query(gt=0)],
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _manage(request, ctx)
    if denied is not None:
        return denied
    service = _profile_service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        service.delete(
            organization_id=ctx.organization_id,
            public_id=profile_public_id,
            expected_revision=expected_revision,
        )
    except Exception as error:
        return _domain_error(error)
    return Response(status_code=204, headers=_PRIVATE_HEADERS)


@router.put(
    "/api/organizations/{organization_public_id}/voice/default-profile",
    response_model=VoiceDefaultResponse,
)
def set_default_voice_profile(
    body: VoiceDefaultUpdateRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _manage(request, ctx)
    if denied is not None:
        return denied
    service = _profile_service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        value = service.set_default(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            request=body,
        )
    except Exception as error:
        return _domain_error(error)
    payload = VoiceDefaultResponse.model_validate(
        {
            "organization_id": value.organization_id,
            "profile_public_id": value.profile_public_id,
            "profile_revision": value.profile_revision,
            "revision": value.revision,
            "updated_at": value.updated_at,
        }
    ).model_dump(mode="json")
    return JSONResponse(payload, headers=_PRIVATE_HEADERS)


@router.post(
    "/api/organizations/{organization_public_id}/voice/profiles/{profile_public_id}/verify"
)
async def verify_voice_profile(
    profile_public_id: str,
    body: VoiceProfileVerifyRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _manage(request, ctx)
    if denied is not None:
        return denied
    service = _profile_service(request)
    if isinstance(service, JSONResponse):
        return service
    current = service.get(organization_id=ctx.organization_id, public_id=profile_public_id)
    if current is None:
        return _error(404, "voice.profile_not_found", "Not found.")
    if current.profile.revision != body.expected_profile_revision:
        return _error(
            409,
            "voice.profile_version_conflict",
            "The Voice Profile changed before verification.",
            current_revision=current.profile.revision,
        )

    async def stream():
        events = service.verify_events(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            public_id=profile_public_id,
            expected_profile_revision=body.expected_profile_revision,
        )
        async for event in events:
            event_name = str(event["event"])
            payload = json.dumps(event, sort_keys=True, separators=(",", ":"))
            yield f"event: {event_name}\ndata: {payload}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={**_PRIVATE_HEADERS, "X-Accel-Buffering": "no"},
    )
