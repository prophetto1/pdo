from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime
import json
from pathlib import Path
import pickle
import sys

import pytest
from fastapi import FastAPI, Request

from app.agent_capabilities import composed_agent_capability_catalog
from app.auth.tenancy import ProjectContext
from app.provider_catalog import (
    CatalogAdapterSelectionError,
    ProviderCatalogService,
    select_catalog_adapter,
)
from app.provider_connections import InMemoryProviderConnectionStore, ProviderConnection
from app.provider_resolution import (
    LlmResolutionRequest,
    ProviderConnectionResolver,
    ProviderResolutionError,
    ResolverContext,
    SpeechResolutionRequest,
    policy_revision,
    resolve_persisted_agent_llm,
)
from app.provider_target_policies import (
    CatalogTargetSnapshot,
    InMemoryProviderTargetPolicyStore,
    ProviderTargetPolicyService,
)
from app.provider_verification import (
    InMemoryProviderVerificationStore,
    ProviderVerificationService,
    ReadinessContext,
    TrustedVerificationResult,
)
from app.schemas.provider_catalog import validate_catalog_artifact_path
from app.schemas.provider_connections import (
    CatalogTargetPolicyUpdate,
    LlmTarget,
    ServiceRoleAssignmentUpdate,
    SttTarget,
)
from app.service_roles import (
    ConnectionEligibility,
    InMemoryServiceRoleAssignmentStore,
    RoleEligibilityError,
    RoleTargetFacts,
    ServiceRoleAssignmentService,
    ServiceRoleRegistry,
)
from app.routes.agent_definitions import _eligible_runtime_binding_candidates
from app.settings import Settings
from app.subscription_runtimes import SubscriptionRuntimeRegistry


REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = REPO_ROOT / "packages/provider-catalog/test/fixtures"
ORG = "11111111-1111-1111-1111-111111111111"
OTHER_ORG = "33333333-3333-3333-3333-333333333333"
ACTOR = "22222222-2222-2222-2222-222222222222"
CONNECTION = "pc_0123456789abcdef0123456789abcdef"
LLM_TARGET = LlmTarget(
    capability="llm",
    provider_id="openai",
    model_id="gpt-5",
    variant_id="low",
)
SUBSCRIPTION_TARGET = LlmTarget(
    capability="llm",
    provider_id="openai",
    model_id="gpt-5.4",
    variant_id="low",
)
STT_TARGET = SttTarget(
    capability="stt",
    provider_id="soniox",
    service_id="soniox.streaming-stt",
    model_id="stt-rt-v5",
)


def _catalog() -> ProviderCatalogService:
    return ProviderCatalogService(
        llm_catalog=validate_catalog_artifact_path(FIXTURES / "llm-catalog.v1.json"),
        llm_runtime=validate_catalog_artifact_path(FIXTURES / "llm-runtime.v1.json"),
        voice_services=validate_catalog_artifact_path(FIXTURES / "voice-services.v1.json"),
        voice_runtime=validate_catalog_artifact_path(FIXTURES / "voice-runtime.v1.json"),
    )


def _connection(
    target,
    *,
    organization_id: str = ORG,
    subscription: bool = False,
) -> ProviderConnection:
    now = datetime.now(UTC)
    speech = target.capability != "llm"
    return ProviderConnection(
        internal_id=None,
        public_id=CONNECTION,
        organization_id=organization_id,
        label="Resolution fixture",
        provider_id=target.provider_id,
        connection_kind=("subscription_runtime" if subscription else "api"),
        auth_method_id=(
            "openai.codex-subscription"
            if subscription
            else ("soniox.api-key" if speech else "openai.api-key")
        ),
        capabilities=frozenset({target.capability}),
        endpoint_profile_id=(None if speech or subscription else "openai.official"),
        runtime_profile_id=("openai.codex-v1" if subscription else None),
        enabled=True,
        status="connected",
        last_error_code=None,
        credential_expires_at=None,
        version=3,
        created_by_user_id=ACTOR,
        updated_by_user_id=ACTOR,
        created_at=now,
        updated_at=now,
        secret_present=not subscription,
    )


def _context(
    *,
    purpose: str = "agent.invoke",
    harness_id: str = "provider-chat",
    organization_id: str = ORG,
    expected_assignment_version: int | None = None,
) -> ResolverContext:
    return ResolverContext(
        organization_id=organization_id,
        user_id=ACTOR,
        project_id="project-fixture",
        agent_public_id="agent-fixture",
        session_public_id="session-fixture",
        purpose=purpose,  # type: ignore[arg-type]
        harness_id=harness_id,
        expected_service_role_assignment_version=expected_assignment_version,
    )


def _resolver_fixture(
    target=LLM_TARGET,
    *,
    voice: bool = False,
    subscription: bool = False,
):
    catalog = _catalog()
    descriptor = catalog.get_target(target)

    connection_store = InMemoryProviderConnectionStore()
    connection = connection_store.create(_connection(target, subscription=subscription))
    adapter = select_catalog_adapter(
        descriptor,
        connection_kind=connection.connection_kind,
        auth_method_id=connection.auth_method_id,
        endpoint_profile_id=connection.endpoint_profile_id,
        runtime_profile_id=connection.runtime_profile_id,
    )
    policy_store = InMemoryProviderTargetPolicyStore()
    policy_service = ProviderTargetPolicyService(
        policy_store,
        lookup_target=lambda candidate: CatalogTargetSnapshot(
            target=candidate,
            composition_revision=catalog.composition_revision(),
            component_revision=catalog.get_target(candidate).component_revision,
        ),
    )
    policy = policy_service.set_enabled(
        organization_id=ORG,
        actor_user_id=ACTOR,
        request=CatalogTargetPolicyUpdate(target=target, enabled=True, expected_version=0),
    )
    verification_service = ProviderVerificationService(InMemoryProviderVerificationStore())
    readiness_context = ReadinessContext(
        organization_id=ORG,
        connection_public_id=connection.public_id,
        connection_version=connection.version,
        capability=target.capability,
        target=target,
        cataloged=True,
        packaged=True,
        connected=True,
        target_enabled=True,
        catalog_composition_revision=catalog.composition_revision(),
        descriptor_revision=descriptor.component_revision,
        adapter_id=adapter.adapter_id,
        adapter_hash=adapter.runtime_artifact_sha256,
        runtime_revision=adapter.runtime_revision,
        policy_revision=policy_revision(policy),
    )
    readiness = verification_service.record(
        TrustedVerificationResult.create(
            context=readiness_context,
            verification_kind="runtime",
            passed=True,
            prerequisites={
                "cataloged": True,
                "packaged": True,
                "connected": True,
                "target_enabled": True,
            },
            metrics={"stream_chunk_count": 2, "cancellation_latency_ms": 1},
            safe_error_code=None,
            verifier_version="pdo-fixture-v1",
            actor_user_id=ACTOR,
        )
    )
    if voice:
        readiness = verification_service.record(
            TrustedVerificationResult.create(
                context=readiness_context,
                verification_kind="voice",
                passed=True,
                prerequisites={
                    "cataloged": True,
                    "packaged": True,
                    "connected": True,
                    "target_enabled": True,
                },
                metrics={"first_token_latency_ms": 1, "session_affinity_ok": True},
                safe_error_code=None,
                verifier_version="pdo-fixture-v1",
                actor_user_id=ACTOR,
            )
        )

    role_registry = ServiceRoleRegistry()
    role_store = InMemoryServiceRoleAssignmentStore()
    resolver = ProviderConnectionResolver(
        catalog=catalog,
        connections=connection_store,
        policies=policy_store,
        verifications=verification_service,
        service_roles=role_registry,
        role_assignments=role_store,
        subscription_runtimes=SubscriptionRuntimeRegistry(
            Settings(
                PDO_PROVIDER_CODEX_SUBSCRIPTION_ENABLED=True,
                PDO_PROVIDER_CODEX_SUBSCRIPTION_EXECUTABLE=sys.executable,
            )
            if subscription
            else Settings()
        ),
    )
    return {
        "catalog": catalog,
        "connection": connection,
        "connection_store": connection_store,
        "policy": policy,
        "policy_service": policy_service,
        "readiness": readiness,
        "verification_service": verification_service,
        "readiness_context": readiness_context,
        "role_registry": role_registry,
        "role_store": role_store,
        "resolver": resolver,
    }


def _assign_role(fixture, target, role_id: str) -> int:
    catalog: ProviderCatalogService = fixture["catalog"]
    descriptor = catalog.get_target(target)
    connection: ProviderConnection = fixture["connection"]
    adapter = select_catalog_adapter(
        descriptor,
        connection_kind=connection.connection_kind,
        auth_method_id=connection.auth_method_id,
        endpoint_profile_id=connection.endpoint_profile_id,
        runtime_profile_id=connection.runtime_profile_id,
    )
    readiness = fixture["readiness"]
    policy = fixture["policy"]
    service = ServiceRoleAssignmentService(
        fixture["role_registry"],
        fixture["role_store"],
        load_connection=lambda organization_id, public_id: (
            ConnectionEligibility(
                organization_id=connection.organization_id,
                public_id=connection.public_id,
                provider_id=connection.provider_id,
                capabilities=connection.capabilities,
                enabled=connection.enabled,
                status=connection.status,
                version=connection.version,
            )
            if organization_id == ORG and public_id == CONNECTION
            else None
        ),
        load_policy=lambda organization_id, candidate: (
            policy if organization_id == ORG and candidate == target else None
        ),
        load_readiness=lambda _connection, _target: readiness,
        lookup_target_facts=lambda candidate: (
            RoleTargetFacts(
                target=target,
                streaming=adapter.streaming,
                cancellation=adapter.cancellation,
                session_affinity=adapter.session_affinity,
                interruption=target.capability == "tts",
                interim_results=target.capability == "stt",
                final_results=target.capability == "stt",
                reasoning_behavior=("low" if target.capability == "llm" else None),
                structured_output_required=False,
                descriptor_revision=descriptor.component_revision,
                adapter_id=adapter.adapter_id,
                adapter_hash=adapter.runtime_artifact_sha256,
            )
            if candidate == target
            else None
        ),
    )
    assignment = service.assign(
        organization_id=ORG,
        actor_user_id=ACTOR,
        role_id=role_id,
        request=ServiceRoleAssignmentUpdate(
            connection_public_id=CONNECTION,
            target=target,
            settings={},
            expected_version=0,
        ),
    )
    return assignment.version


def test_exact_llm_resolution_returns_private_immutable_nonserializable_plan() -> None:
    fixture = _resolver_fixture()
    plan = fixture["resolver"].resolve_llm(
        _context(),
        LlmResolutionRequest(target=LLM_TARGET, connection_public_id=CONNECTION),
    )
    assert plan.target == LLM_TARGET
    assert plan.connection_version == 3
    assert plan.catalog_composition_revision == fixture["catalog"].composition_revision()
    assert "credential_authorization=redacted" in repr(plan)
    with pytest.raises((TypeError, ValueError)):
        json.dumps(plan)
    with pytest.raises(TypeError):
        asdict(plan)
    with pytest.raises(TypeError):
        pickle.dumps(plan.credential_authorization)


def test_same_target_selects_api_or_subscription_adapter_from_concrete_connection() -> None:
    api_fixture = _resolver_fixture(SUBSCRIPTION_TARGET)
    api_plan = api_fixture["resolver"].resolve_llm(
        _context(),
        LlmResolutionRequest(target=SUBSCRIPTION_TARGET, connection_public_id=CONNECTION),
    )
    assert api_plan.adapter_id == "opencode.http.openai"
    assert api_plan.endpoint_profile_id == "openai.official"
    assert api_plan.runtime_profile_id is None

    subscription_fixture = _resolver_fixture(SUBSCRIPTION_TARGET, subscription=True)
    subscription_plan = subscription_fixture["resolver"].resolve_llm(
        _context(),
        LlmResolutionRequest(target=SUBSCRIPTION_TARGET, connection_public_id=CONNECTION),
    )
    assert subscription_plan.adapter_id == "openai.codex-subscription"
    assert subscription_plan.endpoint_profile_id is None
    assert subscription_plan.runtime_profile_id == "openai.codex-v1"
    assert subscription_plan.runtime_revision == "pdo.subscription-profile.v1"

    descriptor = subscription_fixture["catalog"].get_target(SUBSCRIPTION_TARGET)
    subscription_adapter = next(
        adapter
        for adapter in descriptor.adapters
        if adapter.adapter_id == "openai.codex-subscription"
    )
    ambiguous = replace(
        descriptor,
        adapters=(
            *descriptor.adapters,
            subscription_adapter.model_copy(
                update={"adapter_id": "openai.codex-subscription-duplicate"}
            ),
        ),
    )
    with pytest.raises(CatalogAdapterSelectionError) as caught:
        select_catalog_adapter(
            ambiguous,
            connection_kind="subscription_runtime",
            auth_method_id="openai.codex-subscription",
            endpoint_profile_id=None,
            runtime_profile_id="openai.codex-v1",
        )
    assert caught.value.code == "provider.adapter_selection_ambiguous"


def test_agent_capability_facade_is_bounded_and_derived_from_enabled_ready_targets() -> None:
    fixture = _resolver_fixture()
    value = composed_agent_capability_catalog(
        catalog=fixture["catalog"],
        organization_id=ORG,
        connections=fixture["connection_store"].list(ORG),
        target_policies=fixture["policy_service"].list(organization_id=ORG),
        readiness=lambda connection, target: fixture["verification_service"].current(
            fixture["readiness_context"]
        ),
    )

    assert value["catalog_composition_revision"] == fixture["catalog"].composition_revision()
    assert [provider["id"] for provider in value["providers"]] == ["openai"]
    assert [connection["id"] for connection in value["connections"]] == [CONNECTION]
    assert value["models"] == [
        {
            "id": "gpt-5",
            "label": "GPT-5",
            "provider_ids": ["openai"],
            "variants": ["low"],
            "available": True,
            "unavailable_reason": None,
            "reason_codes": [],
        }
    ]
    assert value["harnesses"][0]["id"] == "direct"
    assert value["harnesses"][0]["capabilities"] == {
        "conversation": True,
        "tools": False,
        "delegation": False,
        "director": False,
    }
    assert value["deprecation"]["deprecated"] is True
    assert "gpt-4o" not in json.dumps(value)


def test_cross_organization_and_invalid_purpose_have_fail_closed_parity() -> None:
    resolver = _resolver_fixture()["resolver"]
    with pytest.raises(ProviderResolutionError) as missing:
        resolver.resolve_llm(
            _context(organization_id=OTHER_ORG),
            LlmResolutionRequest(target=LLM_TARGET, connection_public_id=CONNECTION),
        )
    assert missing.value.code == "provider.connection_not_found"

    with pytest.raises(ProviderResolutionError) as harness:
        resolver.resolve_llm(
            _context(harness_id="pipecat-tts"),
            LlmResolutionRequest(target=LLM_TARGET, connection_public_id=CONNECTION),
        )
    assert harness.value.code == "provider.harness_not_allowed"


def test_connection_and_policy_revision_changes_invalidate_exact_readiness() -> None:
    fixture = _resolver_fixture()
    resolver = fixture["resolver"]
    request = LlmResolutionRequest(target=LLM_TARGET, connection_public_id=CONNECTION)
    assert resolver.resolve_llm(_context(), request)

    connection = fixture["connection"]
    fixture["connection_store"].compare_and_set(
        replace(connection, version=connection.version + 1, updated_at=datetime.now(UTC)),
        expected_version=connection.version,
    )
    with pytest.raises(ProviderResolutionError) as stale_connection:
        resolver.resolve_llm(_context(), request)
    assert stale_connection.value.code == "provider.runtime_verification_required"

    fixture = _resolver_fixture()
    fixture["policy_service"].set_enabled(
        organization_id=ORG,
        actor_user_id=ACTOR,
        request=CatalogTargetPolicyUpdate(target=LLM_TARGET, enabled=True, expected_version=1),
    )
    with pytest.raises(ProviderResolutionError) as stale_policy:
        fixture["resolver"].resolve_llm(_context(), request)
    assert stale_policy.value.code == "provider.runtime_verification_required"


def test_persisted_agent_binding_is_rederived_and_closes_launch_toctou() -> None:
    fixture = _resolver_fixture()
    manifest = {
        "agent_id": "agent-fixture",
        "provider": "openai",
        "connection_id": CONNECTION,
        "model": "gpt-5",
        "variant_id": "low",
        "harness_id": "provider-chat",
    }
    plan = resolve_persisted_agent_llm(
        fixture["resolver"],
        organization_id=ORG,
        user_id=ACTOR,
        project_id="project-fixture",
        manifest=manifest,
        purpose="agent.launch",
        session_public_id="session-fixture",
    )
    assert plan is not None
    assert plan.connection_version == 3

    connection = fixture["connection"]
    fixture["connection_store"].compare_and_set(
        replace(connection, version=4, updated_at=datetime.now(UTC)),
        expected_version=3,
    )
    with pytest.raises(ProviderResolutionError) as stale:
        resolve_persisted_agent_llm(
            fixture["resolver"],
            organization_id=ORG,
            user_id=ACTOR,
            project_id="project-fixture",
            manifest=manifest,
            purpose="agent.launch",
            session_public_id="session-fixture",
        )
    assert stale.value.code == "provider.runtime_verification_required"


def test_voice_service_role_requires_exact_voice_evidence_and_session_revision() -> None:
    without_voice = _resolver_fixture(voice=False)
    with pytest.raises(RoleEligibilityError):
        _assign_role(without_voice, LLM_TARGET, "voice.response")

    fixture = _resolver_fixture(voice=True)
    version = _assign_role(fixture, LLM_TARGET, "voice.response")
    binding = fixture["resolver"].resolve_service_role(
        _context(
            purpose="voice.execute",
            expected_assignment_version=version,
        ),
        "voice.response",
    )
    assert binding.llm_plan is not None
    assert binding.speech_binding is None
    assert binding.assignment_version == version
    assert binding.behavior_settings == {"max_output_tokens": 512}

    with pytest.raises(ProviderResolutionError) as stale_session:
        fixture["resolver"].resolve_service_role(
            _context(purpose="voice.execute", expected_assignment_version=version + 1),
            "voice.response",
        )
    assert stale_session.value.code == "provider.service_role_session_stale"


def test_speech_resolution_is_exact_and_requires_voice_verification() -> None:
    without_voice = _resolver_fixture(STT_TARGET, voice=False)
    request = SpeechResolutionRequest(target=STT_TARGET, connection_public_id=CONNECTION)
    context = _context(purpose="speech.construct", harness_id="pipecat-stt")
    with pytest.raises(ProviderResolutionError) as unverified:
        without_voice["resolver"].resolve_speech(context, request)
    assert unverified.value.code == "provider.voice_verification_required"

    fixture = _resolver_fixture(STT_TARGET, voice=True)
    binding = fixture["resolver"].resolve_speech(context, request)
    assert binding.target == STT_TARGET
    assert binding.adapter_id == "pipecat.soniox.stt"


def test_runtime_binding_candidates_are_indivisible_resolver_selected_tuples() -> None:
    fixture = _resolver_fixture(voice=False)
    app = FastAPI()
    app.state.provider_connection_resolver = fixture["resolver"]
    app.state.provider_catalog_service = fixture["catalog"]
    app.state.provider_connection_store = fixture["connection_store"]
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [],
            "query_string": b"",
            "server": ("testserver", 80),
            "client": ("testclient", 50000),
            "scheme": "http",
            "app": app,
        }
    )
    response = _eligible_runtime_binding_candidates(
        request,
        ProjectContext(
            user_id=ACTOR,
            organization_id=ORG,
            organization_public_id="org-fixture",
            organization_membership_id="membership-fixture",
            organization_membership_role="owner",
            project_id="project-fixture",
            project_public_id="project-fixture",
            project_membership_id="project-membership-fixture",
            project_membership_role="owner",
        ),
    )

    assert len(response.items) == 1
    candidate = response.items[0]
    assert candidate.provider == LLM_TARGET.provider_id
    assert candidate.connection_id == CONNECTION
    assert candidate.model == LLM_TARGET.model_id
    assert candidate.variant_id == LLM_TARGET.variant_id
    assert candidate.harness_id == "direct"
    assert candidate.adapter_id == "opencode.http.openai"
    assert response.catalog_composition_revision == fixture["catalog"].composition_revision()
