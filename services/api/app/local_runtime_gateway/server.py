"""Standalone grpc.aio process for PDO local-runtime connectivity."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal

import grpc
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from app.config import ROOT, load_config
from app.database import database_settings
from app.local_runtime_bindings import LocalRuntimeBindingService
from app.local_runtime_config import LocalRuntimeSettings
from app.local_runtime_gateway.auth import BindingAuthInterceptor
from app.local_runtime_gateway.frames import (
    GRACEFUL_SHUTDOWN_SECONDS,
    MAX_CONTROL_FRAME_BYTES,
)
from app.local_runtime_gateway.observability import LocalRuntimeGatewayMetrics
from app.local_runtime_gateway.postgres_events import PostgresGatewayEventListener
from app.local_runtime_gateway.registry import GatewaySessionRegistry
from app.local_runtime_gateway.services import (
    LocalRuntimeControlService,
    LocalRuntimeEnrollmentService,
)
from app.stores.factory import create_local_runtime_binding_store
from pdo.local_runtime.v1 import control_pb2, control_pb2_grpc, enrollment_pb2, enrollment_pb2_grpc


log = logging.getLogger(__name__)
_HEALTH_SERVICES = (
    "",
    control_pb2.DESCRIPTOR.services_by_name["LocalRuntimeControlService"].full_name,
    enrollment_pb2.DESCRIPTOR.services_by_name["LocalRuntimeEnrollmentService"].full_name,
)


class GatewayServerLifecycle:
    def __init__(
        self,
        settings: LocalRuntimeSettings,
        binding_service: LocalRuntimeBindingService,
        listener,
        *,
        host: str | None = None,
        port: int | None = None,
        registry: GatewaySessionRegistry | None = None,
        metrics: LocalRuntimeGatewayMetrics | None = None,
    ) -> None:
        self.settings = settings
        self.binding_service = binding_service
        self.metrics = metrics or LocalRuntimeGatewayMetrics()
        self.registry = registry or GatewaySessionRegistry(
            binding_service,
            metrics=self.metrics,
        )
        self.listener = listener
        self.health = health.aio.HealthServicer()
        self.server = grpc.aio.server(
            interceptors=[
                BindingAuthInterceptor(binding_service, metrics=self.metrics)
            ],
            options=(
                ("grpc.max_receive_message_length", MAX_CONTROL_FRAME_BYTES),
                ("grpc.max_send_message_length", MAX_CONTROL_FRAME_BYTES),
            ),
        )
        enrollment_pb2_grpc.add_LocalRuntimeEnrollmentServiceServicer_to_server(
            LocalRuntimeEnrollmentService(binding_service, metrics=self.metrics),
            self.server,
        )
        control_pb2_grpc.add_LocalRuntimeControlServiceServicer_to_server(
            LocalRuntimeControlService(
                binding_service,
                self.registry,
                metrics=self.metrics,
            ),
            self.server,
        )
        health_pb2_grpc.add_HealthServicer_to_server(self.health, self.server)
        self._configure_reflection()
        bind_host = host if host is not None else settings.gateway_host
        bind_port = port if port is not None else settings.gateway_port
        self.bound_port = self.server.add_insecure_port(f"{bind_host}:{bind_port}")
        if self.bound_port == 0:
            raise RuntimeError("local-runtime gateway listener could not bind")
        self._started = False
        self._shutting_down = False

    def _configure_reflection(self) -> None:
        if not self.settings.reflection:
            return
        try:
            from grpc_reflection.v1alpha import reflection
        except ImportError as error:
            raise RuntimeError(
                "local-runtime reflection was requested but grpc reflection is unavailable"
            ) from error
        reflection.enable_server_reflection(
            (*_HEALTH_SERVICES[1:], health.SERVICE_NAME),
            self.server,
        )

    async def _set_health(self, status: int) -> None:
        for service_name in _HEALTH_SERVICES:
            await self.health.set(service_name, status)

    def _listener_failed(self) -> None:
        if self._started and not self._shutting_down:
            asyncio.create_task(
                self._set_health(health_pb2.HealthCheckResponse.NOT_SERVING)
            )

    async def start(self) -> None:
        if self._started:
            raise RuntimeError("local-runtime gateway already started")
        await self._set_health(health_pb2.HealthCheckResponse.NOT_SERVING)
        await self.server.start()
        try:
            self.listener._failure_callback = self._listener_failed
            self.listener.start(asyncio.get_running_loop())
        except Exception:
            await self.server.stop(0)
            raise
        if not self.listener.healthy:
            await self.server.stop(0)
            raise RuntimeError("local-runtime PostgreSQL listener is not healthy")
        self._started = True
        await self._set_health(health_pb2.HealthCheckResponse.SERVING)

    async def begin_shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        await self._set_health(health_pb2.HealthCheckResponse.NOT_SERVING)
        await self.registry.shutdown()

    async def stop(self) -> None:
        await self.begin_shutdown()
        await asyncio.to_thread(self.listener.stop)
        await self.server.stop(GRACEFUL_SHUTDOWN_SECONDS)
        self._started = False

    async def wait_for_termination(self) -> None:
        await self.server.wait_for_termination()


def create_gateway_lifecycle(config: dict) -> GatewayServerLifecycle:
    settings = LocalRuntimeSettings.from_config(config)
    store = create_local_runtime_binding_store(config)
    binding_service = LocalRuntimeBindingService(store)
    metrics = LocalRuntimeGatewayMetrics()
    registry = GatewaySessionRegistry(binding_service, metrics=metrics)
    listener = PostgresGatewayEventListener(
        database_settings(config).url,
        binding_service,
        registry,
    )
    lifecycle = GatewayServerLifecycle(
        settings,
        binding_service,
        listener,
        registry=registry,
        metrics=metrics,
    )
    return lifecycle


async def serve(config: dict) -> None:
    lifecycle = create_gateway_lifecycle(config)
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_shutdown(*_args) -> None:
        loop.call_soon_threadsafe(shutdown.set)

    for signal_name in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signal_name, request_shutdown)
        except (NotImplementedError, RuntimeError):
            signal.signal(signal_name, request_shutdown)

    await lifecycle.start()
    log.info(
        "local-runtime gateway started",
        extra={"gateway_host": lifecycle.settings.gateway_host, "gateway_port": lifecycle.bound_port},
    )
    await shutdown.wait()
    await lifecycle.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the PDO local-runtime gRPC gateway")
    parser.parse_args(argv)
    try:
        asyncio.run(serve(load_config(ROOT)))
    except KeyboardInterrupt:
        return 130
    except Exception:
        log.exception("local-runtime gateway failed")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
