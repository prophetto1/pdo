from __future__ import annotations

import asyncio
from dataclasses import asdict
from pathlib import Path

import pytest

from app.agent_execution import AgentTurnRequest
from app.provider_catalog import CatalogTargetNotFoundError, ProviderCatalogService
from app.provider_verification import ReadinessContext, TrustedVerificationResult
from app.schemas.provider_connections import (
    ProviderConnectionCreate,
    ProviderCredentialReplace,
    SttTarget,
    TtsTarget,
    target_fingerprint,
)
from app.service_roles import ServiceRoleRegistry
from tests.provider_fakes import ORG, OWNER, ProviderApiFixture, voice_provider_handoff_fixture


REPO_ROOT = Path(__file__).resolve().parents[3]
VOICE_HANDOFF_PATHS = (
    "services/api/app/catalogs/voice-services.v1.json",
    "services/api/app/catalogs/voice-runtime-manifest.v1.json",
    "services/api/app/voice_catalog.py",
    "services/api/app/voice_verification.py",
    "services/api/app/routes/organization_voice.py",
    "services/api/app/voice_runtime/agent_bridge.py",
    "services/api/app/voice_runtime/soniox_stt.py",
    "services/api/app/voice_runtime/tts_factory.py",
    "apps/web/src/lib/organization-voice-api.ts",
)


def test_companion_voice_handoff_is_atomic_or_explicitly_absent() -> None:
    """A partial companion handoff must never be interpreted as packaged voice."""

    present = tuple(path for path in VOICE_HANDOFF_PATHS if (REPO_ROOT / path).is_file())
    assert present in ((), VOICE_HANDOFF_PATHS), (
        "the companion voice handoff is partial; absent files must remain unavailable: "
        f"present={present!r}"
    )

    if not present:
        catalog = ProviderCatalogService.from_repository()
        with pytest.raises(CatalogTargetNotFoundError, match="catalog target is unavailable"):
            catalog.get_target(
                SttTarget(
                    capability="stt",
                    provider_id="soniox",
                    service_id="soniox.streaming-stt",
                    model_id="stt-rt-v5",
                )
            )


def test_canonical_registry_owns_the_three_initial_voice_roles() -> None:
    definitions = {definition.role_id: definition for definition in ServiceRoleRegistry().list()}

    assert set(definitions) == {
        "voice.response",
        "voice.synthesis",
        "voice.transcription",
    }
    assert definitions["voice.response"].capability == "llm"
    assert definitions["voice.response"].required_readiness == "voice_verified"
    assert definitions["voice.response"].behavior_profile_id == ("voice.concise-conversational.v1")
    assert definitions["voice.synthesis"].capability == "tts"
    assert definitions["voice.synthesis"].required_readiness == "voice_verified"
    assert definitions["voice.transcription"].capability == "stt"
    assert definitions["voice.transcription"].required_readiness == "voice_verified"
    assert all(definition.definition_revision for definition in definitions.values())


def test_one_soniox_secret_envelope_supports_stt_and_tts_with_separate_readiness() -> None:
    fixture = ProviderApiFixture()
    connection = fixture.connection_service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        request=ProviderConnectionCreate(
            label="Soniox shared speech",
            provider_id="soniox",
            connection_kind="api",
            auth_method_id="soniox.api-key",
            capabilities=["stt", "tts"],
            endpoint_profile_id=None,
            runtime_profile_id=None,
            enabled=True,
        ),
    )
    connection = fixture.connection_service.replace_credential(
        organization_id=ORG,
        actor_user_id=OWNER,
        actor_role="owner",
        public_id=connection.public_id,
        request=ProviderCredentialReplace(
            credential_schema_id="soniox.api-key.v1",
            credential_schema_version=1,
            fields={"api_key": "pdo-test-soniox-secret"},
            expected_version=connection.version,
        ),
    )
    envelope = fixture.connections.load_secret_envelope(ORG, connection.public_id)
    assert envelope is not None
    assert connection.capabilities == frozenset({"stt", "tts"})
    assert connection.secret_present is True

    targets = (
        SttTarget(
            capability="stt",
            provider_id="soniox",
            service_id="soniox.streaming-stt",
            model_id="stt-rt-v5",
        ),
        TtsTarget(
            capability="tts",
            provider_id="soniox",
            service_id="soniox.streaming-tts",
            model_id="soniox-tts-v1",
            voice_id="soniox.default",
            settings_revision="voice:test-fixture",
        ),
    )
    readiness = []
    for target in targets:
        descriptor = fixture.catalog.get_target(target)
        assert descriptor.adapter is not None
        context = ReadinessContext(
            organization_id=ORG,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            capability=target.capability,
            target=target,
            cataloged=True,
            packaged=True,
            connected=True,
            target_enabled=True,
            catalog_composition_revision=fixture.catalog.composition_revision(),
            descriptor_revision=descriptor.component_revision,
            adapter_id=descriptor.adapter.adapter_id,
            adapter_hash=descriptor.adapter.runtime_artifact_sha256,
            runtime_revision=descriptor.adapter.runtime_revision,
            policy_revision=f"policy:{target_fingerprint(target)}",
        )
        readiness.append(
            fixture.verification_service.record(
                TrustedVerificationResult.create(
                    context=context,
                    verification_kind="runtime",
                    passed=True,
                    prerequisites={
                        "cataloged": True,
                        "packaged": True,
                        "connected": True,
                        "target_enabled": True,
                    },
                    metrics={"stream_chunk_count": 2},
                    safe_error_code=None,
                    verifier_version="voice-convergence-fixture-v1",
                    actor_user_id=OWNER,
                )
            )
        )

    assert readiness[0].target_fingerprint != readiness[1].target_fingerprint
    assert all(item.runtime_verified for item in readiness)
    assert all(item.voice_verified is False for item in readiness)
    assert len(fixture.verifications.list_for_connection(connection.public_id)) == 2
    assert fixture.connections.load_secret_envelope(ORG, connection.public_id) == envelope


def test_voice_bridge_handoff_exposes_only_safe_facade_events() -> None:
    handoff = voice_provider_handoff_fixture()
    assert set(asdict(handoff.execution_context)) == {
        "organization_id",
        "user_id",
        "project_id",
        "mode",
        "execution_service_role_id",
        "voice_profile_public_id",
        "expected_service_role_assignment_version",
    }
    assert handoff.execution_context.execution_service_role_id == "voice.response"
    assert "credential_authorization=redacted" in repr(handoff.speech_binding)

    async def run_turn():
        return [
            event
            async for event in handoff.agent_facade.stream_turn(
                handoff.execution_context,
                handoff.agent_public_id,
                handoff.session_public_id,
                AgentTurnRequest(
                    text="Hello PDO",
                    idempotency_key="voice-convergence-turn-1",
                ),
            )
        ]

    events = asyncio.run(run_turn())
    assert [event.type for event in events] == [
        "agent.turn.started",
        "agent.message.delta",
        "agent.message.delta",
        "agent.usage",
        "agent.turn.completed",
    ]
    rendered = repr([asdict(event) for event in events]).casefold()
    assert "credential" not in rendered
    assert "api_key" not in rendered
    assert handoff.invocation_records[0].service_role_id == "voice.response"
