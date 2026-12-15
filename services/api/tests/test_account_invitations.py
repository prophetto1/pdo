"""Plan 1.5 T6: /api/user/account + organization invitations.

Locks acceptance items 4 and 5: the account endpoint answers from the session
and ignores client-supplied user ids; invitations ride the tenancy seam
(non-member 404), with role rules inside the organization (member invite -> 403).
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _harness(postgres_db):
    from app.routes.auth import router as auth_router
    from app.routes.invitations import router as invitations_router
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    app = FastAPI()
    app.state.identity_store = store
    app.include_router(auth_router)
    app.include_router(invitations_router)
    return store, app


def _signup(client, email, name):
    response = client.post(
        "/auth/signup",
        json={"email": email, "password": "hunter2hunter2", "display_name": name},
    )
    assert response.status_code == 201
    return response.json(), {
        "csrf": response.cookies.get("pdo_csrf"),
        "session": response.cookies.get("pdo_session"),
    }


@pytest.fixture()
def world(postgres_db):
    store, app = _harness(postgres_db)
    with TestClient(app) as client:
        owner_body, owner_token = _signup(client, "owner@example.com", "Owner")
        invitee_body, invitee_token = _signup(client, "invitee@example.com", "Invitee")
        owner = {**owner_body, **owner_token}
        invitee = {**invitee_body, **invitee_token}
        yield store, client, owner, invitee


def _session_cookies(signup_body):
    return {
        "pdo_csrf": signup_body["csrf"],
        "pdo_session": signup_body["session"],
    }


def _csrf_headers(signup_body):
    return {"X-CSRF-Token": signup_body["csrf"]}


# --- /api/user/account ---------------------------------------------------------


def test_account_returns_session_user_and_ignores_client_supplied_ids(world):
    _, client, owner, invitee = world

    # Clear cookies so Bearer header is used instead of the last signup's cookie
    client.cookies.clear()

    response = client.get(
        f"/api/user/account?user_id={invitee['user']['id']}",
        cookies=_session_cookies(owner),
    )
    assert response.status_code == 200
    # The session, not the query param, decides whose account this is.
    assert response.json()["user"]["id"] == owner["user"]["id"]
    assert response.json()["user"]["email"] == "owner@example.com"


def test_account_requires_a_valid_session(world):
    _, client, owner, _ = world
    client.cookies.clear()
    assert client.get("/api/user/account").status_code == 401

    client.post(
        "/auth/logout",
        cookies=_session_cookies(owner),
        headers=_csrf_headers(owner),
    )
    client.cookies.clear()
    assert client.get("/api/user/account", cookies=_session_cookies(owner)).status_code == 401


# --- /api/o/{organization_public_id}/invitations -----------------------------------


def test_owner_invites_existing_user_who_then_has_membership(world):
    store, client, owner, invitee = world
    organization_public_id = owner["organization"]["public_id"]

    client.cookies.clear()
    response = client.post(
        f"/api/o/{organization_public_id}/invitations",
        json={"email": "Invitee@Example.com", "role": "member"},  # case-insensitive
        cookies=_session_cookies(owner),
        headers=_csrf_headers(owner),
    )
    assert response.status_code == 201
    assert response.json()["membership"]["role"] == "member"

    # Server-side truth: the membership row exists.
    organization = store.get_organization_by_public_id(organization_public_id)
    membership = store.get_membership(
        organization_id=organization["id"], user_id=invitee["user"]["id"]
    )
    assert membership is not None and membership["role"] == "member"


def test_non_member_gets_404_member_gets_403(world):
    _, client, owner, invitee = world
    organization_public_id = owner["organization"]["public_id"]
    payload = {"email": "owner@example.com", "role": "member"}

    # Non-member: the tenancy seam fails closed before role logic runs.
    client.cookies.clear()
    assert (
        client.post(
            f"/api/o/{organization_public_id}/invitations",
            json=payload,
            cookies=_session_cookies(invitee),
            headers=_csrf_headers(invitee),
        ).status_code
        == 404
    )

    # Make invitee a plain member; inviting is still owner/admin-only -> 403.
    client.cookies.clear()
    client.post(
        f"/api/o/{organization_public_id}/invitations",
        json={"email": "invitee@example.com", "role": "member"},
        cookies=_session_cookies(owner),
        headers=_csrf_headers(owner),
    )
    client.cookies.clear()
    assert (
        client.post(
            f"/api/o/{organization_public_id}/invitations",
            json=payload,
            cookies=_session_cookies(invitee),
            headers=_csrf_headers(invitee),
        ).status_code
        == 403
    )


def test_duplicate_unknown_email_and_owner_role_are_rejected(world):
    _, client, owner, _ = world
    organization_public_id = owner["organization"]["public_id"]
    headers = _csrf_headers(owner)
    cookies = _session_cookies(owner)

    client.cookies.clear()
    first = client.post(
        f"/api/o/{organization_public_id}/invitations",
        json={"email": "invitee@example.com"},
        cookies=cookies,
        headers=headers,
    )
    assert first.status_code == 201

    client.cookies.clear()
    duplicate = client.post(
        f"/api/o/{organization_public_id}/invitations",
        json={"email": "invitee@example.com"},
        cookies=cookies,
        headers=headers,
    )
    assert duplicate.status_code == 409

    client.cookies.clear()
    unknown = client.post(
        f"/api/o/{organization_public_id}/invitations",
        json={"email": "ghost@example.com"},
        cookies=cookies,
        headers=headers,
    )
    assert unknown.status_code == 404

    client.cookies.clear()
    grant_owner = client.post(
        f"/api/o/{organization_public_id}/invitations",
        json={"email": "invitee@example.com", "role": "owner"},
        cookies=cookies,
        headers=headers,
    )
    assert grant_owner.status_code == 422  # ownership is never granted by invite


# --- contracts -------------------------------------------------------------------


def test_t6_routes_have_registered_contracts():
    from app.endpoint_contract import endpoint_policy_for_path

    account = endpoint_policy_for_path("GET", "/api/user/account")
    assert account.auth == "user-session" and account.surface == "identity"

    invitations = endpoint_policy_for_path(
        "POST", "/api/o/{organization_public_id}/invitations"
    )
    assert invitations.auth == "user-session" and invitations.surface == "identity"
