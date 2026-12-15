from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.runtime.agents import AgentTrigger
from app.runtime.registry import RuntimeRegistry


def test_agent_status_only_lists_instances_bound_to_the_requested_board():
    registry = RuntimeRegistry()
    registry.seed(
        {
            "grok": {"label": "Grok", "color": "#111111"},
            "claude": {"label": "Claude", "color": "#222222"},
        }
    )
    grok = registry.register("grok", singleton=True, kind="cli")
    claude = registry.register("claude", singleton=True, kind="cli")
    assert grok is not None
    assert claude is not None
    assert registry.bind_board_scope(
        grok["name"],
        organization_id="workspace-a",
        project_id="project-a",
        chat_session_id="chat-a",
    )
    assert registry.bind_board_scope(
        claude["name"],
        organization_id="workspace-b",
        project_id="project-b",
        chat_session_id="chat-b",
    )

    status = AgentTrigger(registry).get_status(
        organization_id="workspace-a",
        chat_session_id="chat-a",
    )

    assert set(status) == {"grok"}


def test_status_route_resolves_public_room_scope_before_listing_agents(monkeypatch):
    from app import main

    captured: dict[str, str] = {}

    class ScopedAgents:
        def get_status(self, *, organization_id=None, chat_session_id=None):
            captured["organization_id"] = organization_id
            captured["chat_session_id"] = chat_session_id
            return {"grok": {"available": True}}

    request = SimpleNamespace(
        query_params={
            "organization_public_id": "workspace-public-a",
            "project_public_id": "project-public-a",
            "session_hash": "session-a",
        }
    )
    monkeypatch.setattr(main, "agents", ScopedAgents())
    monkeypatch.setattr(
        main,
        "resolve_board_scope_for_user",
        lambda request, *, organization_public_id, project_public_id, session_hash: SimpleNamespace(
            organization_id="workspace-a",
            project_id="project-a",
            chat_session_id="chat-a",
        ),
    )
    monkeypatch.setattr(
        main,
        "router",
        SimpleNamespace(is_paused_any=lambda channel: False),
    )
    monkeypatch.setattr(main, "room_settings", {"channels": ["general"]})

    status = asyncio.run(main.get_status(request))

    assert status["grok"]["available"] is True
    assert captured == {
        "organization_id": "workspace-a",
        "chat_session_id": "chat-a",
    }
