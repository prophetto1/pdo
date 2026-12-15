from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI

from app.agent_execution import (
    AgentExecutionContext,
    AgentInvocationRecord,
    AuthorizedAgentExecution,
    PdoAgentExecutionFacade,
)
from app.auth.deps import current_session
from app.provider_actions import InMemoryProviderActionStore, ProviderConnectionActionService
from app.provider_catalog import ProviderCatalogService, select_catalog_adapter
from app.provider_connections import (
    InMemoryProviderConnectionStore,
    ProviderConnection,
    ProviderConnectionService,
)
from app.provider_credentials import CredentialCrypto, CredentialKeyring
from app.provider_execution import DeterministicFakeProviderExecutionService, ProviderMessage
from app.provider_resolution import (
    ProviderConnectionResolver,
    ResolverContext,
    ResolvedSpeechBinding,
    policy_revision,
)
from app.provider_target_policies import (
    InMemoryProviderTargetPolicyStore,
    ProviderTargetPolicyService,
)
from app.provider_verification import (
    InMemoryProviderVerificationStore,
    ProviderReadiness,
    ProviderVerificationService,
    ReadinessContext,
    TrustedVerificationResult,
)
from app.routes.provider_catalog import router as provider_catalog_router
from app.routes.provider_connections import router as provider_connections_router
from app.routes.service_roles import router as service_roles_router
from app.schemas.provider_catalog import validate_catalog_artifact_path
from app.schemas.provider_connections import (
    CatalogTarget,
    LlmTarget,
    ServiceRoleAssignmentUpdate,
    SttTarget,
    target_fingerprint,
)
from app.service_roles import (
    ConnectionEligibility,
    InMemoryServiceRoleAssignmentStore,
    RoleTargetFacts,
    ServiceRoleAssignmentService,
    ServiceRoleRegistry,
)
from app.settings import Settings
from app.subscription_runtimes import SubscriptionRuntimeRegistry


REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = REPO_ROOT / "packages/provider-catalog/test/fixtures"
ORG = "11111111-1111-1111-1111-111111111111"
ORG_PUBLIC = "org_fixture"
OTHER_ORG_PUBLIC = "org_other"
OWNER = "22222222-2222-2222-2222-222222222222"
MEMBER = "44444444-4444-4444-4444-444444444444"
PROJECT = "project-provider-fixture"
AGENT = "agent-provider-fixture"
SESSION = "session-provider-fixture"


class FakeIdentityStore:
    def __init__(self, role: Literal["owner", "admin", "member"] = "owner") -> None:
        self.role = role

    def get_organization_by_public_id(self, public_id: str):
        if public_id != ORG_PUBLIC:
            return None
        return {"id": ORG, "public_id": ORG_PUBLIC, "status": "active"}

    def get_membership(self, *, organization_id: str, user_id: str):
        if organization_id != ORG:
            return None
        return {
            "id": "membership-fixture",
            "role": self.role,
            "status": "active",
            "user_id": user_id,
        }


def fixture_catalog() -> ProviderCatalogService:
    return ProviderCatalogService(
        llm_catalog=validate_catalog_artifact_path(FIXTURES / "llm-catalog.v1.json"),
        llm_runtime=validate_catalog_artifact_path(FIXTURES / "llm-runtime.v1.json"),
        voice_services=validate_catalog_artifact_path(FIXTURES / "voice-services.v1.json"),
        voice_runtime=validate_catalog_artifact_path(FIXTURES / "voice-runtime.v1.json"),
    )


class ProviderApiFixture:
    def __init__(
        self,
        role: Literal["owner", "admin", "member"] = "owner",
        *,
        catalog: ProviderCatalogService | None = None,
    ) -> None:
        self.app = FastAPI()
        self.app.include_router(provider_catalog_router)
        self.app.include_router(provider_connections_router)
        self.app.include_router(service_roles_router)
        self.app.state.identity_store = FakeIdentityStore(role)
        self.app.dependency_overrides[current_session] = lambda: {
            "user_id": OWNER if role == "owner" else MEMBER
        }

        self.catalog = catalog or fixture_catalog()
        self.connections = InMemoryProviderConnectionStore()
        self.policies = InMemoryProviderTargetPolicyStore()
        self.verifications = InMemoryProviderVerificationStore()
        self.role_assignments = InMemoryServiceRoleAssignmentStore()
        self.actions = InMemoryProviderActionStore()
        self.connection_service = ProviderConnectionService(
            self.connections,
            lookup_provider=self.catalog.connection_facts,
            crypto=CredentialCrypto(
                CredentialKeyring.parse(
                    '{"test":"MDAxMTIyMzM0NDU1NjY3Nzg4ODk5YWFiYmNjZGVlZmY"}',
                    "test",
                )
            ),
        )
        self.verification_service = ProviderVerificationService(self.verifications)
        self.policy_service = ProviderTargetPolicyService(
            self.policies,
            lookup_target=self.catalog.target_snapshot,
        )
        self.role_registry = ServiceRoleRegistry()
        self.action_service = ProviderConnectionActionService(
            self.actions,
            runner=self._action_runner,
        )
        self.role_service = ServiceRoleAssignmentService(
            self.role_registry,
            self.role_assignments,
            load_connection=self._connection_eligibility,
            load_policy=lambda organization_id, target: self.policy_service.get(
                organization_id=organization_id,
                target=target,
            ),
            load_readiness=self._role_readiness,
            lookup_target_facts=self._role_target_facts,
        )
        self.resolver = ProviderConnectionResolver(
            catalog=self.catalog,
            connections=self.connections,
            policies=self.policies,
            verifications=self.verification_service,
            service_roles=self.role_registry,
            role_assignments=self.role_assignments,
            subscription_runtimes=SubscriptionRuntimeRegistry(Settings()),
        )

        state = self.app.state
        state.provider_catalog_service = self.catalog
        state.provider_catalog_enabled = True
        state.provider_connection_store = self.connections
        state.provider_connection_service = self.connection_service
        state.provider_target_policy_store = self.policies
        state.provider_target_policy_service = self.policy_service
        state.provider_verification_store = self.verifications
        state.provider_verification_service = self.verification_service
        state.service_role_registry = self.role_registry
        state.service_role_assignment_store = self.role_assignments
        state.service_role_assignment_service = self.role_service
        state.provider_connection_resolver = self.resolver
        state.provider_readiness_projection = self.readiness
        state.provider_action_store = self.actions
        state.provider_action_service = self.action_service
        state.provider_action_runner_available = True

    @staticmethod
    async def _action_runner(action, emit, cancelled):
        await emit("started", {"phase": "running"})
        if cancelled.is_set():
            await emit("cancelled", {"reason_code": "provider.action_cancelled"})
        else:
            await emit("succeeded", {"result_code": "provider.action_succeeded"})

    def create_connected_connection(
        self,
        target: CatalogTarget,
        *,
        public_id: str = "pc_0123456789abcdef0123456789abcdef",
        organization_id: str = ORG,
    ) -> ProviderConnection:
        now = datetime.now(UTC)
        speech = target.capability != "llm"
        return self.connections.create(
            ProviderConnection(
                internal_id=None,
                public_id=public_id,
                organization_id=organization_id,
                label=f"{target.provider_id} fixture",
                provider_id=target.provider_id,
                connection_kind="api",
                auth_method_id=("soniox.api-key" if speech else "openai.api-key"),
                capabilities=frozenset({target.capability}),
                endpoint_profile_id=(None if speech else "openai.official"),
                runtime_profile_id=None,
                enabled=True,
                status="connected",
                last_error_code=None,
                credential_expires_at=None,
                version=3,
                created_by_user_id=OWNER,
                updated_by_user_id=OWNER,
                created_at=now,
                updated_at=now,
                secret_present=True,
            )
        )

    def enable_and_verify(
        self,
        connection: ProviderConnection,
        target: CatalogTarget,
        *,
        voice: bool,
    ) -> None:
        from app.schemas.provider_connections import CatalogTargetPolicyUpdate

        policy = self.policy_service.set_enabled(
            organization_id=connection.organization_id,
            actor_user_id=OWNER,
            request=CatalogTargetPolicyUpdate(
                target=target,
                enabled=True,
                expected_version=0,
            ),
        )
        descriptor = self.catalog.get_target(target)
        adapter = select_catalog_adapter(
            descriptor,
            connection_kind=connection.connection_kind,
            auth_method_id=connection.auth_method_id,
            endpoint_profile_id=connection.endpoint_profile_id,
            runtime_profile_id=connection.runtime_profile_id,
        )
        context = ReadinessContext(
            organization_id=connection.organization_id,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            capability=target.capability,
            target=target,
            cataloged=True,
            packaged=True,
            connected=True,
            target_enabled=True,
            catalog_composition_revision=self.catalog.composition_revision(),
            descriptor_revision=descriptor.component_revision,
            adapter_id=adapter.adapter_id,
            adapter_hash=adapter.runtime_artifact_sha256,
            runtime_revision=adapter.runtime_revision,
            policy_revision=policy_revision(policy),
        )
        kinds = ("runtime", "voice") if voice else ("runtime",)
        for kind in kinds:
            self.verification_service.record(
                TrustedVerificationResult.create(
                    context=context,
                    verification_kind=kind,
                    passed=True,
                    prerequisites={
                        "cataloged": True,
                        "packaged": True,
                        "connected": True,
                        "target_enabled": True,
                    },
                    metrics={"stream_chunk_count": 2},
                    safe_error_code=None,
                    verifier_version="provider-api-fixture-v1",
                    actor_user_id=OWNER,
                )
            )

    def readiness(
        self,
        connection: ProviderConnection,
        target: CatalogTarget,
    ) -> ProviderReadiness:
        descriptor = self.catalog.get_target(target)
        adapter = select_catalog_adapter(
            descriptor,
            connection_kind=connection.connection_kind,
            auth_method_id=connection.auth_method_id,
            endpoint_profile_id=connection.endpoint_profile_id,
            runtime_profile_id=connection.runtime_profile_id,
        )
        policy = self.policies.get(connection.organization_id, target_fingerprint(target))
        return self.verification_service.current(
            ReadinessContext(
                organization_id=connection.organization_id,
                connection_public_id=connection.public_id,
                connection_version=connection.version,
                capability=target.capability,
                target=target,
                cataloged=True,
                packaged=True,
                connected=connection.enabled and connection.status == "connected",
                target_enabled=bool(policy and policy.enabled),
                catalog_composition_revision=self.catalog.composition_revision(),
                descriptor_revision=descriptor.component_revision,
                adapter_id=adapter.adapter_id,
                adapter_hash=adapter.runtime_artifact_sha256,
                runtime_revision=adapter.runtime_revision,
                policy_revision=(policy_revision(policy) if policy else "policy:none"),
            )
        )

    def _connection_eligibility(self, organization_id: str, public_id: str):
        connection = self.connections.get(organization_id, public_id)
        if connection is None:
            return None
        return ConnectionEligibility(
            organization_id=connection.organization_id,
            public_id=connection.public_id,
            provider_id=connection.provider_id,
            capabilities=connection.capabilities,
            enabled=connection.enabled,
            status=connection.status,
            version=connection.version,
        )

    def _role_readiness(self, connection: ConnectionEligibility, target: CatalogTarget):
        current = self.connections.get(connection.organization_id, connection.public_id)
        assert current is not None
        return self.readiness(current, target)

    def _role_target_facts(self, target: CatalogTarget):
        descriptor = self.catalog.get_target(target)
        adapters = descriptor.adapters
        if not adapters:
            return None
        return RoleTargetFacts(
            target=target,
            streaming=all(adapter.streaming for adapter in adapters),
            cancellation=all(adapter.cancellation for adapter in adapters),
            session_affinity=all(adapter.session_affinity for adapter in adapters),
            interruption=target.capability == "tts",
            interim_results=target.capability == "stt",
            final_results=target.capability == "stt",
            reasoning_behavior=("low" if target.capability == "llm" else None),
            structured_output_required=False,
            descriptor_revision=descriptor.component_revision,
            adapter_id=(adapters[0].adapter_id if len(adapters) == 1 else "static-candidate-set"),
            adapter_hash=(
                adapters[0].runtime_artifact_sha256
                if len(adapters) == 1
                else self.catalog.composition_revision()
            ),
        )


@dataclass(frozen=True)
class VoiceProviderHandoffFixture:
    """Network-free bridge inputs owned by the provider foundation tests."""

    speech_binding: ResolvedSpeechBinding
    agent_facade: PdoAgentExecutionFacade
    execution_context: AgentExecutionContext
    agent_public_id: str
    session_public_id: str
    invocation_records: list[AgentInvocationRecord]


def voice_provider_handoff_fixture() -> VoiceProviderHandoffFixture:
    """Return the exact safe seams consumed by the companion voice lane.

    The speech binding stays server-private and carries an opaque credential
    authorization marker. The bridge receives only the agent facade and safe
    room events; it never receives an LLM execution plan or credential.
    """

    fixture = ProviderApiFixture()
    llm_target = LlmTarget(
        capability="llm",
        provider_id="openai",
        model_id="gpt-5",
        variant_id="low",
    )
    stt_target = SttTarget(
        capability="stt",
        provider_id="soniox",
        service_id="soniox.streaming-stt",
        model_id="stt-rt-v5",
    )
    llm_connection = fixture.create_connected_connection(
        llm_target,
        public_id="pc_11111111111111111111111111111111",
    )
    stt_connection = fixture.create_connected_connection(
        stt_target,
        public_id="pc_22222222222222222222222222222222",
    )
    fixture.enable_and_verify(llm_connection, llm_target, voice=True)
    fixture.enable_and_verify(stt_connection, stt_target, voice=True)
    voice_response = fixture.role_service.assign(
        organization_id=ORG,
        actor_user_id=OWNER,
        role_id="voice.response",
        request=ServiceRoleAssignmentUpdate(
            connection_public_id=llm_connection.public_id,
            target=llm_target,
            settings={},
            expected_version=0,
        ),
    )
    fixture.role_service.assign(
        organization_id=ORG,
        actor_user_id=OWNER,
        role_id="voice.transcription",
        request=ServiceRoleAssignmentUpdate(
            connection_public_id=stt_connection.public_id,
            target=stt_target,
            settings={},
            expected_version=0,
        ),
    )
    role_binding = fixture.resolver.resolve_service_role(
        ResolverContext(
            organization_id=ORG,
            user_id=OWNER,
            project_id=PROJECT,
            purpose="voice.session",
            harness_id="pipecat-stt",
        ),
        "voice.transcription",
    )
    assert role_binding.speech_binding is not None
    records: list[AgentInvocationRecord] = []
    facade = PdoAgentExecutionFacade(
        resolver=fixture.resolver,
        provider_execution=DeterministicFakeProviderExecutionService(("Hello", " from PDO.")),
        authorize_execution=lambda context, agent, session: (
            AuthorizedAgentExecution(
                organization_id=ORG,
                project_id=PROJECT,
                agent_public_id=AGENT,
                session_public_id=SESSION,
                harness_id="provider-chat",
                target=llm_target,
                connection_public_id=llm_connection.public_id,
            )
            if context.organization_id == ORG and agent == AGENT and session == SESSION
            else None
        ),
        load_authorized_history=lambda _authorized: (
            ProviderMessage(role="system", content="You are the PDO voice fixture."),
        ),
        record_invocation=records.append,
        authorize_cancellation=lambda context, _invocation: context.organization_id == ORG,
    )
    return VoiceProviderHandoffFixture(
        speech_binding=role_binding.speech_binding,
        agent_facade=facade,
        execution_context=AgentExecutionContext(
            organization_id=ORG,
            user_id=OWNER,
            project_id=PROJECT,
            mode="voice",
            execution_service_role_id="voice.response",
            voice_profile_public_id="vp_provider_fixture",
            expected_service_role_assignment_version=voice_response.version,
        ),
        agent_public_id=AGENT,
        session_public_id=SESSION,
        invocation_records=records,
    )
