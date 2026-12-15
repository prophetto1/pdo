# SPDX-License-Identifier: MIT
# Brought from Nous Research hermes-agent
# commit 4f675cf2fc1dede6a6f951f682c3232f41c4efb7 blob b606da7fecaea55aefba3e5dcf5d1600bf9eedb3
# original path: agent/transports/__init__.py
# Landed in PDO director package. Internal imports rewritten to app.director.*

"""Transport layer types and registry for provider response normalization.

Usage:
    from app.director.agent.transports import get_transport
    transport = get_transport("anthropic_messages")
    result = transport.normalize_response(raw_response)
"""

from app.director.agent.transports.types import (
    NormalizedResponse,
    ToolCall,
    Usage,
    build_tool_call,
    map_finish_reason,
)  # noqa: F401

__all__ = [
    "NormalizedResponse",
    "ToolCall",
    "Usage",
    "build_tool_call",
    "get_transport",
    "map_finish_reason",
    "register_transport",
]

_REGISTRY: dict = {}
_discovered: bool = False


def register_transport(api_mode: str, transport_cls: type) -> None:
    """Register a transport class for an api_mode string."""
    _REGISTRY[api_mode] = transport_cls


def get_transport(api_mode: str):
    """Get a transport instance for the given api_mode.

    Returns None if no transport is registered for this api_mode.
    This allows gradual migration — call sites can check for None
    and fall back to the legacy code path.
    """
    global _discovered
    if not _discovered:
        _discover_transports()
    cls = _REGISTRY.get(api_mode)
    if cls is None:
        # The registry can be partially populated when a specific transport
        # module was imported directly (for example chat_completions before
        # codex).  Discover on misses, not only when the registry is empty, so
        # test/order-dependent imports do not make valid api_modes unavailable.
        _discover_transports()
        cls = _REGISTRY.get(api_mode)
    if cls is None:
        return None
    return cls()


def _discover_transports() -> None:
    """Import all transport modules to trigger auto-registration."""
    global _discovered
    _discovered = True
    try:
        import app.director.agent.transports.anthropic  # noqa: F401
    except ImportError:
        pass
    try:
        import app.director.agent.transports.codex  # noqa: F401
    except ImportError:
        pass
    try:
        import app.director.agent.transports.chat_completions  # noqa: F401
    except ImportError:
        pass
    try:
        import app.director.agent.transports.bedrock  # noqa: F401
    except ImportError:
        pass
