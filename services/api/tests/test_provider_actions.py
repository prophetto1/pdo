from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import sys

import pytest
from pydantic import ValidationError

from app.provider_actions import (
    ActiveProviderActionError,
    ActionPayloadError,
    ActionVersionError,
    InMemoryProviderActionStore,
    ProviderConnectionActionService,
    ProviderTargetVerificationActionRunner,
    TargetProbeResult,
)
from app.provider_connections import ProviderConnection
from app.provider_resolution import policy_revision
from app.schemas.provider_connections import (
    CatalogTargetPolicyUpdate,
    LlmTarget,
    ProviderConnectionActionCancel,
    ProviderConnectionActionCreate,
    ProviderConnectionCreate,
    ProviderCredentialReplace,
)
from app.settings import Settings
from app.subscription_runtimes import SubscriptionRuntimeRegistry
from app.voice_verification import VoiceVerificationProducer
from provider_fakes import ProviderApiFixture


ORG = "11111111-1111-1111-1111-111111111111"
ACTOR = "22222222-2222-2222-2222-222222222222"
CONNECTION = "pc_0123456789abcdef0123456789abcdef"


def _verify_request() -> ProviderConnectionActionCreate:
    return ProviderConnectionActionCreate(
        action="verify",
        expected_version=4,
        capability="llm",
        target=LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5.4",
        ),
        verification_kind="runtime",
    )


def test_action_request_shape_is_closed_and_target_specific() -> None:
    _verify_request()
    with pytest.raises(ValidationError):
        ProviderConnectionActionCreate(action="verify", expected_version=1)
    with pytest.raises(ValidationError):
        ProviderConnectionActionCreate(
            action="login",
            expected_version=1,
            capability="llm",
        )
    with pytest.raises(ValidationError):
        ProviderConnectionActionCreate(
            action="verify",
            expected_version=1,
            capability="tts",
            target=LlmTarget(capability="llm", provider_id="openai", model_id="gpt-5.4"),
            verification_kind="runtime",
        )


def test_events_are_ordered_persisted_resumable_and_terminal_without_polling() -> None:
    async def scenario() -> None:
        store = InMemoryProviderActionStore()

        async def runner(action, emit, cancelled):
            assert not cancelled.is_set()
            await emit("started", {"phase": "connecting"})
            await emit("progress", {"phase": "stream", "percent": 50})
            await emit("succeeded", {"result_code": "provider.verified"})

        service = ProviderConnectionActionService(store, runner=runner)
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=CONNECTION,
            request=_verify_request(),
            runtime_revision="runtime-v1",
            policy_revision="policy-v1",
        )
        await service.wait_for_owned_action(action.public_id)

        events = [event async for event in service.events(ORG, action.public_id, after_sequence=0)]
        assert [event.sequence for event in events] == [1, 2, 3, 4]
        assert [event.event_type for event in events] == [
            "accepted",
            "started",
            "progress",
            "succeeded",
        ]

        resumed = [event async for event in service.events(ORG, action.public_id, after_sequence=2)]
        assert [event.sequence for event in resumed] == [3, 4]

    asyncio.run(scenario())


def test_api_target_verification_connects_once_and_records_exact_runtime_then_voice_evidence() -> (
    None
):
    async def scenario() -> None:
        fixture = ProviderApiFixture()
        target = LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5",
            variant_id="low",
        )
        connection = fixture.connection_service.create(
            organization_id=ORG,
            actor_user_id=ACTOR,
            actor_role="owner",
            request=ProviderConnectionCreate(
                label="OpenAI verification fixture",
                provider_id="openai",
                connection_kind="api",
                auth_method_id="openai.api-key",
                capabilities=["llm"],
                endpoint_profile_id="openai.official",
                enabled=True,
            ),
        )
        connection = fixture.connection_service.replace_credential(
            organization_id=ORG,
            actor_user_id=ACTOR,
            actor_role="owner",
            public_id=connection.public_id,
            request=ProviderCredentialReplace(
                credential_schema_id="openai.api-key.v1",
                credential_schema_version=1,
                fields={"api_key": "never-return-this"},
                expected_version=connection.version,
            ),
        )
        policy = fixture.policy_service.set_enabled(
            organization_id=ORG,
            actor_user_id=ACTOR,
            request=CatalogTargetPolicyUpdate(
                target=target,
                enabled=True,
                expected_version=0,
            ),
        )

        calls: list[tuple[str, int]] = []

        async def probe(request, cancelled):
            assert not cancelled.is_set()
            calls.append((request.verification_kind, request.connection.version))
            return TargetProbeResult(
                passed=True,
                metrics={
                    "first_token_latency_ms": 18,
                    "end_to_end_latency_ms": 42,
                    "stream_chunk_count": 2,
                    "session_affinity_ok": True,
                    "cancellation_latency_ms": 9,
                },
                safe_error_code=None,
            )

        action_store = InMemoryProviderActionStore()
        runner = ProviderTargetVerificationActionRunner(
            connections=fixture.connections,
            connection_service=fixture.connection_service,
            catalog=fixture.catalog,
            policies=fixture.policies,
            verifications=fixture.verification_service,
            voice_verification=VoiceVerificationProducer(fixture.verification_service),
            probe=probe,
        )
        service = ProviderConnectionActionService(action_store, runner=runner)

        runtime_action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=connection.public_id,
            request=ProviderConnectionActionCreate(
                action="verify",
                expected_version=connection.version,
                capability="llm",
                target=target,
                verification_kind="runtime",
            ),
            runtime_revision=fixture.catalog.get_target(target).adapter.runtime_revision,
            policy_revision=policy_revision(policy),
        )
        await service.wait_for_owned_action(runtime_action.public_id)
        connected = fixture.connections.get(ORG, connection.public_id)
        assert connected is not None
        assert connected.status == "connected"
        assert connected.version == connection.version + 1
        assert connected.last_error_code is None
        assert fixture.readiness(connected, target).runtime_verified is True

        voice_action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=connected.public_id,
            request=ProviderConnectionActionCreate(
                action="verify",
                expected_version=connected.version,
                capability="llm",
                target=target,
                verification_kind="voice",
            ),
            runtime_revision=fixture.catalog.get_target(target).adapter.runtime_revision,
            policy_revision=policy_revision(policy),
        )
        await service.wait_for_owned_action(voice_action.public_id)
        still_connected = fixture.connections.get(ORG, connected.public_id)
        assert still_connected is not None
        assert still_connected.version == connected.version
        readiness = fixture.readiness(still_connected, target)
        assert readiness.runtime_verified is True
        assert readiness.voice_verified is True
        assert calls == [("runtime", connection.version), ("voice", connected.version)]

    asyncio.run(scenario())


def test_failed_api_target_verification_sets_bounded_error_and_cannot_leave_readiness() -> None:
    async def scenario() -> None:
        fixture = ProviderApiFixture()
        target = LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5",
            variant_id="low",
        )
        connection = fixture.connection_service.create(
            organization_id=ORG,
            actor_user_id=ACTOR,
            actor_role="owner",
            request=ProviderConnectionCreate(
                label="Invalid OpenAI verification fixture",
                provider_id="openai",
                connection_kind="api",
                auth_method_id="openai.api-key",
                capabilities=["llm"],
                endpoint_profile_id="openai.official",
                enabled=True,
            ),
        )
        connection = fixture.connection_service.replace_credential(
            organization_id=ORG,
            actor_user_id=ACTOR,
            actor_role="owner",
            public_id=connection.public_id,
            request=ProviderCredentialReplace(
                credential_schema_id="openai.api-key.v1",
                credential_schema_version=1,
                fields={"api_key": "still-never-return-this"},
                expected_version=connection.version,
            ),
        )
        policy = fixture.policy_service.set_enabled(
            organization_id=ORG,
            actor_user_id=ACTOR,
            request=CatalogTargetPolicyUpdate(
                target=target,
                enabled=True,
                expected_version=0,
            ),
        )

        async def probe(_request, _cancelled):
            return TargetProbeResult(
                passed=False,
                metrics={},
                safe_error_code="provider.authentication_failed",
            )

        action_store = InMemoryProviderActionStore()
        service = ProviderConnectionActionService(
            action_store,
            runner=ProviderTargetVerificationActionRunner(
                connections=fixture.connections,
                connection_service=fixture.connection_service,
                catalog=fixture.catalog,
                policies=fixture.policies,
                verifications=fixture.verification_service,
                voice_verification=VoiceVerificationProducer(fixture.verification_service),
                probe=probe,
            ),
        )
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=connection.public_id,
            request=ProviderConnectionActionCreate(
                action="verify",
                expected_version=connection.version,
                capability="llm",
                target=target,
                verification_kind="runtime",
            ),
            runtime_revision=fixture.catalog.get_target(target).adapter.runtime_revision,
            policy_revision=policy_revision(policy),
        )
        await service.wait_for_owned_action(action.public_id)
        current = fixture.connections.get(ORG, connection.public_id)
        assert current is not None
        assert current.status == "error"
        assert current.last_error_code == "provider.authentication_failed"
        assert current.version == connection.version + 1
        assert fixture.readiness(current, target).runtime_verified is False
        final = action_store.get(ORG, action.public_id)
        assert final is not None
        assert final.status == "failed"
        assert final.failure_code == "provider.authentication_failed"

    asyncio.run(scenario())


def test_failed_voice_probe_preserves_connected_runtime_evidence() -> None:
    async def scenario() -> None:
        fixture = ProviderApiFixture()
        target = LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5",
            variant_id="low",
        )
        connection = fixture.create_connected_connection(target)
        fixture.enable_and_verify(connection, target, voice=False)
        descriptor = fixture.catalog.get_target(target)
        policy = fixture.policies.get(ORG, descriptor.target_fingerprint)
        assert policy is not None

        async def probe(_request, _cancelled):
            return TargetProbeResult(
                passed=False,
                metrics={},
                safe_error_code="voice.attended_media_probe_required",
            )

        action_store = InMemoryProviderActionStore()
        service = ProviderConnectionActionService(
            action_store,
            runner=ProviderTargetVerificationActionRunner(
                connections=fixture.connections,
                connection_service=fixture.connection_service,
                catalog=fixture.catalog,
                policies=fixture.policies,
                verifications=fixture.verification_service,
                voice_verification=VoiceVerificationProducer(fixture.verification_service),
                probe=probe,
            ),
        )
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=connection.public_id,
            request=ProviderConnectionActionCreate(
                action="verify",
                expected_version=connection.version,
                capability="llm",
                target=target,
                verification_kind="voice",
            ),
            runtime_revision=descriptor.adapter.runtime_revision,  # type: ignore[union-attr]
            policy_revision=policy_revision(policy),
        )
        await service.wait_for_owned_action(action.public_id)

        current = fixture.connections.get(ORG, connection.public_id)
        assert current is not None
        assert current.status == "connected"
        assert current.last_error_code is None
        assert current.version == connection.version
        readiness = fixture.readiness(current, target)
        assert readiness.runtime_verified is True
        assert readiness.voice_verified is False
        final = action_store.get(ORG, action.public_id)
        assert final is not None
        assert final.status == "failed"
        assert final.failure_code == "voice.attended_media_probe_required"

    asyncio.run(scenario())


def test_runtime_cleanup_failure_returns_before_connection_or_readiness_mutation() -> None:
    async def scenario() -> None:
        fixture = ProviderApiFixture()
        target = LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5",
            variant_id="low",
        )
        connection = fixture.create_connected_connection(target)
        fixture.enable_and_verify(connection, target, voice=False)
        descriptor = fixture.catalog.get_target(target)
        policy = fixture.policies.get(ORG, descriptor.target_fingerprint)
        assert policy is not None
        records_before = fixture.verifications.list_all()

        async def probe(_request, _cancelled):
            return TargetProbeResult(
                passed=False,
                metrics={},
                safe_error_code="voice.runtime_cleanup_failed",
            )

        action_store = InMemoryProviderActionStore()
        service = ProviderConnectionActionService(
            action_store,
            runner=ProviderTargetVerificationActionRunner(
                connections=fixture.connections,
                connection_service=fixture.connection_service,
                catalog=fixture.catalog,
                policies=fixture.policies,
                verifications=fixture.verification_service,
                voice_verification=VoiceVerificationProducer(fixture.verification_service),
                probe=probe,
            ),
        )
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=connection.public_id,
            request=ProviderConnectionActionCreate(
                action="verify",
                expected_version=connection.version,
                capability="llm",
                target=target,
                verification_kind="runtime",
            ),
            runtime_revision=descriptor.adapter.runtime_revision,  # type: ignore[union-attr]
            policy_revision=policy_revision(policy),
        )
        await service.wait_for_owned_action(action.public_id)

        current = fixture.connections.get(ORG, connection.public_id)
        assert current is not None
        assert current.status == connection.status
        assert current.version == connection.version
        assert current.last_error_code == connection.last_error_code
        assert fixture.verifications.list_all() == records_before
        final = action_store.get(ORG, action.public_id)
        assert final is not None
        assert final.status == "failed"
        assert final.failure_code == "voice.runtime_cleanup_failed"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("passed", "safe_error_code"),
    [
        (True, "provider.malformed_result"),
        (False, None),
    ],
)
def test_malformed_probe_result_fails_closed_without_demoting_connected_health(
    passed: bool,
    safe_error_code: str | None,
) -> None:
    async def scenario() -> None:
        fixture = ProviderApiFixture()
        target = LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5",
            variant_id="low",
        )
        connection = fixture.create_connected_connection(target)
        fixture.enable_and_verify(connection, target, voice=False)
        descriptor = fixture.catalog.get_target(target)
        policy = fixture.policies.get(ORG, descriptor.target_fingerprint)
        assert policy is not None

        async def probe(_request, _cancelled):
            return TargetProbeResult(
                passed=passed,
                metrics={"stream_chunk_count": 999},
                safe_error_code=safe_error_code,
            )

        action_store = InMemoryProviderActionStore()
        service = ProviderConnectionActionService(
            action_store,
            runner=ProviderTargetVerificationActionRunner(
                connections=fixture.connections,
                connection_service=fixture.connection_service,
                catalog=fixture.catalog,
                policies=fixture.policies,
                verifications=fixture.verification_service,
                voice_verification=VoiceVerificationProducer(fixture.verification_service),
                probe=probe,
            ),
        )
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=connection.public_id,
            request=ProviderConnectionActionCreate(
                action="verify",
                expected_version=connection.version,
                capability="llm",
                target=target,
                verification_kind="runtime",
            ),
            runtime_revision=descriptor.adapter.runtime_revision,  # type: ignore[union-attr]
            policy_revision=policy_revision(policy),
        )
        await service.wait_for_owned_action(action.public_id)

        current = fixture.connections.get(ORG, connection.public_id)
        assert current is not None
        assert current.status == "connected"
        assert current.last_error_code is None
        assert current.version == connection.version
        assert fixture.readiness(current, target).runtime_verified is False
        final = action_store.get(ORG, action.public_id)
        assert final is not None
        assert final.status == "failed"
        assert final.failure_code == "provider.verification_result_invalid"

    asyncio.run(scenario())


def test_owned_subscription_login_and_logout_update_connection_status_once() -> None:
    async def scenario() -> None:
        fixture = ProviderApiFixture()
        connection = fixture.connection_service.create(
            organization_id=ORG,
            actor_user_id=ACTOR,
            actor_role="owner",
            request=ProviderConnectionCreate(
                label="Codex subscription fixture",
                provider_id="openai",
                connection_kind="subscription_runtime",
                auth_method_id="openai.codex-subscription",
                capabilities=["llm"],
                runtime_profile_id="openai.codex-v1",
                enabled=True,
            ),
        )

        async def subscription_runner(action, emit, cancelled):
            assert not cancelled.is_set()
            await emit("started", {"phase": action.action})
            await emit(
                "succeeded",
                {"result_code": f"provider.subscription_{action.action}_completed"},
            )

        async def probe(_request, _cancelled):
            raise AssertionError("login and logout must not enter target verification")

        service = ProviderConnectionActionService(
            InMemoryProviderActionStore(),
            runner=ProviderTargetVerificationActionRunner(
                connections=fixture.connections,
                connection_service=fixture.connection_service,
                catalog=fixture.catalog,
                policies=fixture.policies,
                verifications=fixture.verification_service,
                voice_verification=VoiceVerificationProducer(fixture.verification_service),
                probe=probe,
                subscription_runner=subscription_runner,
            ),
        )
        login = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=connection.public_id,
            request=ProviderConnectionActionCreate(
                action="login",
                expected_version=connection.version,
            ),
            runtime_revision="pdo.subscription-profile.v1",
            policy_revision="pdo.provider-action-policy.v1",
        )
        await service.wait_for_owned_action(login.public_id)
        connected = fixture.connections.get(ORG, connection.public_id)
        assert connected is not None
        assert connected.status == "connected"
        assert connected.version == connection.version + 1

        logout = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=connected.public_id,
            request=ProviderConnectionActionCreate(
                action="logout",
                expected_version=connected.version,
            ),
            runtime_revision="pdo.subscription-profile.v1",
            policy_revision="pdo.provider-action-policy.v1",
        )
        await service.wait_for_owned_action(logout.public_id)
        disconnected = fixture.connections.get(ORG, connection.public_id)
        assert disconnected is not None
        assert disconnected.status == "disconnected"
        assert disconnected.version == connected.version + 1

    asyncio.run(scenario())


def test_one_active_action_and_optimistic_cancel_are_enforced() -> None:
    async def scenario() -> None:
        store = InMemoryProviderActionStore()
        started = asyncio.Event()

        async def runner(action, emit, cancelled):
            await emit("started", {"phase": "login"})
            started.set()
            await cancelled.wait()
            await emit("cancelled", {"reason_code": "operator.cancelled"})

        service = ProviderConnectionActionService(store, runner=runner)
        request = ProviderConnectionActionCreate(action="login", expected_version=4)
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=CONNECTION,
            request=request,
            runtime_revision="codex-v1",
            policy_revision="policy-v1",
        )
        await started.wait()
        with pytest.raises(ActiveProviderActionError):
            await service.start(
                organization_id=ORG,
                actor_user_id=ACTOR,
                connection_public_id=CONNECTION,
                request=request,
                runtime_revision="codex-v1",
                policy_revision="policy-v1",
            )
        with pytest.raises(ActionVersionError):
            await service.cancel(
                organization_id=ORG,
                actor_user_id=ACTOR,
                action_public_id=action.public_id,
                request=ProviderConnectionActionCancel(
                    expected_version=99,
                    reason_code="operator.cancelled",
                ),
            )
        cancelling = await service.cancel(
            organization_id=ORG,
            actor_user_id=ACTOR,
            action_public_id=action.public_id,
            request=ProviderConnectionActionCancel(
                expected_version=action.version + 1,
                reason_code="operator.cancelled",
            ),
        )
        assert cancelling.cancel_requested is True
        await service.wait_for_owned_action(action.public_id)
        final = store.get(ORG, action.public_id)
        assert final is not None and final.status == "cancelled"

        # Cancelling a terminal action is idempotent when its current version is supplied.
        again = await service.cancel(
            organization_id=ORG,
            actor_user_id=ACTOR,
            action_public_id=action.public_id,
            request=ProviderConnectionActionCancel(
                expected_version=final.version,
                reason_code="operator.cancelled",
            ),
        )
        assert again.status == "cancelled"

    asyncio.run(scenario())


def test_event_payload_rejects_secrets_urls_prompts_and_unbounded_values() -> None:
    async def scenario() -> None:
        service = ProviderConnectionActionService(InMemoryProviderActionStore())
        action = await service.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=CONNECTION,
            request=ProviderConnectionActionCreate(action="logout", expected_version=4),
            runtime_revision="runtime-v1",
            policy_revision="policy-v1",
        )
        for payload in (
            {"token": "secret"},
            {"instruction_url": "https://provider.example/login"},
            {"prompt": "hello"},
            {"phase": "x" * 513},
            {"percent": 101},
        ):
            with pytest.raises(ActionPayloadError):
                await service.append_event(
                    organization_id=ORG,
                    action_public_id=action.public_id,
                    event_type="progress",
                    payload=payload,
                )

    asyncio.run(scenario())


def test_recovery_marks_interrupted_actions_failed_with_persisted_terminal_event() -> None:
    async def scenario() -> None:
        store = InMemoryProviderActionStore()
        first = ProviderConnectionActionService(store)
        action = await first.start(
            organization_id=ORG,
            actor_user_id=ACTOR,
            connection_public_id=CONNECTION,
            request=ProviderConnectionActionCreate(action="login", expected_version=2),
            runtime_revision="runtime-v1",
            policy_revision="policy-v1",
        )
        recovered = ProviderConnectionActionService(store)
        count = await recovered.recover_interrupted()
        assert count == 1
        final = store.get(ORG, action.public_id)
        assert final is not None and final.status == "failed"
        assert final.failure_code == "provider.action_process_restarted"
        events = [event async for event in recovered.events(ORG, action.public_id, 0)]
        assert events[-1].event_type == "failed"

    asyncio.run(scenario())


def test_subscription_runtime_profiles_are_finite_default_false_and_keep_terms_fail_closed() -> (
    None
):
    defaults = SubscriptionRuntimeRegistry(Settings())
    assert {item.profile.runtime_profile_id for item in defaults.list()} == {
        "openai.codex-v1",
        "anthropic.claude-code-v1",
        "google.gemini-cli-v1",
        "xai.supergrok-v1",
    }
    assert all(not item.available for item in defaults.list())

    enabled = SubscriptionRuntimeRegistry(
        Settings(
            PDO_PROVIDER_CODEX_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_CODEX_SUBSCRIPTION_EXECUTABLE=sys.executable,
            PDO_PROVIDER_CLAUDE_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_CLAUDE_SUBSCRIPTION_EXECUTABLE=sys.executable,
            PDO_PROVIDER_GEMINI_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_XAI_SUBSCRIPTION_ENABLED=True,
        )
    )
    assert enabled.availability("openai.codex-v1").available is True
    assert enabled.availability("anthropic.claude-code-v1").available is True
    assert enabled.availability("google.gemini-cli-v1").available is False
    assert enabled.availability("xai.supergrok-v1").available is False
    assert enabled.availability("xai.supergrok-v1").reason_code == (
        "provider.subscription_runtime_review_required"
    )

    settings_repr = repr(
        Settings(
            PDO_PROVIDER_CREDENTIAL_KEYRING_JSON='{"v1":"do-not-print"}',
            PDO_PROVIDER_CREDENTIAL_ACTIVE_KEY_VERSION="v1",
        )
    )
    assert "do-not-print" not in settings_repr


def test_sqlalchemy_action_store_persists_atomic_ordered_reconnect_stream(postgres_db) -> None:
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.provider_connections_db import (
        SqlAlchemyProviderActionStore,
        SqlAlchemyProviderConnectionStore,
    )

    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(email="action-owner@example.test", display_name="Owner")
    organization = identity.create_organization(
        name="Action Test",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    now = datetime.now(UTC)
    connection = SqlAlchemyProviderConnectionStore(postgres_db).create(
        ProviderConnection(
            internal_id=None,
            public_id=CONNECTION,
            organization_id=organization["id"],
            label="Action connection",
            provider_id="openai",
            connection_kind="subscription_runtime",
            auth_method_id="openai.codex-subscription",
            capabilities=frozenset({"llm"}),
            endpoint_profile_id=None,
            runtime_profile_id="openai.codex-v1",
            enabled=True,
            status="connected",
            last_error_code=None,
            credential_expires_at=None,
            version=1,
            created_by_user_id=owner["id"],
            updated_by_user_id=owner["id"],
            created_at=now,
            updated_at=now,
            secret_present=False,
        )
    )

    async def scenario() -> None:
        async def runner(action, emit, cancelled):
            await emit("started", {"phase": "verify"})
            await emit("succeeded", {"result_code": "provider.verified"})

        store = SqlAlchemyProviderActionStore(postgres_db)
        service = ProviderConnectionActionService(store, runner=runner)
        with pytest.raises(ActionVersionError) as caught:
            await service.start(
                organization_id=organization["id"],
                actor_user_id=owner["id"],
                connection_public_id=connection.public_id,
                request=ProviderConnectionActionCreate(action="logout", expected_version=99),
                runtime_revision="runtime-v1",
                policy_revision="policy-v1",
            )
        assert caught.value.current_version == connection.version
        action = await service.start(
            organization_id=organization["id"],
            actor_user_id=owner["id"],
            connection_public_id=connection.public_id,
            request=ProviderConnectionActionCreate(
                action="verify",
                expected_version=connection.version,
                capability="llm",
                target=LlmTarget(
                    capability="llm",
                    provider_id="openai",
                    model_id="gpt-5.4",
                ),
                verification_kind="runtime",
            ),
            runtime_revision="runtime-v1",
            policy_revision="policy-v1",
        )
        await service.wait_for_owned_action(action.public_id)

        reconnected = ProviderConnectionActionService(SqlAlchemyProviderActionStore(postgres_db))
        events = [
            event
            async for event in reconnected.events(
                organization["id"],
                action.public_id,
                after_sequence=1,
            )
        ]
        assert [event.event_type for event in events] == ["started", "succeeded"]
        assert [event.sequence for event in events] == [2, 3]

    asyncio.run(scenario())
