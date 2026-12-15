"""Bounded OpenTelemetry instruments for the local-runtime gateway."""

from __future__ import annotations

from typing import Any

from app.observability import get_meter, validate_attrs


_ALLOWED_ATTRIBUTES = frozenset(
    {
        "grpc.method",
        "grpc.status_code",
        "organization.public_id",
        "project.public_id",
        "binding.public_id",
        "frame.kind",
        "outcome",
    }
)


class LocalRuntimeGatewayMetrics:
    def __init__(self) -> None:
        meter = get_meter()
        self.connection_attempts = meter.create_counter(
            "pdo.local_runtime.connection.attempts"
        )
        self.connection_active = meter.create_up_down_counter(
            "pdo.local_runtime.connection.active"
        )
        self.enrollment_outcomes = meter.create_counter(
            "pdo.local_runtime.enrollment.outcomes"
        )
        self.frames_accepted = meter.create_counter(
            "pdo.local_runtime.frames.accepted"
        )
        self.frames_replayed = meter.create_counter(
            "pdo.local_runtime.frames.replayed"
        )
        self.frames_rejected = meter.create_counter(
            "pdo.local_runtime.frames.rejected"
        )
        self.revocations = meter.create_counter("pdo.local_runtime.revocations")
        self.heartbeat_age_seconds = meter.create_histogram(
            "pdo.local_runtime.heartbeat.age_seconds",
            unit="s",
        )

    @staticmethod
    def attributes(**values: Any) -> dict[str, Any]:
        attributes = {key: value for key, value in values.items() if value is not None}
        unexpected = set(attributes) - _ALLOWED_ATTRIBUTES
        if unexpected:
            raise ValueError("local-runtime metric attributes are outside the allow-list")
        return validate_attrs(attributes)
