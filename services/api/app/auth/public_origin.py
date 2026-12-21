"""Public origins for OAuth redirect URIs and browser completion behind reverse proxies.

The API owns the provider callback, so the OAuth redirect URI is built from the
exact trusted API origin (``PDO_PUBLIC_API_ORIGIN``) while the browser
completion redirect stays on the public web origin (``PDO_PUBLIC_WEB_ORIGIN``).
Configured values must be bare http(s) origins: no userinfo, path, query or
fragment. The API origin may fall back to the request origin only for verified
local loopback requests (for example the Dev API on http://127.0.0.1:8840).
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from fastapi import Request

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _configured_origin(env_name: str) -> str | None:
    configured = os.environ.get(env_name, "").strip().rstrip("/")
    if not configured:
        return None
    parsed = urlparse(configured)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise RuntimeError(f"{env_name} must be an absolute http(s) origin")
    if parsed.username is not None or parsed.password is not None:
        raise RuntimeError(f"{env_name} must not contain userinfo")
    if parsed.path not in {"", "/"}:
        raise RuntimeError(f"{env_name} must not include a path")
    if parsed.params or parsed.query or parsed.fragment:
        raise RuntimeError(f"{env_name} must not include a query or fragment")
    try:
        parsed.port
    except ValueError as exc:
        raise RuntimeError(f"{env_name} has an invalid port") from exc
    return configured


def _request_origin(request: Request | None) -> str | None:
    if request is None:
        return None
    origin = str(request.base_url).rstrip("/")
    parsed = urlparse(origin)
    if parsed.scheme in {"http", "https"} and parsed.netloc and parsed.hostname:
        return origin
    return None


def public_web_origin(request: Request | None = None) -> str:
    configured = _configured_origin("PDO_PUBLIC_WEB_ORIGIN")
    if configured:
        return configured
    origin = _request_origin(request)
    if origin:
        return origin
    raise RuntimeError(
        "Public web origin is unavailable without request context or PDO_PUBLIC_WEB_ORIGIN"
    )


def public_api_origin(request: Request | None = None) -> str:
    configured = _configured_origin("PDO_PUBLIC_API_ORIGIN")
    if configured:
        return configured
    origin = _request_origin(request)
    if origin is not None:
        hostname = (urlparse(origin).hostname or "").lower()
        if hostname in _LOOPBACK_HOSTS:
            return origin
    raise RuntimeError(
        "PDO_PUBLIC_API_ORIGIN is required unless the API request arrives on local loopback"
    )


def oauth_redirect_uri(*, provider_name: str, request: Request | None = None) -> str:
    return f"{public_api_origin(request)}/auth/oauth/{provider_name}/callback"


def safe_return_to(raw: str | None) -> str | None:
    value = str(raw or "").strip()
    if not value or not value.startswith("/") or value.startswith("//"):
        return None
    return value
