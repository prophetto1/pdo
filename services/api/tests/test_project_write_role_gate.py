"""Shared project write-role gate.

Two user-session seams authorize project scope: ``resolve_project_context``
(tenancy) and ``resolve_session_scope`` (session/board scope). Both call the
same allow-list helper, so a viewer is refused on every mutation regardless of
which dependency a router uses. Neither seam needs a database here: the store
is stubbed and the session/organization dependencies are overridden.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.auth.deps import current_session
from app.auth.tenancy import (
    PROJECT_WRITE_ROLES,
    OrganizationContext,
    ProjectContext,
    require_project_write_role,
    resolve_organization_context,
    resolve_project_context,
)
from app.session_scope import SessionScope, resolve_board_scope_for_user, resolve_session_scope


class _Store:
    def __init__(self, role: str) -> None:
        self.role = role

    def get_project_by_public_id(self, *, organization_id: str, project_public_id: str):
        return {"id": "project-internal", "project_public_id": project_public_id}

    def get_project_membership(self, *, organization_id: str, project_id: str, user_id: str):
        return {"id": "membership-1", "role": self.role, "status": "active"}


def _client(role: str) -> tuple[TestClient, _Store]:
    store = _Store(role)
    app = FastAPI()
    app.state.identity_store = store

    @app.get("/p/{project_public_id}")
    def read(project_public_id: str, ctx: ProjectContext = Depends(resolve_project_context)):
        return {"role": ctx.project_membership_role}

    @app.post("/p/{project_public_id}")
    def write(project_public_id: str, ctx: ProjectContext = Depends(resolve_project_context)):
        return {"role": ctx.project_membership_role}

    def _organization() -> OrganizationContext:
        return OrganizationContext(
            user_id="user-1",
            organization_id="org-internal",
            organization_public_id="org",
            organization_membership_id="org-membership-1",
            membership_role="member",
        )

    app.dependency_overrides[resolve_organization_context] = _organization
    return TestClient(app), store


def test_viewer_can_read_project() -> None:
    client, _ = _client("viewer")
    response = client.get("/p/project-a")
    assert response.status_code == 200
    assert response.json() == {"role": "viewer"}


def test_viewer_cannot_write_project() -> None:
    client, _ = _client("viewer")
    response = client.post("/p/project-a")
    assert response.status_code == 403
    assert response.json()["detail"] == "project write access denied"


def test_editor_can_write_project() -> None:
    client, _ = _client("editor")
    response = client.post("/p/project-a")
    assert response.status_code == 200
    assert response.json() == {"role": "editor"}


def test_owner_can_write_project() -> None:
    client, _ = _client("owner")
    response = client.post("/p/project-a")
    assert response.status_code == 200


def test_disabled_membership_is_not_found() -> None:
    client, store = _client("viewer")
    store.get_project_membership = lambda **_: {
        "id": "membership-1",
        "role": "viewer",
        "status": "disabled",
    }
    assert client.get("/p/project-a").status_code == 404


# --- second seam: resolve_session_scope -------------------------------------


class _ScopeStore:
    def __init__(self, role: str) -> None:
        self.role = role

    def get_organization_by_public_id(self, public_id: str):
        return {"id": "org-internal", "public_id": public_id, "status": "active"}

    def get_membership(self, *, organization_id: str, user_id: str):
        return {"id": "org-membership-1", "role": "member", "status": "active"}

    def get_project_by_public_id(self, *, organization_id: str, project_public_id: str):
        return {"id": "project-internal", "project_public_id": project_public_id, "status": "active"}

    def get_project_membership(self, *, organization_id: str, project_id: str, user_id: str):
        return {"id": "membership-1", "role": self.role, "status": "active"}

    def get_chat_session_by_hash(self, *, organization_id: str, session_hash: str):
        return {
            "id": "chat-session-1",
            "session_hash": session_hash,
            "status": "active",
            "archived_at": None,
            "project_id": "project-internal",
        }


def _scope_client(role: str) -> tuple[TestClient, _ScopeStore]:
    store = _ScopeStore(role)
    app = FastAPI()
    app.state.identity_store = store
    app.state.session_chat_store = None

    @app.get("/s/{organization_public_id}/{project_public_id}/{session_hash}")
    def read(
        organization_public_id: str,
        project_public_id: str,
        session_hash: str,
        scope: SessionScope = Depends(resolve_session_scope),
    ):
        return {"role": scope.project_membership_role}

    @app.post("/s/{organization_public_id}/{project_public_id}/{session_hash}")
    def write(
        organization_public_id: str,
        project_public_id: str,
        session_hash: str,
        scope: SessionScope = Depends(resolve_session_scope),
    ):
        return {"role": scope.project_membership_role}

    app.dependency_overrides[current_session] = lambda: {"user_id": "user-1"}
    return TestClient(app), store


def test_session_scope_viewer_can_read() -> None:
    client, _ = _scope_client("viewer")
    response = client.get("/s/org/project-a/session-1")
    assert response.status_code == 200


def test_session_scope_viewer_cannot_write() -> None:
    client, _ = _scope_client("viewer")
    response = client.post("/s/org/project-a/session-1")
    assert response.status_code == 403
    assert response.json()["detail"] == "project write access denied"


def test_session_scope_editor_can_write() -> None:
    client, _ = _scope_client("editor")
    assert client.post("/s/org/project-a/session-1").status_code == 200


def test_write_allow_list_rejects_any_role_outside_owner_editor() -> None:
    # Polarity guard: a future or unknown role cannot write by default. The
    # scope model's Literal stops an unknown role earlier, so probe the helper.
    assert PROJECT_WRITE_ROLES == frozenset({"owner", "editor"})
    for role in ("viewer", "future-role", ""):
        with pytest.raises(HTTPException) as denied:
            require_project_write_role(SimpleNamespace(method="POST"), role)
        assert denied.value.status_code == 403
    assert require_project_write_role(SimpleNamespace(method="GET"), "viewer") is None


# --- third seam: the board/home-start resolvers -----------------------------


class _BoardStore(_ScopeStore):
    def validate_session(self, token: str):
        return {"user_id": "user-1"} if token == "tok" else None


def _board_client(role: str) -> tuple[TestClient, _BoardStore]:
    store = _BoardStore(role)
    app = FastAPI()
    app.state.identity_store = store

    @app.post("/board/{organization_public_id}/{project_public_id}/{session_hash}")
    def board(
        organization_public_id: str,
        project_public_id: str,
        session_hash: str,
        request: Request,
    ):
        scope = resolve_board_scope_for_user(
            request,
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            session_hash=session_hash,
        )
        return {"role": scope.project_membership_role}

    client = TestClient(app)
    client.cookies.set("pdo_session", "tok")
    return client, store


def test_board_scope_viewer_cannot_mutate() -> None:
    client, _ = _board_client("viewer")
    response = client.post("/board/org/project-a/session-1")
    assert response.status_code == 403
    assert response.json()["detail"] == "project write access denied"


def test_board_scope_editor_can_mutate() -> None:
    client, _ = _board_client("editor")
    assert client.post("/board/org/project-a/session-1").status_code == 200
