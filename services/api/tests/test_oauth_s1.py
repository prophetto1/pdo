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
    monkeypatch.setenv("PDO_PUBLIC_WEB_ORIGIN", "https://web.pdo.test")
    monkeypatch.setenv("PDO_PUBLIC_API_ORIGIN", "https://api.pdo.test")

    store = SqlAlchemyIdentityStore(postgres_db)
    fake = FakeProvider()
    app = FastAPI()
    app.state.identity_store = store
    app.state.oauth_providers = {"auth0": fake}
    app.state.auth_single_owner = False
    app.include_router(auth_router)
    app.include_router(oauth_router)
    with TestClient(app, base_url="https://api.pdo.test") as client:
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


def test_oauth_capability_fails_closed_unless_enabled_and_configured(oauth_harness, monkeypatch):
    store, _, client = oauth_harness
    monkeypatch.delenv("PDO_OAUTH_GITHUB_ENABLED", raising=False)
    assert client.get("/auth/oauth/providers").json() == {"providers": []}

    monkeypatch.setenv("PDO_OAUTH_GITHUB_ENABLED", "true")
    assert client.get("/auth/oauth/providers").json() == {
        "providers": [{"id": "github", "label": "GitHub", "connection": "github"}]
    }

    client.app.state.oauth_providers = {}
    assert client.get("/auth/oauth/providers").json() == {"providers": []}
    client.app.state.oauth_providers = {"auth0": object()}

    client.app.state.identity_store = None
    assert client.get("/auth/oauth/providers").json() == {"providers": []}
    client.app.state.identity_store = store

    monkeypatch.delenv("PDO_PUBLIC_WEB_ORIGIN", raising=False)
    assert client.get("/auth/oauth/providers").json() == {"providers": []}
    monkeypatch.setenv("PDO_PUBLIC_WEB_ORIGIN", "https://web.pdo.test")

    monkeypatch.setenv("PDO_PUBLIC_API_ORIGIN", "https://user:pass@api.pdo.test")
    assert client.get("/auth/oauth/providers").json() == {"providers": []}
    monkeypatch.setenv("PDO_PUBLIC_API_ORIGIN", "https://api.pdo.test")
    assert client.get("/auth/oauth/providers").json() == {
        "providers": [{"id": "github", "label": "GitHub", "connection": "github"}]
    }


def test_oauth_capability_fails_closed_in_single_owner_mode(oauth_harness, monkeypatch):
    _, _, client = oauth_harness
    monkeypatch.setenv("PDO_OAUTH_GITHUB_ENABLED", "true")
    client.app.state.auth_single_owner = True
    assert client.get("/auth/oauth/providers").json() == {"providers": []}
    assert client.get("/auth/oauth/auth0", follow_redirects=False).status_code == 403


def test_binding_cookie_secure_follows_trusted_api_origin_not_forwarded_header(
    oauth_harness, monkeypatch
):
    _, _, client = oauth_harness
    monkeypatch.setenv("PDO_PUBLIC_API_ORIGIN", "https://api.pdo.test")
    secure_start = client.get(
        "/auth/oauth/auth0",
        headers={"x-forwarded-proto": "http"},
        follow_redirects=False,
    )
    assert "secure" in secure_start.headers.get("set-cookie", "").lower()

    monkeypatch.setenv("PDO_PUBLIC_API_ORIGIN", "http://127.0.0.1:8840")
    plain_start = client.get(
        "/auth/oauth/auth0",
        headers={"x-forwarded-proto": "https"},
        follow_redirects=False,
    )
    assert "secure" not in plain_start.headers.get("set-cookie", "").lower()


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


def test_oauth_start_uses_trusted_api_callback_origin_distinct_from_web_completion(
    oauth_harness,
):
    _, fake, client = oauth_harness
    fake.identity = OAuthIdentity(_provider_id("origin"), _unique_email("origin"), email_verified=True)

    start = client.get("/auth/oauth/auth0", follow_redirects=False)
    assert start.status_code == 302
    assert fake.seen_redirect_uri == "https://api.pdo.test/auth/oauth/auth0/callback"
    set_cookie = start.headers.get("set-cookie", "")
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    assert "pdo_oauth_binding=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "path=/auth/oauth" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()
    assert f"pdo_oauth_binding={state}" in set_cookie

    completion = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": state},
        follow_redirects=False,
    )
    assert completion.status_code == 302
    assert completion.headers["location"].startswith("https://web.pdo.test/auth/complete?")
    assert "Max-Age=0" in completion.headers.get("set-cookie", "")


def test_dev_loopback_configuration_uses_exact_api_callback_origin(oauth_harness, monkeypatch):
    _, fake, client = oauth_harness
    monkeypatch.setenv("PDO_PUBLIC_API_ORIGIN", "http://127.0.0.1:8840")
    monkeypatch.setenv("PDO_PUBLIC_WEB_ORIGIN", "http://127.0.0.1:8800")
    fake.identity = OAuthIdentity(_provider_id("dev"), _unique_email("dev"), email_verified=True)

    start = client.get("/auth/oauth/auth0", follow_redirects=False)
    assert start.status_code == 302
    assert fake.seen_redirect_uri == "http://127.0.0.1:8840/auth/oauth/auth0/callback"
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

    completion = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": state},
        follow_redirects=False,
    )
    assert completion.status_code == 302
    assert completion.headers["location"].startswith("http://127.0.0.1:8800/auth/complete?")


def test_loopback_request_origin_fallback_is_allowed_without_explicit_api_origin(
    oauth_harness, monkeypatch
):
    _, fake, client = oauth_harness
    monkeypatch.delenv("PDO_PUBLIC_API_ORIGIN", raising=False)
    with TestClient(client.app, base_url="http://127.0.0.1:8840") as local:
        response = local.get("/auth/oauth/auth0", follow_redirects=False)
    assert response.status_code == 302
    assert fake.seen_redirect_uri == "http://127.0.0.1:8840/auth/oauth/auth0/callback"


def test_non_loopback_configuration_requires_explicit_api_origin(oauth_harness, monkeypatch):
    _, _, client = oauth_harness
    monkeypatch.delenv("PDO_PUBLIC_API_ORIGIN", raising=False)
    with TestClient(client.app, base_url="https://api.pdo.test") as hosted:
        with pytest.raises(RuntimeError, match="PDO_PUBLIC_API_ORIGIN"):
            hosted.get("/auth/oauth/auth0", follow_redirects=False)


@pytest.mark.parametrize(
    "configured",
    [
        "api.pdo.test",
        "https://user:pass@api.pdo.test",
        "https://api.pdo.test/base",
        "https://api.pdo.test?x=1",
        "https://api.pdo.test#frag",
    ],
)
def test_explicit_api_origin_must_be_a_bare_origin(monkeypatch, configured):
    from app.auth.public_origin import public_api_origin

    monkeypatch.setenv("PDO_PUBLIC_API_ORIGIN", configured)
    with pytest.raises(RuntimeError):
        public_api_origin()


def test_callback_from_another_browser_is_rejected_without_consuming_the_attempt(oauth_harness):
    store, fake, client = oauth_harness
    email = _unique_email("foreign")
    provider_account_id = _provider_id("foreign")
    fake.identity = OAuthIdentity(provider_account_id, email, email_verified=True)
    state = _start_and_get_state(client)

    with TestClient(client.app) as other_browser:
        foreign = other_browser.get(
            "/auth/oauth/auth0/callback",
            params={"code": "fake-code", "state": state},
            follow_redirects=False,
        )
    assert foreign.status_code == 302
    assert "auth_error" in foreign.headers["location"]
    assert "pdo_session" not in foreign.cookies
    assert "pdo_oauth_binding" not in foreign.headers.get("set-cookie", "")
    assert store.find_user_by_email(email) is None

    exchange = _callback(client, state)
    assert exchange.status_code == 200
    user = store.find_user_by_email(email)
    assert user is not None and exchange.json()["user"]["id"] == user["id"]


def test_callback_with_mismatched_binding_cookie_fails_closed_and_keeps_cookie(oauth_harness):
    _, fake, client = oauth_harness
    fake.identity = OAuthIdentity(_provider_id("mismatch"), _unique_email("mismatch"), email_verified=True)
    state = _start_and_get_state(client)

    with TestClient(client.app) as tampering_browser:
        tampering_browser.cookies.set("pdo_oauth_binding", "tampered-binding-value")
        response = tampering_browser.get(
            "/auth/oauth/auth0/callback",
            params={"code": "fake-code", "state": state},
            follow_redirects=False,
        )
    assert response.status_code == 302
    assert "auth_error" in response.headers["location"]
    assert "pdo_oauth_binding" not in response.headers.get("set-cookie", "")

    assert _callback(client, state).status_code == 200


def test_malformed_callback_without_state_does_not_burn_the_attempt(oauth_harness):
    _, fake, client = oauth_harness
    fake.identity = OAuthIdentity(_provider_id("malformed"), _unique_email("malformed"), email_verified=True)
    state = _start_and_get_state(client)

    bare = client.get("/auth/oauth/auth0/callback", follow_redirects=False)
    assert bare.status_code == 302
    assert "auth_error" in bare.headers["location"]
    assert "pdo_oauth_binding" not in bare.headers.get("set-cookie", "")

    assert _callback(client, state).status_code == 200


def test_provider_cancellation_returns_to_sign_in_without_a_session(oauth_harness):
    _, _, client = oauth_harness
    start = client.get("/auth/oauth/auth0", params={"next": "/home"}, follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

    callback = client.get(
        "/auth/oauth/auth0/callback",
        params={"state": state, "error": "access_denied"},
        follow_redirects=False,
    )
    assert callback.status_code == 302
    location = urlparse(callback.headers["location"])
    query = parse_qs(location.query)
    assert f"{location.scheme}://{location.netloc}" == "https://web.pdo.test"
    assert location.path == "/login"
    assert query["auth_error"] == ["sign-in was cancelled"]
    assert query["next"] == ["/home"]
    assert "pdo_session" not in callback.cookies
    assert "Max-Age=0" in callback.headers.get("set-cookie", "")


def test_provider_error_and_missing_code_fail_closed_after_consume(oauth_harness):
    _, _, client = oauth_harness

    state = _start_and_get_state(client)
    errored = client.get(
        "/auth/oauth/auth0/callback",
        params={"state": state, "error": "server_error"},
        follow_redirects=False,
    )
    assert errored.status_code == 302
    assert parse_qs(urlparse(errored.headers["location"]).query)["auth_error"] == [
        "oauth sign-in failed"
    ]
    assert "pdo_session" not in errored.cookies
    assert "Max-Age=0" in errored.headers.get("set-cookie", "")
    replay = client.get(
        "/auth/oauth/auth0/callback",
        params={"code": "fake-code", "state": state},
        follow_redirects=False,
    )
    assert "auth_error" in replay.headers["location"]

    state = _start_and_get_state(client)
    missing_code = client.get(
        "/auth/oauth/auth0/callback",
        params={"state": state},
        follow_redirects=False,
    )
    assert missing_code.status_code == 302
    query = parse_qs(urlparse(missing_code.headers["location"]).query)
    assert query["auth_error"] == ["oauth sign-in failed"]
    assert "pdo_session" not in missing_code.cookies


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
    providers = endpoint_policy_for_path("GET", "/auth/oauth/providers")
    assert start.auth == callback.auth == exchange.auth == "public"
    assert start.surface == callback.surface == exchange.surface == "identity"
    assert providers.auth == "public"
    assert providers.surface == "identity"
