"""Fail-closed AsyncIO authentication for the local-runtime gRPC surface."""

from __future__ import annotations

import asyncio
import re

import grpc

from app.local_runtime_bindings import LocalRuntimeBindingService
from app.local_runtime_gateway.context import (
    bind_authenticated_binding,
    reset_authenticated_binding,
)
from app.local_runtime_gateway.observability import LocalRuntimeGatewayMetrics


ENROLL_METHOD = "/pdo.local_runtime.v1.LocalRuntimeEnrollmentService/Enroll"
CONNECT_METHOD = "/pdo.local_runtime.v1.LocalRuntimeControlService/Connect"
HEALTH_CHECK_METHOD = "/grpc.health.v1.Health/Check"
_PUBLIC_METHODS = frozenset({ENROLL_METHOD, HEALTH_CHECK_METHOD})
_UNAUTHENTICATED_DETAIL = "binding authentication failed"
_BEARER = re.compile(r"^Bearer ([A-Za-z0-9_-]{40,128})$")


def _handler_like(handler, behavior):
    kwargs = {
        "request_deserializer": handler.request_deserializer,
        "response_serializer": handler.response_serializer,
    }
    if handler.request_streaming and handler.response_streaming:
        return grpc.stream_stream_rpc_method_handler(behavior, **kwargs)
    if handler.request_streaming:
        return grpc.stream_unary_rpc_method_handler(behavior, **kwargs)
    if handler.response_streaming:
        return grpc.unary_stream_rpc_method_handler(behavior, **kwargs)
    return grpc.unary_unary_rpc_method_handler(behavior, **kwargs)


def _aborting_handler(handler):
    if handler.request_streaming and handler.response_streaming:

        async def abort_stream_stream(_request_iterator, context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, _UNAUTHENTICATED_DETAIL)
            if False:
                yield None

        return _handler_like(handler, abort_stream_stream)
    if handler.request_streaming:

        async def abort_stream_unary(_request_iterator, context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, _UNAUTHENTICATED_DETAIL)

        return _handler_like(handler, abort_stream_unary)
    if handler.response_streaming:

        async def abort_unary_stream(_request, context):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, _UNAUTHENTICATED_DETAIL)
            if False:
                yield None

        return _handler_like(handler, abort_unary_stream)

    async def abort_unary_unary(_request, context):
        await context.abort(grpc.StatusCode.UNAUTHENTICATED, _UNAUTHENTICATED_DETAIL)

    return _handler_like(handler, abort_unary_unary)


def _authenticated_handler(handler, binding):
    if handler.request_streaming and handler.response_streaming:
        original = handler.stream_stream

        async def stream_stream(request_iterator, context):
            token = bind_authenticated_binding(binding)
            try:
                async for response in original(request_iterator, context):
                    yield response
            finally:
                reset_authenticated_binding(token)

        return _handler_like(handler, stream_stream)
    if handler.request_streaming:
        original = handler.stream_unary

        async def stream_unary(request_iterator, context):
            token = bind_authenticated_binding(binding)
            try:
                return await original(request_iterator, context)
            finally:
                reset_authenticated_binding(token)

        return _handler_like(handler, stream_unary)
    if handler.response_streaming:
        original = handler.unary_stream

        async def unary_stream(request, context):
            token = bind_authenticated_binding(binding)
            try:
                async for response in original(request, context):
                    yield response
            finally:
                reset_authenticated_binding(token)

        return _handler_like(handler, unary_stream)
    original = handler.unary_unary

    async def unary_unary(request, context):
        token = bind_authenticated_binding(binding)
        try:
            return await original(request, context)
        finally:
            reset_authenticated_binding(token)

    return _handler_like(handler, unary_unary)


class BindingAuthInterceptor(grpc.aio.ServerInterceptor):
    def __init__(
        self,
        service: LocalRuntimeBindingService,
        *,
        metrics: LocalRuntimeGatewayMetrics | None = None,
    ) -> None:
        self._service = service
        self._metrics = metrics

    def _record_connection_attempt(
        self,
        method: str,
        *,
        status_code: grpc.StatusCode,
        outcome: str,
        binding=None,
    ) -> None:
        if self._metrics is None or method != CONNECT_METHOD:
            return
        values = {
            "grpc.method": method,
            "grpc.status_code": status_code.name,
            "outcome": outcome,
        }
        if binding is not None:
            values.update(
                {
                    "organization.public_id": binding.organization_public_id,
                    "project.public_id": binding.project_public_id,
                    "binding.public_id": binding.binding_public_id,
                }
            )
        self._metrics.connection_attempts.add(
            1,
            self._metrics.attributes(**values),
        )

    async def intercept_service(self, continuation, handler_call_details):
        handler = await continuation(handler_call_details)
        if handler is None or handler_call_details.method in _PUBLIC_METHODS:
            return handler
        metadata = tuple(handler_call_details.invocation_metadata or ())
        authorization = [item.value for item in metadata if item.key == "authorization"]
        if len(authorization) != 1:
            self._record_connection_attempt(
                handler_call_details.method,
                status_code=grpc.StatusCode.UNAUTHENTICATED,
                outcome="rejected",
            )
            return _aborting_handler(handler)
        match = _BEARER.fullmatch(authorization[0])
        if match is None:
            self._record_connection_attempt(
                handler_call_details.method,
                status_code=grpc.StatusCode.UNAUTHENTICATED,
                outcome="rejected",
            )
            return _aborting_handler(handler)
        try:
            binding = await asyncio.to_thread(
                self._service.authenticate_binding,
                credential=match.group(1),
            )
        except Exception:
            self._record_connection_attempt(
                handler_call_details.method,
                status_code=grpc.StatusCode.UNAUTHENTICATED,
                outcome="rejected",
            )
            return _aborting_handler(handler)
        self._record_connection_attempt(
            handler_call_details.method,
            status_code=grpc.StatusCode.OK,
            outcome="authorized",
            binding=binding,
        )
        return _authenticated_handler(handler, binding)
