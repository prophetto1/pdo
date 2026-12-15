"""Endpoint contract registry gates (plan: sim-style endpoint contract, Tasks 1-3).

The fixture `fixtures/endpoint_route_inventory.txt` is the canonical route
inventory (one "METHOD /path" line per safe route). These tests enforce:
drift-lock between fixture and live app, exactly one explicit contract per
route (no orphans), and the canonical URL rules for public
organization/project identifiers.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.routing import APIRoute  # noqa: E402

from app import main as api_main  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "endpoint_route_inventory.txt"

SAFE_METHODS = {"DELETE", "GET", "PATCH", "POST", "PUT"}
DOC_PREFIXES = ("/openapi", "/docs", "/redoc")


def _live_routes() -> set[tuple[str, str]]:
    routes: set[tuple[str, str]] = set()
    for route in api_main.app.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.path.startswith(DOC_PREFIXES):
            continue
        for method in route.methods or set():
            if method in SAFE_METHODS:
                routes.add((method, route.path))
    return routes


def _fixture_routes() -> set[tuple[str, str]]:
    routes: set[tuple[str, str]] = set()
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        method, path = line.split(" ", 1)
        routes.add((method, path))
    return routes


def test_fixture_matches_live_routes() -> None:
    live = _live_routes()
    fixture = _fixture_routes()
    missing_from_fixture = sorted(live - fixture)
    gone_from_app = sorted(fixture - live)
    assert not missing_from_fixture, (
        "Routes exist without inventory entries (add contract + fixture line): "
        f"{missing_from_fixture}"
    )
    assert not gone_from_app, (
        f"Fixture lists routes the app no longer serves: {gone_from_app}"
    )


def test_every_route_has_exactly_one_contract() -> None:
    from app.endpoint_contract_registry import all_contracts, contract_for

    live = _live_routes()
    uncontracted = sorted(
        (m, p) for (m, p) in live if contract_for(m, p) is None
    )
    assert not uncontracted, f"Routes without an endpoint contract: {uncontracted}"

    orphans = sorted(
        (c.method, c.path) for c in all_contracts() if (c.method, c.path) not in live
    )
    assert not orphans, f"Contracts registered for routes that do not exist: {orphans}"

    keys = [(c.method, c.path) for c in all_contracts()]
    assert len(keys) == len(set(keys)), "Duplicate (method, path) contract entries"


def test_local_owner_setup_routes_are_public_internal_identity_contracts() -> None:
    from app.endpoint_contract_registry import contract_for

    for method, path in (
        ("GET", "/auth/local-owner/setup-status"),
        ("POST", "/auth/local-owner/setup"),
    ):
        contract = contract_for(method, path)
        assert contract is not None
        assert contract.auth == "public"
        assert contract.surface == "identity"
        assert contract.scope == "user"
        assert contract.canonical_status == "internal"


def test_local_runtime_administration_is_exactly_project_scoped_and_typed() -> None:
    from app.endpoint_contract_registry import contract_for

    prefix = (
        "/api/organizations/{organization_public_id}/projects/{project_public_id}"
    )
    expected = {
        ("POST", f"{prefix}/local-runtime-enrollments"): (
            "none",
            "LocalRuntimeEnrollmentResponse",
        ),
        ("GET", f"{prefix}/local-runtime-bindings"): (
            "none",
            "LocalRuntimeBindingListResponse",
        ),
        ("DELETE", f"{prefix}/local-runtime-bindings/{{binding_public_id}}"): (
            "LocalRuntimeRevokeRequest",
            "LocalRuntimeBindingResponse",
        ),
    }
    for key, models in expected.items():
        contract = contract_for(*key)
        assert contract is not None, key
        assert contract.auth == "user-session"
        assert contract.proxy == "api"
        assert contract.surface == "agent-runtime"
        assert contract.scope == "project"
        assert contract.canonical_status == "canonical"
        assert contract.tenant_param == "organization_public_id"
        assert contract.project_param == "project_public_id"
        assert contract.session_param is None
        assert (contract.request_model, contract.response_model) == models


def test_project_workspace_mutation_surface_is_exactly_scoped_and_typed() -> None:
    from app.endpoint_contract_registry import contract_for

    prefix = (
        "/api/o/{organization_public_id}/projects/{project_public_id}"
        "/conversations/{session_hash}/workspace"
    )
    expected = {
        ("GET", f"{prefix}/capabilities"): ("untyped", "WorkspaceCapabilitiesResponse"),
        ("GET", f"{prefix}/tree"): ("untyped", "WorkspaceTreeResponse"),
        ("GET", f"{prefix}/file"): ("untyped", "WorkspaceFileResponse"),
        ("POST", f"{prefix}/file"): ("WorkspaceCreateRequest", "WorkspaceMutationResponse"),
        ("PUT", f"{prefix}/file"): ("WorkspaceSaveRequest", "WorkspaceMutationResponse"),
        ("POST", f"{prefix}/directory"): (
            "WorkspaceCreateRequest",
            "WorkspaceMutationResponse",
        ),
        ("POST", f"{prefix}/import"): (
            "application/octet-stream",
            "WorkspaceMutationResponse",
        ),
        ("GET", f"{prefix}/recovery/{{recovery_id}}"): (
            "untyped",
            "WorkspaceMutationResponse",
        ),
        ("POST", f"{prefix}/recovery/{{recovery_id}}/restore"): (
            "none",
            "WorkspaceMutationResponse",
        ),
        ("POST", f"{prefix}/recovery/{{recovery_id}}/keep-current"): (
            "WorkspaceKeepCurrentRequest",
            "WorkspaceMutationResponse",
        ),
        ("POST", f"{prefix}/recovery/{{recovery_id}}/cleanup"): (
            "WorkspaceCleanupRequest",
            "WorkspaceMutationResponse",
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
        assert (contract.request_model, contract.response_model) == models


def test_execution_options_v2_has_exact_project_context_and_response_contract() -> None:
    import pytest
    from fastapi import HTTPException, Request, Response
    from app.endpoint_contract_registry import contract_for
    from app.routes.agent_definitions import ExecutionOptionsResponseV2, resolve_project_context

    path = "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/execution-options"
    contract = contract_for("GET", path)
    assert contract is not None
    assert (contract.auth, contract.proxy, contract.surface) == ("user-session", "api", "agent-runtime")
    assert (contract.scope, contract.canonical_status, contract.data_owner) == ("project", "canonical", "agent_execution_options")
    assert (contract.tenant_param, contract.project_param, contract.session_param) == ("organization_public_id", "project_public_id", None)
    assert (contract.request_model, contract.response_model) == ("untyped", "ExecutionOptionsResponseV2")
    routes = [route for route in api_main.app.routes if isinstance(route, APIRoute) and route.path == path and "GET" in (route.methods or set())]
    assert len(routes) == 1
    route = routes[0]
    assert route.response_model is ExecutionOptionsResponseV2
    assert any(dependency.call is resolve_project_context for dependency in route.dependant.dependencies)
    # Invoke only the fail-closed first guard: no owner/store/catalog can be reached.
    remote = Request({"type": "http", "headers": [], "client": ("203.0.113.1", 1234)})
    with pytest.raises(HTTPException) as denied:
        route.endpoint(request=remote, response=Response(), purpose="create", ctx=object())
    assert denied.value.status_code == 403
    # Similar URL text does not manufacture a contract or grant scope.
    assert contract_for("GET", path + "-unregistered") is None


def test_no_user_identifier_in_any_route_path() -> None:
    from app.endpoint_contract_registry import all_contracts

    offenders = [
        (c.method, c.path)
        for c in all_contracts()
        if "user_id" in c.path or "{userId}" in c.path
    ]
    assert not offenders, f"User identifiers must never appear in URL paths: {offenders}"


def test_organization_session_scope_requires_tenant_and_session_params() -> None:
    from app.endpoint_contract_registry import all_contracts

    query_or_body_scoped_prefixes = (
        "/api/jobs",
        "/api/rules",
        "/api/locked",
        "/api/messages",
        "/api/room",
        "/api/send",
        "/api/pins",
        "/api/export",
        "/api/import",
        "/api/voice",
        "/api/local-runtime/room-",
    )
    broken = []
    for c in all_contracts():
        if c.scope == "organization_session":
            if not c.tenant_param or not c.session_param:
                broken.append((c.method, c.path, "missing tenant/session param"))
            elif any(c.path.startswith(prefix) for prefix in query_or_body_scoped_prefixes):
                # Board HTTP resolves tenant+session from query params; voice resolves
                # tenant+session from the JSON body before provider calls.
                continue
            elif f"{{{c.tenant_param}}}" not in c.path or f"{{{c.session_param}}}" not in c.path:
                broken.append((c.method, c.path, "params not in path template"))
    assert not broken, f"organization_session contracts must carry both params: {broken}"


def test_organization_project_session_scope_requires_all_scope_params() -> None:
    from app.endpoint_contract_registry import all_contracts

    query_or_body_scoped_prefixes = (
        "/api/jobs",
        "/api/rules",
        "/api/locked",
        "/api/messages",
        "/api/room",
        "/api/send",
        "/api/pins",
        "/api/export",
        "/api/import",
        "/api/voice",
        "/api/local-runtime/room-",
        "/api/status",
        "/api/sessions",
        "/api/user/active-context",
    )
    broken = []
    for c in all_contracts():
        if c.scope != "organization_project_session":
            continue
        if not c.tenant_param or not c.project_param or not c.session_param:
            broken.append((c.method, c.path, "missing tenant/project/session param"))
        elif any(c.path.startswith(prefix) for prefix in query_or_body_scoped_prefixes):
            continue
        elif (
            f"{{{c.tenant_param}}}" not in c.path
            or f"{{{c.project_param}}}" not in c.path
            or f"{{{c.session_param}}}" not in c.path
        ):
            broken.append((c.method, c.path, "params not in path template"))
    assert not broken, (
        "organization_project_session contracts must carry all scope params: "
        f"{broken}"
    )


def test_canonical_routes_declare_scope_discipline() -> None:
    from app.endpoint_contract_registry import all_contracts

    broken = [
        (c.method, c.path)
        for c in all_contracts()
        if c.canonical_status == "canonical"
        and c.scope in {
            "organization",
            "project",
            "organization_session",
            "organization_project_session",
        }
        and not c.tenant_param
    ]
    assert not broken, f"Canonical tenant-scoped routes must declare tenant_param: {broken}"


def test_canonical_routes_lock_public_identifier_names() -> None:
    from app.endpoint_contract_registry import all_contracts

    broken = []
    for c in all_contracts():
        if c.canonical_status != "canonical":
            continue
        if "user_id" in c.path:
            broken.append((c.method, c.path, "user identifier in path"))
        if c.scope in {
            "organization",
            "project",
            "organization_session",
            "organization_project_session",
        } and c.tenant_param != "organization_public_id":
            broken.append((c.method, c.path, f"tenant_param must be organization_public_id, got {c.tenant_param!r}"))
        if c.scope in {"project", "organization_project_session"}:
            if c.project_param != "project_public_id":
                broken.append((c.method, c.path, f"project_param must be project_public_id, got {c.project_param!r}"))
            elif c.scope == "project" and (
                "{organization_public_id}" not in c.path
                or "{project_public_id}" not in c.path
            ):
                broken.append((c.method, c.path, "project identifiers not in path template"))
        if c.scope in {"organization_session", "organization_project_session"} and c.session_param != "session_hash":
            broken.append((c.method, c.path, f"session_param must be session_hash, got {c.session_param!r}"))
    assert not broken, f"Canonical route identifier rules violated: {broken}"


def test_organization_and_project_api_routes_use_api_namespace() -> None:
    from app.endpoint_contract_registry import all_contracts

    broken = [
        (c.method, c.path)
        for c in all_contracts()
        if c.scope in {"organization", "project"}
        and c.path.startswith("/w/{organization_public_id}")
    ]
    assert not broken, (
        "Backend-owned organization/project routes must use /api/o; "
        f"/w is reserved for browser redirects: {broken}"
    )
