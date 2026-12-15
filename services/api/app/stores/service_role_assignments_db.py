"""Postgres authority for finite organization Service Role assignments."""

from __future__ import annotations

import threading
import uuid
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.schemas.provider_connections import CatalogTarget
from app.service_roles import ServiceRoleAssignment, ServiceRoleVersionError
from app.stores.base import Base
from app.stores.provider_connections_db import (
    ProviderConnectionRecord,
    ProviderConnectionVerificationRecord,
)


_JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")
_TARGET_ADAPTER = TypeAdapter(CatalogTarget)


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class ServiceRoleAssignmentRecord(Base):
    __tablename__ = "organization_service_role_assignments"
    __table_args__ = (
        CheckConstraint(
            "target_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_service_role_assignments_target",
        ),
        CheckConstraint(
            "connection_version > 0 AND policy_version > 0 AND version > 0",
            name="ck_service_role_assignments_versions",
        ),
        Index("ix_service_role_assignments_connection", "connection_id"),
        Index(
            "ix_service_role_assignments_target",
            "organization_id",
            "target_fingerprint",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    connection_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("model_providers.id", ondelete="RESTRICT"), nullable=False
    )
    connection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    target: Mapped[dict[str, Any]] = mapped_column(_JSON_TYPE, nullable=False)
    target_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    settings: Mapped[dict[str, Any]] = mapped_column(_JSON_TYPE, nullable=False)
    definition_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    catalog_composition_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    descriptor_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_verification_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("provider_connection_verifications.id", ondelete="RESTRICT"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[Any] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[Any] = mapped_column(DateTime(timezone=True), nullable=False)


class SqlAlchemyServiceRoleAssignmentStore:
    def __init__(self, database_url: str | Engine):
        self._engine = (
            database_url
            if isinstance(database_url, Engine)
            else create_database_engine(normalize_database_url(database_url))
        )
        self._sessions = sessionmaker(
            bind=self._engine,
            autoflush=False,
            expire_on_commit=False,
            future=True,
        )
        self._lock = threading.RLock()

    def _session(self) -> Session:
        return self._sessions()

    def get(self, organization_id: str, role_id: str) -> ServiceRoleAssignment | None:
        with self._lock, self._session() as session:
            row = session.get(ServiceRoleAssignmentRecord, (_uuid(organization_id), role_id))
            return self._domain(session, row) if row is not None else None

    def list(self, organization_id: str) -> tuple[ServiceRoleAssignment, ...]:
        with self._lock, self._session() as session:
            rows = session.scalars(
                select(ServiceRoleAssignmentRecord)
                .where(ServiceRoleAssignmentRecord.organization_id == _uuid(organization_id))
                .order_by(ServiceRoleAssignmentRecord.role_id)
            ).all()
            return tuple(self._domain(session, row) for row in rows)

    def compare_and_set(
        self,
        assignment: ServiceRoleAssignment,
        *,
        expected_version: int,
    ) -> ServiceRoleAssignment:
        organization_id = _uuid(assignment.organization_id)
        with self._lock, self._session() as session:
            row = session.scalar(
                select(ServiceRoleAssignmentRecord)
                .where(
                    ServiceRoleAssignmentRecord.organization_id == organization_id,
                    ServiceRoleAssignmentRecord.role_id == assignment.role_id,
                )
                .with_for_update()
            )
            current_version = row.version if row is not None else 0
            if current_version != expected_version:
                raise ServiceRoleVersionError(row.version if row is not None else None)
            connection = session.scalar(
                select(ProviderConnectionRecord).where(
                    ProviderConnectionRecord.organization_id == organization_id,
                    ProviderConnectionRecord.public_id == assignment.connection_public_id,
                )
            )
            verification = session.scalar(
                select(ProviderConnectionVerificationRecord).where(
                    ProviderConnectionVerificationRecord.public_id
                    == assignment.source_verification_public_id
                )
            )
            if connection is None or verification is None:
                raise LookupError("service role dependency is unavailable")
            if verification.connection_id != connection.id:
                raise LookupError("service role verification does not belong to the connection")
            if row is None:
                row = ServiceRoleAssignmentRecord(
                    organization_id=organization_id,
                    role_id=assignment.role_id,
                    created_by_user_id=_uuid(assignment.created_by_user_id),
                    created_at=assignment.created_at,
                )
                session.add(row)
            row.connection_id = connection.id
            row.connection_version = assignment.connection_version
            row.target = assignment.target.model_dump(mode="json", exclude_none=True)
            row.target_fingerprint = assignment.target_fingerprint
            row.settings = dict(assignment.settings)
            row.definition_revision = assignment.definition_revision
            row.catalog_composition_revision = assignment.catalog_composition_revision
            row.descriptor_revision = assignment.descriptor_revision
            row.policy_version = assignment.policy_version
            row.source_verification_id = verification.id
            row.version = assignment.version
            row.updated_by_user_id = _uuid(assignment.updated_by_user_id)
            row.updated_at = assignment.updated_at
            session.commit()
            return self._domain(session, row)

    def delete(self, organization_id: str, role_id: str, *, expected_version: int) -> None:
        key = (_uuid(organization_id), role_id)
        with self._lock, self._session() as session:
            row = session.scalar(
                select(ServiceRoleAssignmentRecord)
                .where(
                    ServiceRoleAssignmentRecord.organization_id == key[0],
                    ServiceRoleAssignmentRecord.role_id == key[1],
                )
                .with_for_update()
            )
            if row is None or row.version != expected_version:
                raise ServiceRoleVersionError(row.version if row is not None else None)
            session.delete(row)
            session.commit()

    @staticmethod
    def _domain(session: Session, row: ServiceRoleAssignmentRecord) -> ServiceRoleAssignment:
        connection = session.get(ProviderConnectionRecord, row.connection_id)
        verification = session.get(ProviderConnectionVerificationRecord, row.source_verification_id)
        if connection is None or verification is None:
            raise RuntimeError("service role assignment references unavailable state")
        return ServiceRoleAssignment(
            organization_id=str(row.organization_id),
            role_id=row.role_id,
            connection_public_id=connection.public_id,
            connection_version=row.connection_version,
            target=_TARGET_ADAPTER.validate_python(row.target),
            target_fingerprint=row.target_fingerprint,
            settings=dict(row.settings),
            definition_revision=row.definition_revision,
            catalog_composition_revision=row.catalog_composition_revision,
            descriptor_revision=row.descriptor_revision,
            policy_version=row.policy_version,
            source_verification_public_id=verification.public_id,
            version=row.version,
            created_by_user_id=str(row.created_by_user_id),
            updated_by_user_id=str(row.updated_by_user_id),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
