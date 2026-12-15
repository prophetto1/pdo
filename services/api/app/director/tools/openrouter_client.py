# SPDX-License-Identifier: MIT
# Brought from Nous Research hermes-agent
# commit 4f675cf2fc1dede6a6f951f682c3232f41c4efb7 blob 9c857076c87531d82eb39a2c50508e5b4405ab90
# original path: tools/openrouter_client.py
# Landed in PDO director package. Internal imports rewritten to app.director.*

"""Shared OpenRouter API client for PDO tools.

Provides a single lazy-initialized AsyncOpenAI client that all tool modules
can share.  Routes through the centralized provider router in
agent/auxiliary_client.py so auth, headers, and API format are handled
consistently.
"""

import os

_client = None


def get_async_client():
    """Return a shared async OpenAI-compatible client for OpenRouter.

    The client is created lazily on first call and reused thereafter.
    Uses the centralized provider router for auth and client construction.
    Raises ValueError if OPENROUTER_API_KEY is not set.
    """
    global _client
    if _client is None:
        from app.director.agent.auxiliary_client import resolve_provider_client
        client, _model = resolve_provider_client("openrouter", async_mode=True)
        if client is None:
            raise ValueError("OPENROUTER_API_KEY environment variable not set")
        _client = client
    return _client


def check_api_key() -> bool:
    """Check whether the OpenRouter API key is present.

    Scope-aware (Slack pattern): tool paths run inside an installed profile
    secret scope, whose verdict is authoritative under multiplex; unscoped
    CLI probes keep the legacy env read.
    """
    try:
        from app.director.agent.secret_scope import UnscopedSecretError, get_secret

        try:
            return bool(get_secret("OPENROUTER_API_KEY"))
        except UnscopedSecretError:
            pass
    except Exception:
        pass
    return bool(os.getenv("OPENROUTER_API_KEY"))
