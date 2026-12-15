"""Single-instance orchestration for project-local runtime streams."""

from __future__ import annotations

import asyncio
import logging
import signal
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pdo.local_runtime.v1 import control_pb2
from pdo_local_runtime import __version__, frames
from pdo_local_runtime.client import BindingStreamClient
from pdo_local_runtime.config import BindingConfig, RestBindingConfig, RuntimePaths
from pdo_local_runtime.credentials import BindingCredentialStore
from pdo_local_runtime.host_loop import RestHostLoop
from pdo_local_runtime.instance_lock import ProcessInstanceLock
from pdo_local_runtime.local_control import (
    ControlRequest,
    LocalControlServer,
)
from pdo_local_runtime.logging_config import get_logger
from pdo_local_runtime.rest_state import RestRuntimeState
from pdo_local_runtime.state import RuntimeState

GRACEFUL_SHUTDOWN_SECONDS = 15.0
_LOGGER = get_logger("daemon")


async def _default_shutdown_wait_for(awaitable: Awaitable[Any], *, timeout: float) -> Any:
    return await asyncio.wait_for(awaitable, timeout=timeout)


@dataclass(frozen=True, slots=True)
class _BindingEvent:
    action: str
    binding_public_id: str
    response: asyncio.Future[bool] | None = None


class LocalRuntimeDaemon:
    """Own the process lock, local state, and one stream task per active binding."""

    def __init__(
        self,
        *,
        paths: RuntimePaths,
        credential_store: BindingCredentialStore,
        client_factory: Callable[..., Any] | None = None,
        state_factory: Callable[[Any], RuntimeState] = RuntimeState,
        lock_factory: Callable[[Any], ProcessInstanceLock] = ProcessInstanceLock,
        shutdown_wait_for: Callable[..., Awaitable[Any]] = _default_shutdown_wait_for,
        rest_state_factory: Callable[[Any], RestRuntimeState] = RestRuntimeState,
        rest_loop_factory: Callable[..., RestHostLoop] | None = None,
    ) -> None:
        self.paths = paths
        self._credential_store = credential_store
        self._client_factory = client_factory or self._create_client
        self._state_factory = state_factory
        self._lock_factory = lock_factory
        self._shutdown_wait_for = shutdown_wait_for
        self._stop_event = asyncio.Event()
        self._started_event = asyncio.Event()
        self._binding_events: asyncio.Queue[_BindingEvent] = asyncio.Queue()
        self._clients: dict[str, Any] = {}
        self._client_tasks: dict[str, asyncio.Task[Any]] = {}
        self._installed_loop_signals: list[signal.Signals] = []
        self._installed_standard_signals: dict[signal.Signals, Any] = {}
        self._control_server: LocalControlServer | None = None
        self._rest_state_factory = rest_state_factory
        self._rest_loop_factory = rest_loop_factory
        self._rest_state: RestRuntimeState | None = None
        self.accepting_work = False

    @staticmethod
    def _create_client(
        *,
        binding: BindingConfig,
        state: RuntimeState,
        credential_store: BindingCredentialStore,
    ) -> BindingStreamClient:
        return BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credential_store,
            runtime_version=__version__,
        )

    async def wait_until_started(self, *, timeout: float) -> None:
        await asyncio.wait_for(self._started_event.wait(), timeout=timeout)

    async def stop(self) -> None:
        self.accepting_work = False
        self._stop_event.set()

    def handle_signal(self, _shutdown_signal: signal.Signals | int) -> None:
        self.accepting_work = False
        self._stop_event.set()

    def notify_binding_added(self, binding: BindingConfig | str) -> None:
        if not self.accepting_work:
            raise RuntimeError("local runtime daemon is not accepting work")
        binding_public_id = (
            binding.binding_public_id if isinstance(binding, BindingConfig) else str(binding)
        )
        self._binding_events.put_nowait(
            _BindingEvent(action="binding-added", binding_public_id=binding_public_id)
        )

    def notify_binding_removed(self, binding_public_id: str) -> None:
        if not self.accepting_work:
            raise RuntimeError("local runtime daemon is not accepting work")
        self._binding_events.put_nowait(
            _BindingEvent(
                action="prepare-binding-removal",
                binding_public_id=str(binding_public_id),
            )
        )

    async def _handle_local_control(self, request: ControlRequest) -> bool:
        if not self.accepting_work:
            return False
        response = asyncio.get_running_loop().create_future()
        self._binding_events.put_nowait(
            _BindingEvent(
                action=request.action,
                binding_public_id=request.binding_public_id,
                response=response,
            )
        )
        return await response

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()

        def schedule_shutdown(signum: int, _frame: Any) -> None:
            loop.call_soon_threadsafe(self.handle_signal, signum)

        for shutdown_signal in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(
                    shutdown_signal,
                    self.handle_signal,
                    shutdown_signal,
                )
            except NotImplementedError:
                pass
            except RuntimeError:
                if threading.current_thread() is threading.main_thread():
                    raise
                continue
            else:
                self._installed_loop_signals.append(shutdown_signal)
                continue
            try:
                prior_handler = signal.getsignal(shutdown_signal)
                signal.signal(shutdown_signal, schedule_shutdown)
            except (OSError, ValueError):
                continue
            self._installed_standard_signals[shutdown_signal] = prior_handler

    def _remove_signal_handlers(self) -> None:
        if self._installed_loop_signals:
            loop = asyncio.get_running_loop()
            for shutdown_signal in self._installed_loop_signals:
                loop.remove_signal_handler(shutdown_signal)
            self._installed_loop_signals.clear()
        for shutdown_signal, prior_handler in self._installed_standard_signals.items():
            try:
                signal.signal(shutdown_signal, prior_handler)
            except (OSError, ValueError):
                continue
        self._installed_standard_signals.clear()

    def _credential_present(self, binding_public_id: str) -> bool:
        credential = self._credential_store.get(binding_public_id)
        present = credential is not None
        credential = None
        return present

    @staticmethod
    def _log_binding(binding_public_id: str, code: str) -> None:
        level = (
            logging.WARNING
            if code
            in {
                "binding_stream_failed",
                "binding_task_failed",
                "credential_delete_failed",
                "credential_unavailable",
                "lifecycle_publish_failed",
            }
            else logging.INFO
        )
        _LOGGER.log(
            level,
            "local runtime binding transition",
            extra={
                "binding_public_id": str(binding_public_id),
                "code": str(code),
            },
        )

    def _reconcile_revoked_credential(self, binding_public_id: str) -> bool:
        try:
            credential = self._credential_store.get(binding_public_id)
            present = credential is not None
            credential = None
            if present:
                self._credential_store.delete(binding_public_id)
        except Exception:  # noqa: BLE001 - credential backends are untrusted
            self._log_binding(binding_public_id, "credential_delete_failed")
            return False
        return True

    def _start_binding(self, binding: BindingConfig, state: RuntimeState) -> bool:
        binding_id = binding.binding_public_id
        if binding_id in self._client_tasks:
            return True
        if not self._credential_present(binding_id):
            self._log_binding(binding_id, "credential_unavailable")
            return False
        client = self._client_factory(
            binding=binding,
            state=state,
            credential_store=self._credential_store,
        )
        next_client_sequence, _, _ = state.binding_cursors(binding_id)
        frames.enqueue_capability_snapshot(state=state, binding=binding)
        frames.enqueue_runtime_event(
            state=state,
            binding=binding,
            kind=(
                control_pb2.RUNTIME_EVENT_KIND_STARTED
                if next_client_sequence == 1
                else control_pb2.RUNTIME_EVENT_KIND_STATE_RECOVERED
            ),
            safe_detail="local runtime binding started",
        )
        self._clients[binding_id] = client
        self._client_tasks[binding_id] = asyncio.create_task(
            client.run_until_stopped(),
            name=f"pdo-local-runtime:{binding_id}",
        )
        self._log_binding(binding_id, "binding_started")
        return True

    def _create_rest_loop(self, *, binding: RestBindingConfig, target: dict[str, Any], state: RestRuntimeState) -> RestHostLoop:
        if self._rest_loop_factory is not None:
            return self._rest_loop_factory(
                binding=binding,
                target=target,
                state=state,
                credential_store=self._credential_store,
                paths=self.paths,
            )
        return RestHostLoop(
            binding=binding,
            target=target,
            state=state,
            credential_store=self._credential_store,
            paths=self.paths,
            sse_enabled=True,
        )

    def _start_rest_binding(self, binding: RestBindingConfig, state: RestRuntimeState) -> bool:
        started = False
        for target in state.list_runtime_targets(binding.binding_public_id):
            key = f"rest:{binding.binding_public_id}:{target['agent_public_id']}:{target['room_session_id']}"
            if key in self._client_tasks:
                started = True
                continue
            try:
                loop = self._create_rest_loop(binding=binding, target=target, state=state)
            except Exception:  # noqa: BLE001 - missing harness/config fails safely
                self._log_binding(key, "binding_stream_failed")
                return False
            self._clients[key] = loop
            self._client_tasks[key] = asyncio.create_task(
                loop.run_until_stopped(),
                name=f"pdo-local-runtime:{key}",
            )
            started = True
            self._log_binding(key, "binding_started")
        return started

    async def _remove_rest_binding_tasks(self, binding_public_id: str) -> None:
        prefix = f"rest:{binding_public_id}:"
        for key in [key for key in self._client_tasks if key.startswith(prefix)]:
            await self._remove_binding_task(key)

    async def _remove_binding_task(self, binding_public_id: str) -> None:
        client = self._clients.pop(binding_public_id, None)
        task = self._client_tasks.pop(binding_public_id, None)
        if client is not None:
            await client.stop()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        if client is not None or task is not None:
            self._log_binding(binding_public_id, "binding_stopped")

    @staticmethod
    def _binding_status(state: RuntimeState, binding_public_id: str) -> str | None:
        for binding, status in state.list_bindings():
            if binding.binding_public_id == binding_public_id:
                return status
        return None

    async def _supervise(self, state: RuntimeState) -> int:
        while not self._stop_event.is_set():
            stop_waiter = asyncio.create_task(self._stop_event.wait())
            binding_waiter = asyncio.create_task(self._binding_events.get())
            task_to_binding = {
                task: binding_id for binding_id, task in self._client_tasks.items()
            }
            watched = {stop_waiter, binding_waiter, *task_to_binding}
            control_task = (
                self._control_server.serve_task if self._control_server is not None else None
            )
            if control_task is not None:
                watched.add(control_task)
            done, pending = await asyncio.wait(watched, return_when=asyncio.FIRST_COMPLETED)
            for waiter in pending:
                if waiter in {stop_waiter, binding_waiter}:
                    waiter.cancel()
            await asyncio.gather(
                *(waiter for waiter in pending if waiter in {stop_waiter, binding_waiter}),
                return_exceptions=True,
            )
            if stop_waiter in done and self._stop_event.is_set():
                if not binding_waiter.done():
                    binding_waiter.cancel()
                return 0
            if binding_waiter in done:
                event = binding_waiter.result()
                ready = False
                try:
                    if event.action == "binding-added":
                        binding = state.get_binding(event.binding_public_id)
                        if binding is not None:
                            ready = (
                                self._binding_status(state, event.binding_public_id) == "active"
                                and self._start_binding(binding, state)
                            )
                        elif self._rest_state is not None:
                            rest_binding = self._rest_state.get_rest_binding(event.binding_public_id)
                            ready = rest_binding is not None and self._start_rest_binding(rest_binding, self._rest_state)
                    elif event.action == "prepare-binding-removal":
                        await self._remove_binding_task(event.binding_public_id)
                        await self._remove_rest_binding_tasks(event.binding_public_id)
                        ready = True
                finally:
                    if event.response is not None and not event.response.done():
                        event.response.set_result(ready)
            if control_task is not None and control_task in done:
                return 1
            for task in done:
                binding_id = task_to_binding.get(task)
                if binding_id is None:
                    continue
                if self._client_tasks.get(binding_id) is not task:
                    continue
                self._client_tasks.pop(binding_id, None)
                client = self._clients.pop(binding_id, None)
                if task.cancelled():
                    continue
                task_error = task.exception()
                terminal_error = (
                    getattr(client, "terminal_error", None) if client is not None else None
                )
                if binding_id.startswith("rest:"):
                    if not self._stop_event.is_set() and (
                        task_error is not None or getattr(client, "terminal_error", None) is not None
                    ):
                        self._log_binding(binding_id, "binding_task_failed")
                        return 1
                    self._log_binding(binding_id, "binding_stopped")
                    continue
                if self._binding_status(state, binding_id) == "revoked":
                    self._log_binding(binding_id, "binding_stopped")
                    if getattr(terminal_error, "code", "") == "credential_delete_failed":
                        self._log_binding(binding_id, "credential_delete_failed")
                    elif task_error is not None:
                        self._log_binding(binding_id, "binding_task_failed")
                    self._reconcile_revoked_credential(binding_id)
                    continue
                if task_error is not None:
                    self._log_binding(binding_id, "binding_task_failed")
                    return 1
                if terminal_error is not None:
                    self._log_binding(binding_id, "binding_stream_failed")
                    return 1
                if not self._stop_event.is_set():
                    self._log_binding(binding_id, "binding_stream_failed")
                    return 1
        return 0

    async def _shutdown_clients(self) -> bool:
        client_items = tuple(self._clients.items())
        clients = tuple(client for _, client in client_items)
        task_items = tuple(self._client_tasks.items())
        failed = False
        if clients:
            stop_results = await asyncio.gather(
                *(client.stop() for client in clients),
                return_exceptions=True,
            )
            for (binding_id, _), outcome in zip(client_items, stop_results, strict=True):
                if isinstance(outcome, BaseException):
                    failed = True
                    self._log_binding(binding_id, "binding_task_failed")
        if task_items:
            task_results = await asyncio.gather(
                *(task for _, task in task_items),
                return_exceptions=True,
            )
            for (binding_id, _), outcome in zip(task_items, task_results, strict=True):
                if isinstance(outcome, BaseException):
                    failed = True
                    self._log_binding(binding_id, "binding_task_failed")
        for binding_id, _ in client_items:
            self._log_binding(binding_id, "binding_stopped")
        return not failed

    def _publish_stopping(self, state: RuntimeState) -> None:
        for binding_id, client in self._clients.items():
            binding = state.get_binding(binding_id)
            if binding is None or self._binding_status(state, binding_id) != "active":
                continue
            frames.enqueue_runtime_event(
                state=state,
                binding=binding,
                kind=control_pb2.RUNTIME_EVENT_KIND_STOPPING,
                safe_detail="local runtime binding stopping",
            )
            client.notify_outbox()

    async def run(self) -> int:
        lock = self._lock_factory(self.paths.lock_path)
        lock.acquire()
        state: RuntimeState | None = None
        result = 0
        try:
            state = self._state_factory(self.paths.database_path)
            self._rest_state = self._rest_state_factory(self.paths.database_path)
            for rest_binding in self._rest_state.list_active_rest_bindings():
                if not self._start_rest_binding(rest_binding, self._rest_state):
                    result = 1
                    break
            for binding, status in state.list_bindings():
                if status == "revoked":
                    self._reconcile_revoked_credential(binding.binding_public_id)
            for binding in state.list_active_bindings():
                if not self._start_binding(binding, state):
                    result = 1
                    break
            if result == 0:
                self._control_server = LocalControlServer(
                    paths=self.paths,
                    handler=self._handle_local_control,
                )
                await self._control_server.start()
            self.accepting_work = result == 0
            self._install_signal_handlers()
            self._started_event.set()
            if result == 0:
                result = await self._supervise(state)
        finally:
            self.accepting_work = False
            self._stop_event.set()
            if state is not None:
                try:
                    self._publish_stopping(state)
                except Exception:  # noqa: BLE001 - shutdown remains bounded and secret-safe
                    result = 1
                    for binding_id in self._clients:
                        self._log_binding(binding_id, "lifecycle_publish_failed")
            if self._control_server is not None:
                try:
                    await self._control_server.close()
                except Exception:  # noqa: BLE001 - local transport detail stays private
                    result = 1
                self._control_server = None
            try:
                clean_shutdown = await self._shutdown_wait_for(
                    self._shutdown_clients(),
                    timeout=GRACEFUL_SHUTDOWN_SECONDS,
                )
                if not clean_shutdown:
                    result = 1
            except TimeoutError:
                result = 1
                for task in self._client_tasks.values():
                    task.cancel()
                if self._client_tasks:
                    await asyncio.gather(
                        *self._client_tasks.values(),
                        return_exceptions=True,
                    )
            except Exception:  # noqa: BLE001 - cleanup failures become safe nonzero status
                result = 1
                for task in self._client_tasks.values():
                    task.cancel()
                if self._client_tasks:
                    await asyncio.gather(
                        *self._client_tasks.values(),
                        return_exceptions=True,
                    )
            finally:
                self._clients.clear()
                self._client_tasks.clear()
                try:
                    self._remove_signal_handlers()
                except Exception:  # noqa: BLE001 - continue state and lock cleanup
                    result = 1
                try:
                    if state is not None:
                        state.close()
                except Exception:  # noqa: BLE001 - continue lock cleanup
                    result = 1
                if self._rest_state is not None:
                    self._rest_state = None
                try:
                    lock.release()
                except Exception:  # noqa: BLE001 - return safe failure status
                    result = 1
        return result
