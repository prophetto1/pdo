"""FastAPI auth dependencies (Plan 1.5).

The identity store is wired by the app at startup as
``app.state.identity_store``; tests inject their own instance the same way.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

from app.auth.session_transport import session_token_from_request, verify_csrf


def _identity_store(request: Request):
    store = getattr(request.app.state, "identity_store", None)
    if store is None:
        # Fail loudly: a route depended on auth before the store was wired.
        raise HTTPException(status_code=500, detail="identity store is not configured")
    return store


def current_session(request: Request) -> dict[str, Any]:
    """Validate the browser/user session cookie against ``auth_sessions``.

    Returns the session dict (incl. ``user_id``). 401 on missing, unknown,
    revoked, expired, or idle-timed-out tokens — the DB row is the single
    source of truth.
    """
    verify_csrf(request)
    token = session_token_from_request(request)
    if not token:
        raise HTTPException(status_code=401, detail="missing session credential")
    session = _identity_store(request).validate_session(token)
    if session is None:
        raise HTTPException(status_code=401, detail="invalid or expired session")
    return session
