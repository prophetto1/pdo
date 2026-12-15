"""Closed, content-free observability contract for provider execution."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import logging
import math
import re
from typing import Any, Iterator, Mapping

from opentelemetry.trace import Span, Status, StatusCode

from app.observability import (
    get_tracer,
    provider_catalog_compose_ms,
    provider_credential_operations_counter,
    provider_resolution_counter,
    provider_resolution_duration_ms,
    provider_runtime_cancel_ack_ms,
    provider_runtime_invocations_counter,
    provider_runtime_protocol_errors_counter,
    provider_runtime_total_ms,
    provider_runtime_ttft_ms,
    provider_service_role_resolution_counter,
    provider_verifications_counter,
    validate_attrs,
)


PROVIDER_SPAN_NAMES = frozenset(
    {
        "provider.catalog.compose",
        "provider.target_policy.change",
        "provider.service_role.assign",
        "provider.service_role.resolve",
        "provider.connection.resolve",
        "provider.credential.use",
        "provider.runtime.invoke",
        "provider.verification.run",
        "provider.subscription.action",
    }
)
PROVIDER_COUNTER_NAMES = frozenset(
    {
        "pdo.provider.resolution.total",
        "pdo.provider.service_role.resolution.total",
        "pdo.provider.runtime.invocations",
        "pdo.provider.runtime.protocol_errors",
        "pdo.provider.verifications",
        "pdo.provider.credential.operations",
    }
)
PROVIDER_HISTOGRAM_NAMES = frozenset(
    {
        "pdo.provider.resolution.duration_ms",
        "pdo.provider.runtime.ttft_ms",
        "pdo.provider.runtime.total_ms",
        "pdo.provider.runtime.cancel_ack_ms",
        "pdo.provider.catalog.compose_ms",
    }
)
PROVIDER_RECORD_NAMES = frozenset(
    {
        "provider.catalog.loaded",
        "provider.target_policy.changed",
        "provider.service_role.assigned",
        "provider.connection.changed",
        "provider.verification.recorded",
        "provider.runtime.terminal",
        "provider.subscription.action_terminal",
        "provider.credential.rotated",
    }
)

_TRACE_ATTRIBUTE_KEYS = frozenset(
    {
        "provider.capability",
        "provider.provider_id",
        "provider.service_id",
        "provider.model_id",
        "provider.variant_id",
        "provider.voice_id",
        "provider.adapter_id",
        "provider.connection_kind",
        "provider.role_id",
        "provider.transport",
        "provider.result",
        "provider.reason_code",
        "provider.phase",
        "provider.purpose",
        "provider.harness_id",
        "provider.adapter_hash_present",
        "provider.runtime_revision_present",
        "provider.connection_revision_present",
        "provider.catalog_revision_present",
        "provider.policy_revision_present",
        "provider.enabled",
        "provider.count",
        "provider.duration_ms",
    }
)
_METRIC_ATTRIBUTE_KEYS = frozenset(
    {
        "provider.capability",
        "provider.provider_id",
        "provider.service_id",
        "provider.role_id",
        "provider.transport",
        "provider.result",
        "provider.reason_code",
    }
)
_SAFE_VALUE = re.compile(r"^[^\x00-\x1f\x7f]+$")
_MAX_ATTRIBUTE_LENGTH = 256
_MAX_MILLISECONDS = 86_400_000.0

provider_observability_logger = logging.getLogger("pdo.provider")


@dataclass(frozen=True, slots=True)
class _ProviderInstruments:
    counters: Mapping[str, Any]
    histograms: Mapping[str, Any]


def _provider_instruments() -> _ProviderInstruments:
    return _ProviderInstruments(
        counters={
            "pdo.provider.resolution.total": provider_resolution_counter(),
            "pdo.provider.service_role.resolution.total": (
                provider_service_role_resolution_counter()
            ),
            "pdo.provider.runtime.invocations": provider_runtime_invocations_counter(),
            "pdo.provider.runtime.protocol_errors": (provider_runtime_protocol_errors_counter()),
            "pdo.provider.verifications": provider_verifications_counter(),
            "pdo.provider.credential.operations": provider_credential_operations_counter(),
        },
        histograms={
            "pdo.provider.resolution.duration_ms": provider_resolution_duration_ms(),
            "pdo.provider.runtime.ttft_ms": provider_runtime_ttft_ms(),
            "pdo.provider.runtime.total_ms": provider_runtime_total_ms(),
            "pdo.provider.runtime.cancel_ack_ms": provider_runtime_cancel_ack_ms(),
            "pdo.provider.catalog.compose_ms": provider_catalog_compose_ms(),
        },
    )


def _bounded_attributes(
    attrs: Mapping[str, object] | None,
    *,
    metric: bool,
) -> dict[str, str | bool | int | float]:
    if attrs is None:
        return {}
    validated = validate_attrs(attrs)
    allowed = _METRIC_ATTRIBUTE_KEYS if metric else _TRACE_ATTRIBUTE_KEYS
    bounded: dict[str, str | bool | int | float] = {}
    for key, value in validated.items():
        if key not in allowed:
            raise ValueError(f"provider telemetry attribute {key!r} is not allowed")
        if isinstance(value, bool):
            bounded[key] = value
        elif isinstance(value, int):
            if abs(value) > 1_000_000:
                raise ValueError(f"provider telemetry integer {key!r} is out of bounds")
            bounded[key] = value
        elif isinstance(value, float):
            if not math.isfinite(value) or abs(value) > _MAX_MILLISECONDS:
                raise ValueError(f"provider telemetry number {key!r} is out of bounds")
            bounded[key] = value
        elif isinstance(value, str):
            normalized = value.strip()
            if (
                not normalized
                or len(normalized) > _MAX_ATTRIBUTE_LENGTH
                or _SAFE_VALUE.fullmatch(normalized) is None
            ):
                raise ValueError(f"provider telemetry string {key!r} is out of bounds")
            bounded[key] = normalized
        else:
            raise TypeError(f"provider telemetry attribute {key!r} must be scalar")
    return bounded


@contextmanager
def provider_span(
    name: str,
    attrs: Mapping[str, object] | None = None,
) -> Iterator[Span]:
    if name not in PROVIDER_SPAN_NAMES:
        raise ValueError(f"unknown provider span {name!r}")
    bounded = _bounded_attributes(attrs, metric=False)
    with get_tracer().start_as_current_span(
        name,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        for key, value in bounded.items():
            span.set_attribute(key, value)
        try:
            yield span
        except BaseException:
            span.set_status(Status(StatusCode.ERROR))
            raise


def set_provider_span_result(
    span: Span,
    *,
    result: str,
    reason_code: str | None = None,
) -> None:
    attrs: dict[str, object] = {"provider.result": result}
    if reason_code is not None:
        attrs["provider.reason_code"] = reason_code
    for key, value in _bounded_attributes(attrs, metric=False).items():
        span.set_attribute(key, value)
    if result in {"failed", "rejected", "cancelled", "error", "protocol_error"}:
        span.set_status(Status(StatusCode.ERROR))
    else:
        span.set_status(Status(StatusCode.OK))


def add_provider_counter(
    name: str,
    value: int = 1,
    attrs: Mapping[str, object] | None = None,
) -> None:
    if name not in PROVIDER_COUNTER_NAMES:
        raise ValueError(f"unknown provider counter {name!r}")
    if value <= 0 or value > 1_000_000:
        raise ValueError("provider counter increments must be positive and bounded")
    instrument = _provider_instruments().counters[name]
    if instrument is not None:
        instrument.add(value, _bounded_attributes(attrs, metric=True))


def record_provider_histogram(
    name: str,
    value_ms: float,
    attrs: Mapping[str, object] | None = None,
) -> None:
    if name not in PROVIDER_HISTOGRAM_NAMES:
        raise ValueError(f"unknown provider histogram {name!r}")
    value = float(value_ms)
    if not math.isfinite(value) or value < 0 or value > _MAX_MILLISECONDS:
        raise ValueError("provider latency must be a finite bounded millisecond value")
    instrument = _provider_instruments().histograms[name]
    if instrument is not None:
        instrument.record(value, _bounded_attributes(attrs, metric=True))


def emit_provider_record(
    name: str,
    attrs: Mapping[str, object] | None = None,
) -> None:
    if name not in PROVIDER_RECORD_NAMES:
        raise ValueError(f"unknown provider record {name!r}")
    bounded = _bounded_attributes(attrs, metric=False)
    provider_observability_logger.info(
        name,
        extra={
            "provider_observability": {
                "event": name,
                "attributes": bounded,
            }
        },
    )
