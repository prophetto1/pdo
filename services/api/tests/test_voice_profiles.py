from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from app.provider_verification import (
    InMemoryProviderVerificationStore,
    ProviderVerification,
    ProviderVerificationService,
)

from app.schemas.organization_voice import (
    VoiceAssignmentVersions,
    VoiceDefaultUpdateRequest,
    VoiceProfileBehaviorV1,
    VoiceProfileCreateRequest,
    VoiceProfilePatchRequest,
)
from app.voice_profiles import (
    InMemoryVoiceProfileStore,
    VoiceDefaultVersionError,
    VoiceProfileIneligibleError,
    VoiceProfileService,
    VoiceProfileVersionError,
    VoiceRoleSnapshot,
    VoiceVerificationMeasurements,
    attended_profile_verifier_required,
    build_attended_voice_profile_verifier,
    build_voice_role_snapshot_loader,
    prepare_voice_profile_authority,
)


ORG = "11111111-1111-1111-1111-111111111111"
OWNER = "22222222-2222-2222-2222-222222222222"


def _snapshots() -> dict[str, VoiceRoleSnapshot]:
    return {
        role_id: VoiceRoleSnapshot(
            organization_id=ORG,
            role_id=role_id,  # type: ignore[arg-type]
            definition_revision=f"definition:{role_id}",
            assignment_revision=revision,
            readiness_revision=f"readiness:{role_id}:v{revision}",
            catalog_composition_revision="catalog:v1",
            adapter_revision=f"adapter:{role_id}:v1",
            runtime_revision=f"runtime:{role_id}:v1",
        )
        for role_id, revision in {
            "voice.transcription": 3,
            "voice.response": 5,
            "voice.synthesis": 7,
        }.items()
    }


def _create_request(**overrides: object) -> VoiceProfileCreateRequest:
    values: dict[str, object] = {
        "name": "Primary voice",
        "enabled": True,
        "behavior": VoiceProfileBehaviorV1(),
        "expected_assignment_versions": {
            "voice.transcription": 3,
            "voice.response": 5,
            "voice.synthesis": 7,
        },
    }
    values.update(overrides)
    return VoiceProfileCreateRequest.model_validate(values)


def _service(
    store: InMemoryVoiceProfileStore,
    snapshots: dict[str, VoiceRoleSnapshot],
    *,
    active: bool = False,
) -> VoiceProfileService:
    async def verify(_profile, _roles):  # noqa: ANN001
        return VoiceVerificationMeasurements(
            passed=True,
            safe_reason=None,
            first_transcript_latency_ms=120,
            first_audio_latency_ms=240,
            cancellation_latency_ms=40,
            session_affinity_turns=20,
        )

    return VoiceProfileService(
        store,
        load_role_snapshot=lambda organization_id, role_id: (
            snapshots.get(role_id) if organization_id == ORG else None
        ),
        verifier=verify,
        is_profile_active=lambda organization_id, _public_id: active and organization_id == ORG,
    )


def test_voice_behavior_and_assignment_contracts_are_closed_and_bounded() -> None:
    literal = VoiceProfileBehaviorV1(
        greeting_mode="literal",
        greeting_text="  Welcome to PDO.  ",
        orb_theme="cloud",
    )
    assert literal.greeting_text == "Welcome to PDO."
    assert literal.orb_theme == "cloud"

    invalid_behaviors = [
        {"greeting_mode": "none", "greeting_text": "not allowed"},
        {"greeting_mode": "literal"},
        {"vad_threshold": 0.99},
        {"turn_strategy": "provider_default"},
        {"provider": "soniox"},
    ]
    for value in invalid_behaviors:
        with pytest.raises(ValidationError):
            VoiceProfileBehaviorV1.model_validate(value)

    with pytest.raises(ValidationError):
        VoiceAssignmentVersions.model_validate(
            {
                "voice.transcription": 3,
                "voice.response": 5,
                "voice.synthesis": 7,
                "voice.translation": 9,
            }
        )


def test_create_captures_exact_current_roles_and_is_organization_scoped() -> None:
    store = InMemoryVoiceProfileStore()
    snapshots = _snapshots()
    service = _service(store, snapshots)

    created = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        request=_create_request(),
    )

    assert created.profile.public_id.startswith("vp_")
    assert created.profile.assignment_versions == {
        "voice.transcription": 3,
        "voice.response": 5,
        "voice.synthesis": 7,
    }
    assert created.verified is False
    assert service.list(organization_id="33333333-3333-3333-3333-333333333333") == ()

    stale = _create_request(
        expected_assignment_versions={
            "voice.transcription": 2,
            "voice.response": 5,
            "voice.synthesis": 7,
        }
    )
    with pytest.raises(VoiceProfileIneligibleError):
        service.create(organization_id=ORG, actor_user_id=OWNER, request=stale)


def test_verification_is_three_event_append_only_and_disconnect_aborts() -> None:
    store = InMemoryVoiceProfileStore()
    snapshots = _snapshots()
    service = _service(store, snapshots)
    created = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        request=_create_request(),
    ).profile

    async def disconnected() -> None:
        stream = service.verify_events(
            organization_id=ORG,
            actor_user_id=OWNER,
            public_id=created.public_id,
            expected_profile_revision=created.revision,
        )
        assert (await anext(stream))["event"] == "started"
        assert (await anext(stream))["event"] == "measurement"
        await stream.aclose()

    asyncio.run(disconnected())
    assert store.latest_verification(ORG, created.public_id) is None

    async def completed() -> list[dict[str, object]]:
        return [
            event
            async for event in service.verify_events(
                organization_id=ORG,
                actor_user_id=OWNER,
                public_id=created.public_id,
                expected_profile_revision=created.revision,
            )
        ]

    events = asyncio.run(completed())
    assert [event["event"] for event in events] == ["started", "measurement", "passed"]
    evidence = store.latest_verification(ORG, created.public_id)
    assert evidence is not None
    assert evidence.measurements.session_affinity_turns == 20
    assert "prompt" not in repr(evidence)
    assert service.get(organization_id=ORG, public_id=created.public_id).verified is True  # type: ignore[union-attr]


def test_default_requires_current_verification_and_optimistic_revisions() -> None:
    store = InMemoryVoiceProfileStore()
    snapshots = _snapshots()
    service = _service(store, snapshots)
    profile = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        request=_create_request(),
    ).profile

    request = VoiceDefaultUpdateRequest(
        profile_public_id=profile.public_id,
        expected_profile_revision=profile.revision,
        expected_default_revision=0,
    )
    with pytest.raises(VoiceProfileIneligibleError):
        service.set_default(organization_id=ORG, actor_user_id=OWNER, request=request)

    async def verify() -> None:
        async for _event in service.verify_events(
            organization_id=ORG,
            actor_user_id=OWNER,
            public_id=profile.public_id,
            expected_profile_revision=profile.revision,
        ):
            pass

    asyncio.run(verify())
    default = service.set_default(organization_id=ORG, actor_user_id=OWNER, request=request)
    assert default.revision == 1

    with pytest.raises(VoiceDefaultVersionError):
        service.set_default(organization_id=ORG, actor_user_id=OWNER, request=request)

    snapshots["voice.synthesis"] = VoiceRoleSnapshot(
        organization_id=ORG,
        role_id="voice.synthesis",
        definition_revision="definition:voice.synthesis",
        assignment_revision=8,
        readiness_revision="readiness:voice.synthesis:v8",
        catalog_composition_revision="catalog:v1",
        adapter_revision="adapter:voice.synthesis:v1",
        runtime_revision="runtime:voice.synthesis:v1",
    )
    with pytest.raises(VoiceProfileIneligibleError):
        service.resolve_current(
            organization_id=ORG,
            explicit_public_id=profile.public_id,
            expected_revision=profile.revision,
        )


def test_patch_is_optimistic_and_invalidates_whole_profile_verification() -> None:
    store = InMemoryVoiceProfileStore()
    snapshots = _snapshots()
    service = _service(store, snapshots)
    profile = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        request=_create_request(),
    ).profile

    with pytest.raises(VoiceProfileVersionError) as stale:
        service.patch(
            organization_id=ORG,
            actor_user_id=OWNER,
            public_id=profile.public_id,
            request=VoiceProfilePatchRequest(expected_revision=99, name="Renamed"),
        )
    assert stale.value.current_revision == 1

    updated = service.patch(
        organization_id=ORG,
        actor_user_id=OWNER,
        public_id=profile.public_id,
        request=VoiceProfilePatchRequest(
            expected_revision=1,
            behavior=VoiceProfileBehaviorV1(turn_strategy="vad_only"),
        ),
    )
    assert updated.profile.revision == 2
    assert updated.profile.behavior.turn_strategy == "vad_only"
    assert updated.verified is False


def test_runtime_snapshot_loader_rejects_drift_and_emits_only_revision_facts() -> None:
    resolution = SimpleNamespace(
        readiness_verification_public_id="verification:v1",
        catalog_composition_revision="catalog:v1",
        adapter_hash="a" * 64,
        runtime_revision="runtime:soniox:v1",
    )
    binding = SimpleNamespace(
        definition_revision="definition:voice.transcription",
        assignment_version=3,
        llm_plan=None,
        speech_binding=resolution,
    )
    current = [binding]

    class Resolver:
        def resolve_service_role(self, context, role_id):  # noqa: ANN001
            assert context.organization_id == ORG
            assert context.purpose == "voice.session"
            assert context.harness_id == "pipecat-stt"
            assert role_id == "voice.transcription"
            value = current[0]
            if isinstance(value, Exception):
                raise value
            return value

    loader = build_voice_role_snapshot_loader(resolver=Resolver())

    snapshot = loader(ORG, "voice.transcription")
    assert snapshot is not None
    assert snapshot.assignment_revision == 3
    assert snapshot.readiness_revision == "verification:v1"
    assert snapshot.adapter_revision == "a" * 64
    assert "credential" not in repr(snapshot)

    from app.provider_resolution import ProviderResolutionError

    current[0] = ProviderResolutionError("provider.service_role_assignment_stale")
    assert loader(ORG, "voice.transcription") is None


def test_runtime_snapshot_loader_uses_exact_selected_multi_candidate_adapter() -> None:
    selected = SimpleNamespace(
        readiness_verification_public_id="verification:openai-api:v7",
        catalog_composition_revision="catalog:v7",
        adapter_hash="b" * 64,
        runtime_revision="runtime:openai-api:v7",
    )

    class Resolver:
        def resolve_service_role(self, context, role_id):  # noqa: ANN001
            assert context.harness_id == "provider-chat"
            assert role_id == "voice.response"
            return SimpleNamespace(
                definition_revision="definition:voice.response",
                assignment_version=7,
                llm_plan=selected,
                speech_binding=None,
            )

    snapshot = build_voice_role_snapshot_loader(resolver=Resolver())(
        ORG,
        "voice.response",
    )

    assert snapshot == VoiceRoleSnapshot(
        organization_id=ORG,
        role_id="voice.response",
        definition_revision="definition:voice.response",
        assignment_revision=7,
        readiness_revision="verification:openai-api:v7",
        catalog_composition_revision="catalog:v7",
        adapter_revision="b" * 64,
        runtime_revision="runtime:openai-api:v7",
    )


def test_attended_profile_verifier_joins_only_exact_current_target_evidence() -> None:
    profile_store = InMemoryVoiceProfileStore()
    snapshots = _snapshots()
    profile = _service(profile_store, snapshots).create(
        organization_id=ORG,
        actor_user_id=OWNER,
        request=_create_request(),
    ).profile
    evidence_store = InMemoryProviderVerificationStore()
    metrics = {
        "voice.transcription": {
            "first_token_latency_ms": 180,
            "known_phrase_match": True,
            "cleanup_ok": True,
        },
        "voice.response": {
            "first_token_latency_ms": 240,
            "cancellation_latency_ms": 40,
            "session_affinity_ok": True,
            "session_affinity_turns": 2,
            "cleanup_ok": True,
        },
        "voice.synthesis": {
            "first_token_latency_ms": 220,
            "cancellation_latency_ms": 35,
            "stream_chunk_count": 4,
            "playable_audio_ok": True,
            "interruption_ok": True,
            "cleanup_ok": True,
        },
    }
    capabilities = {
        "voice.transcription": "stt",
        "voice.response": "llm",
        "voice.synthesis": "tts",
    }
    now = datetime.now(UTC)
    for role_id, snapshot in snapshots.items():
        evidence_store.append(
            ProviderVerification(
                public_id=snapshot.readiness_revision,
                organization_id=ORG,
                connection_public_id=f"connection:{role_id}",
                connection_version=1,
                capability=capabilities[role_id],
                target_fingerprint=f"target:{role_id}",
                catalog_composition_revision=snapshot.catalog_composition_revision,
                descriptor_revision=f"descriptor:{role_id}",
                adapter_id=f"adapter-id:{role_id}",
                adapter_hash=snapshot.adapter_revision,
                runtime_revision=snapshot.runtime_revision,
                policy_revision=f"policy:{role_id}",
                verification_kind="voice",
                prerequisites={
                    "cataloged": True,
                    "packaged": True,
                    "connected": True,
                    "target_enabled": True,
                },
                metrics=metrics[role_id],
                passed=True,
                safe_error_code=None,
                verifier_version="attended-fixture-v1",
                actor_user_id=OWNER,
                created_at=now,
            )
        )

    verifier = build_attended_voice_profile_verifier(
        ProviderVerificationService(evidence_store)
    )
    passed = asyncio.run(verifier(profile, tuple(snapshots.values())))
    assert passed.passed is True
    assert passed.first_transcript_latency_ms == 180
    assert passed.first_audio_latency_ms == 220
    assert passed.cancellation_latency_ms == 40
    assert passed.session_affinity_turns == 2

    stale = snapshots["voice.synthesis"]
    drifted = {
        **snapshots,
        "voice.synthesis": VoiceRoleSnapshot(
            organization_id=stale.organization_id,
            role_id=stale.role_id,
            definition_revision=stale.definition_revision,
            assignment_revision=stale.assignment_revision,
            readiness_revision=stale.readiness_revision,
            catalog_composition_revision=stale.catalog_composition_revision,
            adapter_revision="adapter:drifted",
            runtime_revision=stale.runtime_revision,
        ),
    }
    rejected = asyncio.run(verifier(profile, tuple(drifted.values())))
    assert rejected.passed is False
    assert rejected.safe_reason == "voice.attended_evidence_stale"


def test_prepared_profile_authority_is_verified_and_runtime_set_bound() -> None:
    store = InMemoryVoiceProfileStore()
    snapshots = _snapshots()
    service = _service(store, snapshots)
    profile = service.create(
        organization_id=ORG,
        actor_user_id=OWNER,
        request=_create_request(),
    ).profile

    async def verify() -> None:
        async for _event in service.verify_events(
            organization_id=ORG,
            actor_user_id=OWNER,
            public_id=profile.public_id,
            expected_profile_revision=profile.revision,
        ):
            pass

    asyncio.run(verify())
    authority = prepare_voice_profile_authority(
        service,
        organization_id=ORG,
        explicit_public_id=profile.public_id,
        expected_revision=profile.revision,
    )
    assert authority.public_id == profile.public_id
    assert authority.transcription_assignment_revision == 3
    assert authority.response_assignment_revision == 5
    assert authority.synthesis_assignment_revision == 7
    assert authority.transcription_readiness_revision == "readiness:voice.transcription:v3"
    assert authority.response_readiness_revision == "readiness:voice.response:v5"
    assert authority.synthesis_readiness_revision == "readiness:voice.synthesis:v7"
    assert authority.runtime_revision.startswith("voice-runtime-set:")
    assert len(authority.runtime_revision) == len("voice-runtime-set:") + 64

    failed = asyncio.run(attended_profile_verifier_required(profile, tuple(snapshots.values())))
    assert failed.passed is False
    assert failed.safe_reason == "voice.attended_profile_verification_required"
