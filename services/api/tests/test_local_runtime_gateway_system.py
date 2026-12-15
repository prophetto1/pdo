from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import sys
import types
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import grpc
import pytest
from grpc_health.v1 import health_pb2, health_pb2_grpc
from sqlalchemy import text

from app.local_runtime_bindings import (
    LocalRuntimeBindingService,
    RevokedBindingError,
)
from app.local_runtime_config import LocalRuntimeSettings
from app.local_runtime_gateway.frames import utc_timestamp
from app.local_runtime_gateway.observability import LocalRuntimeGatewayMetrics
from app.local_runtime_gateway.postgres_events import PostgresGatewayEventListener
from app.local_runtime_gateway.registry import GatewaySessionRegistry
from app.local_runtime_gateway.server import GatewayServerLifecycle
from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.local_runtime_bindings_db import SqlAlchemyLocalRuntimeBindingStore
from pdo.local_runtime.v1 import (
    common_pb2,
    control_pb2,
    control_pb2_grpc,
    enrollment_pb2,
    enrollment_pb2_grpc,
)


CAPABILITIES = (
    common_pb2.CAPABILITY_RUNTIME_HEALTH_READ,
    common_pb2.CAPABILITY_RUNTIME_CAPABILITIES_READ,
    common_pb2.CAPABILITY_RUNTIME_DIAGNOSTICS_ECHO,
    common_pb2.CAPABILITY_RUNTIME_EVENTS_WRITE,
)
AUTHORIZATION = "authorization"


@contextmanager
def _production_local_runtime_modules():
    source_root = (
        Path(__file__).resolve().parents[2] / "local-runtime" / "src"
    ).resolve(strict=True)
    preserved = {
        name: module
        for name, module in tuple(sys.modules.items())
        if name == "pdo_local_runtime" or name.startswith("pdo_local_runtime.")
    }
    for name in preserved:
        sys.modules.pop(name, None)
    platformdirs_stubbed = importlib.util.find_spec("platformdirs") is None
    if platformdirs_stubbed:
        platformdirs = types.ModuleType("platformdirs")

        def _unexpected_default_home(*_args, **_kwargs):
            raise AssertionError("the production replay proof must use an explicit state path")

        platformdirs.user_data_path = _unexpected_default_home
        sys.modules["platformdirs"] = platformdirs
    sys.path.insert(0, str(source_root))
    try:
        import pdo_local_runtime.config as runtime_config
        import pdo_local_runtime.frames as runtime_frames
        import pdo_local_runtime.state as runtime_state

        for module in (runtime_config, runtime_frames, runtime_state):
            origin = Path(module.__file__).resolve(strict=True)
            assert source_root in origin.parents
        yield runtime_config, runtime_frames, runtime_state
    finally:
        for name in tuple(sys.modules):
            if name == "pdo_local_runtime" or name.startswith("pdo_local_runtime."):
                sys.modules.pop(name, None)
        sys.modules.update(preserved)
        if platformdirs_stubbed:
            sys.modules.pop("platformdirs", None)
        assert sys.path[0] == str(source_root)
        sys.path.pop(0)


class _RecordingInstrument:
    def __init__(self, name: str, records: list[tuple[str, int, dict[str, object]]]) -> None:
        self._name = name
        self._records = records

    def add(self, delta: int, attributes: dict[str, object] | None = None) -> None:
        self._records.append((self._name, delta, dict(attributes or {})))

    def record(self, _value: float, _attributes: dict[str, object] | None = None) -> None:
        return None


class _RecordingGatewayMetrics:
    def __init__(self) -> None:
        self.records: list[tuple[str, int, dict[str, object]]] = []
        self.connection_attempts = _RecordingInstrument("connection_attempts", self.records)
        self.connection_active = _RecordingInstrument("connection_active", self.records)
        self.enrollment_outcomes = _RecordingInstrument("enrollment_outcomes", self.records)
        self.frames_accepted = _RecordingInstrument("frames_accepted", self.records)
        self.frames_replayed = _RecordingInstrument("frames_replayed", self.records)
        self.frames_rejected = _RecordingInstrument("frames_rejected", self.records)
        self.revocations = _RecordingInstrument("revocations", self.records)
        self.heartbeat_age_seconds = _RecordingInstrument(
            "heartbeat_age_seconds", self.records
        )

    @staticmethod
    def attributes(**values: object) -> dict[str, object]:
        return LocalRuntimeGatewayMetrics.attributes(**values)

    def accepted_count(self, binding_id: str, frame_kind: str) -> int:
        return sum(
            delta
            for name, delta, attributes in self.records
            if name == "frames_accepted"
            and attributes.get("binding.public_id") == binding_id
            and attributes.get("frame.kind") == frame_kind
        )


def test_recording_metrics_delegate_to_production_attribute_allow_list() -> None:
    metrics = _RecordingGatewayMetrics()

    assert metrics.attributes(
        **{"binding.public_id": "lrb_safe", "frame.kind": "heartbeat"}
    ) == {"binding.public_id": "lrb_safe", "frame.kind": "heartbeat"}
    with pytest.raises(ValueError, match="outside the allow-list"):
        metrics.attributes(binding_credential="must-not-be-recorded")


def test_production_runtime_duplicate_diagnostic_is_applied_once(
    tmp_path: Path,
) -> None:
    binding_id = "lrb_production_replay"
    request_id = str(uuid.uuid4())
    payload = b"production-runtime-replay"
    frame = control_pb2.ServerFrame(
        metadata=_metadata(binding_id, 1),
        diagnostic_request=control_pb2.DiagnosticRequest(
            request_id=request_id,
            echo_payload=payload,
        ),
    )
    wire_delivery_count = 0

    with _production_local_runtime_modules() as (
        runtime_config,
        runtime_frames,
        runtime_state,
    ):
        state = runtime_state.RuntimeState(tmp_path / "state.sqlite3")
        binding = runtime_config.BindingConfig(
            binding_public_id=binding_id,
            organization_public_id="org_production_replay",
            project_public_id="prj_production_replay",
            installation_id=uuid.uuid4(),
            grpc_target="127.0.0.1:7110",
            protocol_version=1,
            allow_insecure_loopback=True,
            credential_account=f"binding:{binding_id}",
        )
        state.add_binding(binding)
        try:
            wire_delivery_count += 1
            first_application = runtime_frames.process_server_frame(
                state=state,
                binding=binding,
                frame=frame,
                runtime_version="0.1.0",
            )
            wire_delivery_count += 1
            replay_application = runtime_frames.process_server_frame(
                state=state,
                binding=binding,
                frame=frame,
                runtime_version="0.1.0",
            )

            outbox = state.list_client_outbox(binding_id, 0)
            parsed_outbox = [
                control_pb2.ClientFrame.FromString(row.serialized_frame)
                for row in outbox
            ]
            diagnostic_results = [
                (row, parsed)
                for row, parsed in zip(outbox, parsed_outbox, strict=True)
                if parsed.HasField("diagnostic_result")
            ]
            with sqlite3.connect(state.database_path) as connection:
                application_effect_count = connection.execute(
                    "SELECT count(*) FROM processed_server_frames "
                    "WHERE binding_public_id = ?",
                    (binding_id,),
                ).fetchone()[0]

            assert wire_delivery_count == 2
            assert application_effect_count == 1
            assert len(first_application) == 2
            assert replay_application == (first_application[0],)
            assert len(diagnostic_results) == 1
            result_row, result_frame = diagnostic_results[0]
            assert (result_row.sequence, result_row.message_id) == (
                first_application[1].sequence,
                first_application[1].message_id,
            )
            assert result_frame.diagnostic_result.request_id == request_id
            assert result_frame.diagnostic_result.echo_payload == payload
        finally:
            state.close()


def _seed_scope(postgres_db, label: str):
    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(
        email=f"local-runtime-system-{label}-{uuid.uuid4().hex}@example.test",
        display_name=f"System {label}",
    )
    organization = identity.create_organization(
        name=f"System {label} {uuid.uuid4().hex[:8]}",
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
        name=f"System project {label}",
    )
    return user, organization, project


def _runtime(installation_id: str, label: str) -> common_pb2.RuntimeDescriptor:
    return common_pb2.RuntimeDescriptor(
        installation_id=installation_id,
        machine_label=f"System workstation {label}",
        platform=common_pb2.RUNTIME_PLATFORM_WINDOWS,
        runtime_version="0.1.0",
        capabilities=CAPABILITIES,
    )


async def _enroll(stub, service, scope, label: str):
    user, organization, project = scope
    grant = service.create_enrollment(
        organization_id=organization["id"],
        project_id=project["id"],
        actor_user_id=user["id"],
    )
    installation_id = str(uuid.uuid4())
    request = enrollment_pb2.EnrollRequest(
        enrollment_secret=grant.enrollment_secret,
        runtime=_runtime(installation_id, label),
        protocol_version=1,
    )
    response = await stub.Enroll(request)
    return grant, request, response, installation_id


def _hello(
    response,
    installation_id: str,
    *,
    binding_id: str | None = None,
    last_acked_server_sequence: int = 0,
    next_client_sequence: int = 1,
) -> control_pb2.ClientFrame:
    return control_pb2.ClientFrame(
        hello=control_pb2.ClientHello(
            protocol_version=1,
            binding_id=binding_id or response.binding_id,
            installation_id=installation_id,
            last_acked_server_sequence=last_acked_server_sequence,
            next_client_sequence=next_client_sequence,
            capabilities=CAPABILITIES,
        )
    )


def _metadata(binding_id: str, sequence: int, message_id: str | None = None):
    return common_pb2.FrameMetadata(
        binding_id=binding_id,
        message_id=message_id or str(uuid.uuid4()),
        sequence=sequence,
        sent_at=utc_timestamp(),
    )


def _heartbeat(binding_id: str, sequence: int, message_id: str):
    return control_pb2.ClientFrame(
        metadata=_metadata(binding_id, sequence, message_id),
        heartbeat=control_pb2.Heartbeat(observed_at=utc_timestamp()),
    )


def _server_ack(binding_id: str, sequence: int, frame: control_pb2.ServerFrame):
    return control_pb2.ClientFrame(
        metadata=_metadata(binding_id, sequence),
        acknowledgement=common_pb2.Acknowledgement(
            acknowledged_message_id=frame.metadata.message_id,
            acknowledged_sequence=frame.metadata.sequence,
            accepted_at=utc_timestamp(),
        ),
    )


def _connect(stub, credential: str):
    return stub.Connect(metadata=((AUTHORIZATION, f"Bearer {credential}"),))


async def _read(call, timeout: float = 10.0):
    return await asyncio.wait_for(call.read(), timeout=timeout)


async def _wait_until(predicate, timeout: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("bounded system condition was not reached")
        await asyncio.sleep(0.05)


@asynccontextmanager
async def _gateway(postgres_db, *, metrics=None):
    service = LocalRuntimeBindingService(SqlAlchemyLocalRuntimeBindingStore(postgres_db))
    registry = GatewaySessionRegistry(service, metrics=metrics)
    listener = PostgresGatewayEventListener(
        postgres_db.url.render_as_string(hide_password=False),
        service,
        registry,
    )
    lifecycle = GatewayServerLifecycle(
        LocalRuntimeSettings(gateway_host="127.0.0.1", gateway_port=7110),
        service,
        listener,
        host="127.0.0.1",
        port=0,
        registry=registry,
        metrics=metrics,
    )
    await lifecycle.start()
    channel = grpc.aio.insecure_channel(
        f"127.0.0.1:{lifecycle.bound_port}",
        options=(("grpc.enable_http_proxy", 0),),
    )
    try:
        yield (
            lifecycle,
            service,
            registry,
            enrollment_pb2_grpc.LocalRuntimeEnrollmentServiceStub(channel),
            control_pb2_grpc.LocalRuntimeControlServiceStub(channel),
            health_pb2_grpc.HealthStub(channel),
        )
    finally:
        await channel.close()
        await lifecycle.stop()


@pytest.mark.asyncio
async def test_two_scopes_replay_denial_and_secret_safe_projection(postgres_db, caplog) -> None:
    scope_a = _seed_scope(postgres_db, "a")
    scope_b = _seed_scope(postgres_db, "b")
    async with _gateway(postgres_db) as (
        _lifecycle,
        service,
        _registry,
        enrollment_stub,
        control_stub,
        _health_stub,
    ):
        grant_a, request_a, binding_a, installation_a = await _enroll(
            enrollment_stub, service, scope_a, "a"
        )
        grant_b, _request_b, binding_b, installation_b = await _enroll(
            enrollment_stub, service, scope_b, "b"
        )

        with pytest.raises(grpc.aio.AioRpcError) as replay_error:
            await enrollment_stub.Enroll(request_a)
        assert replay_error.value.code() is grpc.StatusCode.PERMISSION_DENIED

        crossed = _connect(control_stub, binding_a.binding_credential)
        await crossed.write(
            _hello(binding_b, installation_b, binding_id=binding_b.binding_id)
        )
        with pytest.raises(grpc.aio.AioRpcError) as scope_error:
            await _read(crossed)
        assert scope_error.value.code() is grpc.StatusCode.PERMISSION_DENIED

        authenticated_a = service.authenticate_binding(
            credential=binding_a.binding_credential
        )
        authenticated_b = service.authenticate_binding(
            credential=binding_b.binding_credential
        )
        assert authenticated_a.organization_id != authenticated_b.organization_id
        assert authenticated_a.project_id != authenticated_b.project_id
        assert authenticated_a.binding_public_id == binding_a.binding_id
        assert authenticated_b.binding_public_id == binding_b.binding_id

        with postgres_db.connect() as connection:
            enrollment_hashes = connection.execute(
                text("SELECT secret_hash FROM local_runtime_enrollments")
            ).scalars().all()
            credential_hashes = connection.execute(
                text("SELECT credential_hash FROM local_runtime_bindings")
            ).scalars().all()
        safe_projection = json.dumps(
            {
                "bindings": [
                    authenticated_a.binding_public_id,
                    authenticated_b.binding_public_id,
                ],
                "organizations": [
                    authenticated_a.organization_public_id,
                    authenticated_b.organization_public_id,
                ],
                "projects": [
                    authenticated_a.project_public_id,
                    authenticated_b.project_public_id,
                ],
            },
            sort_keys=True,
        )
        forbidden = {
            grant_a.enrollment_secret,
            grant_b.enrollment_secret,
            binding_a.binding_credential,
            binding_b.binding_credential,
            *enrollment_hashes,
            *credential_hashes,
        }
        assert all(value not in caplog.text for value in forbidden)
        assert all(value not in safe_projection for value in forbidden)
        assert installation_a != installation_b


@pytest.mark.asyncio
async def test_both_direction_disconnect_replay_and_duplicate_notification_apply_once(
    postgres_db,
    tmp_path: Path,
) -> None:
    scope = _seed_scope(postgres_db, "replay")
    async with _gateway(postgres_db) as (
        _lifecycle,
        service,
        registry,
        enrollment_stub,
        control_stub,
        _health_stub,
    ):
        _grant, _request, binding, installation_id = await _enroll(
            enrollment_stub, service, scope, "replay"
        )
        user, organization, project = scope
        heartbeat_id = str(uuid.uuid4())

        first = _connect(control_stub, binding.binding_credential)
        await first.write(_hello(binding, installation_id))
        assert (await _read(first)).WhichOneof("payload") == "hello"
        await first.write(_heartbeat(binding.binding_id, 1, heartbeat_id))
        await _wait_until(
            lambda: service.get_binding(
                organization_id=organization["id"],
                project_id=project["id"],
                binding_public_id=binding.binding_id,
            ).last_accepted_client_sequence
            == 1
        )
        first.cancel()
        await _wait_until(lambda: binding.binding_id not in registry._sessions)

        second = _connect(control_stub, binding.binding_credential)
        await second.write(_hello(binding, installation_id, next_client_sequence=2))
        hello = await _read(second)
        assert hello.hello.last_accepted_client_sequence == 1
        await second.write(_heartbeat(binding.binding_id, 1, heartbeat_id))
        replay_ack = await _read(second)
        assert replay_ack.acknowledgement.acknowledged_message_id == heartbeat_id
        assert replay_ack.acknowledgement.acknowledged_sequence == 1

        with postgres_db.connect() as connection:
            receipt_count = connection.execute(
                text(
                    "SELECT count(*) FROM local_runtime_client_receipts r "
                    "JOIN local_runtime_bindings b ON b.id = r.binding_id "
                    "WHERE b.public_id = :binding_id"
                ),
                {"binding_id": binding.binding_id},
            ).scalar_one()
        assert receipt_count == 1

        request_id = str(uuid.uuid4())
        payload = b"system-diagnostic-echo"
        with _production_local_runtime_modules() as (
            runtime_config,
            runtime_frames,
            runtime_state,
        ):
            local_state = runtime_state.RuntimeState(tmp_path / "state.sqlite3")
            local_binding = runtime_config.BindingConfig(
                binding_public_id=binding.binding_id,
                organization_public_id=binding.organization_public_id,
                project_public_id=binding.project_public_id,
                installation_id=uuid.UUID(installation_id),
                grpc_target="127.0.0.1:7110",
                protocol_version=1,
                allow_insecure_loopback=True,
                credential_account=f"binding:{binding.binding_id}",
            )
            local_state.add_binding(local_binding)
            wire_delivery_count = 0

            await registry.request_diagnostic(binding.binding_id, request_id, payload)
            diagnostic = await _read(second)
            wire_delivery_count += 1
            first_application = runtime_frames.process_server_frame(
                state=local_state,
                binding=local_binding,
                frame=diagnostic,
                runtime_version="0.1.0",
            )
            second.cancel()
            await _wait_until(lambda: binding.binding_id not in registry._sessions)

            third = _connect(control_stub, binding.binding_credential)
            await third.write(_hello(binding, installation_id, next_client_sequence=2))
            assert (await _read(third)).WhichOneof("payload") == "hello"
            replayed = await _read(third)
            wire_delivery_count += 1
            assert replayed.metadata.sequence == diagnostic.metadata.sequence
            assert replayed.metadata.message_id == diagnostic.metadata.message_id
            replay_application = runtime_frames.process_server_frame(
                state=local_state,
                binding=local_binding,
                frame=replayed,
                runtime_version="0.1.0",
            )

            outbox = local_state.list_client_outbox(binding.binding_id, 0)
            parsed_outbox = [
                control_pb2.ClientFrame.FromString(row.serialized_frame) for row in outbox
            ]
            diagnostic_results = [
                frame for frame in parsed_outbox if frame.HasField("diagnostic_result")
            ]
            diagnostic_result_identities = {
                (row.sequence, row.message_id)
                for row, frame in zip(outbox, parsed_outbox, strict=True)
                if frame.HasField("diagnostic_result")
            }
            with sqlite3.connect(local_state.database_path) as local_connection:
                application_effect_count = local_connection.execute(
                    "SELECT count(*) FROM processed_server_frames "
                    "WHERE binding_public_id = ?",
                    (binding.binding_id,),
                ).fetchone()[0]
            assert wire_delivery_count == 2
            assert application_effect_count == 1
            assert len(first_application) == 2
            assert replay_application == (first_application[0],)
            assert len(diagnostic_results) == 1
            assert len(diagnostic_result_identities) == 1
            assert diagnostic_results[0].diagnostic_result.request_id == request_id
            assert diagnostic_results[0].diagnostic_result.echo_payload == payload
            local_state.close()

        await lifecycle_dispatch_twice(
            registry,
            binding.binding_id,
        )
        session = await registry.get(binding.binding_id)
        assert session is not None
        assert session.outbound.empty()

        await third.write(_server_ack(binding.binding_id, 2, replayed))
        client_ack = await _read(third)
        assert client_ack.acknowledgement.acknowledged_sequence == 2
        await _wait_until(
            lambda: service.get_binding(
                organization_id=organization["id"],
                project_id=project["id"],
                binding_public_id=binding.binding_id,
            ).last_acknowledged_server_sequence
            == 1
        )
        with postgres_db.connect() as connection:
            state = connection.execute(
                text(
                    "SELECT "
                    "(SELECT count(*) FROM local_runtime_client_receipts r "
                    " JOIN local_runtime_bindings b ON b.id = r.binding_id "
                    " WHERE b.public_id = :binding_id), "
                    "(SELECT count(*) FROM local_runtime_server_frames f "
                    " JOIN local_runtime_bindings b ON b.id = f.binding_id "
                    " WHERE b.public_id = :binding_id)"
                ),
                {"binding_id": binding.binding_id},
            ).one()
        assert state == (2, 0)
        await third.done_writing()


async def lifecycle_dispatch_twice(
    registry: GatewaySessionRegistry,
    binding_id: str,
) -> None:
    """Model duplicate committed-frame notifications through the real registry."""

    await registry.deliver_pending(binding_id)
    await registry.deliver_pending(binding_id)


@pytest.mark.asyncio
async def test_metrics_injection_reports_exact_accepted_foundation_frame_kinds(
    postgres_db,
) -> None:
    metrics = _RecordingGatewayMetrics()
    scope = _seed_scope(postgres_db, "metrics")
    async with _gateway(postgres_db, metrics=metrics) as (
        _lifecycle,
        service,
        registry,
        enrollment_stub,
        control_stub,
        _health_stub,
    ):
        _grant, _request, binding, installation_id = await _enroll(
            enrollment_stub, service, scope, "metrics"
        )
        call = _connect(control_stub, binding.binding_credential)
        await call.write(_hello(binding, installation_id))
        assert (await _read(call)).WhichOneof("payload") == "hello"

        await call.write(
            control_pb2.ClientFrame(
                metadata=_metadata(binding.binding_id, 1),
                capability_snapshot=control_pb2.CapabilitySnapshot(
                    capabilities=CAPABILITIES
                ),
            )
        )
        assert (await _read(call)).acknowledgement.acknowledged_sequence == 1
        await call.write(
            control_pb2.ClientFrame(
                metadata=_metadata(binding.binding_id, 2),
                runtime_event=control_pb2.RuntimeEvent(
                    kind=control_pb2.RUNTIME_EVENT_KIND_STARTED,
                    safe_detail="foundation metrics acceptance",
                ),
            )
        )
        assert (await _read(call)).acknowledgement.acknowledged_sequence == 2
        await call.write(_heartbeat(binding.binding_id, 3, str(uuid.uuid4())))
        assert (await _read(call)).acknowledgement.acknowledged_sequence == 3

        request_id = str(uuid.uuid4())
        payload = b"metrics-echo"
        await registry.request_diagnostic(binding.binding_id, request_id, payload)
        diagnostic = await _read(call)
        await call.write(_server_ack(binding.binding_id, 4, diagnostic))
        assert (await _read(call)).acknowledgement.acknowledged_sequence == 4
        await call.write(
            control_pb2.ClientFrame(
                metadata=_metadata(binding.binding_id, 5),
                diagnostic_result=control_pb2.DiagnosticResult(
                    request_id=request_id,
                    echo_payload=payload,
                    runtime_version="0.1.0",
                ),
            )
        )
        assert (await _read(call)).acknowledgement.acknowledged_sequence == 5

        assert {
            kind: metrics.accepted_count(binding.binding_id, kind)
            for kind in (
                "capability_snapshot",
                "runtime_event",
                "heartbeat",
                "acknowledgement",
                "diagnostic_result",
            )
        } == {
            "capability_snapshot": 1,
            "runtime_event": 1,
            "heartbeat": 1,
            "acknowledgement": 1,
            "diagnostic_result": 1,
        }
        await call.done_writing()


@pytest.mark.asyncio
async def test_cursor_claims_fail_closed_and_revocation_is_binding_local(postgres_db) -> None:
    scope_a = _seed_scope(postgres_db, "cursor-a")
    scope_b = _seed_scope(postgres_db, "cursor-b")
    async with _gateway(postgres_db) as (
        _lifecycle,
        service,
        registry,
        enrollment_stub,
        control_stub,
        _health_stub,
    ):
        _grant_a, _request_a, binding_a, installation_a = await _enroll(
            enrollment_stub, service, scope_a, "cursor-a"
        )
        _grant_b, _request_b, binding_b, installation_b = await _enroll(
            enrollment_stub, service, scope_b, "cursor-b"
        )

        impossible = _connect(control_stub, binding_b.binding_credential)
        await impossible.write(
            _hello(
                binding_b,
                installation_b,
                last_acked_server_sequence=99,
            )
        )
        impossible_response = await _read(impossible)
        assert impossible_response.protocol_error.code == (
            common_pb2.ProtocolError.CODE_OUT_OF_ORDER
        )

        call_a = _connect(control_stub, binding_a.binding_credential)
        call_b = _connect(control_stub, binding_b.binding_credential)
        await call_a.write(_hello(binding_a, installation_a))
        await call_b.write(_hello(binding_b, installation_b))
        assert (await _read(call_a)).WhichOneof("payload") == "hello"
        assert (await _read(call_b)).WhichOneof("payload") == "hello"

        await call_a.write(_heartbeat(binding_a.binding_id, 1, str(uuid.uuid4())))
        assert (await _read(call_a)).acknowledgement.acknowledged_sequence == 1
        call_a.cancel()
        await _wait_until(lambda: binding_a.binding_id not in registry._sessions)

        regressed = _connect(control_stub, binding_a.binding_credential)
        await regressed.write(
            _hello(binding_a, installation_a, next_client_sequence=1)
        )
        regression_response = await _read(regressed)
        assert regression_response.protocol_error.code == (
            common_pb2.ProtocolError.CODE_OUT_OF_ORDER
        )

        call_a = _connect(control_stub, binding_a.binding_credential)
        await call_a.write(_hello(binding_a, installation_a, next_client_sequence=2))
        assert (await _read(call_a)).WhichOneof("payload") == "hello"

        user_a, organization_a, project_a = scope_a
        service.revoke_binding(
            organization_id=organization_a["id"],
            project_id=project_a["id"],
            binding_public_id=binding_a.binding_id,
            actor_user_id=user_a["id"],
            reason="acceptance_revoked",
        )
        revoke_notice = await _read(call_a)
        assert revoke_notice.WhichOneof("payload") == "revoke_notice"
        await _wait_until(lambda: binding_a.binding_id not in registry._sessions)

        await call_b.write(_heartbeat(binding_b.binding_id, 1, str(uuid.uuid4())))
        assert (await _read(call_b)).acknowledgement.acknowledged_sequence == 1
        assert await registry.get(binding_b.binding_id) is not None
        with pytest.raises(RevokedBindingError):
            service.authenticate_binding(credential=binding_a.binding_credential)
        assert service.authenticate_binding(
            credential=binding_b.binding_credential
        ).binding_public_id == binding_b.binding_id
        await call_b.done_writing()


@pytest.mark.asyncio
async def test_gateway_health_transitions_before_graceful_close(postgres_db) -> None:
    async with _gateway(postgres_db) as (
        lifecycle,
        _service,
        _registry,
        _enrollment_stub,
        _control_stub,
        health_stub,
    ):
        serving = await health_stub.Check(health_pb2.HealthCheckRequest(service=""))
        assert serving.status == health_pb2.HealthCheckResponse.SERVING

        await lifecycle.begin_shutdown()
        stopping = await health_stub.Check(health_pb2.HealthCheckRequest(service=""))
        assert stopping.status == health_pb2.HealthCheckResponse.NOT_SERVING


def _load_acceptance_admin():
    path = Path(__file__).resolve().parents[1] / "scripts" / "local_runtime_acceptance_admin.py"
    assert path.is_file(), "acceptance admin helper is missing"
    spec = importlib.util.spec_from_file_location("local_runtime_acceptance_admin", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_acceptance_admin_requires_opt_in_and_validates_before_dispatch(
    monkeypatch,
    capsys,
) -> None:
    admin = _load_acceptance_admin()
    timeline: list[str] = []
    monkeypatch.delenv("PDO_LOCAL_RUNTIME_ACCEPTANCE", raising=False)
    monkeypatch.setenv(
        "PDO_TEST_DATABASE_URL",
        "postgresql://fixture.invalid/pdo_test_acceptance_fixture",
    )
    monkeypatch.setattr(
        admin,
        "validate_disposable_supabase_test_database_url",
        lambda _value: timeline.append("validated"),
    )
    monkeypatch.setattr(admin, "_dispatch", lambda *_args: timeline.append("mutated"))

    assert admin.main(["seed", "--output-mode", "secret-only"]) == 1
    assert timeline == []
    assert capsys.readouterr() == ("", "ACCEPTANCE_ADMIN_DISABLED\n")

    monkeypatch.setenv("PDO_LOCAL_RUNTIME_ACCEPTANCE", "1")

    def _reject(_value: str):
        timeline.append("validated")
        raise RuntimeError("fixture database rejected")

    monkeypatch.setattr(admin, "validate_disposable_supabase_test_database_url", _reject)
    assert admin.main(["seed", "--output-mode", "secret-only"]) == 1
    assert timeline == ["validated"]
    captured = capsys.readouterr()
    assert "fixture database rejected" not in captured.err
    assert "postgresql://" not in captured.err


def test_acceptance_admin_binding_id_matches_production_boundary() -> None:
    admin = _load_acceptance_admin()
    maximum = "lrb_" + ("a" * 72)
    too_long = "lrb_" + ("a" * 73)

    assert admin._binding_id(maximum) == maximum
    with pytest.raises(admin.argparse.ArgumentTypeError, match="binding ID is invalid"):
        admin._binding_id(too_long)
