from __future__ import annotations

import asyncio
import inspect
import json


class _Socket:
    def __init__(self) -> None:
        self.frames: list[str] = []

    async def send_text(self, frame: str) -> None:
        self.frames.append(frame)


class _Agents:
    def get_status(self, *, chat_session_id: str) -> dict:
        return {
            f"agent-{chat_session_id}": {
                "available": True,
                "busy": False,
                "label": chat_session_id,
                "color": "#888888",
                "role": "worker",
                "kind": "cli",
                "base": "agent",
            }
        }


class _Router:
    def is_paused_any(self, _channel: str) -> bool:
        return False


class _Registry:
    def get_agent_config(self, *, chat_session_id: str) -> dict:
        return {
            f"agent-{chat_session_id}": {
                "label": chat_session_id,
                "color": "#888888",
                "base": "agent",
                "state": "active",
            }
        }


def test_status_broadcast_is_scoped_to_each_connected_room(monkeypatch) -> None:
    from app import main

    room_a = _Socket()
    room_b = _Socket()
    monkeypatch.setattr(main, "agents", _Agents())
    monkeypatch.setattr(main, "router", _Router())
    monkeypatch.setattr(main, "room_settings", {"channels": ["general"]})
    monkeypatch.setattr(
        main,
        "ws_clients_by_chat_session",
        {"chat-a": {room_a}, "chat-b": {room_b}},
    )
    monkeypatch.setattr(main, "ws_clients", {room_a, room_b})
    monkeypatch.setattr(
        main,
        "ws_client_chat_session_ids",
        {room_a: "chat-a", room_b: "chat-b"},
    )

    asyncio.run(main.broadcast_status())

    assert len(room_a.frames) == 1
    assert len(room_b.frames) == 1
    payload_a = json.loads(room_a.frames[0])
    payload_b = json.loads(room_b.frames[0])
    assert set(payload_a["data"]) == {"agent-chat-a", "paused"}
    assert set(payload_b["data"]) == {"agent-chat-b", "paused"}


def test_runtime_catalog_broadcast_is_scoped_to_each_connected_room(monkeypatch) -> None:
    from app import main

    room_a = _Socket()
    room_b = _Socket()
    monkeypatch.setattr(main, "registry", _Registry())
    monkeypatch.setattr(
        main,
        "ws_clients_by_chat_session",
        {"chat-a": {room_a}, "chat-b": {room_b}},
    )
    monkeypatch.setattr(main, "ws_clients", {room_a, room_b})
    monkeypatch.setattr(
        main,
        "ws_client_chat_session_ids",
        {room_a: "chat-a", room_b: "chat-b"},
    )

    asyncio.run(main.broadcast_agents())

    payload_a = json.loads(room_a.frames[0])
    payload_b = json.loads(room_b.frames[0])
    assert payload_a["action"] == "changed"
    assert payload_b["action"] == "changed"
    assert set(payload_a["data"]) == {"agent-chat-a"}
    assert set(payload_b["data"]) == {"agent-chat-b"}


def test_pending_instance_frames_are_scoped_for_initial_and_changed_delivery() -> None:
    from app import main

    initial_source = inspect.getsource(main.websocket_endpoint)
    registration_source = inspect.getsource(main.register_agent)

    assert "registry.get_all(chat_session_id=sid)" in initial_source
    assert "_broadcast_to_chat_session(str(join_chat_session_id), pending_event)" in registration_source
    assert "_broadcast(pending_event)" not in registration_source
