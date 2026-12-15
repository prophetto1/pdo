from __future__ import annotations

from contextlib import asynccontextmanager

import grpc
import pytest
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from app.local_runtime_bindings import AuthenticatedBinding, RevokedBindingError
from app.local_runtime_gateway.auth import BindingAuthInterceptor
from app.local_runtime_gateway.context import require_authenticated_binding
from pdo.local_runtime.v1 import (
    control_pb2,
    control_pb2_grpc,
    enrollment_pb2,
    enrollment_pb2_grpc,
)


GOOD_CREDENTIAL = "A" * 40
UNKNOWN_CREDENTIAL = "B" * 40
REVOKED_CREDENTIAL = "C" * 40
BINDING_ID = "lrb_auth_test"
INSTALLATION_ID = "11111111-1111-4111-8111-111111111111"


def _binding() -> AuthenticatedBinding:
    return AuthenticatedBinding(
        binding_public_id=BINDING_ID,
        organization_id="22222222-2222-4222-8222-222222222222",
        project_id="33333333-3333-4333-8333-333333333333",
        organization_public_id="org_auth_test",
        project_public_id="project_auth_test",
        created_by_user_id="44444444-4444-4444-8444-444444444444",
        installation_id=INSTALLATION_ID,
        machine_label="Auth test workstation",
        runtime_platform="windows",
        runtime_version="0.1.0",
        protocol_version=1,
        capabilities=("runtime.health.read",),
        last_accepted_client_sequence=0,
        last_acknowledged_server_sequence=0,
        next_server_sequence=1,
    )


class _AuthService:
    def authenticate_binding(self, *, credential: str) -> AuthenticatedBinding:
        if credential == GOOD_CREDENTIAL:
            return _binding()
        if credential == REVOKED_CREDENTIAL:
            raise RevokedBindingError("binding authentication failed")
        raise ValueError("binding authentication failed")


class _EnrollmentSpy(enrollment_pb2_grpc.LocalRuntimeEnrollmentServiceServicer):
    def __init__(self) -> None:
        self.entries = 0

    async def Enroll(self, request, context):
        del request, context
        self.entries += 1
        return enrollment_pb2.EnrollResponse(protocol_version=1)


class _ControlSpy(control_pb2_grpc.LocalRuntimeControlServiceServicer):
    def __init__(self) -> None:
        self.entries = 0
        self.bindings: list[AuthenticatedBinding] = []

    async def Connect(self, request_iterator, context):
        del request_iterator, context
        self.entries += 1
        binding = require_authenticated_binding()
        self.bindings.append(binding)
        yield control_pb2.ServerFrame(
            hello=control_pb2.ServerHello(binding_id=binding.binding_public_id)
        )


@asynccontextmanager
async def _gateway():
    enrollment = _EnrollmentSpy()
    control = _ControlSpy()
    server = grpc.aio.server(interceptors=[BindingAuthInterceptor(_AuthService())])
    enrollment_pb2_grpc.add_LocalRuntimeEnrollmentServiceServicer_to_server(
        enrollment,
        server,
    )
    control_pb2_grpc.add_LocalRuntimeControlServiceServicer_to_server(control, server)
    health_service = health.aio.HealthServicer()
    health_pb2_grpc.add_HealthServicer_to_server(health_service, server)
    await health_service.set("", health_pb2.HealthCheckResponse.SERVING)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    try:
        yield (
            enrollment,
            control,
            enrollment_pb2_grpc.LocalRuntimeEnrollmentServiceStub(channel),
            control_pb2_grpc.LocalRuntimeControlServiceStub(channel),
            health_pb2_grpc.HealthStub(channel),
        )
    finally:
        await channel.close()
        await server.stop(0)


async def _empty_frames():
    if False:
        yield control_pb2.ClientFrame()


@pytest.mark.asyncio
async def test_only_enroll_and_exact_health_check_are_public() -> None:
    async with _gateway() as (
        enrollment,
        control,
        enrollment_stub,
        control_stub,
        health_stub,
    ):
        response = await enrollment_stub.Enroll(enrollment_pb2.EnrollRequest())
        assert response.protocol_version == 1
        assert enrollment.entries == 1

        health_response = await health_stub.Check(
            health_pb2.HealthCheckRequest(service="")
        )
        assert health_response.status == health_pb2.HealthCheckResponse.SERVING
        assert [field.name for field, _value in health_response.ListFields()] == ["status"]

        watch = health_stub.Watch(health_pb2.HealthCheckRequest(service=""))
        with pytest.raises(grpc.aio.AioRpcError) as watch_error:
            await watch.read()
        assert watch_error.value.code() is grpc.StatusCode.UNAUTHENTICATED

        call = control_stub.Connect(_empty_frames())
        with pytest.raises(grpc.aio.AioRpcError) as error:
            await call.read()
        assert error.value.code() is grpc.StatusCode.UNAUTHENTICATED
        assert control.entries == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metadata",
    (
        (("authorization", "Basic not-a-bearer"),),
        (("authorization", "Bearer too-short"),),
        (("authorization", f"Bearer {UNKNOWN_CREDENTIAL}"),),
        (("authorization", f"Bearer {REVOKED_CREDENTIAL}"),),
        (
            ("authorization", f"Bearer {GOOD_CREDENTIAL}"),
            ("authorization", f"Bearer {GOOD_CREDENTIAL}"),
        ),
    ),
)
async def test_rejected_auth_never_enters_stream_body(metadata) -> None:
    async with _gateway() as (
        _enrollment,
        control,
        _enrollment_stub,
        control_stub,
        _health_stub,
    ):
        call = control_stub.Connect(_empty_frames(), metadata=metadata)
        with pytest.raises(grpc.aio.AioRpcError) as error:
            await call.read()
        assert error.value.code() is grpc.StatusCode.UNAUTHENTICATED
        assert error.value.details() == "binding authentication failed"
        assert control.entries == 0


@pytest.mark.asyncio
async def test_valid_bearer_resolves_one_immutable_authenticated_context() -> None:
    async with _gateway() as (
        _enrollment,
        control,
        _enrollment_stub,
        control_stub,
        _health_stub,
    ):
        call = control_stub.Connect(
            _empty_frames(),
            metadata=(("authorization", f"Bearer {GOOD_CREDENTIAL}"),),
        )
        response = await call.read()
        assert response.hello.binding_id == BINDING_ID
        assert control.entries == 1
        assert control.bindings == [_binding()]
        with pytest.raises(Exception):
            control.bindings[0].binding_public_id = "lrb_forged"
