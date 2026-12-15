from __future__ import annotations

import asyncio
import select
import socket
import threading
import uuid
from concurrent.futures import Future
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.local_runtime_bindings import (
    FOUNDATION_CAPABILITIES,
    AuthenticatedBinding,
    LocalRuntimeBindingService,
    ServerOutboxFrame,
)
from app.local_runtime_gateway.postgres_events import (
    FRAME_READY_CHANNEL,
    REVOCATION_CHANNEL,
    PostgresGatewayEventListener,
)
from app.local_runtime_gateway.registry import GatewaySessionRegistry
from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.local_runtime_bindings_db import SqlAlchemyLocalRuntimeBindingStore
from pdo.local_runtime.v1 import control_pb2


BINDING_ID = "lrb_event_test"
ORGANIZATION_ID = "33333333-3333-4333-8333-333333333333"
PROJECT_ID = "44444444-4444-4444-8444-444444444444"
OTHER_ORGANIZATION_ID = "77777777-7777-4777-8777-777777777777"
OTHER_PROJECT_ID = "88888888-8888-4888-8888-888888888888"


class _DispatchService:
    def __init__(self) -> None:
        self.status = "active"
        self.lookups: list[tuple[str, str, str]] = []

    def get_binding(
        self,
        *,
        organization_id: str,
        project_id: str,
        binding_public_id: str,
    ):
        self.lookups.append((organization_id, project_id, binding_public_id))
        if (
            organization_id != ORGANIZATION_ID
            or project_id != PROJECT_ID
            or binding_public_id != BINDING_ID
        ):
            return None
        return SimpleNamespace(status=self.status)


class _DispatchRegistry:
    def __init__(self) -> None:
        self.revocations: list[tuple[str, str]] = []
        self.frame_reads: list[str] = []
        self.scopes = {BINDING_ID: (ORGANIZATION_ID, PROJECT_ID)}

    async def binding_scope(self, binding_public_id: str):
        return self.scopes.get(binding_public_id)

    async def revoke(self, binding_public_id: str, reason: str) -> bool:
        self.revocations.append((binding_public_id, reason))
        return True

    async def deliver_pending(self, binding_public_id: str) -> int:
        self.frame_reads.append(binding_public_id)
        return 1


@pytest.mark.asyncio
async def test_notifications_reread_committed_state_and_forged_payloads_change_nothing() -> None:
    service = _DispatchService()
    registry = _DispatchRegistry()
    listener = PostgresGatewayEventListener(
        "postgresql://test.invalid/pdo",
        service,
        registry,
    )

    await listener._dispatch(REVOCATION_CHANNEL, BINDING_ID)
    await listener._dispatch(REVOCATION_CHANNEL, "forged")
    await listener._dispatch(FRAME_READY_CHANNEL, "lrb_missing")
    registry.scopes["lrb_cross_scope"] = (
        OTHER_ORGANIZATION_ID,
        OTHER_PROJECT_ID,
    )
    await listener._dispatch(FRAME_READY_CHANNEL, "lrb_cross_scope")
    await listener._dispatch(FRAME_READY_CHANNEL, BINDING_ID)
    assert service.lookups == [
        (ORGANIZATION_ID, PROJECT_ID, BINDING_ID),
        (OTHER_ORGANIZATION_ID, OTHER_PROJECT_ID, "lrb_cross_scope"),
        (ORGANIZATION_ID, PROJECT_ID, BINDING_ID),
    ]
    assert registry.revocations == []
    assert registry.frame_reads == [BINDING_ID]

    service.status = "revoked"
    await listener._dispatch(REVOCATION_CHANNEL, BINDING_ID)
    assert registry.revocations == [(BINDING_ID, "binding revoked")]
    assert registry.frame_reads == [BINDING_ID]


class _RegistryService:
    def __init__(self) -> None:
        payload = control_pb2.ServerFrame(
            diagnostic_request=control_pb2.DiagnosticRequest(
                request_id="11111111-1111-4111-8111-111111111111",
                echo_payload=b"bounded",
            )
        ).SerializeToString()
        self.row = ServerOutboxFrame(
            binding_public_id=BINDING_ID,
            message_id="22222222-2222-4222-8222-222222222222",
            sequence=1,
            frame_kind="diagnostic_request",
            serialized_frame=payload,
            created_at=datetime(2026, 8, 24, 20, 0, tzinfo=UTC),
        )
        self.reads: list[int] = []
        self.enqueued: list[dict[str, object]] = []

    def list_unacknowledged_server_frames(self, **kwargs):
        self.reads.append(kwargs["after_sequence"])
        return (self.row,) if kwargs["after_sequence"] < 1 else ()

    def enqueue_server_frame(self, **kwargs):
        self.enqueued.append(kwargs)
        return self.row


def _binding() -> AuthenticatedBinding:
    return AuthenticatedBinding(
        binding_public_id=BINDING_ID,
        organization_id="33333333-3333-4333-8333-333333333333",
        project_id="44444444-4444-4444-8444-444444444444",
        organization_public_id="org_event_test",
        project_public_id="project_event_test",
        created_by_user_id="55555555-5555-4555-8555-555555555555",
        installation_id="66666666-6666-4666-8666-666666666666",
        machine_label="Event test",
        runtime_platform="windows",
        runtime_version="0.1.0",
        protocol_version=1,
        capabilities=("runtime.diagnostics.echo",),
        last_accepted_client_sequence=0,
        last_acknowledged_server_sequence=0,
        next_server_sequence=1,
    )


@pytest.mark.asyncio
async def test_duplicate_frame_notifications_coalesce_through_committed_cursor_reads() -> None:
    service = _RegistryService()
    registry = GatewaySessionRegistry(service)
    session = await registry.register(_binding())

    first = await registry.deliver_pending(BINDING_ID)
    second = await registry.deliver_pending(BINDING_ID)

    assert first == 1
    assert second == 0
    assert service.reads == [0, 1]
    assert session.outbound.qsize() == 1
    delivered = await session.outbound.get()
    assert delivered.metadata.sequence == 1
    assert session.outstanding_diagnostics == {
        "11111111-1111-4111-8111-111111111111": b"bounded"
    }


@pytest.mark.asyncio
async def test_diagnostic_request_persists_and_waits_for_postgres_notification() -> None:
    service = _RegistryService()
    registry = GatewaySessionRegistry(service)
    await registry.register(_binding())
    request_id = str(uuid.uuid4())

    await registry.request_diagnostic(BINDING_ID, request_id, b"echo")

    assert len(service.enqueued) == 1
    stored = service.enqueued[0]
    assert stored["binding_public_id"] == BINDING_ID
    assert stored["frame_kind"] == "diagnostic_request"
    frame = control_pb2.ServerFrame.FromString(stored["serialized_frame"])
    assert frame.diagnostic_request.request_id == request_id
    assert frame.diagnostic_request.echo_payload == b"echo"


class _Cursor:
    def __init__(self, statements: list[str]) -> None:
        self.statements = statements

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement: str) -> None:
        self.statements.append(statement)


class _Connection:
    def __init__(self) -> None:
        self.closed = False
        self.notifies = []
        self.statements: list[str] = []
        self.autocommit = False

    def set_session(self, *, autocommit: bool) -> None:
        self.autocommit = autocommit

    def cursor(self):
        return _Cursor(self.statements)

    def poll(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _ImmediateLoop:
    def call_soon_threadsafe(self, callback, *args) -> None:
        callback(*args)


def test_failed_dispatch_future_marks_listener_unhealthy_and_invokes_callback(
    monkeypatch,
) -> None:
    connection = _Connection()
    connection.notifies.append(
        SimpleNamespace(channel=FRAME_READY_CHANNEL, payload=BINDING_ID)
    )
    callback_calls: list[str] = []
    listener = PostgresGatewayEventListener(
        "postgresql://test.invalid/pdo",
        _DispatchService(),
        _DispatchRegistry(),
        failure_callback=lambda: callback_calls.append("failed"),
    )
    listener._loop = _ImmediateLoop()
    listener._started.set()
    failed_dispatch: Future[None] = Future()
    failed_dispatch.set_exception(RuntimeError("dispatch failed"))

    def failed_run_coroutine_threadsafe(coroutine, _loop):
        coroutine.close()
        connection.closed = True
        return failed_dispatch

    monkeypatch.setattr(
        "app.local_runtime_gateway.postgres_events.select.select",
        lambda *_args: ([connection], [], []),
    )
    monkeypatch.setattr(
        "app.local_runtime_gateway.postgres_events.asyncio.run_coroutine_threadsafe",
        failed_run_coroutine_threadsafe,
    )

    with socket.socket() as stop_reader:
        listener._run(connection, stop_reader)

    assert listener.healthy is False
    assert isinstance(listener._failure, RuntimeError)
    assert callback_calls == ["failed"]
    failed_dispatch.exception()


def test_listener_uses_one_dedicated_listen_connection_without_scan_loop(monkeypatch) -> None:
    connection = _Connection()
    waiting = threading.Event()
    real_select = select.select
    db_reader, db_peer = socket.socketpair()

    def blocking_select(readable, _writable, _exceptional):
        # The kernel can retain an idle descriptor even after another thread closes it.
        assert connection in readable
        descriptors = [db_reader if item is connection else item for item in readable]
        waiting.set()
        return real_select(descriptors, [], [])

    monkeypatch.setattr(
        "app.local_runtime_gateway.postgres_events.select.select",
        blocking_select,
    )
    monkeypatch.setattr("app.local_runtime_gateway.postgres_events.GRACEFUL_SHUTDOWN_SECONDS", 1)
    listener = PostgresGatewayEventListener(
        "postgresql://test.invalid/pdo",
        _DispatchService(),
        _DispatchRegistry(),
        connection_factory=lambda _url: connection,
    )
    loop = asyncio.new_event_loop()
    with db_reader, db_peer:
        try:
            listener.start(loop)
            assert waiting.wait(2)
            assert listener.healthy
            assert connection.autocommit is True
            assert connection.statements == [
                f"LISTEN {REVOCATION_CHANNEL}",
                f"LISTEN {FRAME_READY_CHANNEL}",
            ]
            listener.stop()
            assert connection.closed
            assert not listener.healthy
        finally:
            # Let an incorrect implementation unwind after its shutdown assertion fails.
            db_peer.send(b"x")
            listener.stop()
            loop.close()


@pytest.mark.asyncio
async def test_real_postgres_notifications_deliver_committed_frame_and_revocation(
    postgres_db,
) -> None:
    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(
        email=f"gateway-listener-{uuid.uuid4().hex}@example.test",
        display_name="Gateway Listener Owner",
    )
    organization = identity.create_organization(
        name=f"Gateway Listener {uuid.uuid4().hex[:8]}",
        created_by_user_id=user["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=user["id"],
        role="owner",
    )
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        name="Gateway listener integration",
    )
    service = LocalRuntimeBindingService(
        SqlAlchemyLocalRuntimeBindingStore(postgres_db)
    )
    enrollment = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    redeemed = service.redeem_enrollment(
        enrollment_secret=enrollment.enrollment_secret,
        installation_id=str(uuid.uuid4()),
        machine_label="PostgreSQL listener test",
        runtime_platform="windows",
        runtime_version="0.1.0",
        protocol_version=1,
        capabilities=tuple(sorted(FOUNDATION_CAPABILITIES)),
    )
    binding = service.authenticate_binding(
        credential=redeemed.binding_credential,
    )
    registry = GatewaySessionRegistry(service)
    session = await registry.register(binding)
    listener = PostgresGatewayEventListener(
        postgres_db.url.render_as_string(hide_password=False),
        service,
        registry,
    )
    request_id = str(uuid.uuid4())
    echo_payload = b"committed-before-notify"
    serialized = control_pb2.ServerFrame(
        diagnostic_request=control_pb2.DiagnosticRequest(
            request_id=request_id,
            echo_payload=echo_payload,
        )
    ).SerializeToString()

    listener.start(asyncio.get_running_loop())
    try:
        persisted = service.enqueue_server_frame(
            binding_public_id=binding.binding_public_id,
            message_id=str(uuid.uuid4()),
            frame_kind="diagnostic_request",
            serialized_frame=serialized,
        )
        delivered = await asyncio.wait_for(session.outbound.get(), timeout=10)
        assert delivered.metadata.sequence == persisted.sequence == 1
        assert delivered.diagnostic_request.request_id == request_id
        assert delivered.diagnostic_request.echo_payload == echo_payload

        service.revoke_binding(
            organization_id=organization["id"],
            project_id=project["id"],
            binding_public_id=binding.binding_public_id,
            actor_user_id=user["id"],
            reason="owner_revoked",
        )
        notice = await asyncio.wait_for(session.outbound.get(), timeout=10)
        closed = await asyncio.wait_for(session.outbound.get(), timeout=10)
        assert notice.WhichOneof("payload") == "revoke_notice"
        assert notice.revoke_notice.safe_reason == "binding revoked"
        assert closed is None
    finally:
        await asyncio.to_thread(listener.stop)
