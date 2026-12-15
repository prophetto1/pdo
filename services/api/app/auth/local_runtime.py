"""Local-runtime authority for host actions.

PDO is a multi-tenant cloud-plus-local platform. The account owner is the
organization owner; there is no platform company and no global platform
operator. Host and machine actions (native folder picker, local runtime
configuration, local terminals, repository inspection) belong to the signed-in
user's local runtime on loopback, never to a global role.

The session is the proof. There is no separate device-enrollment ceremony and
no second passwordless session mint.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

from app.auth.session_transport import session_token_from_request

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def is_loopback_request(request: Request) -> bool:
    """True when the request reaches the API over loopback."""
    host = request.client.host if request.client else ""
    return host in LOOPBACK_HOSTS


def is_local_runtime_request(request: Request) -> bool:
    """True when this request is the signed-in user's local runtime.

    Loopback is the transport boundary. A cloud request from another host can
    never present itself as the local runtime.
    """
    return is_loopback_request(request)


def _identity_store(request: Request):
    store = getattr(request.app.state, "identity_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")
    return store


def require_local_runtime_session(request: Request) -> dict[str, Any]:
    """Require a valid session on the local loopback runtime.

    Replaces the removed ``require_platform_operator`` dependency. There is no
    operator row to check: the signed-in account on this device is the
    authority for host actions.
    """
    token = session_token_from_request(request)
    if not token:
        raise HTTPException(status_code=401, detail="missing session token")

    session = _identity_store(request).validate_session(token)
    if session is None:
        raise HTTPException(status_code=401, detail="invalid or expired session")

    if not is_local_runtime_request(request):
        raise HTTPException(
            status_code=403,
            detail="host actions require the signed-in local runtime on loopback",
        )
    return session
