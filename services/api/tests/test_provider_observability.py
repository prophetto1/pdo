from __future__ import annotations

import logging

import pytest

from app.provider_observability import (
    PROVIDER_COUNTER_NAMES,
    PROVIDER_HISTOGRAM_NAMES,
    PROVIDER_RECORD_NAMES,
    PROVIDER_SPAN_NAMES,
    _bounded_attributes,
    add_provider_counter,
    emit_provider_record,
    provider_observability_logger,
    provider_span,
    record_provider_histogram,
    set_provider_span_result,
)


def test_provider_observability_names_match_the_closed_plan_contract() -> None:
    assert PROVIDER_SPAN_NAMES == {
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
    assert PROVIDER_COUNTER_NAMES == {
        "pdo.provider.resolution.total",
        "pdo.provider.service_role.resolution.total",
        "pdo.provider.runtime.invocations",
        "pdo.provider.runtime.protocol_errors",
        "pdo.provider.verifications",
        "pdo.provider.credential.operations",
    }
    assert PROVIDER_HISTOGRAM_NAMES == {
        "pdo.provider.resolution.duration_ms",
        "pdo.provider.runtime.ttft_ms",
        "pdo.provider.runtime.total_ms",
        "pdo.provider.runtime.cancel_ack_ms",
        "pdo.provider.catalog.compose_ms",
    }
    assert PROVIDER_RECORD_NAMES == {
        "provider.catalog.loaded",
        "provider.target_policy.changed",
        "provider.service_role.assigned",
        "provider.connection.changed",
        "provider.verification.recorded",
        "provider.runtime.terminal",
        "provider.subscription.action_terminal",
        "provider.credential.rotated",
    }


def test_provider_metrics_reject_high_cardinality_and_content_attributes() -> None:
    for attrs in (
        {"provider.model_id": "gpt-5.4"},
        {"provider.catalog_revision_present": True},
        {"connection_public_id": "pc_example"},
        {"provider.provider_id": {"token": "secret"}},
    ):
        with pytest.raises((ValueError, TypeError)):
            _bounded_attributes(attrs, metric=True)


def test_provider_trace_attributes_are_scalar_bounded_and_content_free() -> None:
    assert _bounded_attributes(
        {
            "provider.capability": "llm",
            "provider.provider_id": "openai",
            "provider.model_id": "gpt-5.4",
            "provider.runtime_revision_present": True,
            "provider.result": "ok",
        },
        metric=False,
    ) == {
        "provider.capability": "llm",
        "provider.provider_id": "openai",
        "provider.model_id": "gpt-5.4",
        "provider.runtime_revision_present": True,
        "provider.result": "ok",
    }
    for attrs in (
        {"provider.prompt": "do something"},
        {"provider.model_id": "line one\nline two"},
        {"provider.duration_ms": float("inf")},
        {"provider.count": 1_000_001},
    ):
        with pytest.raises((ValueError, TypeError)):
            _bounded_attributes(attrs, metric=False)


def test_provider_span_metric_and_record_helpers_emit_only_closed_names(caplog, monkeypatch) -> None:
    # Earlier app-configuration tests can disable existing loggers globally.
    # Restore this closed provider logger for the isolated capture assertion.
    monkeypatch.setattr(provider_observability_logger, "disabled", False)
    monkeypatch.setattr(provider_observability_logger, "propagate", True)
    with provider_span(
        "provider.catalog.compose",
        {"provider.capability": "llm"},
    ) as span:
        set_provider_span_result(span, result="ok")
    add_provider_counter(
        "pdo.provider.resolution.total",
        attrs={"provider.capability": "llm", "provider.result": "ok"},
    )
    record_provider_histogram(
        "pdo.provider.catalog.compose_ms",
        1.25,
        attrs={"provider.capability": "llm", "provider.result": "ok"},
    )
    with caplog.at_level(logging.INFO, logger="pdo.provider"):
        emit_provider_record(
            "provider.catalog.loaded",
            {"provider.capability": "llm", "provider.count": 1},
        )
    record = next(item for item in caplog.records if item.message == "provider.catalog.loaded")
    assert record.provider_observability == {
        "event": "provider.catalog.loaded",
        "attributes": {"provider.capability": "llm", "provider.count": 1},
    }

    with pytest.raises(ValueError, match="unknown provider"):
        emit_provider_record("provider.unknown", {})
