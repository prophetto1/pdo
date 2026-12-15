from __future__ import annotations

from datetime import UTC, datetime
from collections.abc import Mapping

import pytest

from app.provider_target_policies import CatalogTargetPolicy
from app.provider_verification import ProviderReadiness
from app.provider_verification import (
    ProviderVerificationService,
    ReadinessContext,
    TrustedVerificationResult,
)
from app.provider_connections import ProviderConnection
from app.schemas.provider_connections import (
    LlmTarget,
    ServiceRoleAssignmentUpdate,
    SttTarget,
    TtsTarget,
    target_fingerprint,
)
from app.service_roles import (
    ConnectionEligibility,
    InMemoryServiceRoleAssignmentStore,
    RoleEligibilityError,
    RoleTargetFacts,
    ServiceRoleAssignmentService,
    ServiceRoleRegistry,
    ServiceRoleVersionError,
    UnknownServiceRoleError,
)


ORG = "11111111-1111-1111-1111-111111111111"
ACTOR = "22222222-2222-2222-2222-222222222222"
CONNECTION = "pc_0123456789abcdef0123456789abcdef"


def _targets():
    return {
        "voice.transcription": SttTarget(
            capability="stt",
            provider_id="soniox",
            service_id="soniox.streaming-stt",
            model_id="stt-rt-v5",
        ),
        "voice.response": LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5.4",
            variant_id="reasoning-low",
        ),
        "voice.synthesis": TtsTarget(
            capability="tts",
            provider_id="soniox",
            service_id="soniox.tts",
            model_id="tts-v1",
            voice_id="aria",
            settings_revision="voice-settings-v1",
        ),
    }


def _connection(capability: str, **overrides: object) -> ConnectionEligibility:
    values: dict[str, object] = {
        "organization_id": ORG,
        "public_id": CONNECTION,
        "provider_id": "openai" if capability == "llm" else "soniox",
        "capabilities": frozenset({capability}),
        "enabled": True,
        "status": "connected",
        "version": 3,
    }
    values.update(overrides)
    return ConnectionEligibility(**values)  # type: ignore[arg-type]


def _policy(target, *, enabled: bool = True) -> CatalogTargetPolicy:
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    return CatalogTargetPolicy(
        organization_id=ORG,
        target=target,
        target_fingerprint=target_fingerprint(target),
        capability=target.capability,
        enabled=enabled,
        composition_revision="composition-v1",
        component_revision="component-v1",
        version=4,
        created_by_user_id=ACTOR,
        updated_by_user_id=ACTOR,
        created_at=now,
        updated_at=now,
    )


def _readiness(target, *, voice_verified: bool = True) -> ProviderReadiness:
    return ProviderReadiness(
        target_fingerprint=target_fingerprint(target),
        cataloged=True,
        packaged=True,
        connected=True,
        runtime_verified=True,
        voice_verified=voice_verified,
        runtime_verification_public_id="pv_11111111111111111111111111111111",
        voice_verification_public_id=(
            "pv_22222222222222222222222222222222" if voice_verified else None
        ),
        reason_codes=(),
    )


def _facts(target, **overrides: object) -> RoleTargetFacts:
    values: dict[str, object] = {
        "target": target,
        "streaming": True,
        "cancellation": True,
        "session_affinity": True,
        "interruption": target.capability == "tts",
        "interim_results": target.capability == "stt",
        "final_results": target.capability == "stt",
        "reasoning_behavior": "low" if target.capability == "llm" else None,
        "structured_output_required": False,
        "descriptor_revision": "component-v1",
        "adapter_id": f"{target.provider_id}.{target.capability}",
        "adapter_hash": "a" * 64,
    }
    values.update(overrides)
    return RoleTargetFacts(**values)  # type: ignore[arg-type]


def _service(target, *, connection=None, policy=None, readiness=None, facts=None):
    selected_connection = connection or _connection(target.capability)
    selected_policy = policy or _policy(target)
    selected_readiness = readiness or _readiness(target)
    selected_facts = facts or _facts(target)
    return ServiceRoleAssignmentService(
        ServiceRoleRegistry(),
        InMemoryServiceRoleAssignmentStore(),
        load_connection=lambda organization_id, public_id: (
            selected_connection if organization_id == ORG and public_id == CONNECTION else None
        ),
        load_policy=lambda organization_id, candidate: (
            selected_policy
            if organization_id == ORG
            and target_fingerprint(candidate) == target_fingerprint(target)
            else None
        ),
        load_readiness=lambda connection_value, candidate: selected_readiness,
        lookup_target_facts=lambda candidate: (
            selected_facts if target_fingerprint(candidate) == target_fingerprint(target) else None
        ),
    )


def test_registry_is_finite_versioned_and_has_exact_initial_voice_roles() -> None:
    registry = ServiceRoleRegistry()
    assert tuple(role.role_id for role in registry.list()) == (
        "voice.response",
        "voice.synthesis",
        "voice.transcription",
    )
    assert all(role.definition_revision for role in registry.list())
    assert registry.get("voice.response").behavior_profile_id == "voice.concise-conversational.v1"
    schema = registry.get("voice.response").settings_schema
    properties = schema["properties"]
    assert isinstance(properties, Mapping)
    with pytest.raises(TypeError):
        schema["additionalProperties"] = True  # type: ignore[index]
    with pytest.raises(TypeError):
        properties["max_output_tokens"] = {}  # type: ignore[index]
    with pytest.raises(UnknownServiceRoleError):
        registry.get("voice.turn_detection")


@pytest.mark.parametrize("role_id", ["voice.transcription", "voice.response", "voice.synthesis"])
def test_assigns_each_role_through_one_canonical_versioned_authority(role_id: str) -> None:
    target = _targets()[role_id]
    service = _service(target)
    settings = {"max_output_tokens": 640} if role_id == "voice.response" else {}
    assigned = service.assign(
        organization_id=ORG,
        actor_user_id=ACTOR,
        role_id=role_id,
        request=ServiceRoleAssignmentUpdate(
            connection_public_id=CONNECTION,
            target=target,
            settings=settings,
            expected_version=0,
        ),
    )
    assert assigned.version == 1
    assert assigned.role_id == role_id
    assert assigned.target_fingerprint == target_fingerprint(target)
    assert assigned.source_verification_public_id == "pv_22222222222222222222222222222222"
    assert assigned.normalized_manifest["role_id"] == role_id
    assert "secret" not in repr(assigned.normalized_manifest).lower()
    if role_id == "voice.response":
        assert assigned.settings == {"max_output_tokens": 640}
        with pytest.raises(TypeError):
            assigned.settings["max_output_tokens"] = 128  # type: ignore[index]


def test_voice_response_defaults_and_closed_settings_are_enforced() -> None:
    target = _targets()["voice.response"]
    service = _service(target)
    assigned = service.assign(
        organization_id=ORG,
        actor_user_id=ACTOR,
        role_id="voice.response",
        request=ServiceRoleAssignmentUpdate(
            connection_public_id=CONNECTION,
            target=target,
            settings={},
            expected_version=0,
        ),
    )
    assert assigned.settings == {"max_output_tokens": 512}

    for settings in (
        {"max_output_tokens": 63},
        {"max_output_tokens": 2049},
        {"max_output_tokens": True},
        {"temperature": 0.5},
    ):
        with pytest.raises(RoleEligibilityError):
            _service(target).assign(
                organization_id=ORG,
                actor_user_id=ACTOR,
                role_id="voice.response",
                request=ServiceRoleAssignmentUpdate(
                    connection_public_id=CONNECTION,
                    target=target,
                    settings=settings,
                    expected_version=0,
                ),
            )


def test_role_target_requirements_and_no_silent_fallback_are_enforced() -> None:
    response = _targets()["voice.response"]
    invalid_facts = [
        _facts(response, streaming=False),
        _facts(response, cancellation=False),
        _facts(response, session_affinity=False),
        _facts(response, reasoning_behavior="high"),
        _facts(response, structured_output_required=True),
    ]
    for facts in invalid_facts:
        with pytest.raises(RoleEligibilityError):
            _service(response, facts=facts).assign(
                organization_id=ORG,
                actor_user_id=ACTOR,
                role_id="voice.response",
                request=ServiceRoleAssignmentUpdate(
                    connection_public_id=CONNECTION,
                    target=response,
                    settings={},
                    expected_version=0,
                ),
            )

    wrong_stt = _targets()["voice.transcription"].model_copy(update={"model_id": "another-model"})
    with pytest.raises(RoleEligibilityError):
        _service(wrong_stt).assign(
            organization_id=ORG,
            actor_user_id=ACTOR,
            role_id="voice.transcription",
            request=ServiceRoleAssignmentUpdate(
                connection_public_id=CONNECTION,
                target=wrong_stt,
                settings={},
                expected_version=0,
            ),
        )


def test_connection_policy_and_voice_readiness_must_all_be_current() -> None:
    target = _targets()["voice.synthesis"]
    bad_inputs = [
        {"connection": _connection("tts", enabled=False)},
        {"connection": _connection("tts", status="disabled")},
        {"connection": _connection("llm")},
        {"policy": _policy(target, enabled=False)},
        {"readiness": _readiness(target, voice_verified=False)},
    ]
    for bad in bad_inputs:
        with pytest.raises(RoleEligibilityError):
            _service(target, **bad).assign(
                organization_id=ORG,
                actor_user_id=ACTOR,
                role_id="voice.synthesis",
                request=ServiceRoleAssignmentUpdate(
                    connection_public_id=CONNECTION,
                    target=target,
                    settings={},
                    expected_version=0,
                ),
            )


def test_assignment_versioning_clear_and_cross_organization_not_found_parity() -> None:
    target = _targets()["voice.response"]
    service = _service(target)
    request = ServiceRoleAssignmentUpdate(
        connection_public_id=CONNECTION,
        target=target,
        settings={},
        expected_version=0,
    )
    created = service.assign(
        organization_id=ORG,
        actor_user_id=ACTOR,
        role_id="voice.response",
        request=request,
    )
    with pytest.raises(ServiceRoleVersionError) as caught:
        service.assign(
            organization_id=ORG,
            actor_user_id=ACTOR,
            role_id="voice.response",
            request=request,
        )
    assert caught.value.current_version == created.version

    other_org = service.list(organization_id="33333333-3333-3333-3333-333333333333")
    assert len(other_org) == 3
    assert all(view.assignment is None for view in other_org)
    with pytest.raises(ServiceRoleVersionError):
        service.clear(
            organization_id=ORG,
            role_id="voice.response",
            expected_version=99,
        )
    service.clear(
        organization_id=ORG,
        role_id="voice.response",
        expected_version=created.version,
    )
    assert service.list(organization_id=ORG)[0].assignment is None


def test_sqlalchemy_service_role_store_persists_one_canonical_assignment(postgres_db) -> None:
    from app.provider_target_policies import ProviderTargetPolicyService, CatalogTargetSnapshot
    from app.schemas.provider_connections import CatalogTargetPolicyUpdate
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.provider_connections_db import (
        SqlAlchemyProviderConnectionStore,
        SqlAlchemyProviderTargetPolicyStore,
        SqlAlchemyProviderVerificationStore,
    )
    from app.stores.service_role_assignments_db import SqlAlchemyServiceRoleAssignmentStore

    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(email="role-owner@example.test", display_name="Owner")
    organization = identity.create_organization(
        name="Role Test",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    now = datetime.now(UTC)
    connection_store = SqlAlchemyProviderConnectionStore(postgres_db)
    connection = connection_store.create(
        ProviderConnection(
            internal_id=None,
            public_id=CONNECTION,
            organization_id=organization["id"],
            label="Voice response connection",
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
            version=3,
            created_by_user_id=owner["id"],
            updated_by_user_id=owner["id"],
            created_at=now,
            updated_at=now,
            secret_present=False,
        )
    )
    target = _targets()["voice.response"]
    facts = _facts(target)
    policy_service = ProviderTargetPolicyService(
        SqlAlchemyProviderTargetPolicyStore(postgres_db),
        lookup_target=lambda candidate: CatalogTargetSnapshot(
            target=candidate,
            composition_revision="composition-v1",
            component_revision=facts.descriptor_revision,
        ),
    )
    policy_service.set_enabled(
        organization_id=organization["id"],
        actor_user_id=owner["id"],
        request=CatalogTargetPolicyUpdate(target=target, enabled=True, expected_version=0),
    )
    readiness_context = ReadinessContext(
        organization_id=organization["id"],
        connection_public_id=connection.public_id,
        connection_version=connection.version,
        capability="llm",
        target=target,
        cataloged=True,
        packaged=True,
        connected=True,
        target_enabled=True,
        catalog_composition_revision="composition-v1",
        descriptor_revision=facts.descriptor_revision,
        adapter_id=facts.adapter_id,
        adapter_hash=facts.adapter_hash,
        runtime_revision="runtime-v1",
        policy_revision="policy-v1",
    )
    verification_service = ProviderVerificationService(
        SqlAlchemyProviderVerificationStore(postgres_db)
    )
    for kind in ("runtime", "voice"):
        verification_service.record(
            TrustedVerificationResult.create(
                context=readiness_context,
                verification_kind=kind,
                passed=True,
                prerequisites={
                    "cataloged": True,
                    "packaged": True,
                    "connected": True,
                    "target_enabled": True,
                },
                metrics={"first_token_latency_ms": 100},
                safe_error_code=None,
                verifier_version="pdo-verifier-v1",
                actor_user_id=owner["id"],
            )
        )

    def build_service() -> ServiceRoleAssignmentService:
        return ServiceRoleAssignmentService(
            ServiceRoleRegistry(),
            SqlAlchemyServiceRoleAssignmentStore(postgres_db),
            load_connection=lambda org_id, public_id: (
                ConnectionEligibility(
                    organization_id=connection.organization_id,
                    public_id=connection.public_id,
                    provider_id=connection.provider_id,
                    capabilities=connection.capabilities,
                    enabled=connection.enabled,
                    status=connection.status,
                    version=connection.version,
                )
                if org_id == organization["id"] and public_id == connection.public_id
                else None
            ),
            load_policy=lambda org_id, candidate: policy_service.get(
                organization_id=org_id,
                target=candidate,
            ),
            load_readiness=lambda _connection, _target: verification_service.current(
                readiness_context
            ),
            lookup_target_facts=lambda candidate: (
                facts if target_fingerprint(candidate) == target_fingerprint(target) else None
            ),
        )

    assigned = build_service().assign(
        organization_id=organization["id"],
        actor_user_id=owner["id"],
        role_id="voice.response",
        request=ServiceRoleAssignmentUpdate(
            connection_public_id=connection.public_id,
            target=target,
            settings={},
            expected_version=0,
        ),
    )
    rehydrated = next(
        view.assignment
        for view in build_service().list(organization_id=organization["id"])
        if view.definition.role_id == "voice.response"
    )
    assert rehydrated == assigned
    assert rehydrated is not None
    assert rehydrated.normalized_manifest["connection_public_id"] == connection.public_id
