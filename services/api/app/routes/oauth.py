"""OAuth sign-in routes — Auth0 identity, PDO sessions.

Browser flow:
  GET /auth/oauth/{provider} → IdP → GET /auth/oauth/{provider}/callback
  → 302 /auth/complete?ticket=… → SPA exchanges ticket for session JSON.

The S1 lock, encoded in the callback:
- a returning provider credential logs in (keyed on the provider's immutable
  account id, never on mutable email);
- an IdP-VERIFIED email that matches an existing user LINKS the new provider
  credential to that user — never a second account;
- an UNVERIFIED email that matches an existing user requires login-then-link
  (409) — prevents unverified-email account takeover;
- a verified unknown email signs up (user + personal workspace + session);
- an unverified unknown email is rejected (403).

State is a server-side single-use hashed attempt row (borrowed shape from
writing-system). The callback verifies the initiating browser through an
HttpOnly binding cookie before consuming the attempt; replay, foreign-browser
callbacks, malformed callbacks and expiry fail closed with a safe sign-in
redirect. Provider cancellation (for example access_denied) returns to sign-in
with a normal error message and never creates a session.
"""

from __future__ import annotations

import hmac
import os
import re
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.auth.bootstrap import build_session_payload
from app.auth.oauth_providers import new_code_verifier
from app.auth.public_origin import (
    oauth_redirect_uri,
    public_api_origin,
    public_web_origin,
    safe_return_to,
)
from app.auth.session_transport import bind_browser_session
from app.auth.single_owner import single_owner_enabled

router = APIRouter()

_AUTH0_CONNECTION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
OAUTH_BINDING_COOKIE_NAME = "pdo_oauth_binding"
_OAUTH_BINDING_COOKIE_PATH = "/auth/oauth"
_OAUTH_BINDING_COOKIE_MAX_AGE_SECONDS = 600


class OAuthExchangeRequest(BaseModel):
    ticket: str = Field(min_length=1)


class OAuthProviderCapability(BaseModel):
    id: str
    label: str
    connection: str


class OAuthCapabilities(BaseModel):
    providers: list[OAuthProviderCapability]


_OAUTH_GITHUB_ENABLED_ENV = "PDO_OAUTH_GITHUB_ENABLED"
_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})


def register_routes(main_module) -> None:  # handlers are local to this module
    return None


def _store(request: Request):
    store = getattr(request.app.state, "identity_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")
    return store


def _provider(request: Request, name: str):
    providers = getattr(request.app.state, "oauth_providers", None) or {}
    if name != "auth0":
        raise HTTPException(status_code=404, detail="unknown oauth provider")
    provider = providers.get(name)
    if provider is None:
        raise HTTPException(status_code=503, detail=f"oauth provider {name} is not configured")
    return provider


def _require_oauth_enabled(request: Request) -> None:
    if single_owner_enabled(request):
        raise HTTPException(
            status_code=403,
            detail="oauth sign-in is disabled in single-owner mode",
        )


def _login_error_redirect(message: str, *, return_to: str | None = None) -> RedirectResponse:
    params: dict[str, str] = {"auth_error": message}
    if return_to:
        params["next"] = return_to
    query = urlencode(params)
    return RedirectResponse(f"{public_web_origin()}/login?{query}", status_code=302)


def _oauth_binding_cookie_secure(request: Request) -> bool:
    # Derive cookie protection from the trusted API origin the browser is sent
    # to, never from a raw request header such as X-Forwarded-Proto.
    return public_api_origin(request).startswith("https://")


def _set_oauth_binding_cookie(response: Response, request: Request, state_value: str) -> None:
    response.set_cookie(
        key=OAUTH_BINDING_COOKIE_NAME,
        value=state_value,
        max_age=_OAUTH_BINDING_COOKIE_MAX_AGE_SECONDS,
        path=_OAUTH_BINDING_COOKIE_PATH,
        httponly=True,
        secure=_oauth_binding_cookie_secure(request),
        samesite="lax",
    )


def _clear_oauth_binding_cookie(response: Response, request: Request) -> None:
    response.set_cookie(
        key=OAUTH_BINDING_COOKIE_NAME,
        value="",
        max_age=0,
        expires=0,
        path=_OAUTH_BINDING_COOKIE_PATH,
        httponly=True,
        secure=_oauth_binding_cookie_secure(request),
        samesite="lax",
    )


def _browser_binding_matches(request: Request, state: str | None) -> bool:
    returned_state = str(state or "").strip()
    cookie_state = (request.cookies.get(OAUTH_BINDING_COOKIE_NAME) or "").strip()
    if not returned_state or not cookie_state:
        return False
    return hmac.compare_digest(returned_state.encode("utf-8"), cookie_state.encode("utf-8"))


def _finish_callback(response: RedirectResponse, request: Request) -> RedirectResponse:
    _clear_oauth_binding_cookie(response, request)
    return response


def _safe_auth0_connection(connection: str | None) -> str | None:
    if connection is None:
        return None
    value = connection.strip()
    if not value:
        return None
    if not _AUTH0_CONNECTION_RE.fullmatch(value):
        raise HTTPException(status_code=400, detail="invalid Auth0 connection hint")
    return value


def _completion_redirect(
    store,
    *,
    payload: dict[str, Any],
    return_to: str | None,
) -> RedirectResponse:
    ticket = store.create_oauth_completion(payload=payload)
    params: dict[str, str] = {"ticket": ticket}
    if return_to:
        params["next"] = return_to
    query = urlencode(params)
    return RedirectResponse(f"{public_web_origin()}/auth/complete?{query}", status_code=302)


def _resolve_oauth_session(
    store,
    *,
    provider_name: str,
    identity,
) -> dict[str, Any]:
    credential = store.find_credential_by_provider_account(
        provider=provider_name, provider_account_id=identity.provider_account_id
    )
    if credential is not None:
        user = store.get_user(credential["user_id"])
        if user is None or user.get("status") != "active":
            raise HTTPException(status_code=401, detail="account is not active")
        return _session_payload(store, user, created=False)

    existing_user = store.find_user_by_email(identity.email)

    if existing_user is not None:
        if not identity.email_verified:
            raise HTTPException(
                status_code=409,
                detail=(
                    "this email already has an account and the provider did not "
                    "verify it - log in with your password, then link the provider"
                ),
            )
        store.add_oauth_credential(
            user_id=existing_user["id"],
            provider=provider_name,
            provider_account_id=identity.provider_account_id,
            email_normalized=identity.email,
        )
        return _session_payload(store, existing_user, created=False)

    if not identity.email_verified:
        raise HTTPException(
            status_code=403, detail="the provider did not verify this email address"
        )
    user = store.create_user(email=identity.email, display_name="")
    store.add_oauth_credential(
        user_id=user["id"],
        provider=provider_name,
        provider_account_id=identity.provider_account_id,
        email_normalized=identity.email,
    )
    owner_label = user["email_normalized"].split("@")[0]
    organization = store.create_organization(
        name=f"{owner_label}'s organization", created_by_user_id=user["id"]
    )
    store.add_membership(
        organization_id=organization["id"],
        user_id=user["id"],
        role="owner",
    )
    return _session_payload(store, user, created=True, organization=organization)


@router.get("/auth/oauth/providers", response_model=OAuthCapabilities)
def oauth_providers(request: Request) -> OAuthCapabilities:
    """Public discovery of sign-in providers this deployment explicitly enables.

    Fails closed: an empty list when OAuth is disabled in single-owner mode,
    when the provider is not configured, or when the pilot flag is unset.
    """
    if single_owner_enabled(request):
        return OAuthCapabilities(providers=[])
    if getattr(request.app.state, "identity_store", None) is None:
        return OAuthCapabilities(providers=[])
    providers = getattr(request.app.state, "oauth_providers", None) or {}
    if providers.get("auth0") is None:
        return OAuthCapabilities(providers=[])
    enabled = os.environ.get(_OAUTH_GITHUB_ENABLED_ENV, "").strip().lower()
    if enabled not in _TRUTHY_ENV_VALUES:
        return OAuthCapabilities(providers=[])
    try:
        # A partial deployment with a missing or invalid public origin would
        # show a button that immediately fails; keep discovery fail-closed.
        public_api_origin(request)
        public_web_origin()
    except RuntimeError:
        return OAuthCapabilities(providers=[])
    return OAuthCapabilities(
        providers=[OAuthProviderCapability(id="github", label="GitHub", connection="github")]
    )


@router.get("/auth/oauth/{provider_name}")
def oauth_start(
    provider_name: str,
    request: Request,
    next: str | None = Query(default=None, alias="next"),
    connection: str | None = Query(default=None, min_length=1, max_length=80),
) -> RedirectResponse:
    _require_oauth_enabled(request)
    provider = _provider(request, provider_name)
    connection_hint = _safe_auth0_connection(connection)
    redirect_uri = oauth_redirect_uri(provider_name=provider_name, request=request)
    uses_pkce = bool(getattr(provider, "uses_pkce", False))
    code_verifier = new_code_verifier() if uses_pkce else None
    return_to = safe_return_to(next)
    attempt = _store(request).create_oauth_attempt(
        provider=provider_name,
        code_verifier=code_verifier,
        return_to=return_to,
    )
    url = provider.authorize_url(
        state=attempt["state"],
        redirect_uri=redirect_uri,
        code_verifier=code_verifier or "",
        connection=connection_hint,
    )
    response = RedirectResponse(url, status_code=302)
    # Double-submit browser binding: the initiating browser keeps the minted
    # state in a host-only HttpOnly cookie; the PKCE verifier stays server-side.
    _set_oauth_binding_cookie(response, request, attempt["state"])
    return response


@router.get("/auth/oauth/{provider_name}/callback")
def oauth_callback(
    provider_name: str,
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    _require_oauth_enabled(request)
    provider = _provider(request, provider_name)
    store = _store(request)

    # Double-submit browser binding: compare the returned state with the
    # host-only cookie minted for the initiating browser before consuming the
    # one-use attempt. Missing or mismatched values leave the attempt and the
    # current cookie untouched so a stale or foreign callback cannot disturb a
    # new attempt.
    if not _browser_binding_matches(request, state):
        return _login_error_redirect("invalid or expired oauth state")

    attempt = store.consume_oauth_attempt(state or "")
    if attempt is None:
        return _login_error_redirect("invalid or expired oauth state")
    if attempt["provider"] != provider_name:
        return _finish_callback(_login_error_redirect("invalid or expired oauth state"), request)

    return_to = safe_return_to(attempt.get("return_to"))
    if error:
        message = "sign-in was cancelled" if error == "access_denied" else "oauth sign-in failed"
        return _finish_callback(_login_error_redirect(message, return_to=return_to), request)
    if not code:
        return _finish_callback(
            _login_error_redirect("oauth sign-in failed", return_to=return_to), request
        )

    redirect_uri = oauth_redirect_uri(provider_name=provider_name, request=request)
    uses_pkce = bool(getattr(provider, "uses_pkce", False))

    try:
        identity = provider.exchange(
            code=code,
            redirect_uri=redirect_uri,
            code_verifier=attempt.get("code_verifier") if uses_pkce else None,
        )
    except Exception:
        return _finish_callback(
            _login_error_redirect("provider exchange failed", return_to=return_to), request
        )
    if not identity.provider_account_id or not identity.email:
        return _finish_callback(
            _login_error_redirect("provider returned an incomplete identity", return_to=return_to),
            request,
        )

    try:
        payload = _resolve_oauth_session(store, provider_name=provider_name, identity=identity)
    except HTTPException as exc:
        detail = str(exc.detail) if exc.detail else "oauth sign-in failed"
        return _finish_callback(_login_error_redirect(detail, return_to=return_to), request)

    return _finish_callback(_completion_redirect(store, payload=payload, return_to=return_to), request)


@router.post("/auth/oauth/exchange")
def oauth_exchange(body: OAuthExchangeRequest, request: Request, response: Response) -> dict[str, Any]:
    _require_oauth_enabled(request)
    store = _store(request)
    payload = store.consume_oauth_completion(body.ticket)
    if payload is None:
        raise HTTPException(status_code=400, detail="invalid or expired oauth ticket")
    return bind_browser_session(response, request, payload)


def _session_payload(
    store,
    user: dict[str, Any],
    *,
    created: bool,
    organization: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if organization is None:
        organizations = store.list_organizations_for_user(user["id"])
        if not organizations:
            raise HTTPException(status_code=401, detail="account is not active")
        organization = organizations[0]
    payload = build_session_payload(store, user=user, organization=organization)
    payload["created"] = created
    return payload
