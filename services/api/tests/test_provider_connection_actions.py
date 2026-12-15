from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
import sys

import pytest

from app.provider_actions import InMemoryProviderActionStore, ProviderConnectionActionService
from app.provider_catalog import ProviderCatalogService
from app.provider_connections import ProviderConnection
from app.provider_execution import ProviderFinishEvent, ProviderReadyEvent, ProviderTextDeltaEvent
from app.runtime.subscription_process import (
    SubscriptionProviderActionRunner,
    SubscriptionRuntimeSupervisor,
)
from app.schemas.provider_catalog import validate_catalog_artifact_path
from app.schemas.provider_connections import (
    LlmTarget,
    ProviderConnectionActionCancel,
    ProviderConnectionActionCreate,
)
from app.settings import Settings
from app.subscription_runtimes import SubscriptionRuntimeRegistry


ORG = "11111111-1111-1111-1111-111111111111"
ACTOR = "22222222-2222-2222-2222-222222222222"
CONNECTION = "pc_0123456789abcdef0123456789abcdef"


class _Connections:
    def __init__(self, connection: ProviderConnection):
        self.connection = connection

    def get(self, organization_id: str, public_id: str):
        if (
            organization_id == self.connection.organization_id
            and public_id == self.connection.public_id
        ):
            return self.connection
        return None


def _connection() -> ProviderConnection:
    now = datetime.now(UTC)
    return ProviderConnection(
        internal_id=None,
        public_id=CONNECTION,
        organization_id=ORG,
        label="Codex subscription",
        provider_id="openai",
        connection_kind="subscription_runtime",
        auth_method_id="openai.codex-subscription",
        capabilities=frozenset({"llm"}),
        endpoint_profile_id=None,
        runtime_profile_id="openai.codex-v1",
        enabled=True,
        status="disconnected",
        last_error_code=None,
        credential_expires_at=None,
        version=4,
        created_by_user_id=ACTOR,
        updated_by_user_id=ACTOR,
        created_at=now,
        updated_at=now,
        secret_present=False,
    )


def _write_action_stub(path: Path, *, wait_for_cancel: bool = False) -> None:
    path.write_text(
        "\n".join(
            [
                "from __future__ import annotations",
                "import sys, time",
                "args = sys.argv[1:]",
                "if '--version' in args:",
                "    print('codex-cli 0.147.0')",
                "    raise SystemExit(0)",
                *(["time.sleep(30)"] if wait_for_cancel else []),
                "print('official runtime action complete')",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def _service(tmp_path: Path, *, wait_for_cancel: bool = False):
    stub = tmp_path / "official_runtime.py"
    _write_action_stub(stub, wait_for_cancel=wait_for_cancel)
    registry = SubscriptionRuntimeRegistry(
        Settings(
            PDO_PROVIDER_CODEX_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_CODEX_SUBSCRIPTION_EXECUTABLE=sys.executable,
        )
    )
    supervisor = SubscriptionRuntimeSupervisor(
        registry,
        timeout_seconds=2 if wait_for_cancel else 10,
        cancel_grace_seconds=0.2,
        test_entrypoints={"openai.codex-v1": stub},
    )
    store = InMemoryProviderActionStore()
    runner = SubscriptionProviderActionRunner(
        connections=_Connections(_connection()),
        supervisor=supervisor,
    )
    return ProviderConnectionActionService(store, runner=runner), store, supervisor


def test_attended_login_is_ordered_event_driven_and_contains_only_safe_codes(tmp_path) -> None:
    async def scenario() -> None:
        service, store, supervisor = _service(tmp_path)
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=CONNECTION,
            request=ProviderConnectionActionCreate(action="login", expected_version=4),
            runtime_revision="pdo.subscription-profile.v1",
            policy_revision="policy-v1",
        )
        await service.wait_for_owned_action(action.public_id)
        events = [event async for event in service.events(ORG, action.public_id, 0)]
        assert [event.event_type for event in events] == [
            "accepted",
            "started",
            "awaiting_user",
            "succeeded",
        ]
        assert all("url" not in str(dict(event.payload)).casefold() for event in events)
        assert all("token" not in str(dict(event.payload)).casefold() for event in events)
        final = store.get(ORG, action.public_id)
        assert final is not None and final.status == "succeeded"
        await supervisor.shutdown()

    asyncio.run(scenario())


def test_subscription_target_verification_uses_owned_stream_and_drops_probe_session(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _service_value, _store, supervisor = _service(tmp_path)
    profile = supervisor.profile("openai.codex-v1")
    assert profile is not None
    target = LlmTarget(
        capability="llm",
        provider_id="openai",
        model_id="gpt-5.4",
        variant_id="low",
    )
    fixtures = Path(__file__).resolve().parents[3] / "packages/provider-catalog/test/fixtures"
    catalog = ProviderCatalogService(
        llm_catalog=validate_catalog_artifact_path(fixtures / "llm-catalog.v1.json"),
        llm_runtime=validate_catalog_artifact_path(fixtures / "llm-runtime.v1.json"),
    )
    descriptor = catalog.get_target(target)
    adapter = next(item for item in descriptor.adapters if item.adapter_id == profile.adapter_id)

    async def stream(scope, plan, turn):
        yield ProviderReadyEvent(turn.invocation_public_id, 0)
        yield ProviderTextDeltaEvent(turn.invocation_public_id, 1, "not retained")
        yield ProviderFinishEvent(turn.invocation_public_id, 2, "completed")

    monkeypatch.setattr(supervisor, "stream", stream)

    async def scenario() -> None:
        result = await supervisor.verify_target(
            connection=replace(_connection(), status="connected"),
            descriptor=descriptor,
            adapter=adapter,
            catalog_composition_revision="fixture-catalog-v1",
            cancellation=asyncio.Event(),
        )
        assert result.passed is True
        assert result.safe_error_code is None
        assert result.metrics["stream_chunk_count"] == 1
        assert supervisor._sessions == {}
        await supervisor.shutdown()

    asyncio.run(scenario())


def test_logout_uses_same_owned_runtime_without_receiving_a_credential(tmp_path) -> None:
    async def scenario() -> None:
        service, _store, supervisor = _service(tmp_path)
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=CONNECTION,
            request=ProviderConnectionActionCreate(action="logout", expected_version=4),
            runtime_revision="pdo.subscription-profile.v1",
            policy_revision="policy-v1",
        )
        await service.wait_for_owned_action(action.public_id)
        events = [event async for event in service.events(ORG, action.public_id, 0)]
        assert [event.event_type for event in events] == ["accepted", "started", "succeeded"]
        await supervisor.shutdown()

    asyncio.run(scenario())


def test_connection_version_and_organization_binding_fail_closed(tmp_path) -> None:
    async def scenario() -> None:
        service, store, supervisor = _service(tmp_path)
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=CONNECTION,
            request=ProviderConnectionActionCreate(action="logout", expected_version=3),
            runtime_revision="pdo.subscription-profile.v1",
            policy_revision="policy-v1",
        )
        await service.wait_for_owned_action(action.public_id)
        final = store.get(ORG, action.public_id)
        assert final is not None
        assert final.status == "failed"
        assert final.failure_code == "provider.subscription_connection_stale"
        await supervisor.shutdown()

    asyncio.run(scenario())


def test_attended_action_cancellation_reaps_the_official_child(tmp_path) -> None:
    async def scenario() -> None:
        service, store, supervisor = _service(tmp_path, wait_for_cancel=True)
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=CONNECTION,
            request=ProviderConnectionActionCreate(action="login", expected_version=4),
            runtime_revision="pdo.subscription-profile.v1",
            policy_revision="policy-v1",
        )
        async for event in service.events(ORG, action.public_id, 0):
            if event.event_type == "awaiting_user":
                break
        else:
            raise AssertionError("attended action never reached its event boundary")
        current = store.get(ORG, action.public_id)
        assert current is not None
        await service.cancel(
            organization_id=ORG,
            actor_user_id=ACTOR,
            action_public_id=action.public_id,
            request=ProviderConnectionActionCancel(
                expected_version=current.version,
                reason_code="operator.cancelled",
            ),
        )
        await service.wait_for_owned_action(action.public_id)
        final = store.get(ORG, action.public_id)
        assert final is not None and final.status == "cancelled"
        assert await supervisor.active_invocation_ids() == ()

    asyncio.run(scenario())
