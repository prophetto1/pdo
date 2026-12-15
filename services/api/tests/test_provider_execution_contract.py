from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.provider_catalog import ProviderCatalogService
from app.provider_execution import (
    DeterministicFakeProviderExecutionService,
    ProviderEventValidator,
    ProviderFinishEvent,
    ProviderMessage,
    ProviderProtocolError,
    ProviderReadyEvent,
    ProviderTextDeltaEvent,
    ProviderToolCallEvent,
    ProviderTurnRequest,
    ProviderUsageEvent,
    provider_event_dict,
)
from app.provider_connections import ProviderConnection
from app.provider_resolution import (
    CredentialBrokerAuthorizationToken,
    ResolvedLlmExecutionPlan,
)
from app.provider_runtime import (
    NodeProviderExecutionService,
    PROVIDER_LLM_CATALOG,
    PROVIDER_RUNTIME_SOURCE_MANIFEST,
    provider_runtime_preflight,
)
from app.schemas.provider_catalog import validate_catalog_artifact_path
from app.schemas.provider_connections import LlmTarget
from app.runtime.provider_process import ProviderProcessRequest


@pytest.mark.parametrize("output_tokens_required", [2, 14])
def test_operator_target_probe_uses_the_exact_runtime_stream_without_retaining_text(
    monkeypatch: pytest.MonkeyPatch,
    output_tokens_required: int,
) -> None:
    class CredentialView:
        @staticmethod
        def require(field_id: str) -> str:
            assert field_id == "api_key"
            return "fixture-secret"

    class Broker:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        async def with_secret_async(self, _binding: object, consumer) -> None:
            await consumer(CredentialView())

    class Supervisor:
        async def stream(self, request: ProviderProcessRequest):
            yield ProviderReadyEvent("pi_probe", 0)
            if request.max_output_tokens < output_tokens_required:
                yield ProviderUsageEvent("pi_probe", 1, 19, request.max_output_tokens)
                yield ProviderFinishEvent("pi_probe", 2, "length")
                return
            yield ProviderTextDeltaEvent("pi_probe", 1, "never retain this")
            yield ProviderFinishEvent("pi_probe", 2, "completed")

        async def cancel(self, _invocation_public_id: str, _reason: str) -> None:
            raise AssertionError("successful verification must not cancel the process")

    target = LlmTarget(
        capability="llm",
        provider_id="openai",
        model_id="gpt-5",
        variant_id="low",
    )
    fixtures = Path(__file__).resolve().parents[3] / "packages/provider-catalog/test/fixtures"
    fixture_catalog = ProviderCatalogService(
        llm_catalog=validate_catalog_artifact_path(fixtures / "llm-catalog.v1.json"),
        llm_runtime=validate_catalog_artifact_path(fixtures / "llm-runtime.v1.json"),
    )
    descriptor = fixture_catalog.get_target(target)
    adapter = descriptor.adapters[0]
    now = datetime.now(UTC)
    connection = ProviderConnection(
        internal_id=None,
        public_id="pc_0123456789abcdef0123456789abcdef",
        organization_id="11111111-1111-1111-1111-111111111111",
        label="Probe fixture",
        provider_id="openai",
        connection_kind="api",
        auth_method_id="openai.api-key",
        capabilities=frozenset({"llm"}),
        endpoint_profile_id="openai.official",
        runtime_profile_id=None,
        enabled=True,
        status="disconnected",
        last_error_code=None,
        credential_expires_at=None,
        version=2,
        created_by_user_id="22222222-2222-2222-2222-222222222222",
        updated_by_user_id="22222222-2222-2222-2222-222222222222",
        created_at=now,
        updated_at=now,
        secret_present=True,
    )
    service = NodeProviderExecutionService(
        crypto=cast(Any, None),
        connections=cast(Any, None),
        catalog=fixture_catalog,
        supervisor=cast(Any, Supervisor()),
    )
    monkeypatch.setattr("app.provider_runtime.ProviderCredentialBroker", Broker)
    monkeypatch.setattr(
        service,
        "_probe_credential_record",
        lambda _connection, _target: SimpleNamespace(binding=object()),
    )
    result = asyncio.run(
        service.verify_target(
            connection=connection,
            descriptor=descriptor,
            adapter=adapter,
            cancellation=asyncio.Event(),
        )
    )

    assert result.passed is True
    assert result.safe_error_code is None
    assert result.metrics["stream_chunk_count"] == 1
    assert "first_token_latency_ms" in result.metrics
    assert "end_to_end_latency_ms" in result.metrics
    assert "text" not in json.dumps(result.metrics).casefold()


def test_attended_llm_probe_proves_two_turns_cancel_and_cleanup_without_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CredentialView:
        @staticmethod
        def require(field_id: str) -> str:
            assert field_id == "api_key"
            return "fixture-secret"

    class Broker:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        async def with_secret_async(self, _binding: object, consumer) -> None:
            await consumer(CredentialView())

    class Supervisor:
        def __init__(self) -> None:
            self.calls = 0
            self.cancelled: set[str] = set()

        async def stream(self, request: ProviderTurnRequest):
            self.calls += 1
            invocation_id = request.invocation_public_id
            yield ProviderReadyEvent(invocation_id, 0)
            if self.calls <= 2:
                yield ProviderTextDeltaEvent(invocation_id, 1, "never retain this")
                yield ProviderFinishEvent(invocation_id, 2, "completed")
                return
            await asyncio.sleep(0)
            assert invocation_id in self.cancelled
            yield ProviderFinishEvent(invocation_id, 1, "cancelled")

        async def cancel(self, invocation_public_id: str, reason: str) -> None:
            assert reason == "operator"
            self.cancelled.add(invocation_public_id)

        async def active_invocation_ids(self) -> tuple[str, ...]:
            return ()

    target = LlmTarget(
        capability="llm",
        provider_id="openai",
        model_id="gpt-5",
        variant_id="low",
    )
    fixtures = Path(__file__).resolve().parents[3] / "packages/provider-catalog/test/fixtures"
    fixture_catalog = ProviderCatalogService(
        llm_catalog=validate_catalog_artifact_path(fixtures / "llm-catalog.v1.json"),
        llm_runtime=validate_catalog_artifact_path(fixtures / "llm-runtime.v1.json"),
    )
    descriptor = fixture_catalog.get_target(target)
    adapter = descriptor.adapters[0]
    now = datetime.now(UTC)
    connection = ProviderConnection(
        internal_id=None,
        public_id="pc_0123456789abcdef0123456789abcdef",
        organization_id="11111111-1111-1111-1111-111111111111",
        label="Probe fixture",
        provider_id="openai",
        connection_kind="api",
        auth_method_id="openai.api-key",
        capabilities=frozenset({"llm"}),
        endpoint_profile_id="openai.official",
        runtime_profile_id=None,
        enabled=True,
        status="connected",
        last_error_code=None,
        credential_expires_at=None,
        version=2,
        created_by_user_id="22222222-2222-2222-2222-222222222222",
        updated_by_user_id="22222222-2222-2222-2222-222222222222",
        created_at=now,
        updated_at=now,
        secret_present=True,
    )
    supervisor = Supervisor()
    service = NodeProviderExecutionService(
        crypto=cast(Any, None),
        connections=cast(Any, None),
        catalog=cast(Any, SimpleNamespace(composition_revision=lambda: "fixture-catalog-v1")),
        supervisor=cast(Any, supervisor),
    )
    monkeypatch.setattr("app.provider_runtime.ProviderCredentialBroker", Broker)
    monkeypatch.setattr(
        service,
        "_probe_credential_record",
        lambda _connection, _target: SimpleNamespace(binding=object()),
    )
    monkeypatch.setattr(
        service,
        "_process_request",
        lambda _plan, turn, **_kwargs: turn,
    )

    result = asyncio.run(
        service.verify_voice_target(
            connection=connection,
            descriptor=descriptor,
            adapter=adapter,
            cancellation=asyncio.Event(),
        )
    )

    assert result.passed is True
    assert result.safe_error_code is None
    assert result.metrics["session_affinity_ok"] is True
    assert result.metrics["session_affinity_turns"] == 2
    assert result.metrics["cleanup_ok"] is True
    assert result.metrics["cancellation_latency_ms"] <= 1_000
    assert "retain" not in json.dumps(result.metrics).casefold()
    assert supervisor.calls == 3


def test_node_bridge_disconnect_cannot_deadlock_on_a_saturated_event_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CredentialView:
        @staticmethod
        def require(field_id: str) -> str:
            assert field_id == "api_key"
            return "fixture-secret"

    class Broker:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        async def with_secret_async(self, _binding: object, consumer) -> None:
            await consumer(CredentialView())

    class SaturatingSupervisor:
        def __init__(self) -> None:
            self.saturated = asyncio.Event()
            self.cancelled: list[tuple[str, str]] = []

        async def stream(self, request: object):
            del request
            yield ProviderReadyEvent("pi_saturated", 0)
            for sequence in range(1, 80):
                if sequence == 33:
                    self.saturated.set()
                yield ProviderTextDeltaEvent("pi_saturated", sequence, "x")

        async def cancel(self, invocation_public_id: str, reason: str) -> None:
            self.cancelled.append((invocation_public_id, reason))

    supervisor = SaturatingSupervisor()
    service = NodeProviderExecutionService(
        crypto=cast(Any, None),
        connections=cast(Any, None),
        catalog=cast(Any, None),
        supervisor=cast(Any, supervisor),
    )
    monkeypatch.setattr("app.provider_runtime.ProviderCredentialBroker", Broker)
    monkeypatch.setattr(
        service,
        "_credential_record",
        lambda _plan: SimpleNamespace(binding=object()),
    )
    monkeypatch.setattr(
        service,
        "_process_request",
        lambda *_args, **_kwargs: object(),
    )

    async def scenario() -> None:
        plan = cast(
            ResolvedLlmExecutionPlan,
            SimpleNamespace(credential_authorization=CredentialBrokerAuthorizationToken("fixture")),
        )
        stream = service.stream(plan, _turn("pi_saturated"))
        assert isinstance(await anext(stream), ProviderReadyEvent)
        await asyncio.wait_for(supervisor.saturated.wait(), timeout=1)
        await asyncio.wait_for(stream.aclose(), timeout=1)

    asyncio.run(scenario())
    assert supervisor.cancelled == [("pi_saturated", "disconnect")]


def _plan() -> ResolvedLlmExecutionPlan:
    return cast(ResolvedLlmExecutionPlan, object())


def _turn(invocation_id: str = "pi_fixture") -> ProviderTurnRequest:
    return ProviderTurnRequest(
        invocation_public_id=invocation_id,
        messages=(ProviderMessage(role="user", content="Say hello."),),
        max_output_tokens=64,
    )


def test_fake_stream_uses_the_finite_versioned_ordered_event_contract() -> None:
    async def scenario():
        service = DeterministicFakeProviderExecutionService(("Hello", " there."))
        return [event async for event in service.stream(_plan(), _turn())]

    events = asyncio.run(scenario())
    assert [event.type for event in events] == [
        "ready",
        "text_delta",
        "text_delta",
        "usage",
        "finish",
    ]
    assert [event.sequence for event in events] == list(range(len(events)))
    assert "".join(event.text for event in events if isinstance(event, ProviderTextDeltaEvent)) == (
        "Hello there."
    )
    assert isinstance(events[-2], ProviderUsageEvent)
    assert isinstance(events[-1], ProviderFinishEvent)
    assert events[-1].reason == "completed"
    wire = [provider_event_dict(event) for event in events]
    assert all(event["schema_version"] == "pdo.provider-event.v1" for event in wire)
    assert json.loads(json.dumps(wire)) == wire
    assert "credential" not in json.dumps(wire).casefold()


def test_fake_stream_cancels_at_the_next_event_boundary_without_polling() -> None:
    async def scenario():
        service = DeterministicFakeProviderExecutionService(("first", "second"))
        stream = service.stream(_plan(), _turn("pi_cancel"))
        ready = await anext(stream)
        await service.cancel("pi_cancel", "user_cancelled")
        remaining = [event async for event in stream]
        return ready, remaining

    ready, remaining = asyncio.run(scenario())
    assert isinstance(ready, ProviderReadyEvent)
    assert len(remaining) == 1
    assert isinstance(remaining[0], ProviderFinishEvent)
    assert remaining[0].reason == "cancelled"
    assert remaining[0].sequence == 1


def test_validator_rejects_wrong_order_identity_and_events_after_terminal() -> None:
    validator = ProviderEventValidator("pi_contract")
    with pytest.raises(ProviderProtocolError) as ready_required:
        validator.accept(ProviderTextDeltaEvent("pi_contract", 0, "no"))
    assert ready_required.value.code == "provider.protocol.ready_required"

    validator = ProviderEventValidator("pi_contract")
    validator.accept(ProviderReadyEvent("pi_contract", 0))
    with pytest.raises(ProviderProtocolError) as wrong_identity:
        validator.accept(ProviderTextDeltaEvent("pi_other", 1, "no"))
    assert wrong_identity.value.code == "provider.protocol.invocation_mismatch"

    validator.accept(ProviderFinishEvent("pi_contract", 1, "completed"))
    with pytest.raises(ProviderProtocolError) as after_terminal:
        validator.accept(ProviderFinishEvent("pi_contract", 2, "completed"))
    assert after_terminal.value.code == "provider.protocol.event_after_terminal"


def test_tool_calls_require_bounded_object_json_and_remain_provider_events() -> None:
    event = ProviderToolCallEvent(
        invocation_public_id="pi_tool",
        sequence=1,
        call_public_id="call_1",
        tool_name="lookup",
        arguments_json='{"query":"PDO"}',
    )
    assert provider_event_dict(event)["arguments_json"] == '{"query":"PDO"}'
    with pytest.raises(ValueError):
        ProviderToolCallEvent(
            invocation_public_id="pi_tool",
            sequence=1,
            call_public_id="call_1",
            tool_name="lookup",
            arguments_json="[]",
        )


def test_request_and_event_bounds_are_fail_closed() -> None:
    with pytest.raises(ValueError):
        ProviderTurnRequest(
            invocation_public_id="bad id",
            messages=(ProviderMessage(role="user", content="hello"),),
        )
    with pytest.raises(ValueError):
        ProviderTextDeltaEvent("pi_valid", 0, "")
    with pytest.raises(ValueError):
        ProviderUsageEvent("pi_valid", 0, -1, 1)


def _report_node_22(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.provider_runtime.subprocess.run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["node", "--version"],
            returncode=0,
            stdout="v22.22.0\n",
            stderr="",
        ),
    )


def test_repository_provider_artifact_pins_pass_launcher_preflight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _report_node_22(monkeypatch)
    result = provider_runtime_preflight()

    assert result.available is True
    assert result.reason_code is None
    assert result.runtime_sha256 is not None


@pytest.mark.parametrize(
    ("source", "argument", "reason_code"),
    [
        (
            PROVIDER_RUNTIME_SOURCE_MANIFEST,
            "source_manifest",
            "provider.runtime_source_manifest_hash_mismatch",
        ),
        (PROVIDER_LLM_CATALOG, "llm_catalog", "provider.catalog_hash_mismatch"),
    ],
)
def test_launcher_preflight_rejects_artifact_pin_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: Path,
    argument: str,
    reason_code: str,
) -> None:
    _report_node_22(monkeypatch)
    changed = tmp_path / source.name
    changed.write_bytes(source.read_bytes() + b"\n")

    result = provider_runtime_preflight(**{argument: changed})

    assert result.available is False
    assert result.reason_code == reason_code


def test_api_image_declares_the_reviewed_node_22_provider_package_boundary() -> None:
    dockerfile = (
        Path(__file__).resolve().parents[3] / "services" / "api" / "Dockerfile"
    ).read_text(encoding="utf-8")
    builder, runtime = dockerfile.split("FROM python:3.11-slim-bookworm", maxsplit=1)

    assert builder.startswith("FROM node:22-bookworm-slim AS provider-build")
    assert "corepack prepare pnpm@10.16.1 --activate" in builder
    assert "node scripts/check-provider-runtime-custody.mjs" in builder
    assert "third_party/models-dev/LICENSE" in builder
    assert "third_party/opencode/LICENSE" in builder
    assert "COPY --from=provider-build /usr/local/bin/node /usr/local/bin/node" in runtime
    assert "PDO_PROVIDER_NODE_EXECUTABLE=/usr/local/bin/node" in runtime
    assert "libatomic1" in runtime
    assert "/app/packages/provider-catalog/generated" in runtime
    assert "/app/packages/provider-runtime/dist" in runtime
    assert "pnpm install" not in runtime
