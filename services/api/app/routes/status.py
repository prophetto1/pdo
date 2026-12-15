"""Status and settings route registration."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.auth.local_runtime import require_local_runtime_session
from app.pydantic_contracts import PydanticContractStatus


router = APIRouter()
_registered = False


def register_routes(main_module) -> None:
    global _registered
    if _registered:
        return
    # Runtime port metadata is intentionally public; the browser uses it to
    # verify the app/API/MCP topology without exposing the session token.
    router.add_api_route("/healthz", main_module.healthz, methods=["GET"])
    router.add_api_route(
        "/schemas/pydantic/status",
        main_module.get_pydantic_contract_status,
        methods=["GET"],
        response_model=PydanticContractStatus,
    )
    router.add_api_route(
        "/schemas/endpoint-contracts/status",
        main_module.get_endpoint_contract_status,
        methods=["GET"],
    )
    router.add_api_route(
        "/observability/endpoints",
        main_module.get_observed_endpoints,
        methods=["GET"],
        dependencies=[Depends(require_local_runtime_session)],
    )
    router.add_api_route(
        "/observability/status",
        main_module.get_observability_status,
        methods=["GET"],
        dependencies=[Depends(require_local_runtime_session)],
    )
    router.add_api_route(
        "/observability/traces",
        main_module.get_observability_traces,
        methods=["GET"],
        dependencies=[Depends(require_local_runtime_session)],
    )
    router.add_api_route(
        "/observability/metrics",
        main_module.get_observability_metrics,
        methods=["GET"],
        dependencies=[Depends(require_local_runtime_session)],
    )
    router.add_api_route(
        "/observability/health",
        main_module.get_observability_health,
        methods=["GET"],
        dependencies=[Depends(require_local_runtime_session)],
    )
    router.add_api_route("/api/status", main_module.get_status, methods=["GET"])
    router.add_api_route("/api/runtime/ports", main_module.get_runtime_ports, methods=["GET"])
    router.add_api_route("/api/settings", main_module.get_settings, methods=["GET"])
    router.add_api_route("/api/settings", main_module.patch_settings, methods=["PATCH"])
    router.add_api_route("/api/themes", main_module.get_themes, methods=["GET"])
    router.add_api_route("/api/version_check", main_module.version_check, methods=["GET"])
    _registered = True
