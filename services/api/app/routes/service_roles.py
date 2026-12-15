"""Owner-managed finite PDO Service Role assignments."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from app.auth.tenancy import OrganizationContext, resolve_organization_context
from app.provider_resolution import (
    ProviderConnectionResolver,
    ProviderResolutionError,
    ResolverContext,
)
from app.schemas.provider_connections import (
    ServiceRoleAssignmentUpdate,
    ServiceRoleAssignmentView,
    ServiceRoleDefinitionView,
    ServiceRolePage,
)
from app.service_roles import (
    RoleEligibilityError,
    ServiceRoleAssignment,
    ServiceRoleAssignmentService,
    ServiceRoleDefinition,
    ServiceRoleVersionError,
    UnknownServiceRoleError,
)


router = APIRouter(tags=["service-roles"])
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
            "Only the organization owner can manage Service Roles.",
        )
    return None


def _service(request: Request) -> ServiceRoleAssignmentService | JSONResponse:
    service = getattr(request.app.state, "service_role_assignment_service", None)
    if service is None:
        return _error(
            503,
            "provider.service_roles_unavailable",
            "Service Roles are unavailable.",
            retryable=True,
        )
    return service


def _thaw(value: object) -> object:
    if isinstance(value, Mapping | MappingProxyType):
        return {str(key): _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [_thaw(item) for item in value]
    return value


def _definition(definition: ServiceRoleDefinition) -> dict[str, object]:
    return ServiceRoleDefinitionView.model_validate(
        {
            "role_id": definition.role_id,
            "display_name": definition.display_name,
            "purpose": definition.purpose,
            "consumers": list(definition.consumers),
            "capability": definition.capability,
            "required_readiness": definition.required_readiness,
            "behavior_profile_id": definition.behavior_profile_id,
            "settings_schema": _thaw(definition.settings_schema),
            "definition_revision": definition.definition_revision,
        }
    ).model_dump(mode="json", exclude_none=True)


def _assignment(assignment: ServiceRoleAssignment) -> dict[str, object]:
    return ServiceRoleAssignmentView.model_validate(
        {
            "organization_id": assignment.organization_id,
            "role_id": assignment.role_id,
            "connection_public_id": assignment.connection_public_id,
            "connection_version": assignment.connection_version,
            "target": assignment.target.model_dump(mode="json", exclude_none=True),
            "target_fingerprint": assignment.target_fingerprint,
            "settings": _thaw(assignment.settings),
            "definition_revision": assignment.definition_revision,
            "catalog_composition_revision": assignment.catalog_composition_revision,
            "descriptor_revision": assignment.descriptor_revision,
            "policy_version": assignment.policy_version,
            "source_verification_public_id": assignment.source_verification_public_id,
            "version": assignment.version,
            "normalized_manifest": _thaw(assignment.normalized_manifest),
            "created_at": assignment.created_at.isoformat(),
            "updated_at": assignment.updated_at.isoformat(),
        }
    ).model_dump(mode="json")


def _resolution_projection(
    request: Request,
    ctx: OrganizationContext,
    definition: ServiceRoleDefinition,
    assignment: ServiceRoleAssignment | None,
) -> dict[str, object]:
    if assignment is None:
        return {
            "eligible": False,
            "reason_codes": ["provider.service_role_unassigned"],
        }
    resolver: ProviderConnectionResolver | None = getattr(
        request.app.state,
        "provider_connection_resolver",
        None,
    )
    if resolver is None:
        return {
            "eligible": False,
            "reason_codes": ["provider.resolver_unavailable"],
        }
    if definition.capability == "llm":
        purpose = "voice.session"
        harness_id = "provider-chat"
    elif definition.capability == "stt":
        purpose = "speech.construct"
        harness_id = "pipecat-stt"
    else:
        purpose = "speech.construct"
        harness_id = "pipecat-tts"
    try:
        binding = resolver.resolve_service_role(
            ResolverContext(
                organization_id=ctx.organization_id,
                user_id=ctx.user_id,
                purpose=purpose,  # type: ignore[arg-type]
                harness_id=harness_id,
                expected_service_role_assignment_version=assignment.version,
            ),
            definition.role_id,
        )
    except ProviderResolutionError as error:
        return {
            "eligible": False,
            "reason_codes": [error.code],
            "retryable": error.retryable,
        }
    return {
        "eligible": True,
        "reason_codes": [],
        "definition_revision": binding.definition_revision,
        "assignment_version": binding.assignment_version,
    }


@router.get(
    "/api/organizations/{organization_public_id}/service-roles",
    response_model=ServiceRolePage,
)
def list_service_roles(
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = _service(request)
    if isinstance(service, JSONResponse):
        return service
    values = service.list(organization_id=ctx.organization_id)
    payload = ServiceRolePage.model_validate(
        {
            "items": [
                {
                    "definition": _definition(view.definition),
                    "assignment": (
                        _assignment(view.assignment) if view.assignment is not None else None
                    ),
                    "resolution": _resolution_projection(
                        request,
                        ctx,
                        view.definition,
                        view.assignment,
                    ),
                }
                for view in values
            ]
        }
    ).model_dump(mode="json")
    for item in payload["items"]:
        if item["resolution"].get("retryable") is None:
            item["resolution"].pop("retryable", None)
        if "assignment" not in item:
            item["assignment"] = None
    return JSONResponse(
        payload,
        headers=_PRIVATE_HEADERS,
    )


@router.put(
    "/api/organizations/{organization_public_id}/service-roles/{role_id}/assignment",
    response_model=ServiceRoleAssignmentView,
)
def assign_service_role(
    role_id: str,
    payload: ServiceRoleAssignmentUpdate,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = _service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        assignment = service.assign(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            role_id=role_id,
            request=payload,
        )
    except UnknownServiceRoleError:
        return _error(404, "provider.service_role_not_found", "Not found.")
    except ServiceRoleVersionError as error:
        return _error(
            409,
            "provider.service_role_version_conflict",
            "The Service Role assignment changed before this update.",
            current_version=error.current_version,
        )
    except RoleEligibilityError:
        return _error(
            422,
            "provider.service_role_target_ineligible",
            "The selected target does not meet the Service Role requirements.",
        )
    return JSONResponse(_assignment(assignment), headers=_PRIVATE_HEADERS)


@router.delete(
    "/api/organizations/{organization_public_id}/service-roles/{role_id}/assignment",
    status_code=204,
)
def clear_service_role(
    role_id: str,
    request: Request,
    expected_version: int = Query(gt=0),
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    denied = _owner(ctx)
    if denied is not None:
        return denied
    service = _service(request)
    if isinstance(service, JSONResponse):
        return service
    try:
        service.clear(
            organization_id=ctx.organization_id,
            role_id=role_id,
            expected_version=expected_version,
        )
    except UnknownServiceRoleError:
        return _error(404, "provider.service_role_not_found", "Not found.")
    except ServiceRoleVersionError as error:
        return _error(
            409,
            "provider.service_role_version_conflict",
            "The Service Role assignment changed before this deletion.",
            current_version=error.current_version,
        )
    return Response(status_code=204, headers=_PRIVATE_HEADERS)
