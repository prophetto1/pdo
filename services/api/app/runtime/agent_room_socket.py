"""Authenticated live room connections for governed agent runtimes."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect

from app.agent_harnesses import (
    SERVER_OWNED_AGENT_HARNESS_IDS,
    agent_harness_runtime,
)

PROTOCOL_VERSION = "pdo.agent-room.v1"
log = logging.getLogger(__name__)


class AgentRoomSocketHub:
    def __init__(self, *, queue_store: Any, runtime_store: Any, registry: Any, routine_store: Any | None = None):
        self._queue = queue_store
        self._runtimes = runtime_store
        self._registry = registry
        self._routine_store = routine_store
        self.file_tool = None
        self._connections: dict[str, tuple[WebSocket, dict[str, Any]]] = {}
        self._server_runtimes: dict[str, tuple[dict[str, Any], Any]] = {}
        self._lock = asyncio.Lock()
        self._generations: dict[str, int] = {}
        self._dispatch_locks: dict[str, asyncio.Lock] = {}
        self._inflight: set[tuple[str, str]] = set()
        self._recovery_disposed = False

    async def register_server_runtime(
        self,
        runtime: dict[str, Any],
        runner: Any,
    ) -> None:
        """Register one in-process provider-backed runner and replay its queue."""

        runtime_id = str(runtime.get("public_id") or "")
        harness_id = str(runtime.get("harness_profile_id") or "")
        expected_provider_base = (
            agent_harness_runtime(harness_id)[0]
            if harness_id in SERVER_OWNED_AGENT_HARNESS_IDS
            else None
        )
        if (
            not runtime_id
            or runtime.get("provider_base") != expected_provider_base
            or getattr(runner, "runtime_session_id", None) != runtime_id
        ):
            raise ValueError("server-owned runtime registration is invalid")
        async with self._lock:
            if runtime_id in self._connections or runtime_id in self._server_runtimes:
                raise ValueError("runtime session is already connected")
            self._advance_generation(runtime_id)
            self._server_runtimes[runtime_id] = (dict(runtime), runner)
        try:
            await self._replay_server(runtime, runner)
        except BaseException:
            async with self._lock:
                current = self._server_runtimes.get(runtime_id)
                if current is not None and current[1] is runner:
                    self._server_runtimes.pop(runtime_id, None)
                    self._advance_generation(runtime_id)
            await runner.shutdown()
            raise

    async def stop_server_runtime(self, runtime_session_id: str) -> bool:
        async with self._lock:
            item = self._server_runtimes.pop(str(runtime_session_id), None)
            if item is not None:
                self._advance_generation(str(runtime_session_id))
        if item is None:
            return False
        _runtime, runner = item
        await runner.shutdown()
        return True

    async def server_owned_runtime_ids(self) -> tuple[str, ...]:
        async with self._lock:
            return tuple(sorted(self._server_runtimes))

    async def get_server_runtime(
        self,
        runtime_session_id: str,
        *,
        organization_id: str,
        project_id: str,
        chat_session_id: str,
        actor_id: str,
    ) -> Any | None:
        """Return one exact in-process runtime only inside its authorized room scope."""

        async with self._lock:
            item = self._server_runtimes.get(str(runtime_session_id))
        if item is None:
            return None
        runtime, runner = item
        if (
            str(runtime.get("organization_id") or "") != str(organization_id)
            or str(runtime.get("project_id") or "") != str(project_id)
            or str(runtime.get("chat_session_id") or "") != str(chat_session_id)
            or str(runtime.get("actor_id") or "") != str(actor_id)
        ):
            return None
        return runner

    async def shutdown_server_runtimes(self) -> None:
        async with self._lock:
            items = tuple(self._server_runtimes.values())
            self._server_runtimes.clear()
            for runtime, _ in items:
                self._advance_generation(str(runtime["public_id"]))
        await asyncio.gather(
            *(runner.shutdown() for _runtime, runner in items),
            return_exceptions=True,
        )

    async def serve(
        self,
        websocket: WebSocket,
        *,
        runtime_session_id: str,
        connection_token: str,
        on_reply: Callable[[dict[str, Any], dict[str, Any]], Awaitable[Any]],
        on_connected: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
    ) -> None:
        try:
            runtime = self._runtimes.validate_connection_token(
                runtime_session_id,
                connection_token,
            )
        except Exception:
            await websocket.accept()
            await websocket.close(code=4003, reason="invalid runtime connection")
            return

        instance = self._registry.get_instance(
            runtime["actor_id"],
            organization_id=runtime["organization_id"],
            runtime_session_id=runtime_session_id,
        )
        if instance is None:
            await websocket.accept()
            await websocket.close(code=4004, reason="runtime must register before connecting")
            return

        await websocket.accept()
        async with self._lock:
            previous = self._connections.get(runtime_session_id)
            self._advance_generation(runtime_session_id)
            self._connections[runtime_session_id] = (websocket, runtime)
        if previous is not None and previous[0] is not websocket:
            try:
                await previous[0].close(code=4009, reason="runtime connection replaced")
            except Exception:
                pass

        connected = False
        try:
            runtime = self._runtimes.mark_socket_connected(
                runtime_session_id,
                connection_token=connection_token,
                runtime_instance_name=instance["name"],
            )
            self._registry.set_socket_connected(
                instance["name"],
                connected=True,
                organization_id=runtime["organization_id"],
                runtime_session_id=runtime_session_id,
            )
            connected = True
            await websocket.send_json(
                {
                    "protocol": PROTOCOL_VERSION,
                    "type": "runtime.ready",
                    "event_id": str(uuid4()),
                    "runtime_session_id": runtime_session_id,
                    "agent_id": runtime["actor_id"],
                }
            )
            if on_connected is not None:
                await on_connected(runtime)
            await self._replay(websocket, runtime)

            while True:
                frame = json.loads(await websocket.receive_text())
                if not isinstance(frame, dict):
                    await self._error(websocket, "invalid_frame", "Frame must be an object.")
                    continue
                if not str(frame.get("event_id") or "").strip():
                    await self._error(
                        websocket,
                        "missing_event_id",
                        "Runtime frames require event_id.",
                    )
                    continue
                event_type = str(frame.get("type") or "")
                if event_type == "runtime.ping":
                    self._runtimes.touch_socket(runtime_session_id)
                    self._registry.touch_presence(
                        instance["name"],
                        organization_id=runtime["organization_id"],
                        runtime_session_id=runtime_session_id,
                    )
                    await websocket.send_json(
                        {
                            "protocol": PROTOCOL_VERSION,
                            "type": "runtime.pong",
                            "event_id": str(uuid4()),
                            "runtime_session_id": runtime_session_id,
                        }
                    )
                elif event_type == "room.ack":
                    delivery_id = str(frame.get("delivery_id") or "")
                    acknowledged = self._queue.ack(
                        delivery_id,
                        agent_name=runtime["actor_id"],
                        organization_id=runtime["organization_id"],
                        chat_session_id=runtime["chat_session_id"],
                    )
                    if not acknowledged and self.file_tool:
                        acknowledged = await asyncio.to_thread(self.file_tool.delivery, delivery_id, runtime, transport="ack")
                    if not acknowledged:
                        await self._error(websocket, "ack_scope_mismatch", "Delivery ACK was rejected.")
                    elif self._routine_store is not None:
                        try:
                            import time as _time
                            delivered = await asyncio.to_thread(
                                self._routine_store.mark_run_delivered,
                                organization_id=runtime["organization_id"],
                                project_id=runtime["project_id"],
                                delivery_id=delivery_id,
                                now=_time.time(),
                            )
                            if delivered is not None:
                                log.info("routine.run.delivered run_id=%s delivery_id=%s", delivery_id, delivery_id)
                        except Exception:
                            log.exception("routine delivery ack hook failed")
                elif event_type == "room.reply":
                    await on_reply(runtime, frame)
                else:
                    await self._error(websocket, "unsupported_event", "Event type is not supported.")
        except (WebSocketDisconnect, json.JSONDecodeError):
            pass
        finally:
            async with self._lock:
                current = self._connections.get(runtime_session_id)
                if current is not None and current[0] is websocket:
                    self._connections.pop(runtime_session_id, None)
                    self._advance_generation(runtime_session_id)
                    current = None
            if current is None and connected:
                self._registry.set_socket_connected(
                    instance["name"],
                    connected=False,
                    organization_id=runtime["organization_id"],
                    runtime_session_id=runtime_session_id,
                )
                try:
                    self._runtimes.mark_socket_disconnected(runtime_session_id)
                except (LookupError, ValueError):
                    pass

    def _advance_generation(self, runtime_id: str) -> None:
        self._generations[runtime_id] = self._generations.get(runtime_id, 0) + 1

    async def owned_runtime_handles(self):
        async with self._lock:
            sockets = [(rid, self._generations.get(rid, 0), runtime, socket, False)
                       for rid, (socket, runtime) in self._connections.items()]
            servers = [(rid, self._generations.get(rid, 0), runtime, runner, True)
                       for rid, (runtime, runner) in self._server_runtimes.items()]
        return sockets + servers

    async def _owns(self, handle):
        rid, generation, _runtime, target, server = handle
        async with self._lock:
            item = (self._server_runtimes if server else self._connections).get(rid)
            return (not self._recovery_disposed and self._generations.get(rid, 0) == generation
                    and item is not None and item[1 if server else 0] is target)

    async def dispose_recovery(self):
        async with self._lock:
            self._recovery_disposed = True
            for rid in set(self._connections) | set(self._server_runtimes):
                self._advance_generation(rid)

    async def dispatch_existing_delivery(self, handle, delivery, *, pending_only=False):
        rid, _generation, captured, target, server = handle
        lock = self._dispatch_locks.setdefault(rid, asyncio.Lock())
        key = (rid, str(delivery.get("id") or ""))
        async with lock:
            if key in self._inflight or not await self._owns(handle):
                return False
            def current_binding(runtime):
                return (runtime is not None and runtime.get("status") in {"launching", "online", "reconnecting"}
                    and all(str(runtime.get(k)) == str(captured.get(k)) for k in
                           ("public_id", "actor_id", "organization_id", "project_id", "chat_session_id",
                            "repository_id", "repository_attachment_id", "project_session_id", "selected_chat_session_id"))
                    and ((runtime.get("project_session_id") is None) == (runtime.get("selected_chat_session_id") is None))
                    and runtime.get("selected_chat_session_id") in (None, runtime.get("chat_session_id")))
            runtime = await asyncio.to_thread(self._runtimes.get_by_public_id, rid)
            if not current_binding(runtime):
                return False
            row = await asyncio.to_thread(self._queue.get_delivery_for_runtime, delivery["id"], runtime,
                                          pending_only=pending_only)
            if row is None and self.file_tool:
                row = await asyncio.to_thread(self.file_tool.delivery, delivery["id"], runtime, pending_only=pending_only)
            if row is None or not await self._owns(handle):
                return False
            # Queue I/O can wait while Stop/rebinding changes the persisted row.
            runtime = await asyncio.to_thread(self._runtimes.get_by_public_id, rid)
            if not current_binding(runtime) or not await self._owns(handle):
                return False
            self._inflight.add(key)
            try:
                if server:
                    if "file_tool_request" in row:
                        # The first supported MCP reader is the governed local wrapper.
                        return False
                    sent = bool(await target.handle_delivery(row))
                    if sent:
                        self._queue.mark_delivered_exact(row["id"], agent_name=runtime["actor_id"],
                            organization_id=runtime["organization_id"], chat_session_id=runtime["chat_session_id"])
                    return sent
                await self._send_delivery(target, runtime, row)
                return True
            finally:
                self._inflight.discard(key)

    async def dispatch(self, delivery: dict[str, Any]) -> bool:
        sent = False
        for handle in await self.owned_runtime_handles():
            runtime = handle[2]
            if (runtime["actor_id"] == delivery.get("agent_name")
                    and runtime["organization_id"] == delivery.get("organization_id")
                    and runtime["chat_session_id"] == delivery.get("chat_session_id")):
                try:
                    sent = await self.dispatch_existing_delivery(handle, delivery) or sent
                except Exception:
                    continue
        return sent

    async def drain_pending(self, handle):
        if not await self._owns(handle):
            return
        rows = await asyncio.to_thread(self._queue.pending_submissions, handle[2], limit=50)
        for row in rows:
            if not await self._owns(handle):
                return
            await self.dispatch_existing_delivery(handle, row, pending_only=True)
            await asyncio.sleep(0)

    async def _replay(self, websocket: WebSocket, runtime: dict[str, Any]) -> None:
        await self._replay_owned(runtime, websocket, False)

    async def _replay_server(self, runtime: dict[str, Any], runner: Any) -> None:
        await self._replay_owned(runtime, runner, True)

    async def _replay_owned(self, runtime, target, server):
        handles = await self.owned_runtime_handles()
        handle = next((h for h in handles if h[0] == runtime["public_id"] and h[3] is target and h[4] == server), None)
        if handle is None:
            return
        rows = await asyncio.to_thread(self._queue.pending_or_active, runtime["actor_id"],
            organization_id=runtime["organization_id"], chat_session_id=runtime["chat_session_id"])
        if self.file_tool:
            rows = [*rows, *await asyncio.to_thread(self.file_tool.pending_deliveries, runtime)]
        for row in rows:
            if not await self._owns(handle):
                return
            await self.dispatch_existing_delivery(handle, row)

    async def _send_delivery(
        self,
        websocket: WebSocket,
        runtime: dict[str, Any],
        delivery: dict[str, Any],
    ) -> None:
        await websocket.send_json(
            {
                "protocol": PROTOCOL_VERSION,
                "type": "room.message",
                "event_id": delivery["id"],
                "delivery_id": delivery["id"],
                "runtime_session_id": runtime["public_id"],
                "agent_id": runtime["actor_id"],
                "channel": delivery.get("channel") or "general",
                "message": delivery.get("payload") or {},
                **({"tool_request": delivery["file_tool_request"]} if "file_tool_request" in delivery else {}),
            }
        )
        if "file_tool_request" in delivery:
            if self.file_tool:
                await asyncio.to_thread(self.file_tool.delivery, delivery["id"], runtime, transport="delivered")
            return
        self._queue.mark_delivered_exact(
            delivery["id"],
            agent_name=runtime["actor_id"],
            organization_id=runtime["organization_id"],
            chat_session_id=runtime["chat_session_id"],
        )

    @staticmethod
    async def _error(websocket: WebSocket, code: str, message: str) -> None:
        await websocket.send_json(
            {
                "protocol": PROTOCOL_VERSION,
                "type": "runtime.error",
                "event_id": str(uuid4()),
                "code": code,
                "message": message,
            }
        )
