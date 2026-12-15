"""OAuth provider adapters for login.

Each provider implements the same two-call surface; the callback route only
ever sees an ``OAuthIdentity``. Configuration comes from the environment
(SOPS-decrypted) - an unconfigured provider simply is not offered (503), and
there is no alternate fallback. Tests replace this external boundary by placing
test-only providers on ``app.state.oauth_providers``.

Env vars: PDO_AUTH0_DOMAIN,
          PDO_AUTH0_CLIENT_ID,
          PDO_AUTH0_CLIENT_SECRET.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
from dataclasses import dataclass
from urllib.parse import urlencode, urlparse

import httpx


@dataclass(frozen=True)
class OAuthIdentity:
    provider_account_id: str
    email: str
    email_verified: bool


def new_code_verifier() -> str:
    return secrets.token_urlsafe(48)


def _code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _normalize_auth0_issuer(domain: str) -> str:
    value = str(domain or "").strip().rstrip("/")
    if not value:
        return ""
    if "://" not in value:
        value = f"https://{value}"
    parsed = urlparse(value)
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or any(char.isspace() for char in parsed.netloc)
        or parsed.path not in ("", "/")
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


class Auth0OAuthProvider:
    name = "auth0"
    uses_pkce = True

    def __init__(self, *, domain: str, client_id: str, client_secret: str):
        issuer = _normalize_auth0_issuer(domain)
        if not issuer:
            raise ValueError("Auth0 domain must be a bare HTTPS host")
        self._issuer = issuer
        self._client_id = client_id
        self._client_secret = client_secret

    def authorize_url(
        self,
        *,
        state: str,
        redirect_uri: str,
        code_verifier: str,
        connection: str | None = None,
    ) -> str:
        params = {
            "client_id": self._client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "code_challenge": _code_challenge(code_verifier),
            "code_challenge_method": "S256",
        }
        if connection:
            params["connection"] = connection
        query = urlencode(params)
        return f"{self._issuer}/authorize?{query}"

    def exchange(
        self, *, code: str, redirect_uri: str, code_verifier: str | None
    ) -> OAuthIdentity:
        with httpx.Client(timeout=15) as client:
            token = client.post(
                f"{self._issuer}/oauth/token",
                data={
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "code": code,
                    "code_verifier": code_verifier or "",
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
            )
            token.raise_for_status()
            access_token = token.json()["access_token"]
            userinfo = client.get(
                f"{self._issuer}/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            userinfo.raise_for_status()
            info = userinfo.json()
        return OAuthIdentity(
            provider_account_id=str(info["sub"]),
            email=str(info.get("email", "")),
            email_verified=bool(info.get("email_verified", False)),
        )


def load_oauth_providers(environ=os.environ) -> dict[str, object]:
    providers: dict[str, object] = {}
    auth0_domain = (
        environ.get("PDO_AUTH0_DOMAIN", "").strip()
        or environ.get("AUTH0_DOMAIN", "").strip()
    )
    auth0_id = (
        environ.get("PDO_AUTH0_CLIENT_ID", "").strip()
        or environ.get("AUTH0_CLIENT_ID", "").strip()
    )
    auth0_secret = (
        environ.get("PDO_AUTH0_CLIENT_SECRET", "").strip()
        or environ.get("AUTH0_CLIENT_SECRET", "").strip()
    )
    if auth0_domain and auth0_id and auth0_secret:
        providers["auth0"] = Auth0OAuthProvider(
            domain=auth0_domain,
            client_id=auth0_id,
            client_secret=auth0_secret,
        )
    return providers
