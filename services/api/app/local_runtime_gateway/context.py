"""Per-RPC immutable binding context populated only by the auth interceptor."""

from __future__ import annotations

from contextvars import ContextVar, Token

from app.local_runtime_bindings import AuthenticatedBinding


_AUTHENTICATED_BINDING: ContextVar[AuthenticatedBinding | None] = ContextVar(
    "pdo_local_runtime_authenticated_binding",
    default=None,
)


def bind_authenticated_binding(binding: AuthenticatedBinding) -> Token:
    return _AUTHENTICATED_BINDING.set(binding)


def reset_authenticated_binding(token: Token) -> None:
    _AUTHENTICATED_BINDING.reset(token)


def require_authenticated_binding() -> AuthenticatedBinding:
    binding = _AUTHENTICATED_BINDING.get()
    if binding is None:
        raise RuntimeError("authenticated local-runtime binding context is unavailable")
    return binding
