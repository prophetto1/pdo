"""Auth session hardening: cookie transport, no browser-replayed tokens, idle timeout."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.session_transport import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME


@pytest.fixture
def auth_client(postgres_db):
    from app.routes.auth import router
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    app = FastAPI()
    app.state.identity_store = store
    app.include_router(router)
    with TestClient(app) as client:
        yield store, client


def test_signup_and_login_do_not_return_raw_tokens(auth_client):
    _, client = auth_client
    signup = client.post("/auth/signup", json={
        "email": "browser@example.com",
        "password": "hunter2hunter2",
        "display_name": "Browser",
    })
    assert signup.status_code == 201
    assert "token" not in signup.json()
    assert signup.cookies.get(SESSION_COOKIE_NAME)
    assert signup.cookies.get(CSRF_COOKIE_NAME)
    assert signup.headers[CSRF_HEADER_NAME] == signup.cookies.get(CSRF_COOKIE_NAME)

    account = client.get("/api/user/account")
    assert account.status_code == 200
    assert account.json()["user"]["email"] == "browser@example.com"

    client.post("/auth/logout", headers={"X-CSRF-Token": signup.cookies.get(CSRF_COOKIE_NAME)})
    login = client.post(
        "/auth/login",
        json={"email": "browser@example.com", "password": "hunter2hunter2"},
    )
    assert login.status_code == 200
    assert "token" not in login.json()
    assert login.cookies.get(SESSION_COOKIE_NAME)
    assert login.headers[CSRF_HEADER_NAME] == login.cookies.get(CSRF_COOKIE_NAME)


def test_hosted_logout_revokes_both_presented_sessions_and_preserves_another_device(auth_client):
    store, client = auth_client
    owner = store.create_user(email="browser-owner@example.test", display_name="Owner")
    other = store.create_user(email="browser-peer@example.test", display_name="Peer")
    hosted = store.issue_session(user_id=owner["id"])["token"]
    legacy = store.issue_session(user_id=other["id"])["token"]
    other_device = store.issue_session(user_id=owner["id"])["token"]
    cookies = {
        "Cookie": f"pdo_session={legacy}; pdo_csrf=old; __Host-pdo_session={hosted}; __Host-pdo_csrf=new"
    }
    assert client.get("/api/user/account", headers=cookies).json()["user"]["id"] == owner["id"]
    assert (
        client.post("/auth/logout", headers={**cookies, CSRF_HEADER_NAME: "old"}).status_code == 403
    )
    assert store.validate_session(hosted) and store.validate_session(legacy)
    response = client.post(
        "/auth/logout", headers={**cookies, CSRF_HEADER_NAME: "new", "X-Forwarded-Proto": "https"}
    )
    assert response.status_code == 200 and response.json() == {"revoked": True}
    assert store.validate_session(hosted) is None and store.validate_session(legacy) is None
    assert store.validate_session(other_device)["user_id"] == owner["id"]

    legacy_only = {"Cookie": f"__Host-pdo_session=; __Host-pdo_csrf=unused; pdo_session={other_device}; pdo_csrf=old"}
    assert client.post("/auth/logout", headers=legacy_only).status_code == 403
    assert client.post("/auth/logout", headers={**legacy_only, CSRF_HEADER_NAME: "unused"}).status_code == 403
    assert store.validate_session(other_device)
    assert client.post("/auth/logout", headers={**legacy_only, CSRF_HEADER_NAME: "old"}).json() == {"revoked": True}


@pytest.mark.parametrize(
    ("api_url", "session_cookie", "csrf_cookie"),
    [
        ("http://testserver", SESSION_COOKIE_NAME, CSRF_COOKIE_NAME),
        ("https://api.example.test", "__Host-pdo_session", "__Host-pdo_csrf"),
    ],
    ids=["ordinary", "partitioned"],
)
def test_direct_cross_origin_account_rehydrates_csrf_header(
    postgres_db, api_url, session_cookie, csrf_cookie
):
    from app.routes.auth import router
    from app.security import create_security_middleware
    from app.stores.identity_db import SqlAlchemyIdentityStore

    web_origin = "https://pdo101.pages.dev"
    store = SqlAlchemyIdentityStore(postgres_db)
    app = FastAPI()
    app.state.identity_store = store
    app.include_router(router)
    app.add_middleware(
        create_security_middleware(
            get_config=lambda: {"security": {"allowed_origins": [web_origin]}},
            get_session_token=lambda: "",
            resolve_authenticated_agent=lambda _request: None,
            validate_user_session=store.validate_session,
        )
    )

    credentials = {"email": "direct-origin@example.com", "password": "hunter2hunter2"}
    with TestClient(app, base_url=api_url) as client:
        signup = client.post(
            "/auth/signup",
            headers={"Origin": web_origin},
            json={**credentials, "display_name": "Direct Origin"},
        )
        assert signup.status_code == 201
        csrf_token = signup.cookies.get(csrf_cookie)
        assert csrf_token
        assert signup.headers[CSRF_HEADER_NAME] == csrf_token
        assert signup.headers["access-control-allow-origin"] == web_origin
        assert signup.headers["access-control-allow-credentials"] == "true"
        assert CSRF_HEADER_NAME.lower() in signup.headers[
            "access-control-expose-headers"
        ].lower()

        account = client.get("/api/user/account", headers={"Origin": web_origin})
        assert account.status_code == 200
        assert account.headers[CSRF_HEADER_NAME] == csrf_token

        if session_cookie == SESSION_COOKIE_NAME:
            other_pair = "__Host-pdo_session=; __Host-pdo_csrf=unselected"
        else:
            peer = store.create_user(email="csrf-peer@example.test", display_name="Peer")
            peer_session = store.issue_session(user_id=peer["id"])["token"]
            other_pair = f"pdo_session={peer_session}; pdo_csrf=unselected"
        pair = f"{session_cookie}={signup.cookies[session_cookie]}; {csrf_cookie}={csrf_token}"
        mixed = {"Origin": web_origin, "Cookie": f"{other_pair}; {pair}"}
        account = client.get("/api/user/account", headers=mixed)
        assert account.status_code == 200
        assert account.json()["user"]["email"] == credentials["email"]
        assert account.headers[CSRF_HEADER_NAME] == csrf_token
        assert client.post("/auth/logout", headers=mixed).status_code == 403
        wrong = client.post("/auth/logout", headers={**mixed, CSRF_HEADER_NAME: "unselected"})
        assert wrong.status_code == 403

        rotated = client.post("/auth/login", headers=mixed, json=credentials)
        assert rotated.status_code == 200
        assert rotated.headers[CSRF_HEADER_NAME] == rotated.cookies[csrf_cookie]
        assert rotated.headers[CSRF_HEADER_NAME] != csrf_token
        logout = client.post("/auth/logout", headers={**mixed, CSRF_HEADER_NAME: csrf_token})
        assert logout.status_code == 200
        assert client.get("/api/user/account", headers=mixed).status_code == 401


def test_idle_timeout_fails_validation(postgres_db):
    from app.stores.identity_db import AuthSession, SqlAlchemyIdentityStore
    from sqlalchemy import select

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="idle@example.com", display_name="Idle")
    issued = store.issue_session(user_id=user["id"])

    with store._lock, store._sessions() as session:  # noqa: SLF001
        record = session.scalar(select(AuthSession))
        record.last_activity_at = datetime.now(UTC) - timedelta(hours=9)
        session.commit()

    assert store.validate_session(issued["token"]) is None


def test_local_session_sets_cookie_without_json_token(auth_client):
    store, client = auth_client
    user = store.create_user(email="owner@local.pdo", display_name="Owner")
    workspace = store.create_organization(
        name="Local Test Workspace",
        created_by_user_id=user["id"],
        public_id="local-test-workspace",
    )
    store.add_membership(organization_id=workspace["id"], user_id=user["id"], role="owner")

    response = client.post("/auth/local-session", json={})
    assert response.status_code == 200
    assert "token" not in response.json()
    assert response.cookies.get(SESSION_COOKIE_NAME)


@pytest.mark.parametrize("owner_exists", [False, True], ids=["empty-store", "existing-owner"])
def test_local_session_does_not_create_owner_or_workspace(auth_client, monkeypatch, owner_exists):
    store, client = auth_client
    owner_email = "owner@local.pdo"
    owner = None
    if owner_exists:
        owner = store.create_user(email=owner_email, display_name="Owner")
        workspace = store.create_organization(name="Local Test Workspace", created_by_user_id=owner["id"])
        store.add_membership(organization_id=workspace["id"], user_id=owner["id"], role="owner")
    monkeypatch.setenv("PDO_INTERNAL_OPEN", "0")

    response = client.post("/auth/local-session", json={})

    assert response.status_code == 403
    assert response.json()["detail"] == "passwordless local session is disabled; sign in with the account password"
    assert SESSION_COOKIE_NAME not in response.cookies
    retained_owner = store.find_user_by_email(owner_email)
    if owner is None:
        assert retained_owner is None
    else:
        assert retained_owner["id"] == owner["id"]
        assert [org["id"] for org in store.list_organizations_for_user(owner["id"])] == [workspace["id"]]


def test_local_session_requires_local_mode_for_non_loopback_without_runtime_designation(auth_client, monkeypatch):
    _, client = auth_client
    monkeypatch.delenv("PDO_RUNTIME_MODE", raising=False)
    remote = TestClient(client.app, client=("203.0.113.9", 4444))

    response = remote.post("/auth/local-session", json={})

    assert response.status_code == 403
    assert response.json()["detail"] == "local bootstrap is local-mode only"
    assert SESSION_COOKIE_NAME not in response.cookies
