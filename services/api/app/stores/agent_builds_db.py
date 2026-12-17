"""Publish verified R2 bytes through a single PostgreSQL identity and revision transaction."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
import logging
import os
import time
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import insert, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.agent_builds import (
    AgentBuild, AgentBuildList, AgentBuildReceipt, AgentBuildSummary, AgentBuildV1, AgentBuildV2, AgentFields,
    AgentProfile, BuildError, ChangeAgentBuild, CreateAgentBuild, ExplicitModelPreference, MemoryPolicy,
    ModelPreference, PreserveAgentBuild, Resources, RuntimeSetupBinding, SaveOperation, encode,
)
from app.auth.tenancy import PROJECT_WRITE_ROLES, ProjectContext
from app.database import create_database_engine
from app.harness_catalog import (
    CatalogDenied, CatalogStorageUnavailable, HarnessOption, RuntimeSetup, find_option, runtime_setup_id,
)
from app.object_storage import R2ObjectStorage, ensure_project_identity, project_namespace_prefix
from app.stores.agent_definitions_db import AgentDefinition as Agent, AgentDefinitionRevision as Revision
from app.stores.harness_catalog_db import (
    OrganizationHarnessOffer, ProjectHarnessSelection, authorize_catalog_write, verify_runtime_setup,
)
from app.stores.identity_db import Organization, Project

log = logging.getLogger(__name__)
Storage = Callable[[], R2ObjectStorage]
_BUILD_SCHEMA = TypeAdapter(AgentBuild)
# Allows the maximum profile strings even when JSON escapes take six bytes per character.
_MAX_BUILD_BYTES = 256 * 1024


@dataclass(frozen=True)
class _ConfirmedSetup:
    option: HarnessOption
    setup: RuntimeSetup


@dataclass(frozen=True)
class _Publication:
    row: Agent | None
    previous: Revision | None
    confirmed: _ConfirmedSetup | None
    schema_version: int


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


def _eligible(session: Session, ctx: ProjectContext, change: CreateAgentBuild) -> _ConfirmedSetup | None:
    option = find_option(change.harness_id, change.provider)
    if option is None:
        raise BuildError("setup_changed")
    pair = dict(organization_id=UUID(ctx.organization_id), harness_id=change.harness_id, provider_key=change.provider)
    offer = session.get(OrganizationHarnessOffer, pair, with_for_update={"read": True})
    selected = session.get(ProjectHarnessSelection, {**pair, "project_id": UUID(ctx.project_id)},
                           with_for_update={"read": True})
    if (not offer or not offer.enabled or offer.version != change.offer_version or not selected
            or not selected.enabled or selected.version != change.selection_version
            or selected.setup_id != offer.setup_id):
        raise BuildError("setup_changed")
    if change.expected_setup_id is not None and change.expected_setup_id != offer.setup_id:
        raise BuildError("setup_changed")
    if offer.setup_id is None:
        return None
    if (selected.offer_version != offer.version
            or isinstance(change, ChangeAgentBuild) and (change.setup_action is None or change.expected_setup_id is None)):
        raise BuildError("setup_changed")
    model_id = offer.setup_model_id
    if model_id == "" or offer.setup_id != runtime_setup_id(pair["organization_id"], option.harness_id,
                                                           option.provider_key, model_id):
        raise BuildError("setup_changed")
    return _ConfirmedSetup(option, RuntimeSetup(id=offer.setup_id, model_id=model_id))


def _revision(session: Session, ctx: ProjectContext, expected: AgentBuildSummary) -> Revision:
    revision = session.get(Revision, {**_scope(ctx), "agent_public_id": expected.agent_id,
                                      "revision_id": expected.revision_id})
    if revision is None or revision.schema_version not in (1, 2) or not 0 < revision.byte_count <= _MAX_BUILD_BYTES:
        raise BuildError("invalid_build")
    return revision


def _check(session: Session, ctx: ProjectContext, change: CreateAgentBuild | PreserveAgentBuild,
           operation: SaveOperation) -> AgentBuildReceipt | _Publication:
    _authorize(session, ctx)
    # Serialize only retries of the same principal's operation, including a first insert.
    session.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": int(operation.key[:15], 16)})
    prior = session.scalar(select(Revision).filter_by(**_scope(ctx), save_key_sha256=operation.key))
    if prior is not None:
        if (prior.request_sha256 != operation.fingerprint or prior.saved_by != UUID(ctx.user_id)
                or prior.agent_public_id != operation.agent_id):
            raise BuildError("operation_reused")
        log.info("Agent save replay schema=%s", prior.schema_version)
        return AgentBuildReceipt(agent_id=prior.agent_public_id, revision_id=prior.revision_id)

    preserve = isinstance(change, PreserveAgentBuild)
    confirmed = None if preserve else _eligible(session, ctx, change)
    row = session.scalar(_cloud(ctx).filter_by(public_id=operation.agent_id).with_for_update())
    if isinstance(change, (ChangeAgentBuild, PreserveAgentBuild)):
        if not row:
            raise BuildError("not_found")
        if row.current_revision_id != change.expected_revision:
            raise BuildError("stale", row.current_revision_id)
    elif row:
        raise BuildError("operation_reused")
    if session.scalar(select(Agent.id).filter_by(**_scope(ctx), name=change.name).where(
        Agent.public_id != operation.agent_id,
    )):
        raise BuildError("handle_taken")
    previous = _revision(session, ctx, _summary(row)) if row is not None else None
    previous_v2 = previous is not None and previous.schema_version == 2
    if previous_v2 and not preserve and confirmed is None:
        raise BuildError("setup_changed")
    version = 2 if confirmed is not None or previous_v2 else 1
    if version == 2 and os.environ.get("PDO_AGENT_BUILD_V2_WRITES", "").strip().lower() not in {
        "1", "true", "yes", "on",
    }:
        log.info("Agent publication paused schema=%s", version)
        raise BuildError("setup_writes_paused")
    return _Publication(row, previous, confirmed, version)


def _read_revision(storage: R2ObjectStorage, ctx: ProjectContext, expected: AgentBuildSummary,
                   revision: Revision) -> AgentBuild:
    keys = {_key(storage, ctx, expected.agent_id, expected.revision_id)}
    if revision.schema_version == 1:
        keys.add(_key(storage, ctx, expected.agent_id, expected.revision_id, legacy=True))
    if revision.object_key not in keys:
        raise BuildError("invalid_build")
    try:
        content = storage.read_object_bounded(revision.object_key, revision.byte_count)
    except OverflowError:
        raise BuildError("invalid_build") from None
    if (not content or len(content) != revision.byte_count
            or sha256(content).hexdigest() != revision.content_sha256):
        raise BuildError("invalid_build")
    try:
        doc = _BUILD_SCHEMA.validate_json(content)
    except ValidationError:
        raise BuildError("invalid_build") from None
    if (doc.schema_version != revision.schema_version or doc.organization_public_id != ctx.organization_public_id
            or doc.project_public_id != ctx.project_public_id
            or doc.model_dump(include=set(AgentBuildSummary.model_fields)) != expected.model_dump()):
        raise BuildError("invalid_build")
    if isinstance(doc, AgentBuildV2):
        preference = doc.model_preference
        model_id = preference.model_id if isinstance(preference, ExplicitModelPreference) else None
        if doc.runtime_setup.setup_id != runtime_setup_id(UUID(ctx.organization_id), doc.harness_id, doc.provider, model_id):
            raise BuildError("invalid_build")
    log.info("Agent definition read schema=%s model_mode=%s", doc.schema_version, doc.model_preference.mode)
    return doc


def _candidate(ctx: ProjectContext, change: CreateAgentBuild | PreserveAgentBuild, operation: SaveOperation,
               publication: _Publication, storage: R2ObjectStorage) -> AgentBuild:
    revision_id = operation.revision_id(publication.schema_version)
    if isinstance(change, PreserveAgentBuild):
        assert publication.row is not None and publication.previous is not None
        current = _read_revision(storage, ctx, _summary(publication.row), publication.previous)
        profile = change.model_dump(include=set(AgentProfile.model_fields))
        return current.model_copy(update={**profile, "revision_id": revision_id})
    fields = change.model_dump(include=set(AgentFields.model_fields))
    fields.update(organization_public_id=ctx.organization_public_id, project_public_id=ctx.project_public_id,
                  agent_id=operation.agent_id, revision_id=revision_id, connection_id=None,
                  resources=Resources(skills=(), plugins=(), connectors=(), hooks=(), knowledge=()),
                  memory=MemoryPolicy(scope="private"))
    default_model = ModelPreference(mode="harness_default")
    if publication.confirmed is None:
        return AgentBuildV1(**fields, schema_version=1, model_preference=default_model)
    option, setup = publication.confirmed.option, publication.confirmed.setup
    verify_runtime_setup(ctx, option, setup, lambda: storage, publish=False)
    return AgentBuildV2(
        **fields, schema_version=2,
        runtime_setup=RuntimeSetupBinding(setup_id=setup.id, offer_version=change.offer_version,
                                          selection_version=change.selection_version, update_policy="pinned"),
        model_preference=default_model if setup.model_id is None
        else ExplicitModelPreference(mode="explicit", model_id=setup.model_id),
    )


class AgentBuildStore:
    def __init__(self, database_url: str | Engine):
        engine = database_url if isinstance(database_url, Engine) else create_database_engine(database_url)
        # Keep the immutable revision and locked agent snapshot accessible after preflight releases its locks.
        self._sessions = sessionmaker(engine, expire_on_commit=False)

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
            revision = _revision(session, ctx, expected)
        try:
            return _read_revision(get_storage(), ctx, expected, revision)
        except BuildError as error:
            log.info("Agent definition read refused schema=%s reason=%s", revision.schema_version, error.code)
            raise
        except Exception:
            raise BuildError("storage_unavailable") from None

    def save(self, ctx: ProjectContext, change: CreateAgentBuild | PreserveAgentBuild, get_storage: Storage,
             target: str | None = None) -> AgentBuildReceipt:
        operation = SaveOperation.for_request(ctx, change, target)
        with self._sessions.begin() as session:
            preflight = _check(session, ctx, change, operation)
        if isinstance(preflight, AgentBuildReceipt):
            return preflight

        try:
            storage = get_storage()
            doc = _candidate(ctx, change, operation, preflight, storage)
            content = encode(doc.model_dump(mode="json"))
            if len(content) > _MAX_BUILD_BYTES:
                raise BuildError("invalid_build")
            ensure_project_identity(storage, ctx.organization_id, ctx.organization_public_id, ctx.project_public_id)
            object_key = _key(storage, ctx, doc.agent_id, doc.revision_id)
            storage.put_object_if_absent(object_key, content)
            if storage.read_object_bounded(object_key, len(content)) != content:
                raise BuildError("invalid_build")
        except OverflowError:
            raise BuildError("invalid_build") from None
        except BuildError:
            raise
        except CatalogStorageUnavailable:
            raise BuildError("storage_unavailable") from None
        except Exception:
            raise BuildError("storage_unavailable") from None
        # A candidate that loses publication stays unreferenced. Never delete a retry's object.
        try:
            with self._sessions.begin() as session:
                final = _check(session, ctx, change, operation)
                if isinstance(final, AgentBuildReceipt):
                    return final
                if final.confirmed != preflight.confirmed or final.schema_version != doc.schema_version:
                    raise BuildError("setup_changed")
                self._publish(session, ctx, doc, final.row, operation.key, operation.fingerprint, object_key, content)
        except (SQLAlchemyError, BuildError) as exc:
            log.warning("Agent publication unconfirmed schema=%s model_mode=%s", doc.schema_version,
                        doc.model_preference.mode)
            if isinstance(exc, IntegrityError):
                raise BuildError("conflict") from None
            raise
        log.info("Agent definition published schema=%s model_mode=%s", doc.schema_version, doc.model_preference.mode)
        return AgentBuildReceipt(agent_id=doc.agent_id, revision_id=doc.revision_id)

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
