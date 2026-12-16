"""PostgreSQL catalog choices and atomic, version-bound PUT receipts."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Integer,
    String, Uuid, and_, func, select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.auth.tenancy import OrganizationContext, ProjectContext, PROJECT_WRITE_ROLES
from app.database import create_database_engine
from app.harness_catalog import (
    CatalogChange, CatalogConflict, CatalogDenied, CatalogItem, HarnessCatalog,
    HarnessOption, ProjectCatalogChange, catalog_options,
)
from app.stores.base import Base
from app.stores.identity_db import Organization, OrganizationMembership, Project, ProjectMembership


class _Choice:
    harness_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean)
    version: Mapped[int] = mapped_column(Integer)
    operation_id: Mapped[UUID] = mapped_column(Uuid())
    updated_by: Mapped[UUID | None] = mapped_column(Uuid(), ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OrganizationHarnessOffer(_Choice, Base):
    __tablename__ = "organization_harness_offers"
    __table_args__ = (
        CheckConstraint("version > 0", name="ck_org_offer_version"),
        CheckConstraint("length(harness_id) > 0 AND length(provider_key) > 0", name="ck_org_offer_key"),
    )

    organization_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True,
    )


class ProjectHarnessSelection(_Choice, Base):
    __tablename__ = "project_harness_selections"
    __table_args__ = (
        CheckConstraint("version > 0", name="ck_project_selection_version"),
        CheckConstraint("length(harness_id) > 0 AND length(provider_key) > 0", name="ck_project_selection_key"),
        CheckConstraint("offer_version > 0", name="ck_project_selection_offer_version"),
        ForeignKeyConstraint(
            ["organization_id", "project_id"], ["projects.organization_id", "projects.id"],
            name="fk_selection_project", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "harness_id", "provider_key"],
            ["organization_harness_offers.organization_id", "organization_harness_offers.harness_id",
             "organization_harness_offers.provider_key"],
            name="fk_selection_offer", ondelete="CASCADE",
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    offer_version: Mapped[int] = mapped_column(Integer)


Context = OrganizationContext | ProjectContext
_ORG_WRITERS = frozenset({"owner", "admin"})


def _can_write(ctx: Context) -> bool:
    if isinstance(ctx, ProjectContext):
        return ctx.project_membership_role in PROJECT_WRITE_ROLES
    return ctx.membership_role in _ORG_WRITERS


def authorize_catalog_write(session: Session, ctx: Context) -> None:
    # Recheck current memberships inside the transaction, including for retries.
    org = UUID(ctx.organization_id)
    actor = UUID(ctx.user_id)
    membership = session.scalar(select(OrganizationMembership).where(
        OrganizationMembership.organization_id == org,
        OrganizationMembership.user_id == actor,
        OrganizationMembership.id == UUID(ctx.organization_membership_id),
        OrganizationMembership.status == "active",
    ).with_for_update(read=True))
    if not membership or not _can_write(ctx):
        raise CatalogDenied
    if isinstance(ctx, ProjectContext):
        role = session.scalar(select(ProjectMembership.role).join(Project, and_(
            Project.organization_id == ProjectMembership.organization_id,
            Project.id == ProjectMembership.project_id,
        )).where(
            Project.status == "active",
            ProjectMembership.organization_id == org,
            ProjectMembership.project_id == UUID(ctx.project_id),
            ProjectMembership.user_id == actor,
            ProjectMembership.id == UUID(ctx.project_membership_id),
            ProjectMembership.status == "active",
        ).with_for_update(read=True))
        if role not in PROJECT_WRITE_ROLES:
            raise CatalogDenied
    elif membership.role not in _ORG_WRITERS:
        raise CatalogDenied


def _entry(option: HarnessOption, choice: _Choice | None, offer_version: int) -> CatalogItem:
    return CatalogItem(**option.model_dump(), enabled=bool(choice and choice.enabled),
                       version=choice.version if choice else 0, offer_version=offer_version)


class HarnessCatalogStore:
    def __init__(self, database_url: str | Engine):
        engine = database_url if isinstance(database_url, Engine) else create_database_engine(database_url)
        self._sessions = sessionmaker(engine)

    def read(self, ctx: Context) -> HarnessCatalog:
        org = UUID(ctx.organization_id)
        offer, selection = OrganizationHarnessOffer, ProjectHarnessSelection
        items = []
        with self._sessions() as session:
            if isinstance(ctx, ProjectContext):
                # One snapshot. Disabled offers disappear without deleting earlier choices.
                query = select(offer, selection).outerjoin(selection, and_(
                    selection.organization_id == offer.organization_id,
                    selection.project_id == UUID(ctx.project_id),
                    selection.harness_id == offer.harness_id,
                    selection.provider_key == offer.provider_key,
                )).where(offer.organization_id == org, offer.enabled.is_(True))
                offered = {(o.harness_id, o.provider_key): (s, o.version) for o, s in session.execute(query)}
                for option in catalog_options():
                    saved = offered.get((option.harness_id, option.provider_key))
                    if saved:
                        items.append(_entry(option, *saved))
                return HarnessCatalog(scope="project", can_manage=_can_write(ctx), items=items)

            choices = {(o.harness_id, o.provider_key): o for o in session.scalars(
                select(offer).where(offer.organization_id == org)
            )}
            for option in catalog_options():
                current = choices.get((option.harness_id, option.provider_key))
                items.append(_entry(option, current, current.version if current else 0))
            return HarnessCatalog(scope="organization", can_manage=_can_write(ctx), items=items)

    def change(self, ctx: Context, option: HarnessOption, change: CatalogChange) -> CatalogItem:
        org, actor = UUID(ctx.organization_id), UUID(ctx.user_id)
        project = isinstance(ctx, ProjectContext)
        if project != isinstance(change, ProjectCatalogChange):
            raise CatalogDenied
        key = dict(organization_id=org, harness_id=option.harness_id, provider_key=option.provider_key)
        with self._sessions.begin() as session:
            authorize_catalog_write(session, ctx)
            # Lock the existing parent even on the first insert. The same offer lock
            # orders project opt-ins against a concurrent organization withdrawal.
            org_query = select(Organization.id).where(Organization.id == org, Organization.status == "active")
            if not session.scalar(org_query.with_for_update(read=project)):
                raise CatalogDenied
            offer = session.get(OrganizationHarnessOffer, key, with_for_update=True)
            choice: OrganizationHarnessOffer | ProjectHarnessSelection | None
            if isinstance(ctx, ProjectContext) and isinstance(change, ProjectCatalogChange):
                if not offer or not offer.enabled or offer.version != change.offer_version:
                    raise CatalogConflict
                choice = session.get(ProjectHarnessSelection, {**key, "project_id": UUID(ctx.project_id)},
                                     with_for_update=True)
            else:
                choice = offer
            version = choice.version if choice else 0
            # The receipt is scoped by the composite primary key. An older retry
            # always conflicts after another edit, even when the value cycles back.
            if choice and choice.operation_id == change.operation_id:
                if (choice.updated_by != actor or choice.enabled != change.enabled
                        or version != change.expected_version + 1
                        or (isinstance(change, ProjectCatalogChange) and isinstance(choice, ProjectHarnessSelection)
                            and choice.offer_version != change.offer_version)):
                    raise CatalogConflict
            else:
                if version != change.expected_version:
                    raise CatalogConflict
                if choice is None:
                    choice = (ProjectHarnessSelection(**key, project_id=UUID(ctx.project_id))
                              if isinstance(ctx, ProjectContext) else OrganizationHarnessOffer(**key))
                    session.add(choice)
                if isinstance(change, ProjectCatalogChange) and isinstance(choice, ProjectHarnessSelection):
                    choice.offer_version = change.offer_version
                choice.enabled = change.enabled
                choice.version = version + 1
                choice.operation_id = change.operation_id
                choice.updated_by = actor
                choice.updated_at = datetime.now(UTC)
                session.flush()
            return _entry(option, choice, change.offer_version if isinstance(change, ProjectCatalogChange)
                          else choice.version)
