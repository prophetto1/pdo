"""Workspace file route registration (Changes/Code/Files docks)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.auth.local_runtime import require_local_runtime_session


router = APIRouter()
_registered = False


def register_routes(main_module) -> None:
    global _registered
    if _registered:
        return
    # Host filesystem reads/writes are platform-operator only (SEC-006 / PLAN-TERM-001 family).
    _op = [Depends(require_local_runtime_session)]
    router.add_api_route(
        "/api/workspace/tree", main_module.get_workspace_tree, methods=["GET"], dependencies=_op
    )
    router.add_api_route(
        "/api/workspace/changes",
        main_module.get_workspace_changes,
        methods=["GET"],
        dependencies=_op,
    )
    router.add_api_route(
        "/api/workspace/file", main_module.get_workspace_file, methods=["GET"], dependencies=_op
    )
    router.add_api_route(
        "/api/workspace/file",
        main_module.save_workspace_file,
        methods=["PUT"],
        dependencies=_op,
    )
    router.add_api_route(
        "/api/workspace/diff", main_module.get_workspace_diff, methods=["GET"], dependencies=_op
    )
    router.add_api_route(
        "/api/workspace/diff-document",
        main_module.get_workspace_diff_document,
        methods=["GET"],
        dependencies=_op,
    )
    _registered = True
