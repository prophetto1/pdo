"""Publish verified R2 bytes through a single PostgreSQL identity and revision transaction."""
from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
import logging
import time
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import insert, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.agent_builds import (
    AgentBuild, AgentBuildList, AgentBuildReceipt, AgentBuildSummary, BuildError, CreateAgentBuild, EditAgentBuild,
    build_candidate, encode,
)
from app.auth.tenancy import PROJECT_WRITE_ROLES, ProjectContext
from app.database import create_database_engine
from app.harness_catalog import CatalogDenied, find_option
from app.object_storage import R2ObjectStorage, ensure_project_identity, project_namespace_prefix
from app.stores.agent_definitions_db import AgentDefinition as Agent, AgentDefinitionRevision as Revision
from app.stores.harness_catalog_db import (
    OrganizationHarnessOffer, ProjectHarnessSelection, authorize_catalog_write,
)
from app.stores.identity_db import Organization, Project

log = logging.getLogger(__name__)
Storage = Callable[[], R2ObjectStorage]


def _scope(ctx: ProjectContext) -> dict[str, UUID]:
    return {"organization_id": UUID(ctx.organization_id), "project_id": UUID(ctx.project_id)}


def _cloud(ctx: ProjectContext):
    return select(Agent).filter_by(**_scope(ctx), definition_source="project_r2")


def _summary(row: Agent) -> AgentBuildSummary:
    return AgentBuildSummary(
        name=row.name, label=row.label, description=row.description, harness_id=row.harness_id,
        provider=row.provider or "harness-default", agent_id=row.public_id, revision_id=row.current_revision_id,
    )


def _key(storage: R2ObjectStorage, ctx: ProjectContext, agent_id: str, revision_id: UUID,
         *, legacy: bool = False) -> str:
    root = project_namespace_prefix(ctx.organization_id, ctx.project_public_id)
    directory = (".pdo", "agents") if legacy else ("agents",)
    return storage.build_key(root, *directory, agent_id, "revisions", str(revision_id), "agent.json")


def _read_access(session: Session, ctx: ProjectContext) -> None:
    if not session.scalar(select(Project.id).join(Organization, Project.organization_id == Organization.id).where(
        Organization.id == UUID(ctx.organization_id), Organization.status == "active",
        Project.id == UUID(ctx.project_id), Project.status == "active",
        Project.project_public_id == ctx.project_public_id, Organization.public_id == ctx.organization_public_id,
    )):
        raise BuildError("not_found")


def _authorize(session: Session, ctx: ProjectContext) -> None:
    # Use catalog lock ordering. No network storage calls occur under any of these locks.
    try:
        authorize_catalog_write(session, ctx)
    except CatalogDenied:
        raise BuildError("forbidden") from None
    org = UUID(ctx.organization_id)
    if not session.scalar(select(Organization.id).where(
        Organization.id == org, Organization.status == "active",
        Organization.public_id == ctx.organization_public_id,
    ).with_for_update(read=True)):
        raise BuildError("forbidden")


def _eligible(session: Session, ctx: ProjectContext, change: CreateAgentBuild) -> None:
    if find_option(change.harness_id, change.provider) is None:
        raise BuildError("setup_changed")
    pair = dict(organization_id=UUID(ctx.organization_id), harness_id=change.harness_id, provider_key=change.provider)
    offer = session.get(OrganizationHarnessOffer, pair, with_for_update={"read": True})
    selected = session.get(ProjectHarnessSelection, {**pair, "project_id": UUID(ctx.project_id)},
                           with_for_update={"read": True})
    if (not offer or not offer.enabled or offer.version != change.offer_version or not selected
            or not selected.enabled or selected.version != change.selection_version
            or selected.setup_id != offer.setup_id):
        raise BuildError("setup_changed")


def _check(session: Session, ctx: ProjectContext, change: CreateAgentBuild, doc: AgentBuild,
           key: str, fingerprint: str) -> tuple[Agent | None, bool]:
    _authorize(session, ctx)
    # Serialize only retries of the same principal's operation, including a first insert.
    session.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": int(key[:15], 16)})
    prior = session.scalar(select(Revision).filter_by(**_scope(ctx), save_key_sha256=key))
    if prior and (prior.request_sha256 != fingerprint or prior.saved_by != UUID(ctx.user_id)
                  or prior.agent_public_id != doc.agent_id or prior.revision_id != doc.revision_id):
        raise BuildError("operation_reused")
    if prior:
        return None, True
    _eligible(session, ctx, change)
    row = session.scalar(_cloud(ctx).filter_by(public_id=doc.agent_id).with_for_update())
    if isinstance(change, EditAgentBuild):
        if not row:
            raise BuildError("not_found")
        if row.current_revision_id != change.expected_revision:
            raise BuildError("stale", row.current_revision_id)
    elif row:
        raise BuildError("operation_reused")
    if session.scalar(select(Agent.id).filter_by(**_scope(ctx), name=change.name).where(
        Agent.public_id != doc.agent_id,
    )):
        raise BuildError("handle_taken")
    return row, False


class AgentBuildStore:
    def __init__(self, database_url: str | Engine):
        engine = database_url if isinstance(database_url, Engine) else create_database_engine(database_url)
        self._sessions = sessionmaker(engine)

    def list_builds(self, ctx: ProjectContext) -> AgentBuildList:
        with self._sessions() as session:
            _read_access(session, ctx)
            rows = session.scalars(_cloud(ctx).order_by(Agent.updated_at.desc(), Agent.public_id))
            return AgentBuildList(items=[_summary(row) for row in rows],
                                  can_manage=ctx.project_membership_role in PROJECT_WRITE_ROLES)

    def read(self, ctx: ProjectContext, agent_id: str, get_storage: Storage) -> AgentBuild:
        with self._sessions() as session:
            _read_access(session, ctx)
            row = session.scalar(_cloud(ctx).filter_by(public_id=agent_id))
            if row is None:
                raise BuildError("not_found")
            expected = _summary(row)
            revision = session.get(Revision, {**_scope(ctx), "agent_public_id": agent_id,
                                              "revision_id": expected.revision_id})
            if not revision or revision.schema_version != 1:
                raise BuildError("invalid_build")
        try:
            storage = get_storage()
            if revision.object_key not in {
                _key(storage, ctx, agent_id, expected.revision_id),
                _key(storage, ctx, agent_id, expected.revision_id, legacy=True),
            }:
                raise BuildError("invalid_build")
            content = storage.read_object(revision.object_key)
        except BuildError:
            raise
        except Exception:
            raise BuildError("storage_unavailable") from None
        if (not content or len(content) != revision.byte_count
                or sha256(content).hexdigest() != revision.content_sha256):
            raise BuildError("invalid_build")
        try:
            doc = AgentBuild.model_validate_json(content)
        except ValidationError:
            raise BuildError("invalid_build") from None
        if (doc.organization_public_id != ctx.organization_public_id or doc.project_public_id != ctx.project_public_id
                or doc.model_dump(include=set(AgentBuildSummary.model_fields)) != expected.model_dump()):
            raise BuildError("invalid_build")
        return doc

    def save(self, ctx: ProjectContext, change: CreateAgentBuild, get_storage: Storage,
             target: str | None = None) -> AgentBuildReceipt:
        doc, key, fingerprint = build_candidate(ctx, change, target)
        receipt = AgentBuildReceipt(agent_id=doc.agent_id, revision_id=doc.revision_id)
        content = encode(doc.model_dump(mode="json"))
        with self._sessions.begin() as session:
            _, replay = _check(session, ctx, change, doc, key, fingerprint)
        if replay:
            return receipt

        try:
            storage = get_storage()
            ensure_project_identity(storage, ctx.organization_id, ctx.organization_public_id, ctx.project_public_id)
            object_key = _key(storage, ctx, doc.agent_id, doc.revision_id)
            storage.put_object_if_absent(object_key, content)
            if storage.read_object(object_key) != content:
                raise BuildError("invalid_build")
        except BuildError:
            raise
        except Exception:
            raise BuildError("storage_unavailable") from None
        # A candidate that loses publication stays unreferenced. Never delete a retry's object.
        try:
            with self._sessions.begin() as session:
                row, replay = _check(session, ctx, change, doc, key, fingerprint)
                if not replay:
                    self._publish(session, ctx, doc, row, key, fingerprint, object_key, content)
        except (SQLAlchemyError, BuildError) as exc:
            log.warning("Agent publication unconfirmed project=%s operation=%s revision=%s",
                        ctx.project_public_id, change.operation_id, doc.revision_id)
            if isinstance(exc, IntegrityError):
                raise BuildError("conflict") from None
            raise
        return receipt

    @staticmethod
    def _publish(session: Session, ctx: ProjectContext, doc: AgentBuild, row: Agent | None,
                 key: str, fingerprint: str, object_key: str, content: bytes) -> None:
        previous = row.current_revision_id if row else None
        values = dict(name=doc.name, label=doc.label, description=doc.description, harness_id=doc.harness_id,
                      provider=None if doc.provider == "harness-default" else doc.provider, updated_at=time.time(),
                      current_revision_id=doc.revision_id)
        if row is None:
            # Explicit NULLs avoid the legacy Python defaults for repository-only fields.
            session.execute(Agent.__table__.insert().values(
                **_scope(ctx), **values, public_id=doc.agent_id, definition_source="project_r2",
                created_by_user_id=UUID(ctx.user_id), personal_memory_backend="postgres",
                model=None, connection_id=None, connection_kind=None, cli_base=None, launch_profile_id=None,
                transport=None, lifecycle_state="draft",
            ))
        else:
            for field, value in values.items():
                setattr(row, field, value)
            session.flush()
        session.execute(insert(Revision).values(
            **_scope(ctx), agent_public_id=doc.agent_id, revision_id=doc.revision_id, previous_revision_id=previous,
            schema_version=doc.schema_version, object_key=object_key, content_sha256=sha256(content).hexdigest(),
            byte_count=len(content), save_key_sha256=key, request_sha256=fingerprint, saved_by=UUID(ctx.user_id),
        ))
