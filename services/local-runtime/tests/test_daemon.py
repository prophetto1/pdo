from __future__ import annotations

import asyncio
import importlib
import io
import signal
from pathlib import Path

import pytest
from fake_gateway import (
    BINDING_A,
    BINDING_B,
    CREDENTIAL_A,
    CREDENTIAL_B,
    FOUNDATION_CAPABILITIES,
    INSTALLATION_ID,
    ORGANIZATION_ID,
    PROJECT_A,
    PROJECT_B,
)

from pdo.local_runtime.v1 import control_pb2
from pdo_local_runtime.config import BindingConfig, RuntimePaths
from pdo_local_runtime.instance_lock import AlreadyRunningError, ProcessInstanceLock
from pdo_local_runtime.logging_config import configure_safe_logging
from pdo_local_runtime.state import RuntimeState


class _CredentialStore:
    def get(self, binding_public_id: str) -> str | None:
        return CREDENTIAL_A if binding_public_id == BINDING_A else None

    def set(self, binding_public_id: str, _credential: str) -> str:
        return f"binding:{binding_public_id}"

    def delete(self, _binding_public_id: str) -> None:
        return None


class _MutableCredentialStore:
    def __init__(
        self,
        values: dict[str, str],
        *,
        fail_delete: set[str] | None = None,
    ) -> None:
        self.values = dict(values)
        self.fail_delete = set(fail_delete or ())
        self.delete_attempts: list[str] = []

    def get(self, binding_public_id: str) -> str | None:
        return self.values.get(binding_public_id)

    def set(self, binding_public_id: str, credential: str) -> str:
        self.values[binding_public_id] = credential
        return f"binding:{binding_public_id}"

    def delete(self, binding_public_id: str) -> None:
        self.delete_attempts.append(binding_public_id)
        if binding_public_id in self.fail_delete:
            raise RuntimeError("unsafe backend detail must not escape")
        self.values.pop(binding_public_id, None)


class _IdleBindingClient:
    def __init__(self, binding: BindingConfig, timeline: list[str]) -> None:
        self.binding = binding
        self.timeline = timeline
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()
        self.is_running = False
        self.outbox_notifications = 0

    async def run_until_stopped(self) -> None:
        self.is_running = True
        self.timeline.append(f"client-start:{self.binding.binding_public_id}")
        self.started.set()
        await self.stopped.wait()
        self.is_running = False
        self.timeline.append(f"client-closed:{self.binding.binding_public_id}")

    async def stop(self) -> None:
        self.timeline.append(f"final-ack-attempt:{self.binding.binding_public_id}")
        self.stopped.set()

    def notify_outbox(self) -> None:
        self.outbox_notifications += 1
        self.timeline.append(f"outbox-notify:{self.binding.binding_public_id}")


class _ClientFactory:
    def __init__(self, timeline: list[str]) -> None:
        self.timeline = timeline
        self.created: list[_IdleBindingClient] = []
        self.by_binding: dict[str, _IdleBindingClient] = {}
        self._created_events: dict[str, asyncio.Event] = {}

    def created_event(self, binding_public_id: str) -> asyncio.Event:
        return self._created_events.setdefault(binding_public_id, asyncio.Event())

    def __call__(self, *, binding, state, credential_store):
        assert state.get_binding(binding.binding_public_id) == binding
        assert credential_store.get(binding.binding_public_id) is not None
        client = _IdleBindingClient(binding, self.timeline)
        self.created.append(client)
        self.by_binding[binding.binding_public_id] = client
        self.created_event(binding.binding_public_id).set()
        return client


class _RecordingState(RuntimeState):
    def __init__(self, database_path: Path, timeline: list[str]) -> None:
        self.timeline = timeline
        super().__init__(database_path)

    def close(self) -> None:
        self.timeline.append("state-closed")
        super().close()


def _daemon_module():
    return importlib.import_module("pdo_local_runtime.daemon")


def _binding(
    binding_public_id: str = BINDING_A,
    project_public_id: str = PROJECT_A,
) -> BindingConfig:
    return BindingConfig(
        binding_public_id=binding_public_id,
        organization_public_id=ORGANIZATION_ID,
        project_public_id=project_public_id,
        installation_id=INSTALLATION_ID,
        grpc_target="127.0.0.1:7110",
        protocol_version=1,
        allow_insecure_loopback=True,
        credential_account=f"binding:{binding_public_id}",
    )


def _seed(paths: RuntimePaths, *bindings: BindingConfig) -> None:
    state = RuntimeState(paths.database_path)
    for binding in bindings or (_binding(),):
        state.add_binding(binding)
    state.close()


def test_windows_signal_fallback_schedules_shutdown_and_restores_handlers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    daemon_module = _daemon_module()
    scheduled: list[tuple[object, tuple[object, ...]]] = []
    prior_handlers = {
        signal.SIGINT: signal.SIG_DFL,
        signal.SIGTERM: signal.SIG_IGN,
    }
    registered_handlers: dict[signal.Signals, object] = dict(prior_handlers)

    class _UnsupportedSignalLoop:
        @staticmethod
        def add_signal_handler(*_args) -> None:
            raise NotImplementedError

        @staticmethod
        def call_soon_threadsafe(callback, *args) -> None:
            scheduled.append((callback, args))

        @staticmethod
        def remove_signal_handler(_shutdown_signal) -> bool:
            raise AssertionError("standard signal handlers must be restored directly")

    fake_loop = _UnsupportedSignalLoop()

    def register_signal(shutdown_signal, handler):
        previous = registered_handlers[shutdown_signal]
        registered_handlers[shutdown_signal] = handler
        return previous

    monkeypatch.setattr(daemon_module.asyncio, "get_running_loop", lambda: fake_loop)
    monkeypatch.setattr(
        daemon_module.signal,
        "getsignal",
        lambda shutdown_signal: registered_handlers[shutdown_signal],
    )
    monkeypatch.setattr(daemon_module.signal, "signal", register_signal)

    daemon = daemon_module.LocalRuntimeDaemon(
        paths=RuntimePaths(tmp_path / "windows-signals"),
        credential_store=_CredentialStore(),
    )
    daemon._install_signal_handlers()

    for shutdown_signal in (signal.SIGINT, signal.SIGTERM):
        daemon.accepting_work = True
        daemon._stop_event.clear()
        handler = registered_handlers[shutdown_signal]
        assert callable(handler)
        handler(shutdown_signal, None)
        callback, args = scheduled[-1]
        assert callback == daemon.handle_signal
        assert args == (shutdown_signal,)
        callback(*args)
        assert daemon.accepting_work is False
        assert daemon._stop_event.is_set()

    assert len(scheduled) == 2
    daemon._remove_signal_handlers()
    assert registered_handlers == prior_handlers


@pytest.mark.asyncio
@pytest.mark.parametrize("shutdown_signal", [signal.SIGINT, signal.SIGTERM])
async def test_signal_shutdown_is_bounded_closes_state_and_releases_lock(
    tmp_path: Path,
    shutdown_signal: signal.Signals,
) -> None:
    daemon_module = _daemon_module()
    paths = RuntimePaths(tmp_path / shutdown_signal.name.lower())
    _seed(paths)
    timeline: list[str] = []
    factory = _ClientFactory(timeline)
    shutdown_timeouts: list[float] = []

    async def bounded_wait(awaitable, *, timeout: float):
        shutdown_timeouts.append(timeout)
        return await asyncio.wait_for(awaitable, timeout=2.0)

    def state_factory(database_path: Path):
        return _RecordingState(database_path, timeline)

    daemon = daemon_module.LocalRuntimeDaemon(
        paths=paths,
        credential_store=_CredentialStore(),
        client_factory=factory,
        state_factory=state_factory,
        shutdown_wait_for=bounded_wait,
    )
    task = asyncio.create_task(daemon.run())
    await daemon.wait_until_started(timeout=5.0)
    await asyncio.wait_for(factory.created[0].started.wait(), timeout=5.0)

    daemon.handle_signal(shutdown_signal)
    result = await asyncio.wait_for(task, timeout=5.0)

    assert result == 0
    assert daemon.accepting_work is False
    assert shutdown_timeouts == [15.0]
    assert timeline.index(f"final-ack-attempt:{BINDING_A}") < timeline.index(
        f"client-closed:{BINDING_A}"
    )
    assert timeline.index(f"client-closed:{BINDING_A}") < timeline.index("state-closed")
    assert not factory.created[0].is_running
    with ProcessInstanceLock(paths.lock_path):
        assert True


@pytest.mark.asyncio
async def test_second_daemon_instance_exits_without_corrupting_first(tmp_path: Path) -> None:
    daemon_module = _daemon_module()
    paths = RuntimePaths(tmp_path / "single-instance")
    _seed(paths)
    first_timeline: list[str] = []
    second_timeline: list[str] = []
    first_factory = _ClientFactory(first_timeline)
    second_factory = _ClientFactory(second_timeline)
    first = daemon_module.LocalRuntimeDaemon(
        paths=paths,
        credential_store=_CredentialStore(),
        client_factory=first_factory,
    )
    second = daemon_module.LocalRuntimeDaemon(
        paths=paths,
        credential_store=_CredentialStore(),
        client_factory=second_factory,
    )
    first_task = asyncio.create_task(first.run())
    await first.wait_until_started(timeout=5.0)
    await asyncio.wait_for(first_factory.created[0].started.wait(), timeout=5.0)

    with pytest.raises(AlreadyRunningError):
        await second.run()

    assert first_factory.created[0].is_running
    assert second_factory.created == []
    inspection = RuntimeState(paths.database_path)
    assert inspection.get_binding(BINDING_A) == _binding()
    inspection.close()
    await first.stop()
    assert await asyncio.wait_for(first_task, timeout=5.0) == 0


@pytest.mark.asyncio
async def test_safe_binding_id_control_rereads_add_and_stops_remove_locally(
    tmp_path: Path,
) -> None:
    daemon_module = _daemon_module()
    try:
        local_control = importlib.import_module("pdo_local_runtime.local_control")
    except ModuleNotFoundError:
        pytest.fail("daemon-owned local control transport is not implemented")
    paths = RuntimePaths(tmp_path / "live-control")
    binding_a = _binding()
    binding_b = _binding(BINDING_B, PROJECT_B)
    _seed(paths, binding_a)
    credentials = _MutableCredentialStore(
        {BINDING_A: CREDENTIAL_A, BINDING_B: CREDENTIAL_B}
    )
    timeline: list[str] = []
    factory = _ClientFactory(timeline)
    daemon = daemon_module.LocalRuntimeDaemon(
        paths=paths,
        credential_store=credentials,
        client_factory=factory,
    )
    task = asyncio.create_task(daemon.run())
    await daemon.wait_until_started(timeout=5.0)
    await asyncio.wait_for(factory.created_event(BINDING_A).wait(), timeout=5.0)
    operator_state = RuntimeState(paths.database_path)
    operator_state.add_binding(binding_b)
    operator_state.close()

    await local_control.notify_binding_added(paths, BINDING_B)
    try:
        await asyncio.wait_for(factory.created_event(BINDING_B).wait(), timeout=0.75)
        added_from_authoritative_state = True
        removal_ready = await local_control.prepare_binding_removal(paths, BINDING_A)
        await asyncio.wait_for(factory.by_binding[BINDING_A].stopped.wait(), timeout=0.75)
        binding_b_remained_running = (
            removal_ready is True and factory.by_binding[BINDING_B].is_running
        )
    except (TimeoutError, KeyError):
        added_from_authoritative_state = False
        binding_b_remained_running = False
    finally:
        await daemon.stop()
        await asyncio.gather(task, return_exceptions=True)

    assert added_from_authoritative_state
    assert binding_b_remained_running


@pytest.mark.asyncio
async def test_daemon_publishes_capabilities_and_lifecycle_frames_across_restart(
    tmp_path: Path,
) -> None:
    daemon_module = _daemon_module()
    paths = RuntimePaths(tmp_path / "lifecycle")
    _seed(paths)

    async def run_once() -> None:
        daemon = daemon_module.LocalRuntimeDaemon(
            paths=paths,
            credential_store=_CredentialStore(),
            client_factory=_ClientFactory([]),
        )
        task = asyncio.create_task(daemon.run())
        await daemon.wait_until_started(timeout=5.0)
        await daemon.stop()
        assert await asyncio.wait_for(task, timeout=5.0) == 0

    await run_once()
    await run_once()

    state = RuntimeState(paths.database_path)
    rows = state.list_client_outbox(BINDING_A, 0)
    state.close()
    parsed: list[control_pb2.ClientFrame] = []
    for row in rows:
        frame = control_pb2.ClientFrame()
        frame.ParseFromString(row.serialized_frame)
        parsed.append(frame)

    assert [frame.WhichOneof("payload") for frame in parsed] == [
        "capability_snapshot",
        "runtime_event",
        "runtime_event",
        "capability_snapshot",
        "runtime_event",
        "runtime_event",
    ]
    assert tuple(parsed[0].capability_snapshot.capabilities) == FOUNDATION_CAPABILITIES
    assert tuple(parsed[3].capability_snapshot.capabilities) == FOUNDATION_CAPABILITIES
    assert [frame.runtime_event.kind for frame in parsed if frame.HasField("runtime_event")] == [
        control_pb2.RUNTIME_EVENT_KIND_STARTED,
        control_pb2.RUNTIME_EVENT_KIND_STOPPING,
        control_pb2.RUNTIME_EVENT_KIND_STATE_RECOVERED,
        control_pb2.RUNTIME_EVENT_KIND_STOPPING,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_fails", [False, True])
async def test_startup_reconciles_revoked_credentials_without_stopping_other_bindings(
    tmp_path: Path,
    delete_fails: bool,
) -> None:
    daemon_module = _daemon_module()
    paths = RuntimePaths(tmp_path / f"revoke-reconcile-{delete_fails}")
    binding_a = _binding()
    binding_b = _binding(BINDING_B, PROJECT_B)
    _seed(paths, binding_a, binding_b)
    state = RuntimeState(paths.database_path)
    state.mark_revoked(BINDING_A)
    state.close()
    credentials = _MutableCredentialStore(
        {BINDING_A: CREDENTIAL_A, BINDING_B: CREDENTIAL_B},
        fail_delete={BINDING_A} if delete_fails else set(),
    )
    stream = io.StringIO()
    configure_safe_logging(stream=stream)
    factory = _ClientFactory([])
    daemon = daemon_module.LocalRuntimeDaemon(
        paths=paths,
        credential_store=credentials,
        client_factory=factory,
    )
    task = asyncio.create_task(daemon.run())
    await daemon.wait_until_started(timeout=5.0)
    await asyncio.wait_for(factory.created_event(BINDING_B).wait(), timeout=5.0)
    other_binding_running = factory.by_binding[BINDING_B].is_running
    await daemon.stop()
    assert await asyncio.wait_for(task, timeout=5.0) == 0

    assert credentials.delete_attempts == [BINDING_A]
    assert other_binding_running
    if delete_fails:
        assert credentials.get(BINDING_A) == CREDENTIAL_A
        output = stream.getvalue()
        assert BINDING_A in output
        assert "code=credential_delete_failed" in output
        assert "unsafe backend detail" not in output
    else:
        assert credentials.get(BINDING_A) is None


@pytest.mark.asyncio
async def test_revoked_child_credential_failure_is_reported_before_fast_path(
    tmp_path: Path,
) -> None:
    daemon_module = _daemon_module()
    client_module = importlib.import_module("pdo_local_runtime.client")
    paths = RuntimePaths(tmp_path / "revoked-child-error")
    binding_a = _binding()
    binding_b = _binding(BINDING_B, PROJECT_B)
    _seed(paths, binding_a, binding_b)
    credentials = _MutableCredentialStore(
        {BINDING_A: CREDENTIAL_A, BINDING_B: CREDENTIAL_B}
    )
    stream = io.StringIO()
    configure_safe_logging(stream=stream)
    revoked_finished = asyncio.Event()
    idle_b = _IdleBindingClient(binding_b, [])

    class _RevokedFailureClient:
        terminal_error = client_module.ClientError(
            "credential_delete_failed",
            "revoked binding credential could not be removed",
        )
        is_running = False

        async def run_until_stopped(self) -> None:
            self.is_running = True
            state = RuntimeState(paths.database_path)
            state.mark_revoked(BINDING_A)
            state.close()
            self.is_running = False
            revoked_finished.set()

        async def stop(self) -> None:
            return None

    def client_factory(*, binding, state, credential_store):
        assert state.get_binding(binding.binding_public_id) == binding
        assert credential_store.get(binding.binding_public_id) is not None
        return _RevokedFailureClient() if binding.binding_public_id == BINDING_A else idle_b

    daemon = daemon_module.LocalRuntimeDaemon(
        paths=paths,
        credential_store=credentials,
        client_factory=client_factory,
    )
    task = asyncio.create_task(daemon.run())
    await daemon.wait_until_started(timeout=5.0)
    await asyncio.wait_for(revoked_finished.wait(), timeout=5.0)
    await asyncio.wait_for(idle_b.started.wait(), timeout=5.0)
    await asyncio.sleep(0)
    other_binding_running = idle_b.is_running
    await daemon.stop()
    assert await asyncio.wait_for(task, timeout=5.0) == 0

    output = stream.getvalue()
    assert other_binding_running
    assert f"binding_public_id={BINDING_A}" in output
    assert "code=credential_delete_failed" in output


@pytest.mark.asyncio
async def test_daemon_logs_safe_structured_binding_transition_codes(tmp_path: Path) -> None:
    daemon_module = _daemon_module()
    paths = RuntimePaths(tmp_path / "safe-transition-logs")
    _seed(paths)
    stream = io.StringIO()
    configure_safe_logging(stream=stream)
    daemon = daemon_module.LocalRuntimeDaemon(
        paths=paths,
        credential_store=_CredentialStore(),
        client_factory=_ClientFactory([]),
    )
    task = asyncio.create_task(daemon.run())
    await daemon.wait_until_started(timeout=5.0)
    await daemon.stop()
    assert await asyncio.wait_for(task, timeout=5.0) == 0

    output = stream.getvalue()
    assert f"binding_public_id={BINDING_A}" in output
    assert "code=binding_started" in output
    assert "code=binding_stopped" in output
    assert CREDENTIAL_A not in output
    assert str(paths.home) not in output


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_location", ["stop", "task"])
async def test_shutdown_child_failures_become_nonzero_safe_completion(
    tmp_path: Path,
    failure_location: str,
) -> None:
    daemon_module = _daemon_module()
    paths = RuntimePaths(tmp_path / f"shutdown-{failure_location}")
    _seed(paths)

    class _FailingShutdownClient(_IdleBindingClient):
        async def run_until_stopped(self) -> None:
            self.is_running = True
            self.started.set()
            await self.stopped.wait()
            self.is_running = False
            if failure_location == "task":
                raise RuntimeError("unsafe child task detail")

        async def stop(self) -> None:
            self.stopped.set()
            if failure_location == "stop":
                raise RuntimeError("unsafe child stop detail")

    class _FailingFactory:
        def __init__(self) -> None:
            self.client: _FailingShutdownClient | None = None

        def __call__(self, *, binding, state, credential_store):
            assert state.get_binding(binding.binding_public_id) == binding
            assert credential_store.get(binding.binding_public_id) is not None
            self.client = _FailingShutdownClient(binding, [])
            return self.client

    factory = _FailingFactory()
    daemon = daemon_module.LocalRuntimeDaemon(
        paths=paths,
        credential_store=_CredentialStore(),
        client_factory=factory,
    )
    task = asyncio.create_task(daemon.run())
    await daemon.wait_until_started(timeout=5.0)
    assert factory.client is not None
    await asyncio.wait_for(factory.client.started.wait(), timeout=5.0)
    await daemon.stop()
    try:
        result = await asyncio.wait_for(task, timeout=5.0)
    except RuntimeError:
        result = "child exception escaped"

    assert result == 1
