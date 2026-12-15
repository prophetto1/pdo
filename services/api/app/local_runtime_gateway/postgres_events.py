"""Socket-blocking PostgreSQL LISTEN/NOTIFY bridge for live gateway sessions."""

from __future__ import annotations

import asyncio
import re
import select
import socket
import threading
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import ExitStack, closing
from typing import Any

import psycopg2

from app.local_runtime_bindings import LocalRuntimeBindingService
from app.local_runtime_gateway.frames import GRACEFUL_SHUTDOWN_SECONDS
from app.local_runtime_gateway.registry import GatewaySessionRegistry


REVOCATION_CHANNEL = "pdo_local_runtime_revoked"
FRAME_READY_CHANNEL = "pdo_local_runtime_frame_ready"
_BINDING_PUBLIC_ID = re.compile(r"^lrb_[A-Za-z0-9_-]{1,72}$")


class PostgresGatewayEventListener:
    def __init__(
        self,
        database_url: str,
        service: LocalRuntimeBindingService,
        registry: GatewaySessionRegistry,
        *,
        connection_factory: Callable[..., Any] = psycopg2.connect,
        failure_callback: Callable[[], None] | None = None,
    ) -> None:
        self._database_url = database_url.replace("postgresql+psycopg2://", "postgresql://", 1)
        self._service = service
        self._registry = registry
        self._connection_factory = connection_factory
        self._failure_callback = failure_callback
        self._stop_writer: socket.socket | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._started = threading.Event()
        self._stopped = threading.Event()
        self._failure: BaseException | None = None
        self._state_lock = threading.Lock()

    @property
    def healthy(self) -> bool:
        return self._started.is_set() and self._failure is None and not self._stopped.is_set()

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._state_lock, ExitStack() as startup:
            if self._thread is not None:
                raise RuntimeError("PostgreSQL gateway listener already started")
            if self._stopped.is_set():
                raise RuntimeError("PostgreSQL gateway listener already stopped")
            connection = self._connection_factory(self._database_url)
            startup.callback(connection.close)
            connection.set_session(autocommit=True)
            with connection.cursor() as cursor:
                cursor.execute(f"LISTEN {REVOCATION_CHANNEL}")
                cursor.execute(f"LISTEN {FRAME_READY_CHANNEL}")
            stop_reader, stop_writer = socket.socketpair()
            startup.callback(stop_reader.close)
            startup.callback(stop_writer.close)
            self._loop = loop
            thread = threading.Thread(
                target=self._run,
                args=(connection, stop_reader),
                name="pdo-local-runtime-postgres-events",
                daemon=True,
            )
            thread.start()
            self._thread = thread
            self._stop_writer = stop_writer
            self._started.set()
            startup.pop_all()

    def _run(self, connection: Any, stop_reader: socket.socket) -> None:
        try:
            with stop_reader, closing(connection):
                while not self._stopped.is_set() and not connection.closed:
                    readable, _, _ = select.select([connection, stop_reader], [], [])
                    if stop_reader in readable or self._stopped.is_set():
                        return
                    if connection not in readable:
                        continue
                    connection.poll()
                    while connection.notifies:
                        notification = connection.notifies.pop(0)
                        if self._loop is not None:
                            future = asyncio.run_coroutine_threadsafe(
                                self._dispatch(notification.channel, notification.payload),
                                self._loop,
                            )
                            future.add_done_callback(self._observe_dispatch)
        except BaseException as error:
            self._record_failure(error)

    def _observe_dispatch(self, future: Future[Any]) -> None:
        try:
            future.result()
        except BaseException as error:
            self._record_failure(error)

    def _record_failure(self, error: BaseException) -> None:
        with self._state_lock:
            if self._stopped.is_set() or self._failure is not None:
                return
            self._failure = error
        if self._loop is not None and self._failure_callback is not None:
            self._loop.call_soon_threadsafe(self._failure_callback)

    async def _dispatch(self, channel: str, payload: str) -> None:
        if not _BINDING_PUBLIC_ID.fullmatch(str(payload or "")):
            return
        if channel not in {REVOCATION_CHANNEL, FRAME_READY_CHANNEL}:
            return
        scope = await self._registry.binding_scope(payload)
        if scope is None:
            return
        organization_id, project_id = scope
        binding = await asyncio.to_thread(
            self._service.get_binding,
            organization_id=organization_id,
            project_id=project_id,
            binding_public_id=payload,
        )
        if binding is None:
            return
        if binding.status == "revoked":
            await self._registry.revoke(payload, "binding revoked")
        elif channel == FRAME_READY_CHANNEL:
            await self._registry.deliver_pending(payload)

    def stop(self) -> None:
        with self._state_lock:
            self._stopped.set()
            if self._stop_writer is not None:
                # EOF on the peer wakes select() even when PostgreSQL is idle.
                self._stop_writer.close()
                self._stop_writer = None
            thread = self._thread
        if thread is not None:
            thread.join(timeout=GRACEFUL_SHUTDOWN_SECONDS)
            if thread.is_alive():
                raise RuntimeError("PostgreSQL gateway listener did not stop in time")
