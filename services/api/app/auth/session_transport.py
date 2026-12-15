"""Browser session transport: HttpOnly session cookie + double-submit CSRF."""

from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response

SESSION_COOKIE_NAME = "pdo_session"
CSRF_COOKIE_NAME = "pdo_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
_ORDINARY_COOKIES = (SESSION_COOKIE_NAME, CSRF_COOKIE_NAME)
_PARTITIONED_COOKIES = ("__Host-pdo_session", "__Host-pdo_csrf")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _cookie_secure(request: Request) -> bool:
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded:
        return forwarded == "https"
    return request.url.scheme == "https"


def _cookie_pair(connection) -> tuple[str, str]:
    # A browser can send both generations after changing its privacy settings.
    if connection.cookies.get(_PARTITIONED_COOKIES[0], "").strip():
        return _PARTITIONED_COOKIES
    return _ORDINARY_COOKIES


def csrf_token_from_request(request: Request) -> str:
    return request.cookies.get(_cookie_pair(request)[1], "").strip()


def session_token_from_request(request: Request) -> str:
    """Resolve the current browser/user request's cookie session token."""
    return request.cookies.get(_cookie_pair(request)[0], "").strip()


def session_token_from_websocket(websocket) -> str:
    return websocket.cookies.get(_cookie_pair(websocket)[0], "").strip()


def session_tokens_for_logout(request: Request) -> list[str]:
    tokens = [
        request.cookies.get(name, "").strip()
        for name in (_PARTITIONED_COOKIES[0], SESSION_COOKIE_NAME)
    ]
    return [token for token in dict.fromkeys(tokens) if token]


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def _cross_site_request(request: Request) -> bool:
    site = request.headers.get("sec-fetch-site")
    if site:
        return site == "cross-site"
    origin = request.headers.get("origin")
    if not origin:
        return False
    try:
        host = urlsplit(origin).hostname
    except ValueError:
        return False
    return bool(host and host != request.url.hostname)


def _write_cookie_pair(
    response: Response,
    names: tuple[str, str],
    *,
    secure: bool,
    values: tuple[str, str] | None = None,
    partitioned: bool = False,
) -> None:
    for index, name in enumerate(names):
        response.set_cookie(
            key=name,
            value=values[index] if values else "",
            max_age=60 * 60 * 24 * 14 if values else 0,
            expires=None if values else 0,
            path="/",
            httponly=index == 0,
            secure=secure,
            samesite="none" if secure else "lax",
        )
        if partitioned:
            # Starlette requires Python 3.14 for its native flag. Keep its cookie
            # serialization on PDO's Python 3.11/3.12 and append the attribute.
            header, cookie = response.raw_headers[-1]
            response.raw_headers[-1] = (header, cookie + b"; Partitioned")


def set_session_cookies(response: Response, request: Request, *, session_token: str) -> str:
    csrf_token = new_csrf_token()
    secure = _cookie_secure(request)
    # The PDO browser and API are intentionally deployed on different sites.
    # The browser cannot read an API-host cookie through document.cookie, so
    # return the same double-submit value in a CORS-exposed response header.
    response.headers[CSRF_HEADER_NAME] = csrf_token
    partitioned = secure and _cross_site_request(request)
    if secure and any(name in request.cookies for name in _PARTITIONED_COOKIES):
        # Older browsers can store the hosted names as ordinary secure cookies.
        _write_cookie_pair(response, _PARTITIONED_COOKIES, secure=True)
        if not partitioned:
            _write_cookie_pair(response, _PARTITIONED_COOKIES, secure=True, partitioned=True)
    if partitioned and any(name in request.cookies for name in _ORDINARY_COOKIES):
        _write_cookie_pair(response, _ORDINARY_COOKIES, secure=True)
    names = _PARTITIONED_COOKIES if partitioned else _ORDINARY_COOKIES
    _write_cookie_pair(
        response, names, secure=secure, values=(session_token, csrf_token), partitioned=partitioned
    )
    return csrf_token


def clear_session_cookies(response: Response, request: Request) -> None:
    secure = _cookie_secure(request)
    if secure:
        _write_cookie_pair(response, _PARTITIONED_COOKIES, secure=True, partitioned=True)
        _write_cookie_pair(response, _PARTITIONED_COOKIES, secure=True)
    _write_cookie_pair(response, _ORDINARY_COOKIES, secure=secure)


def verify_csrf(request: Request) -> None:
    if request.method.upper() in SAFE_METHODS:
        return

    path = request.url.path
    if path.startswith("/auth/oauth/") and path.endswith("/callback"):
        return
    if path == "/auth/local-session":
        return

    if not session_token_from_request(request):
        return

    cookie_token = csrf_token_from_request(request)
    header_token = (request.headers.get(CSRF_HEADER_NAME) or "").strip()
    if not cookie_token or not header_token or cookie_token != header_token:
        raise HTTPException(status_code=403, detail="csrf verification failed")


def strip_session_token(payload: dict[str, Any]) -> dict[str, Any]:
    """Remove raw session token from a browser-facing JSON payload."""
    return {key: value for key, value in payload.items() if key != "token"}


def bind_browser_session(
    response: Response, request: Request, payload: dict[str, Any]
) -> dict[str, Any]:
    token = payload.get("token")
    if isinstance(token, str) and token:
        set_session_cookies(response, request, session_token=token)
    return strip_session_token(payload)
