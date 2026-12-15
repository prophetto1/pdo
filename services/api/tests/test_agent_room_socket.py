from __future__ import annotations

import asyncio
import json
from typing import Any

from starlette.websockets import WebSocketDisconnect

from app.runtime.agent_room_socket import AgentRoomSocketHub, PROTOCOL_VERSION


RUNTIME = {
    "public_id": "rt_0123456789abcdef0123456789abcdef",
    "actor_id": "agt_member_01",
    "organization_id": "organization-1",
    "project_id": "project-1",
    "chat_session_id": "chat-1",
    "repository_id": "repo-1",
    "repository_attachment_id": "attachment-1",
    "project_session_id": "catalog-1",
    "selected_chat_session_id": "chat-1",
    "status": "launching",
}


class _RuntimeStore:
    def __init__(self, *, valid: bool = True):
        self.valid = valid
        self.statuses: list[str] = []
        self.current = dict(RUNTIME)

    def get_by_public_id(self, runtime_session_id: str) -> dict[str, Any] | None:
        return dict(self.current) if runtime_session_id == self.current["public_id"] else None

    def validate_connection_token(self, runtime_session_id: str, token: str) -> dict[str, Any]:
        if not self.valid or runtime_session_id != RUNTIME["public_id"] or token != "secret":
            raise ValueError("invalid token")
        return dict(self.current)

    def mark_socket_connected(
        self,
        runtime_session_id: str,
        *,
        connection_token: str,
        runtime_instance_name: str,
    ) -> dict[str, Any]:
        assert runtime_session_id == RUNTIME["public_id"]
        assert connection_token == "secret"
        assert runtime_instance_name == RUNTIME["actor_id"]
        self.statuses.append("online")
        self.current["status"] = "online"
        return dict(self.current)

    def touch_socket(self, runtime_session_id: str) -> None:
        assert runtime_session_id == RUNTIME["public_id"]

    def mark_socket_disconnected(self, runtime_session_id: str) -> dict[str, Any]:
        assert runtime_session_id == RUNTIME["public_id"]
        self.statuses.append("reconnecting")
        self.current["status"] = "reconnecting"
        return dict(self.current)


class _Registry:
    def __init__(self):
        self.socket_states: list[bool] = []

    def get_instance(self, name: str, *, organization_id: str, runtime_session_id: str):
        assert name == RUNTIME["actor_id"]
        assert organization_id == RUNTIME["organization_id"]
        assert runtime_session_id == RUNTIME["public_id"]
        return {"name": name}

    def set_socket_connected(
        self,
        name: str,
        *,
        connected: bool,
        organization_id: str,
        runtime_session_id: str,
    ) -> bool:
        assert name == RUNTIME["actor_id"]
        assert organization_id == RUNTIME["organization_id"]
        assert runtime_session_id == RUNTIME["public_id"]
        self.socket_states.append(connected)
        return True

    def touch_presence(self, name: str, *, organization_id: str, runtime_session_id: str) -> bool:
        assert self.socket_states[-1] is True
        assert (name, organization_id, runtime_session_id) == (
            RUNTIME["actor_id"], RUNTIME["organization_id"], RUNTIME["public_id"]
        )
        return True


class _QueueStore:
    def __init__(self):
        self.rows = [self._row("delivery-1", "pending"), self._row("delivery-2", "delivered")]
        self.delivered: list[str] = []
        self.acked: list[str] = []

    @staticmethod
    def _row(delivery_id: str, status: str) -> dict[str, Any]:
        return {
            "id": delivery_id,
            "organization_id": RUNTIME["organization_id"],
            "chat_session_id": RUNTIME["chat_session_id"],
            "agent_name": RUNTIME["actor_id"],
            "channel": "general",
            "payload": {"sender": "user", "text": f"message {delivery_id}"},
            "status": status,
        }

    def _scoped_rows(self, agent_name: str, organization_id: str, chat_session_id: str):
        assert agent_name == RUNTIME["actor_id"]
        assert organization_id == RUNTIME["organization_id"]
        assert chat_session_id == RUNTIME["chat_session_id"]
        return [row for row in self.rows if (row["agent_name"], row["organization_id"], row["chat_session_id"])
                == (agent_name, organization_id, chat_session_id)]

    def pending_or_active(self, agent_name: str, *, organization_id: str, chat_session_id: str):
        return [dict(row) for row in self._scoped_rows(agent_name, organization_id, chat_session_id)
                if row["status"] in {"pending", "delivered"}]

    def get_delivery_for_runtime(self, item_id: str, runtime: dict[str, Any], *, pending_only: bool = False):
        assert runtime == {**RUNTIME, "status": "online"}
        rows = self._scoped_rows(runtime["actor_id"], runtime["organization_id"], runtime["chat_session_id"])
        statuses = {"pending"} if pending_only else {"pending", "delivered"}
        return next((dict(row) for row in rows if row["id"] == item_id and row["status"] in statuses), None)

    def mark_delivered_exact(
        self,
        delivery_id: str,
        *,
        agent_name: str,
        organization_id: str,
        chat_session_id: str,
    ) -> bool:
        for row in self._scoped_rows(agent_name, organization_id, chat_session_id):
            if row["id"] == delivery_id and row["status"] == "pending":
                self.delivered.append(delivery_id)
                row["status"] = "delivered"
                return True
        return False

    def ack(
        self,
        delivery_id: str,
        *,
        agent_name: str,
        organization_id: str,
        chat_session_id: str,
    ) -> bool:
        for row in self._scoped_rows(agent_name, organization_id, chat_session_id):
            if row["id"] == delivery_id:
                if row["status"] in {"pending", "delivered"}:
                    self.acked.append(delivery_id)
                    row["status"] = "acked"
                return row["status"] == "acked"
        return False


class _WebSocket:
    def __init__(self):
        self.accepted = False
        self.closed: tuple[int, str] | None = None
        self.sent: list[dict[str, Any]] = []
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        self.receiving = asyncio.Event()

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, *, code: int, reason: str) -> None:
        self.closed = (code, reason)

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def receive_text(self) -> str:
        self.receiving.set()
        value = await self.incoming.get()
        if isinstance(value, BaseException):
            raise value
        return json.dumps(value)


def test_agent_socket_replays_dispatches_acks_replies_and_reconnects() -> None:
    async def scenario() -> None:
        runtimes = _RuntimeStore()
        registry = _Registry()
        queue = _QueueStore()
        websocket = _WebSocket()
        replies: list[tuple[dict[str, Any], dict[str, Any]]] = []
        connected: list[str] = []
        hub = AgentRoomSocketHub(queue_store=queue, runtime_store=runtimes, registry=registry)

        async def on_reply(runtime: dict[str, Any], frame: dict[str, Any]) -> None:
            replies.append((runtime, frame))

        async def on_connected(runtime: dict[str, Any]) -> None:
            connected.append(runtime["status"])

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(hub.serve(
                websocket,
                runtime_session_id=RUNTIME["public_id"],
                connection_token="secret",
                on_reply=on_reply,
                on_connected=on_connected,
            ))
            await websocket.receiving.wait()

            live = _QueueStore._row("delivery-live", "pending")
            other_room = {**_QueueStore._row("other-delivery", "pending"), "chat_session_id": "chat-2"}
            queue.rows.extend([live, other_room])
            # The wakeup identifies a row. Its payload comes from queue readback.
            assert await hub.dispatch({**live, "payload": {}}) is True
            assert await hub.dispatch(other_room) is False
            await websocket.incoming.put({"type": "room.ack", "event_id": "ack-1", "delivery_id": "delivery-1"})
            await websocket.incoming.put({"type": "room.ack", "event_id": "ack-2", "delivery_id": "other-delivery"})
            await websocket.incoming.put({
                "type": "room.reply", "event_id": "reply-1", "text": "socket reply", "channel": "general",
            })
            await websocket.incoming.put({"type": "runtime.ping", "event_id": "ping-1"})
            await websocket.incoming.put(WebSocketDisconnect(code=1000))

        assert websocket.accepted is True
        assert [frame["type"] for frame in websocket.sent] == [
            "runtime.ready",
            "room.message",
            "room.message",
            "room.message",
            "runtime.error",
            "runtime.pong",
        ]
        assert all(frame["protocol"] == PROTOCOL_VERSION for frame in websocket.sent)
        assert all(str(frame["event_id"]) for frame in websocket.sent)
        assert [frame for frame in websocket.sent if frame["type"] == "room.message"] == [
            {"protocol": PROTOCOL_VERSION, "type": "room.message", "event_id": row["id"],
             "delivery_id": row["id"], "runtime_session_id": RUNTIME["public_id"], "agent_id": RUNTIME["actor_id"],
             "channel": "general", "message": row["payload"]}
            for row in queue.rows[:3]
        ]
        assert websocket.sent[-2]["code"] == "ack_scope_mismatch"
        assert websocket.sent[-1]["runtime_session_id"] == RUNTIME["public_id"]
        assert queue.delivered == ["delivery-1", "delivery-live"]
        assert queue.acked == ["delivery-1"]
        assert [row["status"] for row in queue.rows] == ["acked", "delivered", "delivered", "pending"]
        assert len(replies) == 1 and replies[0][0] == {**RUNTIME, "status": "online"}
        assert replies[0][1]["text"] == "socket reply"
        assert connected == ["online"]
        assert runtimes.statuses == ["online", "reconnecting"]
        assert registry.socket_states == [True, False]

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_agent_socket_rejects_runtime_frame_without_event_id() -> None:
    async def scenario() -> None:
        websocket = _WebSocket()
        hub = AgentRoomSocketHub(
            queue_store=_QueueStore(),
            runtime_store=_RuntimeStore(),
            registry=_Registry(),
        )

        async def on_reply(_runtime: dict[str, Any], _frame: dict[str, Any]) -> None:
            raise AssertionError("invalid frame must not publish replies")

        await websocket.incoming.put({"type": "runtime.ping"})
        await websocket.incoming.put(WebSocketDisconnect(code=1000))
        await hub.serve(
            websocket,
            runtime_session_id=RUNTIME["public_id"],
            connection_token="secret",
            on_reply=on_reply,
        )

        error = websocket.sent[-1]
        assert error["type"] == "runtime.error"
        assert error["code"] == "missing_event_id"
        assert error["event_id"]

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_agent_socket_rejects_invalid_runtime_bearer() -> None:
    async def scenario() -> None:
        websocket = _WebSocket()
        hub = AgentRoomSocketHub(
            queue_store=_QueueStore(),
            runtime_store=_RuntimeStore(valid=False),
            registry=_Registry(),
        )

        async def on_reply(_runtime: dict[str, Any], _frame: dict[str, Any]) -> None:
            raise AssertionError("invalid runtime must not publish replies")

        await hub.serve(
            websocket,
            runtime_session_id=RUNTIME["public_id"],
            connection_token="wrong",
            on_reply=on_reply,
        )
        assert websocket.accepted is True
        assert websocket.closed == (4003, "invalid runtime connection")
        assert websocket.sent == []

    asyncio.run(scenario())
