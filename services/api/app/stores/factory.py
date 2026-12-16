"""Store factories for API-owned persistence backends."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.database import database_settings
from app.stores.agent_definitions_db import SqlAlchemyAgentDefinitionStore
from app.stores.agent_builds_db import AgentBuildStore
from app.stores.harness_catalog_db import HarnessCatalogStore
from app.stores.agent_queue import SqlAlchemyAgentQueueStore
from app.stores.hats import SqlAlchemyHatStore
from app.stores.home_start_db import SqlAlchemyHomeStartStore
from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.image_dock_db import SqlAlchemyImageDockStore
from app.stores.issues_db import SqlAlchemyIssueStore
from app.stores.jobs_db import SqlAlchemyJobStore
from app.stores.knowledge_bases_db import SqlAlchemyKnowledgeBaseStore
from app.stores.library_db import SqlAlchemyLibraryStore
from app.stores.local_runtime_bindings_db import SqlAlchemyLocalRuntimeBindingStore
from app.stores.locked_db import SqlAlchemyLockedStore
from app.stores.routing_decisions_db import SqlAlchemyRoutingDecisionStore
from app.stores.rules_db import SqlAlchemyRuleStore
from app.stores.model_providers_db import SqlAlchemyModelProviderStore
from app.stores.messages_db import SqlAlchemyMessageStore
from app.stores.platform_voice_config_db import SqlAlchemyPlatformVoiceConfigStore
from app.stores.provider_connections_db import (
    SqlAlchemyProviderActionStore,
    SqlAlchemyProviderConnectionStore,
    SqlAlchemyProviderTargetPolicyStore,
    SqlAlchemyProviderVerificationStore,
)
from app.stores.repository_catalog_db import SqlAlchemyRepositoryCatalogStore
from app.stores.routines_db import SqlAlchemyRoutineStore
from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore
from app.stores.runtime_state import SqlAlchemyRuntimeStateStore
from app.stores.schedules import SqlAlchemyScheduleStore
from app.stores.session_chats_db import SqlAlchemySessionChatStore
from app.stores.sessions import SqlAlchemySessionStore
from app.stores.settings import SqlAlchemySettingsStore
from app.stores.service_role_assignments_db import SqlAlchemyServiceRoleAssignmentStore
from app.stores.skills_db import SqlAlchemySkillStore
from app.stores.summaries import SqlAlchemySummaryStore
from app.stores.visual_manifest_db import SqlAlchemyVisualManifestStore
from app.stores.voice_profiles_db import SqlAlchemyVoiceProfileStore
from app.stores.voice_sessions_db import SqlAlchemyVoiceSessionStore


SERVICE_ROOT = Path(__file__).resolve().parents[2]


def _local_repository_roots(config: dict[str, Any]) -> list[str]:
    raw_roots = config.get("home", {}).get("local_repository_roots", [])
    if not isinstance(raw_roots, list):
        return []
    roots: list[str] = []
    for raw_root in raw_roots:
        if not isinstance(raw_root, str) or not raw_root.strip():
            continue
        root = Path(raw_root).expanduser()
        if not root.is_absolute():
            root = (SERVICE_ROOT / root).resolve()
        roots.append(str(root))
    return roots


def _postgres_url(config: dict[str, Any]) -> str:
    return database_settings(config).url


def create_settings_store(config: dict[str, Any]) -> SqlAlchemySettingsStore:
    return SqlAlchemySettingsStore(_postgres_url(config))


def create_summary_store(config: dict[str, Any], file_path: str) -> SqlAlchemySummaryStore:
    del file_path
    return SqlAlchemySummaryStore(_postgres_url(config))


def create_schedule_store(config: dict[str, Any], file_path: str) -> SqlAlchemyScheduleStore:
    del file_path
    return SqlAlchemyScheduleStore(_postgres_url(config))


def create_session_store(
    config: dict[str, Any],
    file_path: str,
    templates_dir: str | None = None,
) -> SqlAlchemySessionStore:
    del file_path
    return SqlAlchemySessionStore(_postgres_url(config), templates_dir=templates_dir)


def create_hat_store(config: dict[str, Any], file_path: str) -> SqlAlchemyHatStore:
    del file_path
    return SqlAlchemyHatStore(_postgres_url(config))


def create_agent_queue_store(config: dict[str, Any], file_path: str, *, engine=None) -> SqlAlchemyAgentQueueStore:
    del file_path
    return SqlAlchemyAgentQueueStore(engine if engine is not None else _postgres_url(config))


def create_agent_build_store(config: dict[str, Any]) -> AgentBuildStore:
    return AgentBuildStore(_postgres_url(config))


def create_harness_catalog_store(config: dict[str, Any]) -> HarnessCatalogStore:
    return HarnessCatalogStore(_postgres_url(config))


def create_agent_definition_store(config: dict[str, Any]) -> SqlAlchemyAgentDefinitionStore:
    return SqlAlchemyAgentDefinitionStore(_postgres_url(config))


def create_runtime_state_store(config: dict[str, Any]) -> SqlAlchemyRuntimeStateStore:
    return SqlAlchemyRuntimeStateStore(_postgres_url(config))


def create_rule_store(config: dict[str, Any], file_path: str) -> SqlAlchemyRuleStore:
    del file_path
    return SqlAlchemyRuleStore(_postgres_url(config))


def create_job_store(config: dict[str, Any], file_path: str) -> SqlAlchemyJobStore:
    del file_path
    return SqlAlchemyJobStore(_postgres_url(config))


def create_locked_store(config: dict[str, Any], file_path: str) -> SqlAlchemyLockedStore:
    del file_path
    return SqlAlchemyLockedStore(_postgres_url(config))


def create_model_provider_store(
    config: dict[str, Any],
    file_path: str,
) -> SqlAlchemyModelProviderStore:
    del file_path
    return SqlAlchemyModelProviderStore(_postgres_url(config))


def create_provider_connection_store(
    config: dict[str, Any],
) -> SqlAlchemyProviderConnectionStore:
    return SqlAlchemyProviderConnectionStore(_postgres_url(config))


def create_provider_verification_store(
    config: dict[str, Any],
) -> SqlAlchemyProviderVerificationStore:
    return SqlAlchemyProviderVerificationStore(_postgres_url(config))


def create_provider_target_policy_store(
    config: dict[str, Any],
) -> SqlAlchemyProviderTargetPolicyStore:
    return SqlAlchemyProviderTargetPolicyStore(_postgres_url(config))


def create_service_role_assignment_store(
    config: dict[str, Any],
) -> SqlAlchemyServiceRoleAssignmentStore:
    return SqlAlchemyServiceRoleAssignmentStore(_postgres_url(config))


def create_provider_action_store(
    config: dict[str, Any],
) -> SqlAlchemyProviderActionStore:
    return SqlAlchemyProviderActionStore(_postgres_url(config))


def create_home_start_store(
    config: dict[str, Any],
    file_path: str,
) -> SqlAlchemyHomeStartStore:
    del file_path
    return SqlAlchemyHomeStartStore(_postgres_url(config))


def create_repository_catalog_store(
    config: dict[str, Any],
) -> SqlAlchemyRepositoryCatalogStore:
    return SqlAlchemyRepositoryCatalogStore(
        _postgres_url(config),
        configured_roots=_local_repository_roots(config),
    )


def create_image_dock_store(config: dict[str, Any]) -> SqlAlchemyImageDockStore:
    return SqlAlchemyImageDockStore(_postgres_url(config))


def create_session_chat_store(config: dict[str, Any]) -> SqlAlchemySessionChatStore:
    return SqlAlchemySessionChatStore(_postgres_url(config))


def create_runtime_invocation_store(
    config: dict[str, Any],
) -> SqlAlchemyRuntimeInvocationStore:
    return SqlAlchemyRuntimeInvocationStore(_postgres_url(config))


def create_local_runtime_binding_store(
    config: dict[str, Any],
) -> SqlAlchemyLocalRuntimeBindingStore:
    return SqlAlchemyLocalRuntimeBindingStore(_postgres_url(config))


def create_routing_decision_store(config: dict[str, Any]) -> SqlAlchemyRoutingDecisionStore:
    return SqlAlchemyRoutingDecisionStore(_postgres_url(config))


def create_identity_store(config: dict[str, Any]) -> SqlAlchemyIdentityStore:
    """Identity/auth is Postgres-only."""
    return SqlAlchemyIdentityStore(_postgres_url(config))


def create_visual_manifest_store(
    config: dict[str, Any],
) -> SqlAlchemyVisualManifestStore:
    return SqlAlchemyVisualManifestStore(_postgres_url(config))


def create_platform_voice_config_store(
    config: dict[str, Any],
) -> SqlAlchemyPlatformVoiceConfigStore:
    return SqlAlchemyPlatformVoiceConfigStore(_postgres_url(config))


def create_voice_profile_store(
    config: dict[str, Any],
) -> SqlAlchemyVoiceProfileStore:
    return SqlAlchemyVoiceProfileStore(_postgres_url(config))


def create_voice_session_store(
    config: dict[str, Any],
) -> SqlAlchemyVoiceSessionStore:
    return SqlAlchemyVoiceSessionStore(_postgres_url(config))


def create_library_store(config: dict[str, Any]) -> SqlAlchemyLibraryStore:
    return SqlAlchemyLibraryStore(_postgres_url(config))


def create_knowledge_base_store(config: dict[str, Any]) -> SqlAlchemyKnowledgeBaseStore:
    return SqlAlchemyKnowledgeBaseStore(_postgres_url(config))


def create_issue_store(config: dict[str, Any]) -> SqlAlchemyIssueStore:
    return SqlAlchemyIssueStore(_postgres_url(config))


def create_skill_store(config: dict[str, Any]) -> SqlAlchemySkillStore:
    return SqlAlchemySkillStore(_postgres_url(config))


def create_routine_store(config: dict[str, Any]) -> SqlAlchemyRoutineStore:
    return SqlAlchemyRoutineStore(_postgres_url(config))


def _configured_agent_names(config: dict[str, Any]) -> frozenset[str]:
    agents = config.get("agents", {})
    if not isinstance(agents, dict):
        return frozenset()
    return frozenset(str(name) for name in agents.keys())


def create_message_store(
    config: dict[str, Any],
    file_path: str,
) -> SqlAlchemyMessageStore:
    del file_path
    return SqlAlchemyMessageStore(
        _postgres_url(config),
        agent_names=_configured_agent_names(config),
    )
