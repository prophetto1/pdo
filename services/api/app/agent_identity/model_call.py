"""Call an OpenAI-compatible chat model for a named agent identity.

Supports direct OpenAI / xAI bases, or a multi-model gateway such as OpenRouter
(set base URL + key, or provider=openrouter). Gateway use is for testing many
models quickly — not a locked product strategy.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable

OPENROUTER_DEFAULT_BASE = "https://openrouter.ai/api/v1"


def resolve_llm_endpoint(*, provider: str) -> tuple[str, str]:
    """Return (base_url without trailing slash, api_key)."""
    provider_key = (provider or "openai").strip().casefold()

    # Explicit multi-model gateway (OpenRouter, etc.).
    if provider_key in {"openrouter", "or"}:
        base = (
            os.environ.get("OPENROUTER_BASE_URL", "").strip()
            or os.environ.get("PDO_AGENT_LLM_BASE_URL", "").strip()
            or OPENROUTER_DEFAULT_BASE
        )
        key = (
            os.environ.get("OPENROUTER_API_KEY", "").strip()
            or os.environ.get("PDO_AGENT_LLM_API_KEY", "").strip()
        )
        return base.rstrip("/"), key

    # Global override: one base + key for any agent provider (typical OpenRouter setup).
    override_base = (
        os.environ.get("PDO_AGENT_LLM_BASE_URL", "").strip()
        or os.environ.get("OPENAI_BASE_URL", "").strip()
    )
    override_key = (
        os.environ.get("PDO_AGENT_LLM_API_KEY", "").strip()
        or os.environ.get("OPENROUTER_API_KEY", "").strip()
    )
    if override_base:
        key = (
            override_key
            or os.environ.get("OPENAI_API_KEY", "").strip()
            or os.environ.get("XAI_API_KEY", "").strip()
        )
        return override_base.rstrip("/"), key

    if provider_key in {"xai", "grok"}:
        base = "https://api.x.ai/v1"
        key = (
            os.environ.get("XAI_API_KEY", "").strip()
            or os.environ.get("PDO_AGENT_LLM_API_KEY", "").strip()
            or os.environ.get("OPENAI_API_KEY", "").strip()
        )
        return base, key

    # Default: OpenAI.
    base = "https://api.openai.com/v1"
    key = (
        os.environ.get("OPENAI_API_KEY", "").strip()
        or os.environ.get("PDO_AGENT_LLM_API_KEY", "").strip()
        or os.environ.get("XAI_API_KEY", "").strip()
        or os.environ.get("OPENROUTER_API_KEY", "").strip()
    )
    return base, key


def _extra_headers(base_url: str) -> dict[str, str]:
    """Optional gateway headers (OpenRouter recommends these; harmless elsewhere)."""
    headers: dict[str, str] = {}
    if "openrouter.ai" in base_url.casefold():
        # https://openrouter.ai/docs — optional but improves ranking/debug
        referer = (
            os.environ.get("OPENROUTER_HTTP_REFERER", "").strip()
            or os.environ.get("PDO_PUBLIC_WEB_ORIGIN", "").strip()
            or "https://pdo101.pages.dev"
        )
        title = os.environ.get("OPENROUTER_APP_TITLE", "").strip() or "PDO"
        headers["HTTP-Referer"] = referer
        headers["X-Title"] = title
    return headers


def chat_completion(
    *,
    provider: str,
    model: str,
    system: str,
    messages: list[dict[str, str]],
    temperature: float = 0.4,
) -> dict[str, Any]:
    if not (model or "").strip():
        raise ValueError("model is required on the agent identity")
    base_url, api_key = resolve_llm_endpoint(provider=provider)
    if not api_key:
        raise RuntimeError(
            "No LLM API key configured. For multi-model testing set "
            "OPENROUTER_API_KEY (and optionally PDO_AGENT_LLM_BASE_URL="
            f"{OPENROUTER_DEFAULT_BASE}), or set OPENAI_API_KEY / XAI_API_KEY / "
            "PDO_AGENT_LLM_API_KEY for direct providers."
        )

    payload_messages = [{"role": "system", "content": system}]
    for item in messages:
        role = str(item.get("role") or "user")
        if role not in {"user", "assistant", "system"}:
            role = "user"
        content = str(item.get("content") or "")
        if content:
            payload_messages.append({"role": role, "content": content})

    body = {
        "model": model.strip(),
        "messages": payload_messages,
        "temperature": temperature,
    }
    url = f"{base_url}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        **_extra_headers(base_url),
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"LLM request failed: {exc}") from exc

    try:
        content = raw["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected LLM response shape: {str(raw)[:300]}") from exc
    return {
        "content": str(content or ""),
        "model": model.strip(),
        "provider": provider,
        "base_url": base_url,
        "raw_id": raw.get("id"),
    }


ChatCompletionFn = Callable[..., dict[str, Any]]
