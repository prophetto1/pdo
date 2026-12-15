from __future__ import annotations

import asyncio

import grpc
import pytest
from grpc_health.v1 import health_pb2, health_pb2_grpc

from app.local_runtime_bindings import AuthenticatedBinding
from app.local_runtime_config import LocalRuntimeSettings
from app.local_runtime_gateway.server import GatewayServerLifecycle


CREDENTIAL = "G" * 40


class _BindingService:
    def authenticate_binding(self, *, credential: str) -> AuthenticatedBinding:
        if credential != CREDENTIAL:
            raise ValueError("authentication failed")
        return AuthenticatedBinding(
            binding_public_id="lrb_health_test",
            organization_id="11111111-1111-4111-8111-111111111111",
            project_id="22222222-2222-4222-8222-222222222222",
            organization_public_id="org_health_test",
            project_public_id="project_health_test",
            created_by_user_id="33333333-3333-4333-8333-333333333333",
            installation_id="44444444-4444-4444-8444-444444444444",
            machine_label="Health test",
            runtime_platform="windows",
            runtime_version="0.1.0",
            protocol_version=1,
            capabilities=("runtime.health.read",),
            last_accepted_client_sequence=0,
            last_acknowledged_server_sequence=0,
            next_server_sequence=1,
        )


class _Listener:
    def __init__(self, *, healthy: bool = True) -> None:
        self._healthy = healthy
        self.started = False
        self.stopped = False
        self._failure_callback = None

    @property
    def healthy(self) -> bool:
        return self.started and self._healthy and not self.stopped

    def start(self, loop) -> None:
        del loop
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def fail_dispatch(self) -> None:
        self._healthy = False
        assert self._failure_callback is not None
        self._failure_callback()


def _lifecycle(listener: _Listener) -> GatewayServerLifecycle:
    return GatewayServerLifecycle(
        LocalRuntimeSettings(
            gateway_host="127.0.0.1",
            gateway_port=7110,
            reflection=False,
            allow_insecure_loopback=False,
        ),
        _BindingService(),
        listener,
        host="127.0.0.1",
        port=0,
    )


@pytest.mark.asyncio
async def test_health_is_serving_only_after_listener_start_and_not_serving_before_stop() -> None:
    listener = _Listener()
    lifecycle = _lifecycle(listener)
    await lifecycle.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{lifecycle.bound_port}")
    stub = health_pb2_grpc.HealthStub(channel)
    try:
        serving = await stub.Check(
            health_pb2.HealthCheckRequest(service=""),
        )
        assert listener.started
        assert serving.status == health_pb2.HealthCheckResponse.SERVING

        await lifecycle.begin_shutdown()
        stopping = await stub.Check(
            health_pb2.HealthCheckRequest(service=""),
        )
        assert stopping.status == health_pb2.HealthCheckResponse.NOT_SERVING
    finally:
        await lifecycle.stop()
        await channel.close()
    assert listener.stopped


@pytest.mark.asyncio
async def test_listener_startup_failure_never_advertises_serving() -> None:
    listener = _Listener(healthy=False)
    lifecycle = _lifecycle(listener)
    with pytest.raises(RuntimeError, match="listener is not healthy"):
        await lifecycle.start()
    response = await lifecycle.health.Check(
        health_pb2.HealthCheckRequest(service=""),
        None,
    )
    assert response.status == health_pb2.HealthCheckResponse.NOT_SERVING


@pytest.mark.asyncio
async def test_listener_dispatch_failure_turns_public_health_not_serving() -> None:
    listener = _Listener()
    lifecycle = _lifecycle(listener)
    await lifecycle.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{lifecycle.bound_port}")
    stub = health_pb2_grpc.HealthStub(channel)
    try:
        listener.fail_dispatch()
        await asyncio.sleep(0)
        response = await stub.Check(health_pb2.HealthCheckRequest(service=""))
        assert response.status == health_pb2.HealthCheckResponse.NOT_SERVING
    finally:
        await lifecycle.stop()
        await channel.close()
