"""Organization target enablement over immutable catalog identities."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import threading
from typing import Callable, Protocol

from app.schemas.provider_connections import (
    CatalogTarget,
    CatalogTargetPolicyUpdate,
    canonical_target_json,
    target_fingerprint,
)


def _now() -> datetime:
    return datetime.now(UTC)


class TargetPolicyNotFoundError(LookupError):
    pass


class TargetPolicyVersionError(RuntimeError):
    def __init__(self, current_version: int | None):
        super().__init__("target policy version is stale")
        self.current_version = current_version


@dataclass(frozen=True, slots=True)
class CatalogTargetSnapshot:
    target: CatalogTarget
    composition_revision: str
    component_revision: str


@dataclass(frozen=True, slots=True)
class CatalogTargetPolicy:
    organization_id: str
    target: CatalogTarget
    target_fingerprint: str
    capability: str
    enabled: bool
    composition_revision: str
    component_revision: str
    version: int
    created_by_user_id: str
    updated_by_user_id: str
    created_at: datetime
    updated_at: datetime


class ProviderTargetPolicyStore(Protocol):
    def get(self, organization_id: str, fingerprint: str) -> CatalogTargetPolicy | None: ...

    def list(self, organization_id: str) -> tuple[CatalogTargetPolicy, ...]: ...

    def compare_and_set(
        self,
        policy: CatalogTargetPolicy,
        *,
        expected_version: int,
    ) -> CatalogTargetPolicy: ...


class InMemoryProviderTargetPolicyStore:
    """Deterministic fixture store. Production uses the SQLAlchemy store."""

    def __init__(self) -> None:
        self._items: dict[tuple[str, str], CatalogTargetPolicy] = {}
        self._lock = threading.RLock()

    def get(self, organization_id: str, fingerprint: str) -> CatalogTargetPolicy | None:
        with self._lock:
            return self._items.get((organization_id, fingerprint))

    def list(self, organization_id: str) -> tuple[CatalogTargetPolicy, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (
                        policy
                        for (policy_org, _), policy in self._items.items()
                        if policy_org == organization_id
                    ),
                    key=lambda policy: (policy.capability, policy.target_fingerprint),
                )
            )

    def compare_and_set(
        self,
        policy: CatalogTargetPolicy,
        *,
        expected_version: int,
    ) -> CatalogTargetPolicy:
        key = (policy.organization_id, policy.target_fingerprint)
        with self._lock:
            current = self._items.get(key)
            current_version = current.version if current is not None else 0
            if current_version != expected_version:
                raise TargetPolicyVersionError(current.version if current is not None else None)
            self._items[key] = policy
            return policy


class ProviderTargetPolicyService:
    def __init__(
        self,
        store: ProviderTargetPolicyStore,
        *,
        lookup_target: Callable[[CatalogTarget], CatalogTargetSnapshot | None],
    ) -> None:
        self._store = store
        self._lookup_target = lookup_target

    def get(
        self,
        *,
        organization_id: str,
        target: CatalogTarget,
    ) -> CatalogTargetPolicy | None:
        return self._store.get(organization_id, target_fingerprint(target))

    def list(self, *, organization_id: str) -> tuple[CatalogTargetPolicy, ...]:
        return self._store.list(organization_id)

    def set_enabled(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        request: CatalogTargetPolicyUpdate,
    ) -> CatalogTargetPolicy:
        from app.provider_observability import (
            emit_provider_record,
            provider_span,
            set_provider_span_result,
        )

        attrs = {
            "provider.capability": request.target.capability,
            "provider.provider_id": request.target.provider_id,
            "provider.enabled": request.enabled,
        }
        with provider_span("provider.target_policy.change", attrs) as span:
            try:
                policy = self._set_enabled(
                    organization_id=organization_id,
                    actor_user_id=actor_user_id,
                    request=request,
                )
            except TargetPolicyNotFoundError:
                set_provider_span_result(
                    span,
                    result="rejected",
                    reason_code="provider.target_not_cataloged",
                )
                raise
            except TargetPolicyVersionError:
                set_provider_span_result(
                    span,
                    result="rejected",
                    reason_code="provider.target_policy_stale",
                )
                raise
            except BaseException:
                set_provider_span_result(
                    span,
                    result="failed",
                    reason_code="provider.target_policy_change_failed",
                )
                raise
            set_provider_span_result(span, result="ok")
            emit_provider_record(
                "provider.target_policy.changed",
                {
                    **attrs,
                    "provider.result": "ok",
                    "provider.catalog_revision_present": bool(policy.composition_revision),
                    "provider.policy_revision_present": True,
                },
            )
            return policy

    def _set_enabled(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        request: CatalogTargetPolicyUpdate,
    ) -> CatalogTargetPolicy:
        fingerprint = target_fingerprint(request.target)
        current = self._store.get(organization_id, fingerprint)
        snapshot = self._lookup_target(request.target)
        if request.enabled and snapshot is None:
            raise TargetPolicyNotFoundError("catalog target is unavailable")
        if snapshot is None:
            if current is None:
                raise TargetPolicyNotFoundError("catalog target is unavailable")
            composition_revision = current.composition_revision
            component_revision = current.component_revision
        else:
            if canonical_target_json(snapshot.target) != canonical_target_json(request.target):
                raise TargetPolicyNotFoundError("catalog target is unavailable")
            composition_revision = snapshot.composition_revision
            component_revision = snapshot.component_revision

        current_version = current.version if current is not None else 0
        if current_version != request.expected_version:
            raise TargetPolicyVersionError(current.version if current is not None else None)
        now = _now()
        policy = CatalogTargetPolicy(
            organization_id=organization_id,
            target=request.target,
            target_fingerprint=fingerprint,
            capability=request.target.capability,
            enabled=request.enabled,
            composition_revision=composition_revision,
            component_revision=component_revision,
            version=current_version + 1,
            created_by_user_id=(current.created_by_user_id if current else actor_user_id),
            updated_by_user_id=actor_user_id,
            created_at=(current.created_at if current else now),
            updated_at=now,
        )
        return self._store.compare_and_set(policy, expected_version=request.expected_version)
