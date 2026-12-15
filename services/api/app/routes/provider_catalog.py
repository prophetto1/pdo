"""Authenticated organization-scoped provider catalog projections."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from app.auth.tenancy import OrganizationContext, resolve_organization_context
from app.provider_catalog import (
    CatalogCursorError,
    CatalogQuery,
    CatalogTargetDescriptor,
    CatalogTargetNotFoundError,
    ProviderCatalogService,
)
from app.provider_connections import ProviderConnection
from app.provider_target_policies import CatalogTargetPolicy
from app.provider_verification import ProviderReadiness
from app.schemas.provider_catalog import LlmModelDescriptor
from app.schemas.provider_connections import (
    CatalogPageResponse,
    CatalogTargetSummary,
    LlmModelDetailView,
    ProviderSummaryView,
)


router = APIRouter(tags=["provider-catalog"])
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
) -> JSONResponse:
    return JSONResponse(
        {
            "code": code,
            "message": message,
            "retryable": retryable,
        },
        status_code=status_code,
        headers=_PRIVATE_HEADERS,
    )


def _catalog(request: Request) -> ProviderCatalogService | JSONResponse:
    catalog = getattr(request.app.state, "provider_catalog_service", None)
    enabled = bool(getattr(request.app.state, "provider_catalog_enabled", False))
    if catalog is None:
        return _error(
            503,
            "provider.catalog_unavailable",
            "The provider catalog is unavailable.",
            retryable=True,
        )
    if not enabled:
        return _error(
            503,
            "provider.catalog_disabled",
            "The provider catalog is disabled.",
            retryable=False,
        )
    return catalog


def _etag_response(
    request: Request,
    payload: dict[str, object],
    revision: str,
    *,
    status_code: int = 200,
) -> Response:
    etag = f'"{revision}"'
    headers = {**_PRIVATE_HEADERS, "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return JSONResponse(payload, status_code=status_code, headers=headers)


def _connections(request: Request, organization_id: str) -> tuple[ProviderConnection, ...]:
    store = getattr(request.app.state, "provider_connection_store", None)
    return store.list(organization_id) if store is not None else ()


def _policy(
    request: Request,
    organization_id: str,
    descriptor: CatalogTargetDescriptor,
) -> CatalogTargetPolicy | None:
    store = getattr(request.app.state, "provider_target_policy_store", None)
    if store is None:
        return None
    return store.get(organization_id, descriptor.target_fingerprint)


def _readiness(
    request: Request,
    connection: ProviderConnection,
    descriptor: CatalogTargetDescriptor,
) -> ProviderReadiness | None:
    projection = getattr(request.app.state, "provider_readiness_projection", None)
    if projection is None:
        return None
    try:
        return projection(connection, descriptor.target)
    except (LookupError, ValueError):
        return None


def _connection_summary(connection: ProviderConnection) -> dict[str, object]:
    from app.schemas.provider_connections import ProviderConnectionSummary

    return ProviderConnectionSummary.model_validate(connection.safe_dict()).model_dump(mode="json")


def _provider_summary(
    provider,
    connections: tuple[ProviderConnection, ...],
) -> dict[str, object]:
    matching = tuple(item for item in connections if item.provider_id == provider.provider_id)
    value = provider.model_dump(mode="json", exclude_none=True)
    value["availability"] = {
        "configured": bool(matching),
        "connected": any(item.enabled and item.status == "connected" for item in matching),
        "connection_count": len(matching),
        "reason_codes": ([] if matching else ["connection_not_configured"]),
    }
    return ProviderSummaryView.model_validate(value).model_dump(mode="json", exclude_none=True)


def _target_summary(
    request: Request,
    ctx: OrganizationContext,
    descriptor: CatalogTargetDescriptor,
    connections: tuple[ProviderConnection, ...],
) -> dict[str, object]:
    policy = _policy(request, ctx.organization_id, descriptor)
    compatible = tuple(
        connection
        for connection in connections
        if connection.provider_id == descriptor.target.provider_id
        and descriptor.target.capability in connection.capabilities
    )
    readiness = tuple(
        item
        for item in (_readiness(request, connection, descriptor) for connection in compatible)
        if item is not None
    )
    value = {
        "target": descriptor.target.model_dump(mode="json", exclude_none=True),
        "target_fingerprint": descriptor.target_fingerprint,
        "descriptor": dict(descriptor.descriptor),
        "descriptor_revision": descriptor.descriptor_revision,
        "cataloged": True,
        "packaged": descriptor.packaged,
        "adapters": [
            adapter.model_dump(mode="json", exclude_none=True) for adapter in descriptor.adapters
        ],
        "policy": (
            {
                "enabled": policy.enabled,
                "version": policy.version,
                "composition_revision": policy.composition_revision,
                "component_revision": policy.component_revision,
            }
            if policy is not None
            else None
        ),
        "connections": [_connection_summary(item) for item in compatible],
        "readiness": {
            "runtime_verified": any(item.runtime_verified for item in readiness),
            "voice_verified": any(item.voice_verified for item in readiness),
            "reason_codes": sorted({reason for item in readiness for reason in item.reason_codes}),
        },
    }
    result = CatalogTargetSummary.model_validate(value).model_dump(mode="json", exclude_none=True)
    result["policy"] = value["policy"]
    return result


def _page_payload(page, items: list[object]) -> dict[str, object]:
    return {
        "items": items,
        "next_cursor": page.next_cursor,
        "composition_revision": page.composition_revision,
        "component_revisions": dict(page.component_revisions),
    }


@router.get(
    "/api/organizations/{organization_public_id}/provider-catalog/providers",
    response_model=CatalogPageResponse[ProviderSummaryView],
)
def list_providers(
    request: Request,
    capability: Literal["llm", "stt", "tts"] | None = None,
    query: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    catalog = _catalog(request)
    if isinstance(catalog, JSONResponse):
        return catalog
    try:
        page = catalog.list_providers(
            CatalogQuery(
                capability=capability,
                query=query,
                cursor=cursor,
                limit=limit,
            )
        )
    except (CatalogCursorError, ValueError):
        return _error(400, "provider.catalog_cursor_invalid", "The catalog cursor is invalid.")
    connections = _connections(request, ctx.organization_id)
    payload = (
        CatalogPageResponse[ProviderSummaryView]
        .model_validate(
            _page_payload(
                page,
                [_provider_summary(provider, connections) for provider in page.items],
            )
        )
        .model_dump(mode="json")
    )
    return _etag_response(
        request,
        payload,
        page.composition_revision,
    )


@router.get(
    "/api/organizations/{organization_public_id}/provider-catalog/targets",
    response_model=CatalogPageResponse[CatalogTargetSummary],
)
def list_targets(
    request: Request,
    capability: Literal["llm", "stt", "tts"],
    provider_id: Annotated[str | None, Query(max_length=128)] = None,
    query: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    catalog = _catalog(request)
    if isinstance(catalog, JSONResponse):
        return catalog
    try:
        page = catalog.list_targets(
            CatalogQuery(
                capability=capability,
                provider_id=provider_id,
                query=query,
                cursor=cursor,
                limit=limit,
            )
        )
    except (CatalogCursorError, ValueError):
        return _error(400, "provider.catalog_cursor_invalid", "The catalog cursor is invalid.")
    connections = _connections(request, ctx.organization_id)
    payload = (
        CatalogPageResponse[CatalogTargetSummary]
        .model_validate(
            _page_payload(
                page,
                [
                    _target_summary(request, ctx, descriptor, connections)
                    for descriptor in page.items
                ],
            )
        )
        .model_dump(mode="json")
    )
    return _etag_response(
        request,
        payload,
        page.composition_revision,
    )


@router.get(
    "/api/organizations/{organization_public_id}/provider-catalog/llm-models",
    response_model=CatalogPageResponse[LlmModelDescriptor],
)
def list_llm_models(
    request: Request,
    provider_id: Annotated[str, Query(min_length=1, max_length=128)],
    query: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    del ctx
    catalog = _catalog(request)
    if isinstance(catalog, JSONResponse):
        return catalog
    try:
        page = catalog.list_llm_models(
            CatalogQuery(
                capability="llm",
                provider_id=provider_id,
                query=query,
                cursor=cursor,
                limit=limit,
            )
        )
    except (CatalogCursorError, ValueError):
        return _error(400, "provider.catalog_cursor_invalid", "The catalog cursor is invalid.")
    payload = (
        CatalogPageResponse[LlmModelDescriptor]
        .model_validate(
            _page_payload(
                page,
                [item.model_dump(mode="json", exclude_none=True) for item in page.items],
            )
        )
        .model_dump(mode="json", exclude_none=True)
    )
    return _etag_response(
        request,
        payload,
        page.composition_revision,
    )


@router.get(
    "/api/organizations/{organization_public_id}/provider-catalog/llm-model",
    response_model=LlmModelDetailView,
)
def get_llm_model(
    request: Request,
    provider_id: Annotated[str, Query(min_length=1, max_length=128)],
    model_id: Annotated[str, Query(min_length=1, max_length=512)],
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    del ctx
    catalog = _catalog(request)
    if isinstance(catalog, JSONResponse):
        return catalog
    try:
        model = catalog.get_llm_model(provider_id, model_id)
    except CatalogTargetNotFoundError:
        return _error(404, "provider.catalog_model_not_found", "Not found.")
    payload = model.model_dump(mode="json", exclude_none=True)
    payload["composition_revision"] = catalog.composition_revision()
    return _etag_response(
        request,
        LlmModelDetailView.model_validate(payload).model_dump(mode="json", exclude_none=True),
        catalog.composition_revision(),
    )
