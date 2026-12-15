"""In-memory ownership of live local-runtime transports only."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field

from app.local_runtime_bindings import AuthenticatedBinding, LocalRuntimeBindingService
from app.local_runtime_gateway.frames import (
    MAX_DIAGNOSTIC_BYTES,
    FrameValidationError,
    server_frame_from_outbox,
)
from app.local_runtime_gateway.observability import LocalRuntimeGatewayMetrics
from pdo.local_runtime.v1 import control_pb2


_OUTBOUND_QUEUE_SIZE = 128


class DuplicateGatewaySessionError(RuntimeError):
    pass


@dataclass(slots=True)
class GatewaySession:
    binding: AuthenticatedBinding
    connection_id: str
    outbound: asyncio.Queue[control_pb2.ServerFrame | None]
    last_accepted_client_sequence: int
    last_acked_server_sequence: int
    highest_queued_server_sequence: int
    delivery_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    outstanding_diagnostics: dict[str, bytes] = field(default_factory=dict)
    last_seen_monotonic: float = field(default_factory=time.monotonic)
    closing: bool = False

    def touch(self) -> None:
        self.last_seen_monotonic = time.monotonic()


class GatewaySessionRegistry:
    def __init__(
        self,
        service: LocalRuntimeBindingService,
        *,
        metrics: LocalRuntimeGatewayMetrics | None = None,
    ) -> None:
        self._service = service
        self._metrics = metrics
        self._sessions: dict[str, GatewaySession] = {}
        self._lock = asyncio.Lock()

    async def register(self, binding: AuthenticatedBinding) -> GatewaySession:
        async with self._lock:
            if binding.binding_public_id in self._sessions:
                raise DuplicateGatewaySessionError("binding already has an active connection")
            session = GatewaySession(
                binding=binding,
                connection_id=str(uuid.uuid4()),
                outbound=asyncio.Queue(maxsize=_OUTBOUND_QUEUE_SIZE),
                last_accepted_client_sequence=binding.last_accepted_client_sequence,
                last_acked_server_sequence=binding.last_acknowledged_server_sequence,
                highest_queued_server_sequence=binding.last_acknowledged_server_sequence,
            )
            self._sessions[binding.binding_public_id] = session
            return session

    async def unregister(self, binding_public_id: str, connection_id: str) -> None:
        async with self._lock:
            session = self._sessions.get(binding_public_id)
            if session is not None and session.connection_id == connection_id:
                self._sessions.pop(binding_public_id, None)

    async def get(self, binding_public_id: str) -> GatewaySession | None:
        async with self._lock:
            return self._sessions.get(binding_public_id)

    async def binding_scope(self, binding_public_id: str) -> tuple[str, str] | None:
        session = await self.get(binding_public_id)
        if session is None:
            return None
        return session.binding.organization_id, session.binding.project_id

    async def revoke(self, binding_public_id: str, safe_reason: str) -> bool:
        del safe_reason
        session = await self.get(binding_public_id)
        if session is None or session.closing:
            return False
        await self.deliver_pending(binding_public_id)
        async with self._lock:
            current = self._sessions.get(binding_public_id)
            if current is not session or session.closing:
                return False
            session.closing = True
        await session.outbound.put(None)
        if self._metrics is not None:
            self._metrics.revocations.add(
                1,
                self._metrics.attributes(
                    **{
                        "organization.public_id": session.binding.organization_public_id,
                        "project.public_id": session.binding.project_public_id,
                        "binding.public_id": session.binding.binding_public_id,
                        "outcome": "stream_closed",
                    }
                ),
            )
        return True

    async def request_diagnostic(
        self,
        binding_public_id: str,
        request_id: str,
        echo_payload: bytes,
    ) -> None:
        normalized_request_id = str(uuid.UUID(str(request_id)))
        payload = bytes(echo_payload)
        if len(payload) > MAX_DIAGNOSTIC_BYTES:
            raise ValueError("diagnostic payload exceeds the maximum size")
        frame = control_pb2.ServerFrame(
            diagnostic_request=control_pb2.DiagnosticRequest(
                request_id=normalized_request_id,
                echo_payload=payload,
            )
        )
        await asyncio.to_thread(
            self._service.enqueue_server_frame,
            binding_public_id=binding_public_id,
            message_id=str(uuid.uuid4()),
            frame_kind="diagnostic_request",
            serialized_frame=frame.SerializeToString(),
        )

    async def deliver_pending(self, binding_public_id: str) -> int:
        session = await self.get(binding_public_id)
        if session is None or session.closing:
            return 0
        async with session.delivery_lock:
            if session.closing:
                return 0
            after_sequence = max(
                session.last_acked_server_sequence,
                session.highest_queued_server_sequence,
            )
            rows = await asyncio.to_thread(
                self._service.list_unacknowledged_server_frames,
                binding_public_id=binding_public_id,
                after_sequence=after_sequence,
            )
            delivered = 0
            for row in rows:
                if row.sequence <= session.highest_queued_server_sequence:
                    continue
                try:
                    frame = server_frame_from_outbox(row)
                except FrameValidationError:
                    continue
                if frame.WhichOneof("payload") == "diagnostic_request":
                    session.outstanding_diagnostics[
                        frame.diagnostic_request.request_id
                    ] = bytes(frame.diagnostic_request.echo_payload)
                await session.outbound.put(frame)
                session.highest_queued_server_sequence = row.sequence
                delivered += 1
            return delivered

    async def record_server_ack(self, binding_public_id: str, sequence: int) -> None:
        session = await self.get(binding_public_id)
        if session is not None:
            session.last_acked_server_sequence = max(
                session.last_acked_server_sequence,
                sequence,
            )

    async def shutdown(self) -> None:
        async with self._lock:
            sessions = tuple(self._sessions.values())
            for session in sessions:
                session.closing = True
        for session in sessions:
            await session.outbound.put(None)
