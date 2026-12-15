"""Deprecated model-provider compatibility shim.

The physical table and canonical mutations are owned by
``SqlAlchemyProviderConnectionStore``. These legacy methods can create only a
disabled ``needs_migration`` row; they never create an executable provider,
read an environment value, or write an encrypted credential.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.stores.identity_db import Organization, OrganizationMembership, User
from app.stores.provider_connections_db import (
    ModelProvider,
    ProviderConnectionCapabilityRecord,
    ProviderConnectionRecord,
    SqlAlchemyProviderConnectionStore,
)


MAX_NAME_CHARS = 120
MAX_PROVIDER_CHARS = 80
MAX_MODEL_CHARS = 120
MAX_URL_CHARS = 1024
MAX_KEY_ENV_CHARS = 120
MAX_CREATED_BY_CHARS = 120


def _trim(value: object, limit: int, *, required: bool = False) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > limit:
        return None
    return cleaned


class SqlAlchemyModelProviderStore(SqlAlchemyProviderConnectionStore):
    """Read/delegation shim for the retired unscoped API surface."""

    def __init__(self, database_url):
        super().__init__(database_url)
        self._callbacks: list = []

    def on_change(self, callback) -> None:
        self._callbacks.append(callback)

    def _fire(self, action: str, provider: dict[str, Any]) -> None:
        for callback in self._callbacks:
            try:
                callback(action, provider)
            except Exception:
                continue

    def list_all(self, *, include_inactive: bool = True) -> list[dict[str, Any]]:
        with self._lock, self._session() as session:
            query = select(ProviderConnectionRecord).order_by(ProviderConnectionRecord.id)
            if not include_inactive:
                query = query.where(ProviderConnectionRecord.enabled.is_(True))
            return [self._legacy_dict(row) for row in session.scalars(query).all()]

    def get(self, provider_id: int) -> dict[str, Any] | None:  # type: ignore[override]
        with self._lock, self._session() as session:
            row = session.get(ProviderConnectionRecord, provider_id)
            return self._legacy_dict(row) if row is not None else None

    def create(
        self,
        *,
        name: str,
        provider: str,
        model: str,
        base_url: str = "",
        api_key_env: str = "",
        enabled: bool = True,
        created_by: str = "user",
    ) -> dict[str, Any] | None:
        del enabled
        normalized = self._normalize(name, provider, model, base_url, api_key_env)
        if normalized is None:
            return None
        with self._lock, self._session() as session:
            owner = self._single_owner(session)
            if owner is None:
                return None
            organization_id, owner_user_id = owner
            if session.scalar(
                select(ProviderConnectionRecord.id).where(
                    ProviderConnectionRecord.organization_id == organization_id,
                    func.lower(ProviderConnectionRecord.label) == normalized["name"].lower(),
                )
            ) is not None:
                return None
            now = time.time()
            legacy_uid = str(uuid.uuid4())
            row = ProviderConnectionRecord(
                uid=legacy_uid,
                name=normalized["name"],
                provider=normalized["provider"],
                model=normalized["model"],
                base_url="",
                api_key_env="",
                enabled=False,
                created_at=now,
                updated_at=now,
                created_by=_trim(created_by, MAX_CREATED_BY_CHARS) or "user",
                updated_by=_trim(created_by, MAX_CREATED_BY_CHARS) or "user",
                public_id=f"pc_{uuid.UUID(legacy_uid).hex}",
                organization_id=organization_id,
                label=normalized["name"],
                provider_id=normalized["provider"].lower(),
                connection_kind="api",
                auth_method_id="legacy.env-name",
                endpoint_profile_id=None,
                runtime_profile_id=None,
                status="needs_migration",
                last_error_code="legacy.compatibility-write",
                credential_expires_at=None,
                version=1,
                created_by_user_id=owner_user_id,
                updated_by_user_id=owner_user_id,
            )
            session.add(row)
            try:
                session.flush()
                session.add(
                    ProviderConnectionCapabilityRecord(
                        connection_id=row.id,
                        capability="llm",
                    )
                )
                session.commit()
            except IntegrityError:
                session.rollback()
                return None
            result = self._legacy_dict(row)
        self._fire("create", result)
        return result

    def update(
        self,
        provider_id: int,
        *,
        name: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        api_key_env: str | None = None,
        enabled: bool | None = None,
        updated_by: str = "user",
    ) -> dict[str, Any] | None:
        with self._lock, self._session() as session:
            row = session.get(ProviderConnectionRecord, provider_id)
            if row is None or row.auth_method_id != "legacy.env-name":
                return None
            if name is not None:
                cleaned = _trim(name, MAX_NAME_CHARS, required=True)
                if cleaned is None:
                    return None
                conflict = session.scalar(
                    select(ProviderConnectionRecord.id).where(
                        ProviderConnectionRecord.id != row.id,
                        ProviderConnectionRecord.organization_id == row.organization_id,
                        func.lower(ProviderConnectionRecord.label) == cleaned.lower(),
                    )
                )
                if conflict is not None:
                    return None
                row.name = cleaned
                row.label = cleaned
            if provider is not None:
                cleaned = _trim(provider, MAX_PROVIDER_CHARS, required=True)
                if cleaned is None:
                    return None
                row.provider = cleaned
                row.provider_id = cleaned.lower()
            if model is not None:
                cleaned = _trim(model, MAX_MODEL_CHARS, required=True)
                if cleaned is None:
                    return None
                row.model = cleaned
            # Legacy endpoint/runtime authority fields are intentionally ignored.
            # They remain on migrated pre-Task-3 rows solely for binary rollback.
            del base_url, api_key_env
            # Quarantined compatibility rows cannot be enabled as runtime authority.
            row.enabled = False
            row.updated_by = _trim(updated_by, MAX_CREATED_BY_CHARS) or row.updated_by
            row.updated_at = time.time()
            row.version += 1
            session.commit()
            result = self._legacy_dict(row)
        self._fire("update", result)
        return result

    def delete(self, provider_id: int) -> dict[str, Any] | None:
        with self._lock, self._session() as session:
            row = session.get(ProviderConnectionRecord, provider_id)
            if row is None or row.auth_method_id != "legacy.env-name":
                return None
            result = self._legacy_dict(row)
            session.delete(row)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                return None
        self._fire("delete", result)
        return result

    @staticmethod
    def _single_owner(session) -> tuple[uuid.UUID, uuid.UUID] | None:
        rows = session.execute(
            select(Organization.id, OrganizationMembership.user_id)
            .join(
                OrganizationMembership,
                OrganizationMembership.organization_id == Organization.id,
            )
            .join(User, User.id == OrganizationMembership.user_id)
            .where(
                Organization.status == "active",
                OrganizationMembership.status == "active",
                OrganizationMembership.role == "owner",
                User.status == "active",
            )
        ).all()
        return rows[0] if len(rows) == 1 else None

    @staticmethod
    def _normalize(
        name: str,
        provider: str,
        model: str,
        base_url: str,
        api_key_env: str,
    ) -> dict[str, str] | None:
        cleaned_name = _trim(name, MAX_NAME_CHARS, required=True)
        cleaned_provider = _trim(provider, MAX_PROVIDER_CHARS, required=True)
        cleaned_model = _trim(model, MAX_MODEL_CHARS, required=True)
        if cleaned_name is None or cleaned_provider is None or cleaned_model is None:
            return None
        cleaned_base_url = _trim(base_url, MAX_URL_CHARS) if base_url else ""
        cleaned_key_name = _trim(api_key_env, MAX_KEY_ENV_CHARS) if api_key_env else ""
        if cleaned_base_url is None or cleaned_key_name is None:
            return None
        return {
            "name": cleaned_name,
            "provider": cleaned_provider,
            "model": cleaned_model,
            "base_url": cleaned_base_url,
            "api_key_env": cleaned_key_name,
        }

    @staticmethod
    def _legacy_dict(row: ProviderConnectionRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "uid": row.uid,
            "name": row.name,
            "provider": row.provider,
            "model": row.model,
            "base_url": "",
            "api_key_env": "",
            "enabled": row.enabled,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "created_by": row.created_by,
            "updated_by": row.updated_by,
        }


__all__ = ["ModelProvider", "SqlAlchemyModelProviderStore"]

# Register the Task 3 Service Role ORM model whenever the legacy import path is
# used by Alembic/test metadata discovery.
import app.stores.service_role_assignments_db as _service_role_assignments_db  # noqa: E402,F401
