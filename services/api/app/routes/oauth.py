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
writing-system); replay or expiry fails closed with 400.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.auth.bootstrap import build_session_payload
from app.auth.oauth_providers import new_code_verifier
from app.auth.public_origin import oauth_redirect_uri, public_web_origin, safe_return_to
from app.auth.session_transport import bind_browser_session
from app.auth.single_owner import single_owner_enabled

router = APIRouter()

_AUTH0_CONNECTION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


class OAuthExchangeRequest(BaseModel):
    ticket: str = Field(min_length=1)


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


@router.get("/auth/oauth/{provider_name}")
def oauth_start(
    provider_name: str,
    request: Request,
    next: str | None = Query(default=None, alias="next"),
    connection: str | None = Query(default=None, min_length=1, max_length=80),
) -> RedirectResponse:
    _require_oauth_enabled(request)
    provider = _provider(request, provider_name)
    code_verifier = new_code_verifier() if getattr(provider, "uses_pkce", False) else None
    return_to = safe_return_to(next)
    attempt = _store(request).create_oauth_attempt(
        provider=provider_name,
        code_verifier=code_verifier,
        return_to=return_to,
    )
    redirect_uri = oauth_redirect_uri(provider_name=provider_name, request=request)
    url = provider.authorize_url(
        state=attempt["state"],
        redirect_uri=redirect_uri,
        code_verifier=code_verifier or "",
        connection=_safe_auth0_connection(connection),
    )
    return RedirectResponse(url, status_code=302)


@router.get("/auth/oauth/{provider_name}/callback")
def oauth_callback(
    provider_name: str,
    code: str,
    state: str,
    request: Request,
) -> RedirectResponse:
    _require_oauth_enabled(request)
    provider = _provider(request, provider_name)
    store = _store(request)

    attempt = store.consume_oauth_attempt(state)
    if attempt is None or attempt["provider"] != provider_name:
        return _login_error_redirect("invalid or expired oauth state")

    return_to = safe_return_to(attempt.get("return_to"))
    redirect_uri = oauth_redirect_uri(provider_name=provider_name, request=request)

    try:
        identity = provider.exchange(
            code=code,
            redirect_uri=redirect_uri,
            code_verifier=attempt.get("code_verifier"),
        )
    except Exception:
        return _login_error_redirect("provider exchange failed", return_to=return_to)
    if not identity.provider_account_id or not identity.email:
        return _login_error_redirect("provider returned an incomplete identity", return_to=return_to)

    try:
        payload = _resolve_oauth_session(store, provider_name=provider_name, identity=identity)
    except HTTPException as exc:
        detail = str(exc.detail) if exc.detail else "oauth sign-in failed"
        return _login_error_redirect(detail, return_to=return_to)

    return _completion_redirect(store, payload=payload, return_to=return_to)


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
