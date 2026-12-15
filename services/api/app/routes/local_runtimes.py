"""Project-scoped enrollment, inventory, and revocation for local runtimes."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from app.auth.session_transport import verify_csrf
from app.auth.tenancy import (
    ProjectContext,
    require_project_write_role,
    resolve_project_context,
)
from app.endpoint_contract_registry import EndpointContract, define_endpoint_contract
from app.local_runtime_bindings import (
    BindingNotFoundError,
    BindingView,
    InvalidLocalRuntimeInputError,
    LocalRuntimeBindingService,
)
from app.local_runtime_config import LocalRuntimeSettings
from app.local_runtime_gateway.frames import STALE_AFTER_SECONDS
from app.schemas.local_runtimes import (
    LocalRuntimeBindingListResponse,
    LocalRuntimeBindingResponse,
    LocalRuntimeEnrollmentResponse,
    LocalRuntimeRevokeRequest,
)


router = APIRouter(tags=["local-runtimes"])
from app.routes.runtime_protocol import router as runtime_protocol_router  # noqa: E402

router.include_router(runtime_protocol_router)
_BASE = (
    "/api/organizations/{organization_public_id}/projects/{project_public_id}"
)


for _contract in (
    EndpointContract(
        method="POST",
        path=f"{_BASE}/local-runtime-enrollments",
        auth="user-session",
        proxy="api",
        surface="agent-runtime",
        scope="project",
        canonical_status="canonical",
        data_owner="local_runtime_enrollments",
        tenant_param="organization_public_id",
        project_param="project_public_id",
        request_model="none",
        response_model="LocalRuntimeEnrollmentResponse",
    ),
    EndpointContract(
        method="GET",
        path=f"{_BASE}/local-runtime-bindings",
        auth="user-session",
        proxy="api",
        surface="agent-runtime",
        scope="project",
        canonical_status="canonical",
        data_owner="local_runtime_bindings",
        tenant_param="organization_public_id",
        project_param="project_public_id",
        request_model="none",
        response_model="LocalRuntimeBindingListResponse",
    ),
    EndpointContract(
        method="DELETE",
        path=f"{_BASE}/local-runtime-bindings/{{binding_public_id}}",
        auth="user-session",
        proxy="api",
        surface="agent-runtime",
        scope="project",
        canonical_status="canonical",
        data_owner="local_runtime_bindings",
        tenant_param="organization_public_id",
        project_param="project_public_id",
        request_model="LocalRuntimeRevokeRequest",
        response_model="LocalRuntimeBindingResponse",
    ),
):
    define_endpoint_contract(_contract)


def _error(status_code: int, code: str, message: str, *, retryable: bool = False) -> JSONResponse:
    return JSONResponse(
        {"code": code, "message": message, "retryable": retryable},
        status_code=status_code,
        headers={"Cache-Control": "private, no-store", "Vary": "Cookie"},
    )


def _can_manage(ctx: ProjectContext) -> bool:
    return ctx.project_membership_role in {"owner", "editor"}


def _require_editor(request: Request, ctx: ProjectContext) -> None:
    require_project_write_role(request, ctx.project_membership_role)


def _settings(request: Request) -> LocalRuntimeSettings | None:
    configured = getattr(request.app.state, "local_runtime_settings", None)
    if isinstance(configured, LocalRuntimeSettings):
        return configured
    try:
        return LocalRuntimeSettings.from_config(
            getattr(request.app.state, "pdo_config", {})
        )
    except ValueError:
        return None


def _service(request: Request) -> LocalRuntimeBindingService | JSONResponse:
    store = getattr(request.app.state, "local_runtime_binding_store", None)
    if store is None:
        return _error(
            503,
            "local_runtime.binding_store_unavailable",
            "The local runtime binding store is unavailable.",
            retryable=True,
        )
    return LocalRuntimeBindingService(store)


def _binding_response(binding: BindingView) -> LocalRuntimeBindingResponse:
    return LocalRuntimeBindingResponse(
        binding_id=binding.binding_public_id,
        installation_id=binding.installation_id,
        machine_label=binding.machine_label,
        runtime_platform=binding.runtime_platform,
        runtime_version=binding.runtime_version,
        protocol_version=binding.protocol_version,
        capabilities=binding.capabilities,
        status=binding.status,
        last_connected_at=binding.last_connected_at,
        last_seen_at=binding.last_seen_at,
        last_disconnected_at=binding.last_disconnected_at,
        revoked_at=binding.revoked_at,
        created_at=binding.created_at,
    )


def _iso_z(value) -> str:
    normalized = value.astimezone(UTC).isoformat()
    return normalized.removesuffix("+00:00") + "Z"


@router.post(
    f"{_BASE}/local-runtime-enrollments",
    status_code=status.HTTP_201_CREATED,
    response_model=LocalRuntimeEnrollmentResponse,
)
def create_local_runtime_enrollment(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_editor(request, ctx)
    settings = _settings(request)
    if settings is None:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "local_runtime.configuration_invalid",
                "message": "The local runtime gateway configuration is invalid.",
            },
        )
    if settings.public_target is None and settings.runtime_base_url is None:
        return _error(
            503,
            "local_runtime.public_target_unavailable",
            "The local runtime public gRPC target is not configured.",
            retryable=True,
        )
    verify_csrf(request)
    service = _service(request)
    if isinstance(service, JSONResponse):
        return service
    grant = service.create_enrollment(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        actor_user_id=ctx.user_id,
    )
    validated = LocalRuntimeEnrollmentResponse(
        enrollment_id=grant.enrollment_public_id,
        enrollment_secret=grant.enrollment_secret,
        expires_at=grant.expires_at,
        grpc_target=settings.public_target,
        protocol_version=1 if settings.public_target is not None else None,
        runtime_base_url=settings.runtime_base_url,
        runtime_protocol_version=2 if settings.runtime_base_url is not None else None,
    )
    payload: dict[str, object] = {
        "enrollment_id": validated.enrollment_id,
        "enrollment_secret": validated.enrollment_secret.get_secret_value(),
        "expires_at": _iso_z(validated.expires_at),
    }
    if validated.grpc_target is not None:
        payload["grpc_target"] = validated.grpc_target
        payload["protocol_version"] = validated.protocol_version
    if validated.runtime_base_url is not None:
        payload["runtime_base_url"] = validated.runtime_base_url
        payload["runtime_protocol_version"] = validated.runtime_protocol_version
    return JSONResponse(
        payload,
        status_code=status.HTTP_201_CREATED,
        headers={"Cache-Control": "private, no-store", "Vary": "Cookie"},
    )


@router.get(
    f"{_BASE}/local-runtime-bindings",
    response_model=LocalRuntimeBindingListResponse,
)
def list_local_runtime_bindings(
    request: Request,
    response: Response,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    service = _service(request)
    if isinstance(service, JSONResponse):
        return service
    settings = _settings(request)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    return LocalRuntimeBindingListResponse(
        items=tuple(
            _binding_response(binding)
            for binding in service.list_bindings(
                organization_id=ctx.organization_id,
                project_id=ctx.project_id,
            )
        ),
        can_manage=_can_manage(ctx),
        enrollment_available=settings is not None and (settings.public_target is not None or settings.runtime_base_url is not None),
        allow_insecure_loopback=settings is not None and settings.allow_insecure_loopback,
        observed_at=datetime.now(UTC),
        stale_after_seconds=STALE_AFTER_SECONDS,
    )


@router.delete(
    f"{_BASE}/local-runtime-bindings/{{binding_public_id}}",
    response_model=LocalRuntimeBindingResponse,
)
def revoke_local_runtime_binding(
    binding_public_id: str,
    payload: LocalRuntimeRevokeRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_editor(request, ctx)
    verify_csrf(request)
    service = _service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        binding = service.revoke_binding(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            binding_public_id=binding_public_id,
            actor_user_id=ctx.user_id,
            reason=payload.reason,
        )
    except BindingNotFoundError as error:
        raise HTTPException(status_code=404, detail="not found") from error
    except InvalidLocalRuntimeInputError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return _binding_response(binding)
