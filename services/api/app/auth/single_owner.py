"""Shared fail-closed single-owner mode detection."""

from __future__ import annotations

import os

from fastapi import Request


def _configured_single_owner() -> bool:
    from app import main as main_mod

    cfg = getattr(main_mod, "config", None) or {}
    auth = cfg.get("auth")
    if not isinstance(auth, dict):
        # Missing auth configuration is closed, never open enrollment.
        return True
    return bool(auth.get("single_owner", True))


def single_owner_enabled(request: Request) -> bool:
    env = os.environ.get("PDO_SINGLE_OWNER", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    state_value = getattr(request.app.state, "auth_single_owner", None)
    if state_value is not None:
        return bool(state_value)
    try:
        return _configured_single_owner()
    except Exception:
        return True
