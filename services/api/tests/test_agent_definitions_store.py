"""Store-level tests for agent definitions + runtime bindings (Postgres)."""

from __future__ import annotations

from pathlib import Path
import re
import shutil

import pytest


class FakeBlobStore:
    def __init__(self, key_prefix: str = "pdo") -> None:
        self.key_prefix = key_prefix
        self.objects: dict[str, bytes] = {}

    def build_key(self, *parts: str) -> str:
        cleaned = [str(p or "").strip().strip("/") for p in parts]
        pieces = [p for p in (self.key_prefix, *cleaned) if p]
        return "/".join(pieces)

    def put_object_bytes(
        self, object_key: str, content: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        self.objects[object_key] = content
        return object_key

    def read_object(self, object_key: str) -> bytes | None:
        return self.objects.get(object_key)


@pytest.fixture()
def store(postgres_db, tmp_path: Path):
    from app.stores.agent_definitions_db import SqlAlchemyAgentDefinitionStore
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.base import Base

    # Ensure tables exist on the test engine metadata.
    Base.metadata.create_all(bind=postgres_db)
    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(email="builder@example.com", display_name="Builder")
    organization = identity.create_organization(
        name="Agent Lab",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=owner["id"],
        name="Agent Project",
        is_default=True,
    )
    repository = tmp_path / "repository"
    repository.mkdir()
    chat = identity.create_chat_session(
        organization_id=organization["id"],
        project_id=project["id"],
        created_by_user_id=owner["id"],
        title="Room",
        mode="scratch",
    )
    return (
        SqlAlchemyAgentDefinitionStore(postgres_db),
        owner,
        organization,
        project,
        chat,
        repository,
    )


def test_create_publish_and_bind_process(store):
    definitions, owner, organization, project, chat, repository = store
    created = definitions.create(
        organization_id=organization["id"],
        project_id=project["id"],
        name="kathleen",
        label="Kathleen",
        provider="openai",
        connection_id="openai-subscription",
        connection_kind="subscription",
        model="native-default",
        harness_id="codex-native",
        cli_base="codex",
        launch_profile_id="agent.codex",
        role="principal",
        agent_type="architect",
        permissions=["repository.read"],
        capabilities=["planning"],
        tools=["search"],
        skills=["architecture-review"],
        restrictions=["no-deploy"],
        created_by_user_id=owner["id"],
        lifecycle_state="draft",
        repository_root=repository,
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
    )
    assert created["lifecycle_state"] == "draft"
    assert created["cli_base"] == "codex"
    assert created["provider"] == "openai"
    assert created["connection_id"] == "openai-subscription"
    assert created["connection_kind"] == "subscription"
    assert created["model"] == "native-default"
    assert created["harness_id"] == "codex-native"
    assert created["role"] == "principal"
    assert created["agent_type"] == "architect"
    assert created["permissions"] == ["repository.read"]
    assert created["capabilities"] == ["planning"]
    assert created["tools"] == ["search"]
    assert created["skills"] == ["architecture-review"]
    assert created["restrictions"] == ["no-deploy"]
    assert created["instruction_path"]
    assert created["personal_db_path"]
    assert created["personal_memory_backend"] == "local"
    assert created["personal_memory_ref"]
    assert created["repository_agent_path"] == f".pdo/agents/{created['public_id']}"
    assert re.fullmatch(r"[0-9a-f]{64}", created["manifest_sha256"])
    agent_root = repository / ".pdo/agents" / created["public_id"]
    assert Path(created["personal_db_path"]) == agent_root / "memory.db"
    assert Path(created["instruction_path"]) == agent_root / "instructions.md"
    assert (agent_root / "agent.json").is_file()
    manifest = (agent_root / "agent.json").read_text(encoding="utf-8")
    assert '"connection_id": "openai-subscription"' in manifest
    assert '"connection_kind": "subscription"' in manifest
    assert '"harness_id": "codex-native"' in manifest

    published = definitions.publish(
        organization_id=organization["id"],
        project_id=project["id"],
        public_id=created["public_id"],
        repository_root=str(repository),
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
    )
    assert published is not None
    assert published["lifecycle_state"] == "published"
    assert published["manifest_sha256"] != created["manifest_sha256"]
    assert '"lifecycle_state": "published"' in (agent_root / "agent.json").read_text(
        encoding="utf-8"
    )

    binding = definitions.upsert_runtime_binding(
        instance_name="grok",
        definition_id=created["id"],
        organization_id=organization["id"],
        chat_session_id=chat["id"],
        process_id=41001,
        vscode_pid=32001,
    )
    assert binding["process_id"] == 41001
    assert binding["vscode_pid"] == 32001
    assert binding["instance_name"] == "grok"

    listed = definitions.list_runtime_bindings(chat_session_id=chat["id"])
    assert len(listed) == 1
    assert listed[0]["vscode_pid"] == 32001


def test_create_rejects_incompatible_nonlegacy_runtime_mapping(store):
    definitions, owner, organization, project, _chat, repository = store

    # grok-build is server-owned now: the legacy subscription identity is
    # rejected before any forged cli/launch profile can be persisted.
    with pytest.raises(
        ValueError,
        match="agent harnesses require a canonical connection public ID",
    ):
        definitions.create(
            organization_id=organization["id"],
            project_id=project["id"],
            name="forged-runtime",
            provider="openai",
            connection_id="openai-subscription",
            connection_kind="subscription",
            model="native-default",
            harness_id="grok-build",
            cli_base="grok",
            launch_profile_id="agent.grok",
            transport="console",
            repository_root=repository,
            organization_public_id=organization["public_id"],
            project_public_id=project["project_public_id"],
            created_by_user_id=owner["id"],
        )


def test_create_uses_repository_local_memory_even_when_object_storage_exists(store):
    definitions, owner, organization, project, _chat, repository = store
    created = definitions.create(
        organization_id=organization["id"],
        project_id=project["id"],
        name="r2agent",
        provider="xai",
        model="grok-3",
        repository_root=repository,
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
        created_by_user_id=owner["id"],
    )
    assert created["personal_memory_backend"] == "local"
    ref = created["personal_memory_ref"]
    assert str(repository / ".pdo") in ref
    assert "agents" in ref
    assert ref.endswith("memory.db")
    assert created["instruction_object_key"] == ""
    assert Path(ref).is_file()


def test_create_retry_adopts_bundle_after_database_commit_failure(store, monkeypatch):
    definitions, owner, organization, project, _chat, repository = store
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session, sessionmaker

    original_sessions = definitions._sessions

    class FailFirstCommitSession(Session):
        failure_armed = True

        def commit(self) -> None:
            if type(self).failure_armed:
                type(self).failure_armed = False
                raise OperationalError(
                    "forced agent-index commit failure",
                    {},
                    RuntimeError("forced agent-index commit failure"),
                )
            super().commit()

    monkeypatch.setattr(
        definitions,
        "_sessions",
        sessionmaker(
            bind=definitions._engine,
            class_=FailFirstCommitSession,
            autoflush=False,
            expire_on_commit=False,
            future=True,
        ),
    )
    create_kwargs = {
        "organization_id": organization["id"],
        "project_id": project["id"],
        "name": "retry-agent",
        "label": "Retry Agent",
        "model": "retry-model",
        "repository_root": repository,
        "organization_public_id": organization["public_id"],
        "project_public_id": project["project_public_id"],
        "created_by_user_id": owner["id"],
    }
    with pytest.raises(OperationalError):
        definitions.create(**create_kwargs)

    agent_roots = list((repository / ".pdo" / "agents").iterdir())
    assert len(agent_roots) == 1
    repository_agent_id = agent_roots[0].name

    monkeypatch.setattr(definitions, "_sessions", original_sessions)
    assert (
        definitions.list_for_project(
            organization_id=organization["id"],
            project_id=project["id"],
        )
        == []
    )

    recovered = definitions.create(**create_kwargs)
    assert recovered["public_id"] == repository_agent_id
    assert [path.name for path in (repository / ".pdo" / "agents").iterdir()] == [
        repository_agent_id
    ]
    assert [
        item["public_id"]
        for item in definitions.list_for_project(
            organization_id=organization["id"],
            project_id=project["id"],
        )
    ] == [repository_agent_id]


def test_reconcile_removes_index_rows_absent_from_repository_authority(store):
    definitions, owner, organization, project, _chat, repository = store
    from app.pdo_repository import discover_agent_bundles, provision_agent_bundle
    from app.stores.agent_definitions_db import AgentDefinition
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    first = definitions.create(
        organization_id=organization["id"],
        project_id=project["id"],
        name="present-agent",
        model="model-present",
        repository_root=repository,
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
        created_by_user_id=owner["id"],
    )
    stale = definitions.create(
        organization_id=organization["id"],
        project_id=project["id"],
        name="stale-agent",
        model="model-stale",
        repository_root=repository,
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
        created_by_user_id=owner["id"],
    )
    shutil.rmtree(repository / ".pdo" / "agents" / stale["public_id"])
    # First repair the repository-owned fleet index, then create a replacement
    # immutable identity with the same canonical name. PostgreSQL still contains
    # the stale name when the single reconciliation call begins.
    discover_agent_bundles(
        repository,
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
        repair_index=True,
    )
    replacement = provision_agent_bundle(
        repository,
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
        agent_id="agent-replacement-01",
        name="stale-agent",
        label="Replacement Agent",
        description="",
        provider="codex",
        model="replacement-model",
        cli_base="codex",
        launch_profile_id="agent.codex",
        transport="console",
        lifecycle_state="draft",
        instruction_text="Replacement repository identity.",
    )
    bundles = discover_agent_bundles(
        repository,
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
        repair_index=True,
    )

    reconciled = definitions.reconcile_repository_agents(
        organization_id=organization["id"],
        project_id=project["id"],
        bundles=bundles,
        created_by_user_id=owner["id"],
    )

    assert {item["public_id"] for item in reconciled} == {
        first["public_id"],
        replacement.agent_id,
    }
    assert {
        item["public_id"]
        for item in definitions.list_for_project(
            organization_id=organization["id"],
            project_id=project["id"],
        )
    } == {first["public_id"], replacement.agent_id}
    assert (
        definitions.get_by_public_id(
            organization_id=organization["id"],
            project_id=project["id"],
            public_id=stale["public_id"],
        )
        is None
    )
    with Session(definitions._engine) as session:
        stale_row = session.scalar(
            select(AgentDefinition).where(AgentDefinition.public_id == stale["public_id"])
        )
        assert stale_row is None
    replacement_row = definitions.get_by_public_id(
        organization_id=organization["id"],
        project_id=project["id"],
        public_id=replacement.agent_id,
    )
    assert replacement_row is not None
    assert replacement_row["name"] == "stale-agent"
    assert replacement.agent_id != stale["public_id"]


def test_get_by_public_id_is_organization_and_project_scoped(store):
    definitions, owner, organization, project, _chat, repository = store
    from app.stores.identity_db import SqlAlchemyIdentityStore

    created = definitions.create(
        organization_id=organization["id"],
        project_id=project["id"],
        name="scoped",
        model="m1",
        repository_root=repository,
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
        created_by_user_id=owner["id"],
    )
    identity = SqlAlchemyIdentityStore(definitions._engine)
    other = identity.create_organization(name="Other", created_by_user_id=owner["id"])
    other_project = identity.create_project(
        organization_id=other["id"],
        created_by_user_id=owner["id"],
        name="Other Project",
        is_default=True,
    )
    sibling_project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=owner["id"],
        name="Sibling Project",
    )
    sibling_repository = repository.parent / "sibling-repository"
    sibling_repository.mkdir()
    assert (
        definitions.get_by_public_id(
            organization_id=other["id"],
            project_id=other_project["id"],
            public_id=created["public_id"],
        )
        is None
    )
    assert (
        definitions.get_by_public_id(
            organization_id=organization["id"],
            project_id=sibling_project["id"],
            public_id=created["public_id"],
        )
        is None
    )
    assert (
        definitions.get_by_public_id(
            organization_id=organization["id"],
            project_id=project["id"],
            public_id=created["public_id"],
        )
        is not None
    )

    same_name = definitions.create(
        organization_id=organization["id"],
        project_id=sibling_project["id"],
        name="scoped",
        model="m2",
        repository_root=sibling_repository,
        organization_public_id=organization["public_id"],
        project_public_id=sibling_project["project_public_id"],
        created_by_user_id=owner["id"],
    )
    assert same_name["project_id"] == sibling_project["id"]
    assert same_name["personal_db_path"] != created["personal_db_path"]
