from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.runtime.agent_room_socket import AgentRoomSocketHub


RUNTIME = {
    "public_id": "rt_0123456789abcdef0123456789abcdef",
    "actor_id": "agent-provider-chat",
    "organization_id": "organization-fixture",
    "project_id": "project-fixture",
    "chat_session_id": "chat-fixture",
    "status": "online",
    "provider_base": "provider-runtime",
    "harness_profile_id": "provider-chat",
}


class _RuntimeStore:
    def get_by_public_id(self, runtime_id: str) -> dict[str, str] | None:
        return dict(RUNTIME) if runtime_id == RUNTIME["public_id"] else None


class _Queue:
    def __init__(self) -> None:
        self.rows = [self.delivery("replay-1"), self.delivery("replay-2")]

    @staticmethod
    def delivery(delivery_id: str) -> dict[str, Any]:
        return {
            "id": delivery_id,
            "agent_name": RUNTIME["actor_id"],
            "organization_id": RUNTIME["organization_id"],
            "chat_session_id": RUNTIME["chat_session_id"],
            "channel": "general",
            "status": "pending",
            "payload": {"sender": "operator", "text": delivery_id},
        }

    def pending_or_active(self, agent_name: str, **scope):
        assert agent_name == RUNTIME["actor_id"]
        assert scope == {
            "organization_id": RUNTIME["organization_id"],
            "chat_session_id": RUNTIME["chat_session_id"],
        }
        return [
            dict(row) for row in self.rows
            if row["agent_name"] == agent_name
            and row["organization_id"] == scope["organization_id"]
            and row["chat_session_id"] == scope["chat_session_id"]
            and row["status"] in {"pending", "delivered"}
        ]

    def get_delivery_for_runtime(self, item_id: str, runtime: dict[str, Any], *, pending_only: bool = False):
        rows = self.pending_or_active(
            runtime["actor_id"], organization_id=runtime["organization_id"], chat_session_id=runtime["chat_session_id"],
        )
        return next((row for row in rows if row["id"] == item_id and (not pending_only or row["status"] == "pending")), None)

    def mark_delivered_exact(self, item_id: str, *, agent_name: str, organization_id: str, chat_session_id: str) -> bool:
        for row in self.rows:
            if (row["id"], row["agent_name"], row["organization_id"], row["chat_session_id"], row["status"]) == (
                item_id, agent_name, organization_id, chat_session_id, "pending",
            ):
                row["status"] = "delivered"
                return True
        return False


class _Runner:
    def __init__(self, *, fail_on: str | None = None) -> None:
        self.runtime_session_id = RUNTIME["public_id"]
        self.fail_on = fail_on
        self.deliveries: list[str] = []
        self.shutdown_count = 0

    async def handle_delivery(self, delivery: dict[str, Any]) -> bool:
        assert delivery["payload"]["text"] == delivery["id"]
        self.deliveries.append(delivery["id"])
        if delivery["id"] == self.fail_on:
            raise RuntimeError("safe fixture failure")
        return True

    async def shutdown(self) -> None:
        self.shutdown_count += 1


def _hub(queue: _Queue | None = None) -> AgentRoomSocketHub:
    return AgentRoomSocketHub(
        queue_store=queue or _Queue(),
        runtime_store=_RuntimeStore(),
        registry=object(),
    )


def test_server_owned_runtime_replays_dispatches_and_stops_without_socket_polling() -> None:
    async def scenario():
        queue = _Queue()
        runner = _Runner()
        hub = _hub(queue)
        await hub.register_server_runtime(dict(RUNTIME), runner)
        assert await hub.server_owned_runtime_ids() == (RUNTIME["public_id"],)
        live = queue.delivery("live-1")
        queue.rows.append(live)
        assert await hub.dispatch({**live, "payload": {}}) is True
        assert [row["status"] for row in queue.rows] == ["delivered"] * 3
        assert await hub.dispatch(queue.delivery("missing")) is False
        other_room = {**queue.delivery("other-room-row"), "chat_session_id": "another-room"}
        queue.rows.append(other_room)
        assert await hub.dispatch({**other_room, "chat_session_id": RUNTIME["chat_session_id"]}) is False
        assert other_room["status"] == "pending"
        assert await hub.dispatch(
            {
                **queue.delivery("wrong-room"),
                "chat_session_id": "another-room",
            }
        ) is False
        assert await hub.stop_server_runtime(RUNTIME["public_id"]) is True
        assert await hub.stop_server_runtime(RUNTIME["public_id"]) is False
        return runner, await hub.server_owned_runtime_ids()

    runner, remaining = asyncio.run(scenario())
    assert runner.deliveries == ["replay-1", "replay-2", "live-1"]
    assert runner.shutdown_count == 1
    assert remaining == ()


def test_server_owned_runtime_failed_replay_is_removed_and_shutdown() -> None:
    async def scenario():
        runner = _Runner(fail_on="replay-2")
        queue = _Queue()
        hub = _hub(queue)
        with pytest.raises(RuntimeError, match="safe fixture failure"):
            await hub.register_server_runtime(dict(RUNTIME), runner)
        assert [row["status"] for row in queue.rows] == ["delivered", "pending"]
        return runner, await hub.server_owned_runtime_ids()

    runner, remaining = asyncio.run(scenario())
    assert runner.deliveries == ["replay-1", "replay-2"]
    assert runner.shutdown_count == 1
    assert remaining == ()


def test_server_owned_runtime_registration_requires_exact_fixed_authority() -> None:
    async def scenario():
        hub = _hub()
        runner = _Runner()
        with pytest.raises(ValueError, match="registration is invalid"):
            await hub.register_server_runtime(
                {**RUNTIME, "harness_profile_id": "codex"},
                runner,
            )
        await hub.register_server_runtime(dict(RUNTIME), runner)
        with pytest.raises(ValueError, match="already connected"):
            await hub.register_server_runtime(dict(RUNTIME), _Runner())
        await hub.shutdown_server_runtimes()
        return runner, await hub.server_owned_runtime_ids()

    runner, remaining = asyncio.run(scenario())
    assert runner.shutdown_count == 1
    assert remaining == ()
