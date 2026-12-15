"""Auth0 OAuth callback with the S1 link rule.

A fake provider stands in for the external IdP boundary only — attempt rows,
state hashing/expiry/replay, the S1 decision tree, credentials, organizations,
and sessions all run the real code paths.
"""

from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.oauth_providers import OAuthIdentity, load_oauth_providers


class FakeProvider:
    name = "auth0"
    uses_pkce = True

    def __init__(self):
        self.identity: OAuthIdentity | None = None
        self.seen_code_verifier = "unset"
        self.seen_connection: str | None = None
        self.seen_redirect_uri = "unset"

    def authorize_url(
        self,
        *,
        state: str,
        redirect_uri: str,
        code_verifier: str,
        connection: str | None = None,
    ) -> str:
        self.seen_connection = connection
        self.seen_redirect_uri = redirect_uri
        return f"https://idp.example/authorize?state={state}&redirect_uri={redirect_uri}"

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str | None):
        self.seen_code_verifier = code_verifier
        self.seen_redirect_uri = redirect_uri
        if self.identity is None:
            raise RuntimeError("exchange failure")
        return self.identity


@pytest.fixture
def oauth_harness(postgres_db, monkeypatch):
    from app.routes.auth import router as auth_router
    from app.routes.oauth import router as oauth_router
    from app.stores.identity_db import SqlAlchemyIdentityStore

    # This harness selects the account mode through application state.
    monkeypatch.delenv("PDO_SINGLE_OWNER", raising=False)
    monkeypatch.setenv("PDO_PUBLIC_WEB_ORIGIN", "https://dev.pdo101.pages.dev")

    store = SqlAlchemyIdentityStore(postgres_db)
    fake = FakeProvider()
    app = FastAPI()
    app.state.identity_store = store
    app.state.oauth_providers = {"auth0": fake}
    app.state.auth_single_owner = False
    app.include_router(auth_router)
    app.include_router(oauth_router)
    with TestClient(app) as client:
        yield store, fake, client


def _start_and_get_state(client) -> str:
    response = client.get("/auth/oauth/auth0", follow_redirects=False)
    assert response.status_code == 302
    return parse_qs(urlparse(response.headers["location"]).query)["state"][0]


def test_single_owner_mode_disables_all_oauth_entry_points(oauth_harness):
    store, _, client = oauth_harness
    client.app.state.auth_single_owner = True

    assert client.get("/auth/oauth/auth0", follow_redirects=False).status_code == 403
    assert (
        client.get(
            "/auth/oauth/auth0/callback",
            params={"code": "unused", "state": "pdo_os_unused"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    payload = {"test": "pending-completion"}
    ticket = store.create_oauth_completion(payload=payload)
    assert client.post("/auth/oauth/exchange", json={"ticket": ticket}).status_code == 403
    assert store.consume_oauth_completion(ticket) == payload


def _callback(client, state):
    response = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": state},
        follow_redirects=False,
    )
    assert response.status_code == 302
    location = response.headers["location"]
    parsed = urlparse(location)
    assert parsed.path == "/auth/complete", location
    ticket = parse_qs(parsed.query)["ticket"][0]
    exchange = client.post("/auth/oauth/exchange", json={"ticket": ticket})
    assert exchange.status_code == 200
    return exchange


def _unique_email(local: str) -> str:
    return f"{local}-{uuid.uuid4().hex[:8]}@example.com"


def _existing_password_user(store, client, email: str) -> dict[str, Any]:
    from app.auth.passwords import hash_password

    user = store.create_user(email=email, display_name="Jon")
    store.add_password_credential(
        user_id=user["id"],
        email_normalized=user["email_normalized"],
        password_hash=hash_password("hunter2hunter2"),
    )
    organization = store.create_organization(
        name="Jon organization",
        created_by_user_id=user["id"],
    )
    store.add_membership(
        organization_id=organization["id"],
        user_id=user["id"],
        role="owner",
    )
    return {"user": user, "organization": organization}


def _provider_id(label: str) -> str:
    return f"a0-{label}-{uuid.uuid4().hex[:8]}"


def test_unknown_provider_404_and_unconfigured_503(oauth_harness):
    _, _, client = oauth_harness
    assert client.get("/auth/oauth/gitlab", follow_redirects=False).status_code == 404
    assert client.get("/auth/oauth/github", follow_redirects=False).status_code == 404
    client.app.state.oauth_providers = {}
    assert client.get("/auth/oauth/auth0", follow_redirects=False).status_code == 503


def test_auth0_provider_loader_uses_auth0_env_only():
    providers = load_oauth_providers(
        {
            "PDO_AUTH0_DOMAIN": "tenant.us.auth0.com/",
            "PDO_AUTH0_CLIENT_ID": "auth0-client",
            "PDO_AUTH0_CLIENT_SECRET": "auth0-secret",
            "UNRELATED_GOOGLE_CLIENT_ID": "ignored-google-client",
            "UNRELATED_GITHUB_CLIENT_ID": "ignored-github-client",
        }
    )

    assert list(providers) == ["auth0"]
    provider = providers["auth0"]
    url = provider.authorize_url(
        state="pdo_os_test",
        redirect_uri="https://dev.pdo101.pages.dev/auth/oauth/auth0/callback",
        code_verifier="verifier",
    )
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "tenant.us.auth0.com"
    assert parsed.path == "/authorize"
    assert query["client_id"] == ["auth0-client"]
    assert query["scope"] == ["openid email profile"]
    assert query["code_challenge_method"] == ["S256"]
    assert "code_challenge" in query

    hinted_url = provider.authorize_url(
        state="pdo_os_test",
        redirect_uri="https://dev.pdo101.pages.dev/auth/oauth/auth0/callback",
        code_verifier="verifier",
        connection="github",
    )
    assert parse_qs(urlparse(hinted_url).query)["connection"] == ["github"]


def test_auth0_provider_loader_requires_complete_valid_config():
    assert load_oauth_providers({}) == {}
    assert (
        load_oauth_providers(
            {
                "PDO_AUTH0_DOMAIN": "tenant.us.auth0.com",
                "PDO_AUTH0_CLIENT_ID": "auth0-client",
            }
        )
        == {}
    )
    with pytest.raises(ValueError):
        load_oauth_providers(
            {
                "PDO_AUTH0_DOMAIN": "https://tenant.us.auth0.com/path",
                "PDO_AUTH0_CLIENT_ID": "auth0-client",
                "PDO_AUTH0_CLIENT_SECRET": "auth0-secret",
            }
        )


def test_oauth_start_uses_public_web_origin(oauth_harness):
    _, fake, client = oauth_harness
    client.get("/auth/oauth/auth0", follow_redirects=False)
    assert fake.seen_redirect_uri == "https://dev.pdo101.pages.dev/auth/oauth/auth0/callback"


def test_oauth_start_passes_auth0_connection_hint(oauth_harness):
    _, fake, client = oauth_harness
    response = client.get(
        "/auth/oauth/auth0",
        params={"connection": "google-oauth2", "next": "/home"},
        follow_redirects=False,
    )
    location = response.headers["location"]

    assert response.status_code == 302
    assert fake.seen_connection == "google-oauth2"
    state = parse_qs(urlparse(location).query)["state"][0]
    callback = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": state},
        follow_redirects=False,
    )
    assert "next=%2Fhome" in callback.headers["location"]


def test_oauth_start_rejects_invalid_auth0_connection_hint(oauth_harness):
    _, _, client = oauth_harness
    response = client.get(
        "/auth/oauth/auth0",
        params={"connection": "https://evil.example"},
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert "connection" in response.json()["detail"].lower()


def test_verified_email_links_to_existing_user_never_a_second_account(oauth_harness):
    store, fake, client = oauth_harness
    email = _unique_email("jon")
    provider_account_id = _provider_id("link")
    existing = _existing_password_user(store, client, email)
    fake.identity = OAuthIdentity(provider_account_id, email.title(), email_verified=True)

    response = _callback(client, _start_and_get_state(client))

    body = response.json()
    assert body["created"] is False
    assert body["user"]["id"] == existing["user"]["id"]
    linked = store.find_credential_by_provider_account(
        provider="auth0", provider_account_id=provider_account_id
    )
    assert linked is not None and linked["user_id"] == existing["user"]["id"]
    assert fake.seen_code_verifier


def test_unverified_email_with_existing_account_requires_login_then_link(oauth_harness):
    store, fake, client = oauth_harness
    email = _unique_email("jon")
    provider_account_id = _provider_id("unverified")
    _existing_password_user(store, client, email)
    fake.identity = OAuthIdentity(provider_account_id, email, email_verified=False)

    response = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": _start_and_get_state(client)},
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert "auth_error" in response.headers["location"]
    assert (
        store.find_credential_by_provider_account(
            provider="auth0", provider_account_id=provider_account_id
        )
        is None
    )


def test_verified_unknown_email_signs_up_with_personal_organization(oauth_harness):
    store, fake, client = oauth_harness
    email = _unique_email("new")
    fake.identity = OAuthIdentity(_provider_id("new"), email, email_verified=True)

    exchange = _callback(client, _start_and_get_state(client))
    body = exchange.json()
    token = exchange.cookies.get("pdo_session")

    assert body["created"] is True
    assert not body["organization"]["public_id"].startswith("wsp_")
    user = store.find_user_by_email(email)
    organization = store.get_organization_by_public_id(body["organization"]["public_id"])
    membership = store.get_membership(
        organization_id=organization["id"],
        user_id=user["id"],
    )
    assert membership is not None and membership["role"] == "owner"
    assert body.get("project") is None
    assert body.get("chat_session") is None
    assert body["default_route"] == f"/o/{organization['public_id']}/projects"
    assert store.list_projects_for_user(organization_id=organization["id"], user_id=user["id"]) == []
    session = store.validate_session(token)
    assert session["active_project_id"] is None
    assert session["active_chat_session_id"] is None


def test_unverified_unknown_email_is_rejected(oauth_harness):
    store, fake, client = oauth_harness
    email = _unique_email("shady")
    fake.identity = OAuthIdentity(_provider_id("shady"), email, email_verified=False)

    response = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": _start_and_get_state(client)},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert "auth_error" in response.headers["location"]
    assert store.find_user_by_email(email) is None


def test_returning_provider_credential_logs_in_without_duplicates(oauth_harness):
    _, fake, client = oauth_harness
    email = _unique_email("returning")
    fake.identity = OAuthIdentity(_provider_id("new"), email, email_verified=True)
    first = _callback(client, _start_and_get_state(client)).json()

    second = _callback(client, _start_and_get_state(client))
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["user"]["id"] == first["user"]["id"]


def test_state_is_single_use_and_garbage_state_fails_closed(oauth_harness):
    _, fake, client = oauth_harness
    fake.identity = OAuthIdentity(_provider_id("replay"), _unique_email("replay"), email_verified=True)
    state = _start_and_get_state(client)

    assert _callback(client, state).status_code == 200
    replay = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": state},
        follow_redirects=False,
    )
    assert replay.status_code == 302
    assert "auth_error" in replay.headers["location"]
    garbage = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": "pdo_os_garbage"},
        follow_redirects=False,
    )
    assert garbage.status_code == 302
    assert "auth_error" in garbage.headers["location"]


def test_oauth_ticket_is_single_use(oauth_harness):
    _, fake, client = oauth_harness
    fake.identity = OAuthIdentity(_provider_id("ticket"), _unique_email("ticket"), email_verified=True)
    callback = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": _start_and_get_state(client)},
        follow_redirects=False,
    )
    ticket = parse_qs(urlparse(callback.headers["location"]).query)["ticket"][0]
    first = client.post("/auth/oauth/exchange", json={"ticket": ticket})
    second = client.post("/auth/oauth/exchange", json={"ticket": ticket})
    assert first.status_code == 200
    assert second.status_code == 400


def test_oauth_routes_have_public_contracts():
    from app.endpoint_contract import endpoint_policy_for_path

    start = endpoint_policy_for_path("GET", "/auth/oauth/{provider_name}")
    callback = endpoint_policy_for_path("GET", "/auth/oauth/{provider_name}/callback")
    exchange = endpoint_policy_for_path("POST", "/auth/oauth/exchange")
    assert start.auth == callback.auth == exchange.auth == "public"
    assert start.surface == callback.surface == exchange.surface == "identity"
