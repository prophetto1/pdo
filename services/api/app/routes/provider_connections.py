"""Canonical organization provider connections, actions, and target policies."""

from __future__ import annotations

import base64
from dataclasses import asdict
from hashlib import sha256
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.auth.tenancy import OrganizationContext, resolve_organization_context
from app.provider_actions import (
    ActionVersionError,
    ActiveProviderActionError,
    ProviderActionNotFoundError,
    ProviderConnectionAction,
    ProviderConnectionActionService,
)
from app.provider_catalog import (
    CatalogAdapterSelectionError,
    CatalogTargetNotFoundError,
    ProviderCatalogService,
    select_catalog_adapter,
)
from app.provider_connections import (
    ProviderConnection,
    ProviderConnectionConflictError,
    ProviderConnectionInUseError,
    ProviderConnectionService,
    ProviderConnectionUnavailableError,
    ProviderConnectionVersionError,
)
from app.provider_credentials import CredentialConfigurationError, CredentialValidationError
from app.provider_resolution import policy_revision
from app.provider_target_policies import (
    ProviderTargetPolicyService,
    TargetPolicyNotFoundError,
    TargetPolicyVersionError,
)
from app.provider_verification import ProviderVerificationService
from app.schemas.provider_connections import (
    CatalogTargetPolicyUpdate,
    CatalogTargetPolicyView,
    ProviderActionAccepted,
    ProviderConnectionActionCancel,
    ProviderConnectionActionCreate,
    ProviderConnectionCreate,
    ProviderConnectionDetail,
    ProviderConnectionPage,
    ProviderConnectionPatch,
    ProviderCredentialReplace,
    ProviderVerificationPage,
)


router = APIRouter(tags=["provider-connections"])
_PRIVATE_HEADERS = {
    "Cache-Control": "private, no-store",
    "Vary": "Authorization",
}


def _error(
    status_code: int,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    current_version: int | None = None,
) -> JSONResponse:
    payload: dict[str, object] = {
        "code": code,
        "message": message,
        "retryable": retryable,
    }
    if current_version is not None:
        payload["current_version"] = current_version
    return JSONResponse(payload, status_code=status_code, headers=_PRIVATE_HEADERS)


def _owner(ctx: OrganizationContext) -> JSONResponse | None:
    if ctx.membership_role != "owner":
        return _error(
            403,
            "provider.owner_required",
            "Only the organization owner can manage provider connections.",
        )
    return None


def _connection_service(request: Request) -> ProviderConnectionService | JSONResponse:
    service = getattr(request.app.state, "provider_connection_service", None)
    if service is None:
        return _error(
            503,
            "provider.connection_service_unavailable",
            "The provider connection service is unavailable.",
            retryable=True,
        )
    return service


def _catalog(request: Request) -> ProviderCatalogService | JSONResponse:
    catalog = getattr(request.app.state, "provider_catalog_service", None)
    if catalog is None:
        return _error(
            503,
            "provider.catalog_unavailable",
            "The provider catalog is unavailable.",
            retryable=True,
        )
    return catalog


def _connection_detail(
    request: Request,
    connection: ProviderConnection,
) -> dict[str, object]:
    value = connection.safe_dict()
    catalog = getattr(request.app.state, "provider_catalog_service", None)
    facts = catalog.connection_facts(connection.provider_id) if catalog is not None else None
    auth = facts.auth_methods.get(connection.auth_method_id) if facts is not None else None
    schema = auth.credential_schema if auth is not None else None
    value["credential_schema"] = (
        schema.model_dump(mode="json", exclude_none=True) if schema is not None else None
    )
    verification_service = getattr(
        request.app.state,
        "provider_verification_service",
        None,
    )
    evidence = (
        verification_service.list_for_connection(connection.public_id)
        if verification_service is not None
        else ()
    )
    value["verification_summary"] = {
        "runtime_passed": any(
            record.verification_kind == "runtime" and record.passed for record in evidence
        ),
        "voice_passed": any(
            record.verification_kind == "voice" and record.passed for record in evidence
        ),
        "evidence_count": len(evidence),
    }
    detail = ProviderConnectionDetail.model_validate(value).model_dump(mode="json")
    if schema is not None:
        detail["credential_schema"] = schema.model_dump(mode="json", exclude_none=True)
    return detail


def _cursor_filter(kind: str, values: object) -> str:
    encoded = json.dumps(values, separators=(",", ":"), sort_keys=True)
    return sha256(f"{kind}:{encoded}".encode()).hexdigest()


def _encode_cursor(kind: str, filter_hash: str, offset: int) -> str:
    body = {"kind": kind, "filter": filter_hash, "offset": offset}
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(
    cursor: str | None,
    kind: str,
    filter_hash: str,
) -> int:
    if cursor is None:
        return 0
    try:
        padding = "=" * ((4 - len(cursor) % 4) % 4)
        value = json.loads(base64.b64decode(cursor + padding, altchars=b"-_", validate=True))
        if (
            not isinstance(value, dict)
            or value.get("kind") != kind
            or value.get("filter") != filter_hash
            or type(value.get("offset")) is not int
            or value["offset"] < 0
        ):
            raise ValueError
        return value["offset"]
    except (ValueError, TypeError, json.JSONDecodeError):
        raise ValueError("provider cursor is invalid") from None


@router.get(
    "/api/organizations/{organization_public_id}/provider-connections",
    response_model=ProviderConnectionPage,
)
def list_connections(
    request: Request,
    capability: Literal["llm", "stt", "tts"] | None = None,
    provider_id: Annotated[str | None, Query(max_length=128)] = None,
    include_disabled: bool = False,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    service = _connection_service(request)
    if isinstance(service, JSONResponse):
        return service
    filters = (capability, provider_id, include_disabled)
    filter_hash = _cursor_filter("connections", filters)
    try:
        offset = _decode_cursor(cursor, "connections", filter_hash)
    except ValueError:
        return _error(400, "provider.cursor_invalid", "The provider cursor is invalid.")
    values = tuple(
        connection
        for connection in service.list(organization_id=ctx.organization_id)
        if (capability is None or capability in connection.capabilities)
        and (provider_id is None or provider_id == connection.provider_id)
        and (include_disabled or connection.enabled)
    )
    page = values[offset : offset + limit]
    next_offset = offset + len(page)
    payload = {
        "items": [_connection_detail(request, item) for item in page],
        "next_cursor": (
            _encode_cursor("connections", filter_hash, next_offset)
            if next_offset < len(values)
            else None
        ),
    }
    ProviderConnectionPage.model_validate(payload)
    return JSONResponse(
        payload,
        headers=_PRIVATE_HEADERS,
    )


@router.post(
    "/api/organizations/{organization_public_id}/provider-connections",
    status_code=201,
    response_model=ProviderConnectionDetail,
)
def create_connection(
    payload: ProviderConnectionCreate,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = _connection_service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        connection = service.create(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            actor_role=ctx.membership_role,
            request=payload,
        )
    except ProviderConnectionConflictError:
        return _error(409, "provider.connection_conflict", "The connection already exists.")
    except ProviderConnectionUnavailableError:
        return _error(422, "provider.connection_invalid", "The connection is not supported.")
    return JSONResponse(
        _connection_detail(request, connection),
        status_code=201,
        headers=_PRIVATE_HEADERS,
    )


@router.get(
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}",
    response_model=ProviderConnectionDetail,
)
def get_connection(
    public_id: str,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    service = _connection_service(request)
    if isinstance(service, JSONResponse):
        return service
    connection = service.get(organization_id=ctx.organization_id, public_id=public_id)
    if connection is None:
        return _error(404, "provider.connection_not_found", "Not found.")
    return JSONResponse(_connection_detail(request, connection), headers=_PRIVATE_HEADERS)


@router.patch(
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}",
    response_model=ProviderConnectionDetail,
)
def patch_connection(
    public_id: str,
    payload: ProviderConnectionPatch,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = _connection_service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        connection = service.patch(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            actor_role=ctx.membership_role,
            public_id=public_id,
            request=payload,
        )
    except ProviderConnectionVersionError as error:
        return _error(
            409,
            "provider.connection_version_conflict",
            "The connection changed before this update.",
            current_version=error.current_version,
        )
    except ProviderConnectionConflictError:
        return _error(409, "provider.connection_conflict", "The connection already exists.")
    except ProviderConnectionUnavailableError:
        return _error(404, "provider.connection_not_found", "Not found.")
    return JSONResponse(_connection_detail(request, connection), headers=_PRIVATE_HEADERS)


@router.put(
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}/credential",
    response_model=ProviderConnectionDetail,
)
def replace_credential(
    public_id: str,
    payload: ProviderCredentialReplace,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = _connection_service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        connection = service.replace_credential(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            actor_role=ctx.membership_role,
            public_id=public_id,
            request=payload,
        )
    except ProviderConnectionVersionError as error:
        return _error(
            409,
            "provider.connection_version_conflict",
            "The connection changed before this update.",
            current_version=error.current_version,
        )
    except CredentialConfigurationError:
        return _error(
            503,
            "provider.credential_keyring_unavailable",
            "Credential storage is unavailable.",
            retryable=True,
        )
    except CredentialValidationError:
        return _error(422, "provider.credential_invalid", "The credential is invalid.")
    except ProviderConnectionUnavailableError:
        return _error(404, "provider.connection_not_found", "Not found.")
    return JSONResponse(_connection_detail(request, connection), headers=_PRIVATE_HEADERS)


@router.delete(
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}/credential",
    status_code=204,
)
def revoke_credential(
    public_id: str,
    request: Request,
    expected_version: Annotated[int, Query(gt=0)],
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = _connection_service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        service.revoke_credential(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            actor_role=ctx.membership_role,
            public_id=public_id,
            expected_version=expected_version,
        )
    except ProviderConnectionVersionError as error:
        return _error(
            409,
            "provider.connection_version_conflict",
            "The connection changed before this update.",
            current_version=error.current_version,
        )
    except ProviderConnectionUnavailableError:
        return _error(404, "provider.connection_not_found", "Not found.")
    return Response(status_code=204, headers=_PRIVATE_HEADERS)


@router.delete(
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}",
    status_code=204,
)
def delete_connection(
    public_id: str,
    request: Request,
    expected_version: Annotated[int, Query(gt=0)],
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = _connection_service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        service.delete(
            organization_id=ctx.organization_id,
            actor_role=ctx.membership_role,
            public_id=public_id,
            expected_version=expected_version,
        )
    except ProviderConnectionVersionError as error:
        return _error(
            409,
            "provider.connection_version_conflict",
            "The connection changed before this deletion.",
            current_version=error.current_version,
        )
    except ProviderConnectionInUseError:
        return _error(
            409,
            "provider.connection_in_use",
            "The connection is still assigned or referenced.",
        )
    except ProviderConnectionUnavailableError:
        return _error(404, "provider.connection_not_found", "Not found.")
    return Response(status_code=204, headers=_PRIVATE_HEADERS)


def _action_accepted(action: ProviderConnectionAction) -> dict[str, object]:
    return ProviderActionAccepted.model_validate(
        {
            "action_public_id": action.public_id,
            "action_version": action.version,
            "connection_public_id": action.connection_public_id,
            "accepted_connection_version": action.accepted_connection_version,
            "status": action.status,
            "event_path": (
                f"/api/organizations/{{organization_public_id}}/"
                f"provider-connection-actions/{action.public_id}/events"
            ),
        }
    ).model_dump(mode="json")


@router.post(
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}/actions",
    status_code=202,
    response_model=ProviderActionAccepted,
)
async def start_action(
    public_id: str,
    payload: ProviderConnectionActionCreate,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    if not bool(getattr(request.app.state, "provider_action_runner_available", False)):
        return _error(
            503,
            "provider.action_runtime_unavailable",
            "The provider action runtime is unavailable.",
            retryable=True,
        )
    connection_store = getattr(request.app.state, "provider_connection_store", None)
    connection = (
        connection_store.get(ctx.organization_id, public_id)
        if connection_store is not None
        else None
    )
    if connection is None:
        return _error(404, "provider.connection_not_found", "Not found.")
    if connection.version != payload.expected_version:
        return _error(
            409,
            "provider.connection_version_conflict",
            "The connection changed before this action.",
            current_version=connection.version,
        )
    action_policy_revision = "pdo.provider-action-policy.v1"
    profile = None
    if connection.connection_kind == "subscription_runtime":
        if not connection.runtime_profile_id:
            return _error(
                422,
                "provider.subscription_profile_mismatch",
                "The subscription runtime profile does not match this connection.",
            )
        runtime_registry = getattr(request.app.state, "subscription_runtime_registry", None)
        if runtime_registry is None:
            return _error(
                503,
                "provider.subscription_runtime_unavailable",
                "The subscription runtime registry is unavailable.",
                retryable=True,
            )
        profile = runtime_registry.get(connection.runtime_profile_id)
        if (
            profile is None
            or profile.provider_id != connection.provider_id
            or profile.auth_method_id != connection.auth_method_id
        ):
            return _error(
                422,
                "provider.subscription_profile_mismatch",
                "The subscription runtime profile does not match this connection.",
            )
        availability = runtime_registry.availability(connection.runtime_profile_id)
        if not availability.available:
            return _error(
                503,
                availability.reason_code or "provider.subscription_runtime_unavailable",
                "The configured subscription runtime is unavailable.",
                retryable=False,
            )
    elif payload.action != "verify":
        return _error(
            422,
            "provider.subscription_action_unsupported",
            "Login and logout require a provider-owned subscription runtime.",
        )

    runtime_revision = (
        profile.runtime_revision if profile is not None else "pdo.provider-verification.v1"
    )
    if payload.action == "verify" and payload.target is not None:
        if not connection.enabled:
            return _error(422, "provider.connection_disabled", "The connection is disabled.")
        if connection.provider_id != payload.target.provider_id:
            return _error(
                422,
                "provider.connection_target_mismatch",
                "The target does not belong to this connection provider.",
            )
        if payload.target.capability not in connection.capabilities:
            return _error(
                422,
                "provider.connection_capability_mismatch",
                "The connection does not provide this target capability.",
            )
        if connection.connection_kind in {"api", "gateway"} and not connection.secret_present:
            return _error(
                422,
                "provider.credential_unavailable",
                "The connection credential is not configured.",
            )
        catalog = _catalog(request)
        if isinstance(catalog, JSONResponse):
            return catalog
        try:
            descriptor = catalog.get_target(payload.target)
        except CatalogTargetNotFoundError:
            return _error(422, "provider.target_invalid", "The target is unavailable.")
        if not descriptor.adapters:
            return _error(422, "provider.target_not_packaged", "The target is not packaged.")
        try:
            adapter = select_catalog_adapter(
                descriptor,
                connection_kind=connection.connection_kind,
                auth_method_id=connection.auth_method_id,
                endpoint_profile_id=connection.endpoint_profile_id,
                runtime_profile_id=connection.runtime_profile_id,
            )
        except CatalogAdapterSelectionError as error:
            return _error(
                422,
                error.code,
                "The target is not compatible with this connection.",
            )
        if profile is not None and adapter.adapter_id != profile.adapter_id:
            return _error(
                422,
                "provider.subscription_target_incompatible",
                "The target is not compatible with this subscription runtime.",
            )
        policy_store = getattr(request.app.state, "provider_target_policy_store", None)
        policy = (
            policy_store.get(ctx.organization_id, descriptor.target_fingerprint)
            if policy_store is not None
            else None
        )
        if policy is None or not policy.enabled:
            return _error(422, "provider.target_disabled", "The target is not enabled.")
        if (
            policy.composition_revision != catalog.composition_revision()
            or policy.component_revision != descriptor.component_revision
        ):
            return _error(409, "provider.target_policy_stale", "The target policy is stale.")
        runtime_revision = adapter.runtime_revision
        action_policy_revision = policy_revision(policy)
    service: ProviderConnectionActionService | None = getattr(
        request.app.state,
        "provider_action_service",
        None,
    )
    if service is None:
        return _error(503, "provider.action_service_unavailable", "Actions are unavailable.")
    try:
        action = await service.start(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_public_id=public_id,
            request=payload,
            runtime_revision=runtime_revision,
            policy_revision=action_policy_revision,
        )
    except ActiveProviderActionError:
        return _error(409, "provider.action_active", "A provider action is already active.")
    accepted = _action_accepted(action)
    accepted["event_path"] = (
        f"/api/organizations/{ctx.organization_public_id}/"
        f"provider-connection-actions/{action.public_id}/events"
    )
    return JSONResponse(accepted, status_code=202, headers=_PRIVATE_HEADERS)


@router.post(
    "/api/organizations/{organization_public_id}/provider-connection-actions/"
    "{action_public_id}/cancel",
    status_code=202,
    response_model=ProviderActionAccepted,
)
async def cancel_action(
    action_public_id: str,
    payload: ProviderConnectionActionCancel,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = getattr(request.app.state, "provider_action_service", None)
    if service is None:
        return _error(503, "provider.action_service_unavailable", "Actions are unavailable.")
    try:
        action = await service.cancel(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            action_public_id=action_public_id,
            request=payload,
        )
    except ProviderActionNotFoundError:
        return _error(404, "provider.action_not_found", "Not found.")
    except ActionVersionError as error:
        return _error(
            409,
            "provider.action_version_conflict",
            "The action changed before cancellation.",
            current_version=error.current_version,
        )
    accepted = _action_accepted(action)
    accepted["event_path"] = (
        f"/api/organizations/{ctx.organization_public_id}/"
        f"provider-connection-actions/{action.public_id}/events"
    )
    return JSONResponse(accepted, status_code=202, headers=_PRIVATE_HEADERS)


@router.get(
    "/api/organizations/{organization_public_id}/provider-connection-actions/"
    "{action_public_id}/events"
)
def action_events(
    action_public_id: str,
    request: Request,
    cursor: Annotated[int, Query(ge=0)] = 0,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = getattr(request.app.state, "provider_action_service", None)
    store = getattr(request.app.state, "provider_action_store", None)
    if service is None or store is None:
        return _error(503, "provider.action_service_unavailable", "Actions are unavailable.")
    if store.get(ctx.organization_id, action_public_id) is None:
        return _error(404, "provider.action_not_found", "Not found.")

    async def stream():
        try:
            async for event in service.events(
                ctx.organization_id,
                action_public_id,
                cursor,
            ):
                payload = {
                    "sequence": event.sequence,
                    "action_version": event.action_version,
                    "event_type": event.event_type,
                    "payload": dict(event.payload),
                    "created_at": event.created_at.isoformat(),
                }
                yield (
                    f"id: {event.sequence}\n"
                    f"event: {event.event_type}\n"
                    f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"
                )
        except ProviderActionNotFoundError:
            return

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            **_PRIVATE_HEADERS,
            "X-Accel-Buffering": "no",
            "Content-Type": "text/event-stream; charset=utf-8",
        },
    )


@router.get(
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}/verifications",
    response_model=ProviderVerificationPage,
)
def list_verifications(
    public_id: str,
    request: Request,
    capability: Literal["llm", "stt", "tts"] | None = None,
    target_fingerprint: Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")] = None,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    connection_store = getattr(request.app.state, "provider_connection_store", None)
    if connection_store is None or connection_store.get(ctx.organization_id, public_id) is None:
        return _error(404, "provider.connection_not_found", "Not found.")
    service: ProviderVerificationService | None = getattr(
        request.app.state,
        "provider_verification_service",
        None,
    )
    if service is None:
        return _error(503, "provider.verification_unavailable", "Evidence is unavailable.")
    filter_hash = _cursor_filter("verifications", (public_id, capability, target_fingerprint))
    try:
        offset = _decode_cursor(cursor, "verifications", filter_hash)
    except ValueError:
        return _error(400, "provider.cursor_invalid", "The provider cursor is invalid.")
    values = tuple(
        record
        for record in service.list_for_connection(public_id)
        if record.organization_id == ctx.organization_id
        and (capability is None or record.capability == capability)
        and (target_fingerprint is None or record.target_fingerprint == target_fingerprint)
    )
    page = values[offset : offset + limit]
    next_offset = offset + len(page)
    payload = ProviderVerificationPage.model_validate(
        {
            "items": [
                {
                    **asdict(record),
                    "created_at": record.created_at.isoformat(),
                }
                for record in page
            ],
            "next_cursor": (
                _encode_cursor("verifications", filter_hash, next_offset)
                if next_offset < len(values)
                else None
            ),
        }
    ).model_dump(mode="json")
    return JSONResponse(
        payload,
        headers=_PRIVATE_HEADERS,
    )


@router.put(
    "/api/organizations/{organization_public_id}/provider-target-policies",
    response_model=CatalogTargetPolicyView,
)
def set_target_policy(
    payload: CatalogTargetPolicyUpdate,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service: ProviderTargetPolicyService | None = getattr(
        request.app.state,
        "provider_target_policy_service",
        None,
    )
    if service is None:
        return _error(503, "provider.target_policy_unavailable", "Target policy is unavailable.")
    try:
        policy = service.set_enabled(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            request=payload,
        )
    except TargetPolicyVersionError as error:
        return _error(
            409,
            "provider.target_policy_version_conflict",
            "The target policy changed before this update.",
            current_version=error.current_version,
        )
    except TargetPolicyNotFoundError:
        return _error(422, "provider.target_invalid", "The target is unavailable.")
    value = CatalogTargetPolicyView.model_validate(
        {
            **asdict(policy),
            "target": policy.target.model_dump(mode="json", exclude_none=True),
            "created_at": policy.created_at.isoformat(),
            "updated_at": policy.updated_at.isoformat(),
        }
    ).model_dump(mode="json")
    return JSONResponse(
        value,
        headers=_PRIVATE_HEADERS,
    )
