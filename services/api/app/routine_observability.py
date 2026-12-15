"""Bounded observability instruments for project routines."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from opentelemetry import metrics, trace

from app.observability import validate_attrs


_TRACER = trace.get_tracer("pdo.routine")
_METER = metrics.get_meter("pdo.routine")
_RUN_COUNTER = _METER.create_counter("pdo.project.routine.run.count")

_ALLOWED_ATTRIBUTES = frozenset(
    {
        "routine_id",
        "run_id",
        "delivery_id",
        "organization_id",
        "project_id",
        "trigger",
        "status",
        "schedule_kind",
        "waiting_reason",
        "error_code",
        "reply_sequence",
        "claimed_count",
        "expired_count",
    }
)


@contextmanager
def routine_span(name: str, **attributes: Any) -> Iterator[Any]:
    with _TRACER.start_as_current_span(name) as span:
        safe = {key: value for key, value in attributes.items() if value is not None}
        if set(safe) - _ALLOWED_ATTRIBUTES:
            raise ValueError("routine span attributes are outside the allow-list")
        span.set_attributes(validate_attrs(safe))
        yield span


def record_run_outcome(*, status: str, trigger: str) -> None:
    _RUN_COUNTER.add(
        1,
        validate_attrs({"status": status, "trigger": trigger}),
    )
