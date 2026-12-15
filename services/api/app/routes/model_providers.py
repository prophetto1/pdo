"""Model provider route registration."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.auth.local_runtime import require_local_runtime_session


router = APIRouter()
_registered = False


def register_routes(main_module) -> None:
    global _registered
    if _registered:
        return
    operator_only = [Depends(require_local_runtime_session)]
    router.add_api_route(
        "/api/model-providers",
        main_module.get_model_providers,
        methods=["GET"],
        deprecated=True,
    )
    router.add_api_route(
        "/api/model-providers",
        main_module.create_model_provider,
        methods=["POST"],
        dependencies=operator_only,
        deprecated=True,
    )
    router.add_api_route(
        "/api/model-providers/{provider_id}",
        main_module.get_model_provider,
        methods=["GET"],
        deprecated=True,
    )
    router.add_api_route(
        "/api/model-providers/{provider_id}",
        main_module.update_model_provider,
        methods=["PATCH"],
        dependencies=operator_only,
        deprecated=True,
    )
    router.add_api_route(
        "/api/model-providers/{provider_id}",
        main_module.delete_model_provider,
        methods=["DELETE"],
        dependencies=operator_only,
        deprecated=True,
    )
    _registered = True
