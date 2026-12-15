"""Enrollment and bidirectional control services for the local-runtime gateway."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime

import grpc

from app.local_runtime_bindings import (
    EnrollmentDeniedError,
    InvalidLocalRuntimeInputError,
    LocalRuntimeBindingService,
    OutOfOrderClientFrameError,
    RevokedBindingError,
    ScopeMismatchError,
    ServerCursorError,
)
from app.local_runtime_gateway.context import require_authenticated_binding
from app.local_runtime_gateway.frames import (
    HEARTBEAT_INTERVAL_SECONDS,
    MAX_CONTROL_FRAME_BYTES,
    PROTOCOL_VERSION,
    STALE_AFTER_SECONDS,
    FrameValidationError,
    acknowledgement_frame,
    protocol_error_frame,
    utc_timestamp,
    validate_client_frame,
    validate_client_hello,
    validate_runtime_descriptor,
)
from app.local_runtime_gateway.observability import LocalRuntimeGatewayMetrics
from app.local_runtime_gateway.registry import (
    DuplicateGatewaySessionError,
    GatewaySession,
    GatewaySessionRegistry,
)
from pdo.local_runtime.v1 import (
    common_pb2,
    control_pb2,
    control_pb2_grpc,
    enrollment_pb2,
    enrollment_pb2_grpc,
)


class LocalRuntimeEnrollmentService(enrollment_pb2_grpc.LocalRuntimeEnrollmentServiceServicer):
    def __init__(
        self,
        service: LocalRuntimeBindingService,
        *,
        body_entry_hook: Callable[[], None] | None = None,
        metrics: LocalRuntimeGatewayMetrics | None = None,
    ) -> None:
        self._service = service
        self._body_entry_hook = body_entry_hook
        self._metrics = metrics

    def _record_outcome(self, status_code: grpc.StatusCode, outcome: str, binding=None) -> None:
        if self._metrics is None:
            return
        values = {
            "grpc.method": "/pdo.local_runtime.v1.LocalRuntimeEnrollmentService/Enroll",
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
        self._metrics.enrollment_outcomes.add(
            1,
            self._metrics.attributes(**values),
        )

    async def Enroll(self, request, context):
        if self._body_entry_hook is not None:
            self._body_entry_hook()
        if request.protocol_version != PROTOCOL_VERSION:
            self._record_outcome(
                grpc.StatusCode.FAILED_PRECONDITION,
                "unsupported_version",
            )
            await context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                "protocol version is unsupported",
            )
        try:
            runtime = validate_runtime_descriptor(request.runtime)
            redeemed = await asyncio.to_thread(
                self._service.redeem_enrollment,
                enrollment_secret=request.enrollment_secret,
                installation_id=runtime.installation_id,
                machine_label=runtime.machine_label,
                runtime_platform=runtime.runtime_platform,
                runtime_version=runtime.runtime_version,
                protocol_version=request.protocol_version,
                capabilities=runtime.capabilities,
            )
        except FrameValidationError as error:
            self._record_outcome(grpc.StatusCode.INVALID_ARGUMENT, "invalid_input")
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, error.safe_message)
        except EnrollmentDeniedError:
            self._record_outcome(grpc.StatusCode.PERMISSION_DENIED, "denied")
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "enrollment cannot be redeemed")
        except InvalidLocalRuntimeInputError:
            self._record_outcome(grpc.StatusCode.INVALID_ARGUMENT, "invalid_input")
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "enrollment input is invalid")
        binding = redeemed.binding
        self._record_outcome(grpc.StatusCode.OK, "redeemed", binding)
        return enrollment_pb2.EnrollResponse(
            binding_id=binding.binding_public_id,
            binding_credential=redeemed.binding_credential,
            organization_public_id=binding.organization_public_id,
            project_public_id=binding.project_public_id,
            protocol_version=PROTOCOL_VERSION,
            issued_at=utc_timestamp(),
            server_last_accepted_client_sequence=binding.last_accepted_client_sequence,
        )


class LocalRuntimeControlService(control_pb2_grpc.LocalRuntimeControlServiceServicer):
    def __init__(
        self,
        service: LocalRuntimeBindingService,
        registry: GatewaySessionRegistry,
        *,
        body_entry_hook: Callable[[], None] | None = None,
        metrics: LocalRuntimeGatewayMetrics | None = None,
    ) -> None:
        self._service = service
        self._registry = registry
        self._body_entry_hook = body_entry_hook
        self._metrics = metrics

    def _binding_attributes(
        self,
        binding,
        *,
        frame_kind: str | None = None,
        outcome: str | None = None,
        status_code: grpc.StatusCode | None = None,
    ) -> dict:
        if self._metrics is None:
            return {}
        return self._metrics.attributes(
            **{
                "organization.public_id": binding.organization_public_id,
                "project.public_id": binding.project_public_id,
                "binding.public_id": binding.binding_public_id,
                "frame.kind": frame_kind,
                "outcome": outcome,
                "grpc.status_code": None if status_code is None else status_code.name,
            }
        )

    def _record_rejected(self, binding, frame, outcome: str) -> None:
        if self._metrics is None:
            return
        self._metrics.frames_rejected.add(
            1,
            self._binding_attributes(
                binding,
                frame_kind=frame.WhichOneof("payload") or "unknown",
                outcome=outcome,
            ),
        )

    async def _receive_frames(
        self,
        request_iterator,
        context,
        session: GatewaySession,
    ) -> None:
        binding = session.binding
        try:
            async for frame in request_iterator:
                is_replay = (
                    frame.HasField("metadata")
                    and frame.metadata.sequence <= session.last_accepted_client_sequence
                )
                try:
                    validated = validate_client_frame(
                        frame,
                        binding,
                        outstanding_diagnostics=session.outstanding_diagnostics,
                        semantic_validation=not is_replay,
                    )
                    acceptance = await asyncio.to_thread(
                        self._service.accept_client_frame,
                        binding_public_id=binding.binding_public_id,
                        organization_id=binding.organization_id,
                        project_id=binding.project_id,
                        message_id=validated.message_id,
                        sequence=validated.sequence,
                        acknowledged_server_message_id=(
                            validated.acknowledged_server_message_id
                        ),
                        acknowledged_server_sequence=(
                            validated.acknowledged_server_sequence
                        ),
                        apply_effect=None,
                    )
                    if (
                        acceptance.applied
                        and validated.acknowledged_server_sequence is not None
                    ):
                        await self._registry.record_server_ack(
                            binding.binding_public_id,
                            validated.acknowledged_server_sequence,
                        )
                    if acceptance.applied and validated.diagnostic_request_id is not None:
                        session.outstanding_diagnostics.pop(
                            validated.diagnostic_request_id,
                            None,
                        )
                    session.last_accepted_client_sequence = acceptance.accepted_sequence
                    session.touch()
                    if self._metrics is not None:
                        instrument = (
                            self._metrics.frames_accepted
                            if acceptance.applied
                            else self._metrics.frames_replayed
                        )
                        instrument.add(
                            1,
                            self._binding_attributes(
                                binding,
                                frame_kind=validated.frame_kind,
                                outcome="accepted" if acceptance.applied else "replayed",
                            ),
                        )
                        if validated.heartbeat_observed_at is not None:
                            age = max(
                                0.0,
                                (
                                    datetime.now(UTC) - validated.heartbeat_observed_at
                                ).total_seconds(),
                            )
                            self._metrics.heartbeat_age_seconds.record(
                                age,
                                self._binding_attributes(
                                    binding,
                                    frame_kind="heartbeat",
                                    outcome="observed",
                                ),
                            )
                    await session.outbound.put(
                        acknowledgement_frame(
                            binding_public_id=binding.binding_public_id,
                            acknowledged_message_id=validated.message_id,
                            acknowledged_sequence=validated.sequence,
                        )
                    )
                except FrameValidationError as error:
                    self._record_rejected(binding, frame, "invalid_frame")
                    await session.outbound.put(protocol_error_frame(error))
                    await session.outbound.put(None)
                    return
                except (OutOfOrderClientFrameError, ServerCursorError) as error:
                    self._record_rejected(binding, frame, "out_of_order")
                    safe = FrameValidationError(
                        common_pb2.ProtocolError.CODE_OUT_OF_ORDER,
                        "frame cursor is out of order",
                        related_message_id=(
                            frame.metadata.message_id if frame.HasField("metadata") else ""
                        ),
                    )
                    del error
                    await session.outbound.put(protocol_error_frame(safe))
                    await session.outbound.put(None)
                    return
                except (ScopeMismatchError, RevokedBindingError):
                    self._record_rejected(binding, frame, "scope_mismatch")
                    safe = FrameValidationError(
                        common_pb2.ProtocolError.CODE_SCOPE_MISMATCH,
                        "binding scope does not match",
                    )
                    await session.outbound.put(protocol_error_frame(safe))
                    await session.outbound.put(None)
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            await context.abort(grpc.StatusCode.INTERNAL, "local runtime stream failed")
        finally:
            if not session.closing:
                await session.outbound.put(None)

    async def Connect(self, request_iterator, context):
        if self._body_entry_hook is not None:
            self._body_entry_hook()
        binding = require_authenticated_binding()
        session: GatewaySession | None = None
        receiver: asyncio.Task | None = None
        active_metric_recorded = False
        try:
            try:
                first_frame = await request_iterator.__anext__()
            except StopAsyncIteration:
                yield protocol_error_frame(
                    FrameValidationError(
                        common_pb2.ProtocolError.CODE_EXPECTED_HELLO,
                        "the first client frame must be a hello",
                    )
                )
                return
            if (
                first_frame.WhichOneof("payload") == "hello"
                and first_frame.hello.binding_id != binding.binding_public_id
            ):
                self._record_rejected(binding, first_frame, "scope_mismatch")
                await context.abort(
                    grpc.StatusCode.PERMISSION_DENIED,
                    "binding scope does not match",
                )
            try:
                validate_client_hello(first_frame, binding)
            except FrameValidationError as error:
                self._record_rejected(binding, first_frame, "invalid_hello")
                yield protocol_error_frame(error)
                return
            try:
                session = await self._registry.register(binding)
            except DuplicateGatewaySessionError:
                await context.abort(
                    grpc.StatusCode.ALREADY_EXISTS,
                    "binding already has an active connection",
                )
            await asyncio.to_thread(
                self._service.mark_connected,
                binding_public_id=binding.binding_public_id,
            )
            if self._metrics is not None:
                self._metrics.connection_active.add(
                    1,
                    self._binding_attributes(binding, outcome="connected"),
                )
                active_metric_recorded = True
            yield control_pb2.ServerFrame(
                hello=control_pb2.ServerHello(
                    protocol_version=PROTOCOL_VERSION,
                    connection_id=session.connection_id,
                    binding_id=binding.binding_public_id,
                    last_accepted_client_sequence=binding.last_accepted_client_sequence,
                    heartbeat_interval_seconds=HEARTBEAT_INTERVAL_SECONDS,
                    stale_after_seconds=STALE_AFTER_SECONDS,
                    maximum_frame_bytes=MAX_CONTROL_FRAME_BYTES,
                    connected_at=utc_timestamp(),
                )
            )
            replay = asyncio.create_task(
                self._registry.deliver_pending(binding.binding_public_id),
                name=f"pdo-local-runtime-replay-{session.connection_id}",
            )
            outbound_get: asyncio.Task | None = None
            try:
                while not replay.done():
                    outbound_get = asyncio.create_task(session.outbound.get())
                    done, _pending = await asyncio.wait(
                        (replay, outbound_get),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if outbound_get in done:
                        outbound = outbound_get.result()
                        outbound_get = None
                        if outbound is None:
                            return
                        yield outbound
                    else:
                        outbound_get.cancel()
                        with suppress(asyncio.CancelledError):
                            await outbound_get
                        outbound_get = None
                await replay
                while not session.outbound.empty():
                    outbound = session.outbound.get_nowait()
                    if outbound is None:
                        return
                    yield outbound
            finally:
                if outbound_get is not None and not outbound_get.done():
                    outbound_get.cancel()
                    with suppress(asyncio.CancelledError):
                        await outbound_get
                if not replay.done():
                    replay.cancel()
                    with suppress(asyncio.CancelledError):
                        await replay
            receiver = asyncio.create_task(
                self._receive_frames(request_iterator, context, session),
                name=f"pdo-local-runtime-receive-{session.connection_id}",
            )
            while True:
                remaining = STALE_AFTER_SECONDS - (
                    time.monotonic() - session.last_seen_monotonic
                )
                if remaining <= 0:
                    await context.abort(
                        grpc.StatusCode.DEADLINE_EXCEEDED,
                        "local runtime heartbeat deadline exceeded",
                    )
                try:
                    outbound = await asyncio.wait_for(
                        session.outbound.get(),
                        timeout=remaining,
                    )
                except TimeoutError:
                    await context.abort(
                        grpc.StatusCode.DEADLINE_EXCEEDED,
                        "local runtime heartbeat deadline exceeded",
                    )
                if outbound is None:
                    return
                yield outbound
        except grpc.RpcError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception:
            await context.abort(grpc.StatusCode.INTERNAL, "local runtime stream failed")
        finally:
            if receiver is not None:
                receiver.cancel()
                with suppress(asyncio.CancelledError):
                    await receiver
            if session is not None:
                await self._registry.unregister(
                    binding.binding_public_id,
                    session.connection_id,
                )
                with suppress(Exception):
                    await asyncio.to_thread(
                        self._service.mark_disconnected,
                        binding_public_id=binding.binding_public_id,
                    )
            if active_metric_recorded and self._metrics is not None:
                self._metrics.connection_active.add(
                    -1,
                    self._binding_attributes(binding, outcome="disconnected"),
                )
