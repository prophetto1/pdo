from __future__ import annotations

import importlib

import pytest
from fastapi.routing import APIRoute


def _route_module():
    try:
        return importlib.import_module("app.routes.repository_inspector")
    except ModuleNotFoundError as exc:
        pytest.fail(f"Repository Inspector route module is missing ({exc})")


def test_repository_inspector_router_has_exact_first_slice_surface() -> None:
    module = _route_module()
    router = getattr(module, "router", None)
    assert router is not None, "Repository Inspector router is not implemented"
    actual = {
        (method, route.path)
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods or set()
        if method in {"GET", "POST"}
    }
    assert actual == {
        ("GET", "/catalog"),
        ("GET", "/runs"),
        ("POST", "/runs"),
        ("GET", "/runs/{run_id}"),
        ("POST", "/runs/{run_id}/cancel"),
        ("GET", "/runs/{run_id}/groups"),
        ("GET", "/runs/{run_id}/occurrences"),
    }


def test_repository_inspector_router_does_not_expose_artifact_or_export_routes() -> None:
    module = _route_module()
    router = getattr(module, "router", None)
    assert router is not None
    paths = {route.path for route in router.routes if isinstance(route, APIRoute)}
    assert not any("artifact" in path or "export" in path for path in paths)


def test_repository_inspector_surface_is_exactly_scoped_and_typed() -> None:
    from app.endpoint_contract_registry import contract_for

    prefix = (
        "/api/o/{organization_public_id}/projects/{project_public_id}"
        "/conversations/{session_hash}/workspace/inspections"
    )
    expected = {
        ("GET", f"{prefix}/catalog"): ("none", "RepositoryInspectorCatalogResponse"),
        ("GET", f"{prefix}/runs"): ("none", "RepositoryInspectorRunListResponse"),
        ("POST", f"{prefix}/runs"): (
            "RepositoryInspectorRunRequest",
            "RepositoryInspectorRunAcceptedResponse",
        ),
        ("GET", f"{prefix}/runs/{{run_id}}"): (
            "none",
            "RepositoryInspectorRunDetailResponse",
        ),
        ("POST", f"{prefix}/runs/{{run_id}}/cancel"): (
            "RepositoryInspectorCancelRequest",
            "RepositoryInspectorRunDetailResponse",
        ),
        ("GET", f"{prefix}/runs/{{run_id}}/groups"): (
            "none",
            "RepositoryInspectorGroupListResponse",
        ),
        ("GET", f"{prefix}/runs/{{run_id}}/occurrences"): (
            "none",
            "RepositoryInspectorOccurrenceListResponse",
        ),
    }

    for key, models in expected.items():
        contract = contract_for(*key)
        assert contract is not None, key
        assert contract.auth == "platform-operator"
        assert contract.scope == "organization_project_session"
        assert contract.canonical_status == "canonical"
        assert contract.tenant_param == "organization_public_id"
        assert contract.project_param == "project_public_id"
        assert contract.session_param == "session_hash"
        assert contract.data_owner == (
            ".pdo repository artifacts + exact project repository binding"
        )
        assert (contract.request_model, contract.response_model) == models
