"""Phase 0 auth unification (plan v2) — Task 0: local owner bootstrap.

POST /auth/local-session mints the local owner's session: loopback-only,
local-runtime-mode-only, AuthSession response shape identical to
signup/login, idempotent owner/workspace ensure with a browser-safe
workspace public_id. Task 1 adds the middleware-flip cases here.
"""

from __future__ import annotations

import importlib
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.session_transport import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
)


@pytest.fixture
def local_auth_app(postgres_db):
    from app.routes.auth import router
    from app.stores.identity_db import SqlAlchemyIdentityStore

    app = FastAPI()
    app.state.identity_store = SqlAlchemyIdentityStore(postgres_db)
    app.include_router(router)
    return app


def _app(*, with_store: bool = True, runtime_mode: str | None = None, postgres_db=None):
    from app.routes.auth import router
    from app.stores.identity_db import SqlAlchemyIdentityStore

    app = FastAPI()
    if with_store:
        app.state.identity_store = SqlAlchemyIdentityStore(postgres_db)
    if runtime_mode is not None:
        app.state.runtime_mode = runtime_mode
    app.include_router(router)
    return app


def _seed_local_owner_workspace(store, *, public_id: str = "local-test-workspace"):
    user = store.create_user(email="owner@local.pdo", display_name="Owner")
    workspace = store.create_organization(
        name="Local Test Workspace",
        created_by_user_id=user["id"],
        public_id=public_id,
    )
    store.add_membership(organization_id=workspace["id"], user_id=user["id"], role="owner")
    return user, workspace


def test_local_session_mints_owner_session_idempotently(postgres_db):
    app = _app(postgres_db=postgres_db)
    _, workspace = _seed_local_owner_workspace(app.state.identity_store)
    client = TestClient(app)

    first = client.post("/auth/local-session", json={})
    assert first.status_code == 200
    body = first.json()
    assert "token" not in body
    first_token = first.cookies.get("pdo_session")
    assert first_token and first_token.startswith("pdo_")
    assert body["expires_at"]
    assert body["user"]["email"]
    assert body["organization"]["public_id"] == workspace["public_id"]
    assert body["default_route"] == f"/o/{workspace['public_id']}/projects"
    assert body.get("project") is None
    assert body.get("chat_session") is None

    second = client.post("/auth/local-session", json={})
    assert second.status_code == 200
    again = second.json()
    # Same owner identity, fresh session token.
    assert again["user"]["id"] == body["user"]["id"]
    assert again["organization"]["public_id"] == body["organization"]["public_id"]
    assert second.cookies.get("pdo_session") != first_token

    # Exactly one owner user / one browser-safe workspace exist server-side.
    store = app.state.identity_store
    assert store.list_projects_for_user(organization_id=workspace["id"], user_id=body["user"]["id"]) == []
    assert store.get_organization_by_public_id("local") is None
    ws = store.get_organization_by_public_id(body["organization"]["public_id"])
    assert ws is not None
    membership = store.get_membership(organization_id=ws["id"], user_id=body["user"]["id"])
    assert membership is not None and membership["role"] == "owner"


def test_local_session_rejects_legacy_local_organization_public_id(postgres_db):
    app = _app(postgres_db=postgres_db)
    store = app.state.identity_store
    owner, legacy = _seed_local_owner_workspace(store, public_id="local")
    client = TestClient(app)

    response = client.post("/auth/local-session", json={})

    assert response.status_code == 409
    assert "legacy local organization public id" in response.json()["detail"]
    assert SESSION_COOKIE_NAME not in response.cookies
    organizations = store.list_organizations_for_user(owner["id"])
    assert [organization["id"] for organization in organizations] == [legacy["id"]]


def test_user_account_rejects_existing_token_with_legacy_local_workspace(postgres_db):
    app = _app(postgres_db=postgres_db)
    store = app.state.identity_store
    user, legacy = _seed_local_owner_workspace(store, public_id="local")
    token = store.issue_session(user_id=user["id"], active_organization_id=legacy["id"])["token"]
    client = TestClient(app)

    response = client.get(
        "/api/user/account",
        headers={"Cookie": f"{SESSION_COOKIE_NAME}={token}"},
    )

    assert response.status_code == 409
    assert "legacy local organization public id" in response.json()["detail"]
    assert store.get_organization_by_public_id("local") is not None


def test_local_session_rejects_non_loopback_clients(postgres_db):
    app = _app(postgres_db=postgres_db)
    client = TestClient(app, client=("203.0.113.9", 4444))
    response = client.post("/auth/local-session", json={})
    assert response.status_code == 403


def test_local_session_rejects_cloud_runtime_mode(postgres_db):
    app = _app(runtime_mode="cloud", postgres_db=postgres_db)
    client = TestClient(app)
    response = client.post("/auth/local-session", json={})
    assert response.status_code == 403


def test_local_session_503_without_identity_store():
    app = _app(with_store=False, postgres_db=None)
    client = TestClient(app)
    response = client.post("/auth/local-session", json={})
    assert response.status_code == 503


# --- Task 1: middleware flip — auth_sessions is the single user authority ---


def _configured_app_with_identity(postgres_db):
    from app import main as app_module
    from app.stores.identity_db import SqlAlchemyIdentityStore

    app_module = importlib.reload(app_module)
    tmp = tempfile.TemporaryDirectory()
    cfg = {
        "server": {"port": 8840, "data_dir": tmp.name},
        "database": {
            "mode": "postgres",
            "url": postgres_db.url.render_as_string(hide_password=False),
        },
        "agents": {"codex": {"command": "codex", "cwd": ".", "label": "Codex"}},
        "routing": {"default": "none", "max_agent_hops": 4},
        "images": {"upload_dir": str(Path(tmp.name) / "uploads"), "max_size_mb": 10},
        "mcp": {"http_port": 8841, "sse_port": 8842},
    }
    app_module.configure(cfg, session_token="legacy-launcher-token")
    identity_store = SqlAlchemyIdentityStore(postgres_db)
    app_module.app.state.identity_store = identity_store
    owner, organization = _seed_local_owner_workspace(identity_store)
    project = identity_store.create_project(
        organization_id=organization["id"],
        created_by_user_id=owner["id"],
        name="Middleware test project",
    )
    identity_store.create_chat_session(
        organization_id=organization["id"],
        project_id=project["id"],
        created_by_user_id=owner["id"],
        title="Middleware test room",
        mode="scratch",
    )
    client = TestClient(app_module.app)
    local_session = client.post("/auth/local-session", json={})
    assert local_session.status_code == 200, local_session.text
    payload = local_session.json()
    token = local_session.cookies.get("pdo_session")
    assert token, "expected session cookie from local-session"
    scope = {
        "organization_public_id": payload["organization"]["public_id"],
        "project_public_id": payload["project"]["project_id"],
        "session_hash": payload["chat_session"]["session_hash"],
    }
    return app_module, client, token, scope, tmp


def _uncookied_client(app_module):
    return TestClient(app_module.app)


def test_flipped_routes_reject_header_tokens_and_accept_cookie_session(postgres_db):
    app_module, _client, token, scope, _tmp = _configured_app_with_identity(postgres_db)
    header_client = _uncookied_client(app_module)

    legacy = header_client.get("/api/jobs", headers={"X-Session-Token": "legacy-launcher-token"}, params=scope)
    assert legacy.status_code == 401

    via_legacy_header = header_client.get("/api/jobs", headers={"X-Session-Token": token}, params=scope)
    assert via_legacy_header.status_code == 401

    via_bearer = header_client.get("/api/jobs", headers={"Authorization": f"Bearer {token}"}, params=scope)
    assert via_bearer.status_code == 401

    via_cookie = header_client.get(
        "/api/jobs",
        headers={"Cookie": f"{SESSION_COOKIE_NAME}={token}"},
        params=scope,
    )
    assert via_cookie.status_code == 200

    missing = header_client.get("/api/jobs")
    assert missing.status_code == 401

    missing_scope = header_client.get(
        "/api/jobs",
        headers={"Cookie": f"{SESSION_COOKIE_NAME}={token}"},
    )
    assert missing_scope.status_code == 400


@pytest.mark.parametrize(
    ("csrf_cookie_present", "csrf_header_kind", "expected_status"),
    [
        pytest.param(False, "matching", 403, id="missing-cookie"),
        pytest.param(True, "missing", 403, id="missing-header"),
        pytest.param(True, "mismatched", 403, id="mismatched-token"),
        pytest.param(True, "matching", 200, id="matching-control"),
    ],
)
def test_cookie_session_product_write_csrf_contract(
    postgres_db,
    csrf_cookie_present: bool,
    csrf_header_kind: str,
    expected_status: int,
):
    _app_module, client, _token, scope, _tmp = _configured_app_with_identity(postgres_db)
    csrf = client.cookies.get(CSRF_COOKIE_NAME)
    assert csrf, "expected local-session to set csrf cookie"
    assert client.cookies.get(SESSION_COOKIE_NAME), "expected authenticated session cookie"
    if not csrf_cookie_present:
        client.cookies.delete(CSRF_COOKIE_NAME)
        assert client.cookies.get(CSRF_COOKIE_NAME) is None

    headers = {}
    if csrf_header_kind == "matching":
        headers[CSRF_HEADER_NAME] = csrf
    elif csrf_header_kind == "mismatched":
        headers[CSRF_HEADER_NAME] = "mismatched-csrf-token"

    response = client.post(
        "/api/jobs",
        headers=headers,
        params=scope,
        json={"title": "CSRF Probe", "created_by": "csrf-test"},
    )
    assert response.status_code == expected_status
    if expected_status == 403:
        assert response.json()["detail"] == "csrf verification failed"
    else:
        assert response.json()["title"] == "CSRF Probe"

    listed = client.get("/api/jobs", params=scope)
    assert listed.status_code == 200
    assert len(listed.json()) == (1 if expected_status == 200 else 0)


def test_workspace_file_write_requires_signed_in_local_runtime(postgres_db, monkeypatch):
    app_module, client, token, _scope, _tmp = _configured_app_with_identity(postgres_db)

    def unexpected_workspace_write(*_args):
        pytest.fail("remote request reached the workspace file writer")

    monkeypatch.setattr(app_module.workspace_files, "write_file", unexpected_workspace_write)
    with TestClient(app_module.app, client=("203.0.113.10", 55123)) as remote:
        remote.cookies.update(client.cookies)
        assert remote.cookies.get(SESSION_COOKIE_NAME) == token
        response = remote.put(
            "/api/workspace/file",
            headers={CSRF_HEADER_NAME: remote.cookies.get(CSRF_COOKIE_NAME)},
            json={"path": "fixture.md", "content": "fixture content"},
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "host actions require the signed-in local runtime on loopback"


def test_expired_session_rejected(postgres_db):
    app_module, _client, _token, scope, _tmp = _configured_app_with_identity(postgres_db)
    store = app_module.app.state.identity_store
    user = store.find_user_by_email("owner@local.pdo")
    expired = store.issue_session(user_id=user["id"], ttl_seconds=-60)
    response = _uncookied_client(app_module).get(
        "/api/jobs",
        headers={"X-Session-Token": expired["token"]},
        params=scope,
    )
    assert response.status_code == 401


def test_agent_bearer_lane_unaffected_by_flip(postgres_db):
    app_module, client, token, scope, _tmp = _configured_app_with_identity(postgres_db)
    registration = app_module.registry.register("codex", singleton=True)
    assert registration is not None
    try:
        posted = client.post(
            f"/api/terminal/{registration['name']}",
            json={"text": "agent screen"},
            headers={"Authorization": f"Bearer {registration['token']}"},
        )
        assert posted.status_code == 200
    finally:
        app_module.registry.deregister(registration["name"])
