"""Plan 1.5 T4: signup / login / logout routes.

Signup creates a user and personal organization without creating a default
project. Login issues a revocable session. Logout revokes it. Login errors are
uniform (no account enumeration).
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.auth.session_transport import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME
from app.product_routes import (
    organization_project_library_url,
    organization_project_session_url,
    organization_projects_url,
)


@pytest.fixture
def auth_client(postgres_db, monkeypatch):
    from app.routes.auth import router
    from app.stores.identity_db import SqlAlchemyIdentityStore

    monkeypatch.setenv("PDO_SINGLE_OWNER", "0")
    store = SqlAlchemyIdentityStore(postgres_db)
    app = FastAPI()
    app.state.identity_store = store
    app.include_router(router)
    with TestClient(app) as client:
        yield store, client


SIGNUP = {"email": "Jon@Example.com", "password": "hunter2hunter2", "display_name": "Jon"}


def _session_token(response) -> str:
    token = response.cookies.get(SESSION_COOKIE_NAME)
    assert token, "expected session cookie"
    return token


def _csrf_headers(response) -> dict[str, str]:
    csrf = response.cookies.get(CSRF_COOKIE_NAME)
    assert csrf, "expected csrf cookie"
    return {CSRF_HEADER_NAME: csrf}


def test_signup_creates_user_and_organization_without_default_project(auth_client):
    store, client = auth_client
    response = client.post("/auth/signup", json=SIGNUP)

    assert response.status_code == 201
    body = response.json()
    assert "token" not in body
    session_token = _session_token(response)
    assert session_token.startswith("pdo_")
    assert body["user"]["email"] == "jon@example.com"  # normalized
    assert body["organization"]["public_id"]
    assert body["organization"]["tier"] == "free"
    assert body.get("project") is None
    assert body.get("chat_session") is None
    assert body["default_route"] == organization_projects_url(
        body["organization"]["public_id"],
    )

    organization = store.get_organization_by_public_id(body["organization"]["public_id"])
    membership = store.get_membership(
        organization_id=organization["id"],
        user_id=body["user"]["id"],
    )
    assert membership is not None and membership["role"] == "owner"
    assert store.list_projects_for_user(
        organization_id=organization["id"],
        user_id=body["user"]["id"],
    ) == []
    session = store.validate_session(session_token)
    assert session["user_id"] == body["user"]["id"]
    assert session["active_organization_id"] == organization["id"]
    assert session["active_project_id"] is None
    assert session["active_chat_session_id"] is None


def test_signup_duplicate_email_is_409_even_with_different_case(auth_client):
    _, client = auth_client
    assert client.post("/auth/signup", json=SIGNUP).status_code == 201
    duplicate = dict(SIGNUP, email="JON@example.COM", display_name="Other")
    assert client.post("/auth/signup", json=duplicate).status_code == 409


def test_projectless_signup_emits_count_without_identifiers(auth_client, monkeypatch):
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    from app.auth import bootstrap

    _, client = auth_client
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    monkeypatch.setattr(bootstrap, "get_meter", lambda: provider.get_meter("pdo.runtime"))
    try:
        assert client.post("/auth/signup", json=SIGNUP).status_code == 201
        counters = [
            metric
            for resource in reader.get_metrics_data().resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
        ]
        assert [counter.name for counter in counters] == ["pdo.auth.projectless_session.issue.count"]
        sample, = counters[0].data.data_points
        assert sample.value == 1
        assert sample.attributes == {"result": "issued"}
    finally:
        provider.shutdown()


def test_signup_rejects_short_password_and_garbage_email(auth_client):
    _, client = auth_client
    assert client.post("/auth/signup", json=dict(SIGNUP, password="short")).status_code == 422
    assert client.post("/auth/signup", json=dict(SIGNUP, email="not-an-email")).status_code == 422


def test_login_roundtrip_and_uniform_errors(auth_client):
    store, client = auth_client
    signup = client.post("/auth/signup", json=SIGNUP)
    signup_body = signup.json()

    ok = client.post(
        "/auth/login", json={"email": "jon@example.com", "password": SIGNUP["password"]}
    )
    assert ok.status_code == 200
    body = ok.json()
    assert "token" not in body
    assert body["organization"]["public_id"] == signup_body["organization"]["public_id"]
    assert body.get("project") is None
    assert body.get("chat_session") is None
    assert body["default_route"] == organization_projects_url(
        signup_body["organization"]["public_id"],
    )
    assert store.validate_session(_session_token(ok)) is not None

    wrong_password = client.post(
        "/auth/login", json={"email": "jon@example.com", "password": "wrong-password"}
    )
    unknown_email = client.post(
        "/auth/login", json={"email": "ghost@example.com", "password": "whatever1"}
    )
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()


def test_logout_revokes_the_session(auth_client):
    store, client = auth_client
    signup = client.post("/auth/signup", json=SIGNUP)
    token = _session_token(signup)

    response = client.post("/auth/logout", headers=_csrf_headers(signup))
    assert response.status_code == 200 and response.json()["revoked"] is True
    assert store.validate_session(token) is None
    assert client.post("/auth/logout").json()["revoked"] is False


def test_auth_routes_have_registered_contracts():
    from app.endpoint_contract import endpoint_policy_for_path

    assert endpoint_policy_for_path("POST", "/auth/signup").auth == "public"
    assert endpoint_policy_for_path("POST", "/auth/login").auth == "public"
    assert endpoint_policy_for_path("GET", "/auth/local-owner/setup-status").auth == "public"
    assert endpoint_policy_for_path("POST", "/auth/local-owner/setup").auth == "public"
    logout_policy = endpoint_policy_for_path("POST", "/auth/logout")
    assert logout_policy.auth == "user-session"
    assert logout_policy.surface == "identity"
    assert endpoint_policy_for_path("GET", "/api/user/organizations").auth == "user-session"
    assert endpoint_policy_for_path("PATCH", "/api/user/active-organization").auth == "user-session"
    active_context = endpoint_policy_for_path("PATCH", "/api/user/active-context")
    assert active_context.auth == "user-session"
    from app.endpoint_contract_registry import contract_for

    assert contract_for("PATCH", "/api/user/active-context").scope == (
        "organization_project_session"
    )


def test_account_includes_organization_without_project(auth_client):
    _, client = auth_client
    signup = client.post("/auth/signup", json=SIGNUP).json()
    response = client.get("/api/user/account")
    assert response.status_code == 200
    body = response.json()
    assert body["organization"]["public_id"] == signup["organization"]["public_id"]
    assert body.get("project") is None
    assert body.get("chat_session") is None
    assert body["default_route"] == organization_projects_url(
        signup["organization"]["public_id"],
    )


def test_account_routes_enforce_the_shared_user_account_response_model():
    from app.routes.auth import UserAccount, router

    account_routes = {
        (route.path, next(iter(route.methods))): route
        for route in router.routes
        if isinstance(route, APIRoute)
        and route.path in {"/api/user/account", "/api/user/active-context"}
    }

    assert account_routes[("/api/user/account", "GET")].response_model is UserAccount
    assert account_routes[("/api/user/active-context", "PATCH")].response_model is UserAccount


def test_user_organizations_lists_memberships(auth_client):
    store, client = auth_client
    signup = client.post("/auth/signup", json=SIGNUP).json()
    user_id = signup["user"]["id"]
    second = store.create_organization(name="Second", created_by_user_id=user_id)
    store.add_membership(organization_id=second["id"], user_id=user_id, role="owner")

    response = client.get("/api/user/organizations")
    assert response.status_code == 200
    public_ids = {item["public_id"] for item in response.json()["organizations"]}
    assert signup["organization"]["public_id"] in public_ids
    assert second["public_id"] in public_ids


def test_active_organization_switch_returns_route_for_target_project(auth_client):
    store, client = auth_client
    signup_response = client.post("/auth/signup", json=SIGNUP)
    signup = signup_response.json()
    user_id = signup["user"]["id"]
    second = store.create_organization(name="Second", created_by_user_id=user_id)
    store.add_membership(organization_id=second["id"], user_id=user_id, role="owner")
    project = store.create_project(
        organization_id=second["id"],
        created_by_user_id=user_id,
        name="Second project",
    )
    chat = store.create_chat_session(
        organization_id=second["id"],
        project_id=project["id"],
        created_by_user_id=user_id,
        title="Second room",
        mode="scratch",
    )

    response = client.patch(
        "/api/user/active-organization",
        json={"organization_public_id": second["public_id"]},
        headers=_csrf_headers(signup_response),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["organization"]["public_id"] == second["public_id"]
    assert body["project"]["project_id"] == project["project_public_id"]
    assert body["chat_session"]["session_hash"] == chat["session_hash"]
    assert body["default_route"] == organization_project_library_url(
        second["public_id"],
        project["project_public_id"],
    )


def test_active_organization_switch_without_projects_returns_projects_route(auth_client):
    store, client = auth_client
    signup_response = client.post("/auth/signup", json=SIGNUP)
    signup = signup_response.json()
    user_id = signup["user"]["id"]
    second = store.create_organization(name="Second", created_by_user_id=user_id)
    store.add_membership(organization_id=second["id"], user_id=user_id, role="owner")

    response = client.patch(
        "/api/user/active-organization",
        json={"organization_public_id": second["public_id"]},
        headers=_csrf_headers(signup_response),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["organization"]["public_id"] == second["public_id"]
    assert body.get("project") is None
    assert body.get("chat_session") is None
    assert body["default_route"] == organization_projects_url(second["public_id"])
    account = client.get("/api/user/account")
    assert account.status_code == 200
    assert account.json()["organization"]["public_id"] == second["public_id"]
    assert account.json().get("project") is None
    assert account.json()["default_route"] == body["default_route"]


def test_revoked_project_cannot_supply_login_or_switch_context(auth_client):
    from uuid import UUID

    from sqlalchemy import update

    from app.stores.identity_db import ProjectMembership

    store, client = auth_client
    signup = client.post("/auth/signup", json=SIGNUP)
    user_id = signup.json()["user"]["id"]
    organization_public_id = signup.json()["organization"]["public_id"]
    organization = store.get_organization_by_public_id(organization_public_id)
    project = store.create_project(
        organization_id=organization["id"],
        created_by_user_id=user_id,
        name="No longer authorized",
    )
    store.create_chat_session(
        organization_id=organization["id"],
        project_id=project["id"],
        created_by_user_id=user_id,
        title="Previous room",
        mode="scratch",
    )
    with store._sessions.begin() as db:
        db.execute(
            update(ProjectMembership)
            .where(ProjectMembership.project_id == UUID(project["id"]))
            .values(status="disabled")
        )

    login = client.post("/auth/login", json={"email": SIGNUP["email"], "password": SIGNUP["password"]})
    assert login.status_code == 200, login.text
    switch = client.patch(
        "/api/user/active-organization",
        json={"organization_public_id": organization_public_id},
        headers=_csrf_headers(login),
    )
    assert switch.status_code == 200, switch.text
    for payload in (login.json(), switch.json(), client.get("/api/user/account").json()):
        assert payload.get("project") is None
        assert payload.get("chat_session") is None
        assert payload["default_route"] == organization_projects_url(organization_public_id)
    session = store.validate_session(_session_token(login))
    assert session["active_project_id"] is None
    assert session["active_chat_session_id"] is None


def test_active_context_persists_exact_project_and_chat_for_account_reload(auth_client):
    store, client = auth_client
    signup_response = client.post("/auth/signup", json=SIGNUP)
    signup = signup_response.json()
    organization = store.get_organization_by_public_id(signup["organization"]["public_id"])
    assert organization is not None

    project_b = store.create_project(
        organization_id=organization["id"],
        created_by_user_id=signup["user"]["id"],
        name="Project B",
    )
    chat_b = store.create_chat_session(
        organization_id=organization["id"],
        project_id=project_b["id"],
        created_by_user_id=signup["user"]["id"],
        title="Project B room",
        mode="scratch",
    )

    switched = client.patch(
        "/api/user/active-context",
        json={
            "organization_public_id": organization["public_id"],
            "project_public_id": project_b["project_public_id"],
            "session_hash": chat_b["session_hash"],
        },
        headers=_csrf_headers(signup_response),
    )
    assert switched.status_code == 200
    assert switched.json()["default_route"] == organization_project_session_url(
        chat_b["session_hash"],
        organization["public_id"],
        project_b["project_public_id"],
    )

    session = store.validate_session(_session_token(signup_response))
    assert session is not None
    assert session["active_project_id"] == project_b["id"]
    assert session["active_chat_session_id"] == chat_b["id"]

    reloaded = client.get("/api/user/account")
    assert reloaded.status_code == 200
    assert reloaded.json()["project"]["project_id"] == project_b["project_public_id"]
    assert reloaded.json()["chat_session"]["session_hash"] == chat_b["session_hash"]
    assert reloaded.json()["default_route"] == organization_project_library_url(
        organization["public_id"],
        project_b["project_public_id"],
    )


def test_active_context_rejects_cross_project_chat_without_changing_session(auth_client):
    store, client = auth_client
    signup_response = client.post("/auth/signup", json=SIGNUP)
    signup = signup_response.json()
    organization = store.get_organization_by_public_id(signup["organization"]["public_id"])
    assert organization is not None
    project_b = store.create_project(
        organization_id=organization["id"],
        created_by_user_id=signup["user"]["id"],
        name="Project B",
    )
    chat_b = store.create_chat_session(
        organization_id=organization["id"],
        project_id=project_b["id"],
        created_by_user_id=signup["user"]["id"],
        title="Project B room",
        mode="scratch",
    )
    project_a = store.create_project(
        organization_id=organization["id"],
        created_by_user_id=signup["user"]["id"],
        name="Project A",
    )
    headers = _csrf_headers(signup_response)
    valid = client.patch(
        "/api/user/active-context",
        json={
            "organization_public_id": organization["public_id"],
            "project_public_id": project_b["project_public_id"],
            "session_hash": chat_b["session_hash"],
        },
        headers=headers,
    )
    assert valid.status_code == 200

    rejected = client.patch(
        "/api/user/active-context",
        json={
            "organization_public_id": organization["public_id"],
            "project_public_id": project_a["project_public_id"],
            "session_hash": chat_b["session_hash"],
        },
        headers=headers,
    )
    assert rejected.status_code == 404
    account = client.get("/api/user/account").json()
    assert account["project"]["project_id"] == project_b["project_public_id"]
    assert account["chat_session"]["session_hash"] == chat_b["session_hash"]


def test_owner_creates_organization_idempotently_without_switching_or_projects(auth_client):
    from sqlalchemy import func, select

    from app.stores.identity_db import OrganizationCreationReceipt

    store, client = auth_client
    unauthenticated = client.post(
        "/api/user/organizations",
        json={"name": "No Session", "expected_organization_public_id": "any"},
        headers={"Idempotency-Key": "no-session-key"},
    )
    assert unauthenticated.status_code == 401
    signup_response = client.post("/auth/signup", json=SIGNUP)
    signup = signup_response.json()
    original_org = signup["organization"]["public_id"]
    user_id = signup["user"]["id"]
    headers = {**_csrf_headers(signup_response), "Idempotency-Key": "create-owner-key-1"}
    missing_csrf = client.post(
        "/api/user/organizations",
        json={"name": "No CSRF", "expected_organization_public_id": original_org},
        headers={"Idempotency-Key": "no-csrf-key"},
    )
    assert missing_csrf.status_code == 403

    capability = client.get("/api/user/organizations")
    assert capability.status_code == 200
    assert capability.json()["create_organization_from"] == original_org
    missing_key = client.post(
        "/api/user/organizations",
        json={"name": "New Org", "expected_organization_public_id": original_org},
        headers=_csrf_headers(signup_response),
    )
    assert missing_key.status_code == 422

    created_response = client.post(
        "/api/user/organizations",
        json={"name": "  New Org  ", "expected_organization_public_id": original_org},
        headers=headers,
    )
    assert created_response.status_code == 201, created_response.text
    created = created_response.json()["organization"]
    assert created["name"] == "New Org" and created["role"] == "owner" and created["tier"] == "free"
    assert client.get("/api/user/account").json()["organization"]["public_id"] == original_org
    assert store.list_projects_for_user(
        organization_id=store.get_organization_by_public_id(created["public_id"])["id"],
        user_id=user_id,
    ) == []
    memberships = client.get("/api/user/organizations").json()["organizations"]
    assert {item["public_id"] for item in memberships} == {original_org, created["public_id"]}
    assert client.get("/api/user/organizations").json()["create_organization_from"] == original_org

    replay = client.post(
        "/api/user/organizations",
        json={"name": "New Org", "expected_organization_public_id": original_org},
        headers=headers,
    )
    assert replay.status_code == 201 and replay.json()["organization"]["public_id"] == created["public_id"]
    for changed_name in ("new Org", "New  Org"):
        changed = client.post(
            "/api/user/organizations",
            json={"name": changed_name, "expected_organization_public_id": original_org},
            headers=headers,
        )
        assert changed.status_code == 409
    stale = client.post(
        "/api/user/organizations",
        json={"name": "Other", "expected_organization_public_id": "stale-organization"},
        headers={**_csrf_headers(signup_response), "Idempotency-Key": "create-owner-key-2"},
    )
    assert stale.status_code == 409
    with store._sessions() as db:
        count = db.scalar(select(func.count()).select_from(OrganizationCreationReceipt))
        assert count == 1
        receipt = db.scalar(select(OrganizationCreationReceipt))
        assert receipt is not None and len(receipt.idempotency_key_hash) == 64
        assert not hasattr(receipt, "name") and not hasattr(receipt, "idempotency_key")


def test_organization_creation_authority_member_admin_managed_and_inactive_fail_closed(auth_client, monkeypatch):
    from sqlalchemy import update

    from app.stores.identity_db import Organization

    store, client = auth_client
    owner_response = client.post("/auth/signup", json=SIGNUP)
    owner = owner_response.json()
    organization = store.get_organization_by_public_id(owner["organization"]["public_id"])
    for role in ("admin", "member"):
        other_response = client.post("/auth/signup", json={
            "email": f"{role}@example.com", "password": "hunter2hunter2", "display_name": role.title(),
        })
        other = other_response.json()
        store.add_membership(organization_id=organization["id"], user_id=other["user"]["id"], role=role)
        token = _session_token(other_response)
        store.set_active_organization_for_token(token, organization_public_id=organization["public_id"])
        assert client.get("/api/user/organizations").json()["create_organization_from"] is None
        denied = client.post(
            "/api/user/organizations",
            json={"name": f"{role} org", "expected_organization_public_id": organization["public_id"]},
            headers={**_csrf_headers(other_response), "Idempotency-Key": f"{role}-key-1"},
        )
        assert denied.status_code == 403

    # An inactive stored active organization fails closed rather than selecting another owner org.
    from app.auth.passwords import hash_password

    store.create_test_id(
        organization_id=organization["id"], created_by_user_id=owner["user"]["id"],
        email="managed-owner@example.com", display_name="Managed Owner",
        password_hash=hash_password("managedpass1234"), role="owner",
    )
    managed_login = client.post("/auth/login", json={
        "email": "managed-owner@example.com", "password": "managedpass1234",
    })
    assert managed_login.status_code == 200
    assert client.get("/api/user/organizations").json()["create_organization_from"] is None
    managed_denied = client.post(
        "/api/user/organizations",
        json={"name": "Managed create", "expected_organization_public_id": organization["public_id"]},
        headers={**_csrf_headers(managed_login), "Idempotency-Key": "managed-owner-key"},
    )
    assert managed_denied.status_code == 403

    second = store.create_organization(name="Second owner org", created_by_user_id=owner["user"]["id"])
    store.add_membership(organization_id=second["id"], user_id=owner["user"]["id"], role="owner")
    owner_login = client.post("/auth/login", json={
        "email": SIGNUP["email"], "password": SIGNUP["password"],
    })
    assert owner_login.status_code == 200
    with store._sessions.begin() as db:
        db.execute(update(Organization).where(Organization.id == organization["id"]).values(status="inactive"))
    inactive = client.post(
        "/api/user/organizations",
        json={"name": "Should fail", "expected_organization_public_id": organization["public_id"]},
        headers={**_csrf_headers(owner_login), "Idempotency-Key": "inactive-owner-key"},
    )
    assert inactive.status_code == 403
    assert client.get("/api/user/organizations").json()["create_organization_from"] is None


def test_organization_creation_rollback_concurrency_and_revoked_replay(auth_client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import contextlib
    import hashlib

    from sqlalchemy import func, select, update

    import app.stores.identity_db as identity_db
    from app.stores.identity_db import Organization, OrganizationMembership, OrganizationCreationReceipt

    store, client = auth_client
    signup = client.post("/auth/signup", json=SIGNUP).json()
    user_id = signup["user"]["id"]
    organization = store.get_organization_by_public_id(signup["organization"]["public_id"])
    session = store.validate_session(_session_token(client.post("/auth/login", json={
        "email": SIGNUP["email"], "password": SIGNUP["password"],
    })))
    fingerprint = hashlib.sha256(b"Concurrent Org").hexdigest()
    key_hash = hashlib.sha256(b"concurrent-key").hexdigest()

    def failing_receipt_init(self, *args, **kwargs):
        raise RuntimeError("injected receipt write failure")

    # Keep the mapped class intact so later queries still work; fail only after both flushes.
    with monkeypatch.context() as patch:
        patch.setattr(identity_db.OrganizationCreationReceipt, "__init__", failing_receipt_init)
        with pytest.raises(RuntimeError, match="injected receipt write failure"):
            store.create_organization_for_owner(
                actor_user_id=user_id, auth_session_id=session["id"],
                expected_organization_public_id=organization["public_id"], name="Rollback Org",
                name_fingerprint=hashlib.sha256(b"Rollback Org").hexdigest(),
                idempotency_key_hash=hashlib.sha256(b"rollback-key").hexdigest(),
            )
    with store._sessions() as db:
        assert db.scalar(select(func.count()).select_from(Organization).where(Organization.name == "Rollback Org")) == 0
        assert db.scalar(select(func.count()).select_from(OrganizationMembership).where(OrganizationMembership.user_id == user_id)) == 1

    def create(_):
        return store.create_organization_for_owner(
            actor_user_id=user_id, auth_session_id=session["id"],
            expected_organization_public_id=organization["public_id"], name="Concurrent Org",
            name_fingerprint=fingerprint, idempotency_key_hash=key_hash,
        )

    # Bypass the process-local lock so the two threads use their own sessions and PostgreSQL row locks.
    with monkeypatch.context() as patch:
        patch.setattr(store, "_lock", contextlib.nullcontext())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, range(2)))
    assert results[0]["public_id"] == results[1]["public_id"]
    with store._sessions() as db:
        assert db.scalar(select(func.count()).select_from(Organization).where(Organization.name == "Concurrent Org")) == 1
        assert db.scalar(select(func.count()).select_from(OrganizationCreationReceipt)) == 1
        created = db.scalar(select(Organization).where(Organization.public_id == results[0]["public_id"]))
        assert created is not None

    with store._sessions.begin() as db:
        db.execute(
            update(OrganizationMembership)
            .where(
                OrganizationMembership.organization_id == created.id,
                OrganizationMembership.user_id == created.created_by_user_id,
            )
            .values(role="member")
        )
    with pytest.raises(identity_db.OrganizationCreationError) as revoked:
        create(0)
    assert revoked.value.status_code == 403
