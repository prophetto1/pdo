"""Repository-authoritative agent definitions with a PostgreSQL live index.

Durable product identity: project-local ``.pdo/agents/<id>`` bundles.
Queryable product index: project-scoped ``agent_definitions`` rows.
Ephemeral runtime presence: agent_runtime_bindings (instance_name + PIDs + session).
"""

from __future__ import annotations

import re
import secrets
import threading
import time
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.agent_capabilities import validate_persisted_agent_runtime
from app.database import create_database_engine, normalize_database_url
from app.pdo_repository import (
    PdoAgentBundle,
    PdoRepositoryError,
    agent_manifest_sha256,
    discover_agent_bundles,
    provision_agent_bundle,
    update_agent_bundle_lifecycle,
)
from app.stores.base import Base
from app.stores.identity_db import Project

_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_PUBLIC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9._-]{0,119}$")
LIFECYCLE_STATES = frozenset({"draft", "published", "archived"})
TRANSPORTS = frozenset({"console", "pty"})
CONNECTION_KINDS = frozenset(
    {
        "subscription",
        "api",
        "legacy",
        "subscription_runtime",
        "gateway",
        "local_runtime",
    }
)


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def new_agent_public_id() -> str:
    return f"agent-{secrets.token_hex(10)}"


def _now() -> float:
    return time.time()


class AgentDefinitionRevision(Base):
    __tablename__ = "agent_definition_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id", "agent_public_id"],
            ["agent_definitions.organization_id", "agent_definitions.project_id", "agent_definitions.public_id"],
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "agent_public_id", "previous_revision_id"],
            ["agent_definition_revisions." + key for key in
             ("organization_id", "project_id", "agent_public_id", "revision_id")],
        ),
        UniqueConstraint("organization_id", "project_id", "save_key_sha256"),
        UniqueConstraint("organization_id", "project_id", "agent_public_id", "previous_revision_id"),
        Index("uq_agent_definition_initial_revision", "organization_id", "project_id", "agent_public_id",
              unique=True, postgresql_where=text("previous_revision_id IS NULL")),
        CheckConstraint("previous_revision_id IS DISTINCT FROM revision_id"),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$' AND byte_count > 0"),
        CheckConstraint("save_key_sha256 ~ '^[0-9a-f]{64}$' AND request_sha256 ~ '^[0-9a-f]{64}$'"),
        CheckConstraint("schema_version > 0 AND length(object_key) BETWEEN 1 AND 1024"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True)
    agent_public_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    revision_id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True)
    previous_revision_id: Mapped[uuid.UUID | None] = mapped_column(Uuid())
    schema_version: Mapped[int] = mapped_column(Integer)
    object_key: Mapped[str] = mapped_column(Text, unique=True)
    content_sha256: Mapped[str] = mapped_column(String(64))
    byte_count: Mapped[int] = mapped_column(BigInteger)
    save_key_sha256: Mapped[str] = mapped_column(String(64))
    request_sha256: Mapped[str] = mapped_column(String(64))
    saved_by: Mapped[uuid.UUID] = mapped_column(Uuid(), ForeignKey("users.id"))
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentDefinition(Base):
    __tablename__ = "agent_definitions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id", "public_id", "current_revision_id"],
            ["agent_definition_revisions." + key for key in
             ("organization_id", "project_id", "agent_public_id", "revision_id")],
            name="fk_agent_current_revision", deferrable=True, initially="DEFERRED", use_alter=True,
        ),
        CheckConstraint(
            """(definition_source = 'repository' AND current_revision_id IS NULL
                     AND provider IS NOT NULL AND model IS NOT NULL AND connection_id IS NOT NULL
                     AND connection_kind IS NOT NULL AND cli_base IS NOT NULL
                     AND launch_profile_id IS NOT NULL AND transport IS NOT NULL)
                    OR
                    (definition_source = 'project_r2' AND current_revision_id IS NOT NULL
                     AND personal_memory_backend = 'postgres' AND lifecycle_state = 'draft'
                     AND instruction_path = '' AND personal_db_path = '' AND repository_agent_path = ''
                     AND instruction_object_key = '' AND manifest_sha256 = ''
                     AND cli_base IS NULL AND launch_profile_id IS NULL AND transport IS NULL
                     AND connection_id IS NULL AND connection_kind IS NULL AND model IS NULL)""",
            name="ck_agent_definition_origin",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_agent_definitions_organization_project",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "public_id",
            name="uq_agent_definitions_project_public",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "name",
            name="uq_agent_definitions_project_name",
        ),
        CheckConstraint(
            "manifest_sha256 = '' or manifest_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_agent_definitions_manifest_sha256",
        ),
        CheckConstraint(
            "connection_kind IN ('subscription', 'api', 'legacy', "
            "'subscription_runtime', 'gateway', 'local_runtime')",
            name="ck_agent_definitions_connection_kind",
        ),
    )

    definition_source: Mapped[str] = mapped_column(String(16), server_default="repository")
    current_revision_id: Mapped[uuid.UUID | None] = mapped_column(Uuid())
    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False, index=True)
    public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Durable model identity (Postgres).
    provider: Mapped[str | None] = mapped_column(String(128), nullable=True, default="openai")
    connection_id: Mapped[str | None] = mapped_column(String(120), nullable=True, default="legacy")
    connection_kind: Mapped[str | None] = mapped_column(String(32), nullable=True, default="legacy")
    model: Mapped[str | None] = mapped_column(String(256), nullable=True, default="")
    provider_variant_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    harness_id: Mapped[str] = mapped_column(String(120), nullable=False, default="legacy")
    voice_profile_public_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    instruction_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    personal_db_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Personal memory locator (local work-copy path, R2 object key, or libsql URL).
    personal_memory_backend: Mapped[str] = mapped_column(String(32), nullable=False, default="local")
    personal_memory_ref: Mapped[str] = mapped_column(Text, nullable=False, default="")
    instruction_object_key: Mapped[str] = mapped_column(Text, nullable=False, default="")
    repository_agent_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # Optional CLI invoker mapping (existing launcher path).
    cli_base: Mapped[str | None] = mapped_column(String(80), nullable=True)
    launch_profile_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    transport: Mapped[str | None] = mapped_column(String(32), nullable=True, default="console")
    lifecycle_state: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class AgentRuntimeBinding(Base):
    """Ephemeral invoker binding: which process is which instance in which room.

    process_id  — wrapper / bridge OS PID
    vscode_pid  — VS Code-family editor PID when the agent was launched from that host
    """

    __tablename__ = "agent_runtime_bindings"

    instance_name: Mapped[str] = mapped_column(String(120), primary_key=True)
    definition_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("agent_definitions.id", ondelete="SET NULL"), nullable=True
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True
    )
    chat_session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True
    )
    process_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vscode_pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    health_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class SqlAlchemyAgentDefinitionStore:
    def __init__(self, database_url: str | Engine):
        if isinstance(database_url, Engine):
            self._engine = database_url
        else:
            url = normalize_database_url(database_url)
            if not url:
                raise ValueError("database_url is required")
            self._engine = create_database_engine(url)
        self._sessions = sessionmaker(
            bind=self._engine, autoflush=False, expire_on_commit=False, future=True
        )
        self._lock = threading.Lock()

    def create(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        name: str,
        label: str | None = None,
        description: str = "",
        provider: str = "codex",
        connection_id: str | None = None,
        connection_kind: str | None = None,
        model: str = "",
        variant_id: str | None = None,
        harness_id: str | None = None,
        voice_profile_public_id: str | None = None,
        cli_base: str | None = None,
        launch_profile_id: str | None = None,
        transport: str = "console",
        repository_root: str,
        organization_public_id: str,
        project_public_id: str,
        instruction_text: str | None = None,
        created_by_user_id: str | uuid.UUID | None = None,
        lifecycle_state: str = "draft",
        public_id: str | None = None,
        role: str = "worker",
        agent_type: str = "project-agent",
        permissions: list[str] | tuple[str, ...] | None = None,
        capabilities: list[str] | tuple[str, ...] | None = None,
        tools: list[str] | tuple[str, ...] | None = None,
        skills: list[str] | tuple[str, ...] | None = None,
        restrictions: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip().casefold()
        if not _NAME_RE.match(clean_name):
            raise ValueError(
                "name must be lowercase alphanumeric starting with a letter (a-z0-9_-)"
            )
        clean_provider = (provider or "codex").strip().casefold() or "codex"
        clean_model = (model or "").strip()
        clean_variant_id = (variant_id or "").strip().casefold() or None
        clean_voice_profile_public_id = (voice_profile_public_id or "").strip() or None
        if not clean_model:
            raise ValueError("model is required")
        # The harness mapping is persisted with the repository-owned identity.
        clean_base = (cli_base or clean_provider).strip().casefold() or "api"
        if clean_base in {"openai", "xai"}:
            clean_base = "api"
        profile = (launch_profile_id or f"agent.{clean_base}").strip()
        transport_value = (transport or "console").strip().casefold()
        if transport_value not in TRANSPORTS:
            raise ValueError("transport must be console or pty")
        clean_connection_kind = (
            connection_kind
            or ("api" if clean_base == "api" else "subscription")
        ).strip().casefold()
        if clean_connection_kind not in CONNECTION_KINDS:
            raise ValueError("connection_kind is invalid")
        clean_connection_id = (
            connection_id
            or f"legacy.{clean_provider}.{clean_connection_kind}"
        ).strip().casefold()
        clean_harness_id = (harness_id or f"legacy.{clean_base}").strip().casefold()
        if not _PROFILE_ID_RE.fullmatch(clean_connection_id):
            raise ValueError("connection_id is invalid")
        if not _PROFILE_ID_RE.fullmatch(clean_harness_id):
            raise ValueError("harness_id is invalid")
        validate_persisted_agent_runtime(
            provider_id=clean_provider,
            connection_id=clean_connection_id,
            connection_kind=clean_connection_kind,
            model_id=clean_model,
            variant_id=clean_variant_id,
            harness_id=clean_harness_id,
            cli_base=clean_base,
            launch_profile_id=profile,
            transport=transport_value,
        )
        state = (lifecycle_state or "draft").strip().casefold()
        if state not in LIFECYCLE_STATES:
            raise ValueError("invalid lifecycle_state")

        requested_public_id = str(public_id or "").strip()
        if requested_public_id and not _PUBLIC_ID_RE.fullmatch(requested_public_id):
            raise ValueError("public_id is invalid")
        if not str(repository_root or "").strip():
            raise ValueError("an attached repository is required for agent creation")
        if not str(organization_public_id or "").strip() or not str(
            project_public_id or ""
        ).strip():
            raise ValueError("organization and project scope are required for repository agents")

        with self._lock, self._sessions() as session:
            project_row = session.scalar(
                select(Project).where(
                    Project.organization_id == _uuid(organization_id),
                    Project.id == _uuid(project_id),
                    Project.status == "active",
                ).with_for_update()
            )
            if project_row is None:
                raise ValueError("project is unavailable for agent creation")
            existing = session.scalar(
                select(AgentDefinition).where(
                    AgentDefinition.organization_id == _uuid(organization_id),
                    AgentDefinition.project_id == _uuid(project_id),
                    AgentDefinition.name == clean_name,
                )
            )
            if existing is not None:
                raise ValueError("an agent with this name already exists in the project")
            repository_bundles = discover_agent_bundles(
                repository_root,
                organization_public_id=str(organization_public_id),
                project_public_id=str(project_public_id),
                repair_index=True,
            )
            matching_bundles = [
                candidate for candidate in repository_bundles if candidate.name == clean_name
            ]
            if len(matching_bundles) > 1:
                raise PdoRepositoryError(
                    "pdo_agent_name_conflict",
                    "Multiple repository agents use the requested name.",
                )
            if matching_bundles:
                repository_agent_id = matching_bundles[0].agent_id
                if requested_public_id and requested_public_id != repository_agent_id:
                    raise PdoRepositoryError(
                        "pdo_agent_conflict",
                        "The agent name already belongs to a different repository identity.",
                    )
                definition_public_id = repository_agent_id
            else:
                definition_public_id = requested_public_id or new_agent_public_id()
            bundle = provision_agent_bundle(
                repository_root,
                organization_public_id=str(organization_public_id),
                project_public_id=str(project_public_id),
                agent_id=definition_public_id,
                name=clean_name,
                label=(label or clean_name).strip() or clean_name,
                description=description,
                provider=clean_provider,
                connection_id=clean_connection_id,
                connection_kind=clean_connection_kind,
                model=clean_model,
                variant_id=clean_variant_id,
                harness_id=clean_harness_id,
                voice_profile_public_id=clean_voice_profile_public_id,
                cli_base=clean_base,
                launch_profile_id=profile,
                transport=transport_value,
                lifecycle_state=state,
                instruction_text=instruction_text,
                role=role,
                agent_type=agent_type,
                permissions=permissions,
                capabilities=capabilities,
                tools=tools,
                skills=skills,
                restrictions=restrictions,
            )
            row = AgentDefinition(
                organization_id=_uuid(organization_id),
                project_id=_uuid(project_id),
                public_id=definition_public_id,
                name=clean_name,
                label=(label or clean_name).strip() or clean_name,
                description=(description or "").strip(),
                provider=clean_provider,
                connection_id=clean_connection_id,
                connection_kind=clean_connection_kind,
                model=clean_model,
                provider_variant_id=clean_variant_id,
                harness_id=clean_harness_id,
                voice_profile_public_id=clean_voice_profile_public_id,
                instruction_path=str(bundle.instructions_path),
                personal_db_path=str(bundle.memory_db_path),
                personal_memory_backend="local",
                personal_memory_ref=str(bundle.memory_db_path),
                instruction_object_key="",
                repository_agent_path=f".pdo/agents/{definition_public_id}",
                manifest_sha256=agent_manifest_sha256(bundle),
                cli_base=clean_base,
                launch_profile_id=profile,
                transport=transport_value,
                lifecycle_state=state,
                created_by_user_id=_uuid(created_by_user_id) if created_by_user_id else None,
                created_at=_now(),
                updated_at=_now(),
            )
            session.add(row)
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("agent definition conflicts with existing project state") from exc
            return self._definition_dict(row, bundle=bundle)

    def reconcile_repository_agents(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        bundles: tuple[PdoAgentBundle, ...] | list[PdoAgentBundle],
        created_by_user_id: str | uuid.UUID | None = None,
    ) -> list[dict[str, Any]]:
        """Rebuild the governed database index from repository-authoritative bundles."""

        organization_uuid = _uuid(organization_id)
        project_uuid = _uuid(project_id)
        reconciled: list[tuple[AgentDefinition, PdoAgentBundle]] = []
        with self._lock, self._sessions() as session:
            project_row = session.scalar(
                select(Project).where(
                    Project.organization_id == organization_uuid,
                    Project.id == project_uuid,
                    Project.status == "active",
                ).with_for_update()
            )
            if project_row is None:
                raise ValueError("project is unavailable for agent reconciliation")
            repository_agent_ids = {bundle.agent_id for bundle in bundles}
            indexed_rows = session.scalars(
                select(AgentDefinition).where(
                    AgentDefinition.organization_id == organization_uuid,
                    AgentDefinition.project_id == project_uuid,
                    AgentDefinition.definition_source == "repository",
                    AgentDefinition.repository_agent_path != "",
                    AgentDefinition.manifest_sha256 != "",
                )
            ).all()
            removed_index_row = False
            for indexed_row in indexed_rows:
                if indexed_row.public_id in repository_agent_ids:
                    continue
                # PostgreSQL is the live index, not the durable agent authority.
                # Removing an absent index row also releases its unique name;
                # runtime bindings retain history with ON DELETE SET NULL.
                session.delete(indexed_row)
                removed_index_row = True
            if removed_index_row:
                # This store intentionally disables autoflush. Apply removals
                # before checking names so a replacement repository identity can
                # reuse the canonical name in this same reconciliation transaction.
                session.flush()
            for bundle in bundles:
                manifest = bundle.manifest
                harness = manifest.get("harness") or {}
                row = session.scalar(
                    select(AgentDefinition).where(
                        AgentDefinition.organization_id == organization_uuid,
                        AgentDefinition.project_id == project_uuid,
                        AgentDefinition.definition_source == "repository",
                        AgentDefinition.public_id == bundle.agent_id,
                    )
                )
                if row is None:
                    name_conflict = session.scalar(
                        select(AgentDefinition).where(
                            AgentDefinition.organization_id == organization_uuid,
                            AgentDefinition.project_id == project_uuid,
                            (AgentDefinition.name == bundle.name) | (AgentDefinition.public_id == bundle.agent_id),
                        )
                    )
                    if name_conflict is not None:
                        raise ValueError(
                            "repository agent name conflicts with a different indexed identity"
                        )
                    row = AgentDefinition(
                        organization_id=organization_uuid,
                        project_id=project_uuid,
                        public_id=bundle.agent_id,
                        name=bundle.name,
                        label=str(manifest.get("label") or bundle.name),
                        description=str(manifest.get("description") or ""),
                        provider=str(manifest.get("provider") or "openai"),
                        connection_id=str(manifest.get("connection_id") or "legacy"),
                        connection_kind=str(manifest.get("connection_kind") or "legacy"),
                        model=str(manifest.get("model") or ""),
                        provider_variant_id=(
                            str(manifest.get("variant_id") or "").strip() or None
                        ),
                        harness_id=str(manifest.get("harness_id") or "legacy"),
                        voice_profile_public_id=(
                            str(manifest.get("voice_profile_public_id") or "").strip() or None
                        ),
                        instruction_path=str(bundle.instructions_path),
                        personal_db_path=str(bundle.memory_db_path),
                        personal_memory_backend="local",
                        personal_memory_ref=str(bundle.memory_db_path),
                        instruction_object_key="",
                        repository_agent_path=f".pdo/agents/{bundle.agent_id}",
                        manifest_sha256=agent_manifest_sha256(bundle),
                        cli_base=str(harness.get("cli_base") or "api"),
                        launch_profile_id=str(harness.get("launch_profile_id") or "agent.api"),
                        transport=str(harness.get("transport") or "console"),
                        lifecycle_state=str(manifest.get("lifecycle_state") or "draft"),
                        created_by_user_id=(
                            _uuid(created_by_user_id) if created_by_user_id else None
                        ),
                        created_at=_now(),
                        updated_at=_now(),
                    )
                    session.add(row)
                else:
                    row.name = bundle.name
                    row.label = str(manifest.get("label") or bundle.name)
                    row.description = str(manifest.get("description") or "")
                    row.provider = str(manifest.get("provider") or "openai")
                    row.connection_id = str(manifest.get("connection_id") or "legacy")
                    row.connection_kind = str(manifest.get("connection_kind") or "legacy")
                    row.model = str(manifest.get("model") or "")
                    row.provider_variant_id = (
                        str(manifest.get("variant_id") or "").strip() or None
                    )
                    row.harness_id = str(manifest.get("harness_id") or "legacy")
                    row.voice_profile_public_id = (
                        str(manifest.get("voice_profile_public_id") or "").strip() or None
                    )
                    row.instruction_path = str(bundle.instructions_path)
                    row.personal_db_path = str(bundle.memory_db_path)
                    row.personal_memory_backend = "local"
                    row.personal_memory_ref = str(bundle.memory_db_path)
                    row.instruction_object_key = ""
                    row.repository_agent_path = f".pdo/agents/{bundle.agent_id}"
                    row.manifest_sha256 = agent_manifest_sha256(bundle)
                    row.cli_base = str(harness.get("cli_base") or "api")
                    row.launch_profile_id = str(harness.get("launch_profile_id") or "agent.api")
                    row.transport = str(harness.get("transport") or "console")
                    row.lifecycle_state = str(manifest.get("lifecycle_state") or "draft")
                    row.updated_at = _now()
                reconciled.append((row, bundle))
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("repository agents conflict with the project index") from exc
            return [self._definition_dict(row, bundle=bundle) for row, bundle in reconciled]

    def list_for_project(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
    ) -> list[dict[str, Any]]:
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(AgentDefinition)
                .where(
                    AgentDefinition.organization_id == _uuid(organization_id),
                    AgentDefinition.project_id == _uuid(project_id),
                    AgentDefinition.repository_agent_path != "",
                    AgentDefinition.manifest_sha256 != "",
                )
                .order_by(AgentDefinition.updated_at.desc())
            ).all()
            return [self._definition_dict(row) for row in rows]

    def get_by_public_id(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        public_id: str,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            filters = [
                AgentDefinition.organization_id == _uuid(organization_id),
                AgentDefinition.public_id == str(public_id or "").strip(),
                AgentDefinition.repository_agent_path != "",
                AgentDefinition.manifest_sha256 != "",
            ]
            filters.append(AgentDefinition.project_id == _uuid(project_id))
            row = session.scalars(select(AgentDefinition).where(*filters)).first()
            return self._definition_dict(row) if row else None

    def get_by_id(self, definition_id: str | uuid.UUID) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            row = session.scalar(
                select(AgentDefinition).where(
                    AgentDefinition.id == _uuid(definition_id),
                    AgentDefinition.repository_agent_path != "",
                    AgentDefinition.manifest_sha256 != "",
                )
            )
            return self._definition_dict(row) if row else None

    def publish(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        public_id: str,
        repository_root: str,
        organization_public_id: str,
        project_public_id: str,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            project_row = session.scalar(
                select(Project).where(
                    Project.organization_id == _uuid(organization_id),
                    Project.id == _uuid(project_id),
                    Project.status == "active",
                ).with_for_update()
            )
            if project_row is None:
                return None
            row = session.scalars(
                select(AgentDefinition).where(
                    AgentDefinition.organization_id == _uuid(organization_id),
                    AgentDefinition.project_id == _uuid(project_id),
                    AgentDefinition.public_id == str(public_id or "").strip(),
                    AgentDefinition.repository_agent_path != "",
                    AgentDefinition.manifest_sha256 != "",
                )
            ).first()
            if row is None:
                return None
            bundle = update_agent_bundle_lifecycle(
                repository_root,
                organization_public_id=organization_public_id,
                project_public_id=project_public_id,
                agent_id=row.public_id,
                lifecycle_state="published",
            )
            row.lifecycle_state = "published"
            row.manifest_sha256 = agent_manifest_sha256(bundle)
            row.updated_at = _now()
            session.commit()
            return self._definition_dict(row, bundle=bundle)

    def upsert_runtime_binding(
        self,
        *,
        instance_name: str,
        definition_id: str | uuid.UUID | None = None,
        organization_id: str | uuid.UUID | None = None,
        chat_session_id: str | uuid.UUID | None = None,
        process_id: int | None = None,
        vscode_pid: int | None = None,
        health_port: int | None = None,
    ) -> dict[str, Any]:
        name = str(instance_name or "").strip()
        if not name:
            raise ValueError("instance_name is required")
        with self._lock, self._sessions() as session:
            row = session.get(AgentRuntimeBinding, name)
            if row is None:
                row = AgentRuntimeBinding(instance_name=name)
                session.add(row)
            if definition_id is not None:
                row.definition_id = _uuid(definition_id)
            if organization_id is not None:
                row.organization_id = _uuid(organization_id)
            if chat_session_id is not None:
                row.chat_session_id = _uuid(chat_session_id)
            if process_id is not None:
                row.process_id = int(process_id) if int(process_id) > 0 else None
            if vscode_pid is not None:
                row.vscode_pid = int(vscode_pid) if int(vscode_pid) > 0 else None
            if health_port is not None:
                row.health_port = int(health_port) if int(health_port) > 0 else None
            row.updated_at = _now()
            session.commit()
            return self._binding_dict(row)

    def get_runtime_binding(self, instance_name: str) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            row = session.get(AgentRuntimeBinding, str(instance_name or "").strip())
            return self._binding_dict(row) if row else None

    def list_runtime_bindings(
        self, *, chat_session_id: str | uuid.UUID | None = None
    ) -> list[dict[str, Any]]:
        with self._lock, self._sessions() as session:
            stmt = select(AgentRuntimeBinding)
            if chat_session_id is not None:
                stmt = stmt.where(AgentRuntimeBinding.chat_session_id == _uuid(chat_session_id))
            rows = session.scalars(stmt.order_by(AgentRuntimeBinding.updated_at.desc())).all()
            return [self._binding_dict(row) for row in rows]

    def delete_runtime_binding(self, instance_name: str) -> bool:
        with self._lock, self._sessions() as session:
            row = session.get(AgentRuntimeBinding, str(instance_name or "").strip())
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def _definition_dict(
        self,
        row: AgentDefinition,
        *,
        bundle: PdoAgentBundle | None = None,
    ) -> dict[str, Any]:
        result = {
            "id": str(row.id),
            "organization_id": str(row.organization_id),
            "project_id": str(row.project_id),
            "public_id": row.public_id,
            "name": row.name,
            "label": row.label,
            "description": row.description,
            "provider": getattr(row, "provider", None) or "openai",
            "connection_id": getattr(row, "connection_id", None) or "legacy",
            "connection_kind": getattr(row, "connection_kind", None) or "legacy",
            "model": getattr(row, "model", None) or "",
            "variant_id": getattr(row, "provider_variant_id", None),
            "harness_id": getattr(row, "harness_id", None) or "legacy",
            "voice_profile_public_id": getattr(row, "voice_profile_public_id", None),
            "instruction_path": getattr(row, "instruction_path", None) or "",
            "personal_db_path": getattr(row, "personal_db_path", None) or "",
            "personal_memory_backend": getattr(row, "personal_memory_backend", None) or "local",
            "personal_memory_ref": getattr(row, "personal_memory_ref", None) or "",
            "instruction_object_key": getattr(row, "instruction_object_key", None) or "",
            "repository_agent_path": getattr(row, "repository_agent_path", None) or "",
            "manifest_sha256": getattr(row, "manifest_sha256", None) or "",
            "cli_base": row.cli_base,
            "launch_profile_id": row.launch_profile_id,
            "transport": row.transport,
            "lifecycle_state": row.lifecycle_state,
            "created_by_user_id": str(row.created_by_user_id) if row.created_by_user_id else None,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }
        if bundle is not None:
            manifest = bundle.manifest
            result.update(
                {
                    "role": str(manifest.get("role") or "worker"),
                    "agent_type": str(manifest.get("agent_type") or "project-agent"),
                    "permissions": list(manifest.get("permissions") or []),
                    "capabilities": list(manifest.get("capabilities") or []),
                    "tools": list(manifest.get("tools") or []),
                    "skills": list(manifest.get("skills") or []),
                    "restrictions": list(manifest.get("restrictions") or []),
                }
            )
        return result

    def _binding_dict(self, row: AgentRuntimeBinding) -> dict[str, Any]:
        return {
            "instance_name": row.instance_name,
            "definition_id": str(row.definition_id) if row.definition_id else None,
            "organization_id": str(row.organization_id) if row.organization_id else None,
            "chat_session_id": str(row.chat_session_id) if row.chat_session_id else None,
            "process_id": row.process_id,
            "vscode_pid": row.vscode_pid,
            "health_port": row.health_port,
            "updated_at": row.updated_at,
        }
