"""Public web origin for OAuth redirect URIs behind reverse proxies."""

from __future__ import annotations

import os
from urllib.parse import urlparse

from fastapi import Request


def public_web_origin(request: Request | None = None) -> str:
    configured = os.environ.get("PDO_PUBLIC_WEB_ORIGIN", "").strip().rstrip("/")
    if configured:
        parsed = urlparse(configured)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise RuntimeError("PDO_PUBLIC_WEB_ORIGIN must be an absolute http(s) origin")
        return configured
    if request is not None:
        origin = str(request.base_url).rstrip("/")
        parsed = urlparse(origin)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            return origin
    raise RuntimeError("Public web origin is unavailable without request context or PDO_PUBLIC_WEB_ORIGIN")


def oauth_redirect_uri(*, provider_name: str, request: Request | None = None) -> str:
    return f"{public_web_origin(request)}/auth/oauth/{provider_name}/callback"


def safe_return_to(raw: str | None) -> str | None:
    value = str(raw or "").strip()
    if not value or not value.startswith("/") or value.startswith("//"):
        return None
    return value
