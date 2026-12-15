from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.provider_verification import (
    InMemoryProviderVerificationStore,
    ProviderVerificationService,
    ReadinessContext,
    TrustedVerificationResult,
    VerificationValidationError,
)
from app.provider_connections import ProviderConnection
from app.schemas.provider_connections import LlmTarget


def _context(**overrides: object) -> ReadinessContext:
    values: dict[str, object] = {
        "organization_id": "11111111-1111-1111-1111-111111111111",
        "connection_public_id": "pc_0123456789abcdef0123456789abcdef",
        "connection_version": 3,
        "capability": "llm",
        "target": LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5.4",
            variant_id="reasoning-low",
        ),
        "cataloged": True,
        "packaged": True,
        "connected": True,
        "target_enabled": True,
        "catalog_composition_revision": "composition-v1",
        "descriptor_revision": "models-v1",
        "adapter_id": "openai.api",
        "adapter_hash": "a" * 64,
        "runtime_revision": "runtime-v1",
        "policy_revision": "policy-v1",
    }
    values.update(overrides)
    return ReadinessContext(**values)  # type: ignore[arg-type]


def _result(
    context: ReadinessContext,
    *,
    kind: str = "runtime",
    passed: bool = True,
    actor_user_id: str = "22222222-2222-2222-2222-222222222222",
):
    return TrustedVerificationResult.create(
        context=context,
        verification_kind=kind,
        passed=passed,
        prerequisites={
            "cataloged": True,
            "packaged": True,
            "connected": True,
            "target_enabled": True,
        },
        metrics={"first_token_latency_ms": 125.5, "stream_chunk_count": 4},
        safe_error_code=None if passed else "provider.timeout",
        verifier_version="pdo-verifier-v1",
        actor_user_id=actor_user_id,
    )


def test_readiness_is_derived_and_requires_current_exact_runtime_and_voice_evidence() -> None:
    context = _context()
    store = InMemoryProviderVerificationStore()
    service = ProviderVerificationService(store)

    initial = service.current(context)
    assert initial.cataloged is True
    assert initial.packaged is True
    assert initial.connected is True
    assert initial.runtime_verified is False
    assert initial.voice_verified is False

    runtime = service.record(_result(context))
    assert runtime.runtime_verified is True
    assert runtime.voice_verified is False

    voice = service.record(_result(context, kind="voice"))
    assert voice.runtime_verified is True
    assert voice.voice_verified is True
    assert len(store.list_for_target(context.connection_public_id, context.target_fingerprint)) == 2


def test_every_revision_change_invalidates_prior_evidence_without_deleting_it() -> None:
    context = _context()
    store = InMemoryProviderVerificationStore()
    service = ProviderVerificationService(store)
    service.record(_result(context))
    service.record(_result(context, kind="voice"))

    changes = [
        {"connection_version": 4},
        {"catalog_composition_revision": "composition-v2"},
        {"descriptor_revision": "models-v2"},
        {"adapter_hash": "b" * 64},
        {"runtime_revision": "runtime-v2"},
        {"policy_revision": "policy-v2"},
        {
            "target": LlmTarget(
                capability="llm",
                provider_id="openai",
                model_id="gpt-5.4",
                variant_id="reasoning-medium",
            )
        },
    ]
    for change in changes:
        stale = service.current(replace(context, **change))
        assert stale.runtime_verified is False
        assert stale.voice_verified is False

    assert len(store.list_all()) == 2


def test_later_failed_evidence_supersedes_earlier_success_for_same_kind() -> None:
    context = _context()
    store = InMemoryProviderVerificationStore()
    service = ProviderVerificationService(store)
    service.record(_result(context))
    failed = service.record(_result(context, passed=False))
    assert failed.runtime_verified is False
    assert "runtime_verification_failed" in failed.reason_codes


def test_later_readiness_facts_fail_when_prerequisites_are_false() -> None:
    for field in ("cataloged", "packaged", "connected", "target_enabled"):
        context = replace(_context(), **{field: False})
        readiness = ProviderVerificationService(InMemoryProviderVerificationStore()).current(
            context
        )
        if field == "cataloged":
            assert readiness.packaged is False
        assert readiness.runtime_verified is False
        assert readiness.voice_verified is False


def test_record_rejects_unbounded_or_sensitive_metrics_and_inconsistent_results() -> None:
    context = _context()
    service = ProviderVerificationService(InMemoryProviderVerificationStore())
    base = {
        "context": context,
        "verification_kind": "runtime",
        "passed": True,
        "prerequisites": {
            "cataloged": True,
            "packaged": True,
            "connected": True,
            "target_enabled": True,
        },
        "safe_error_code": None,
        "verifier_version": "pdo-verifier-v1",
        "actor_user_id": "22222222-2222-2222-2222-222222222222",
    }
    invalid_metrics = [
        {"token": "secret"},
        {"first_token_latency_ms": -1},
        {"stream_chunk_count": 1000001},
        {"first_token_latency_ms": float("inf")},
    ]
    for metrics in invalid_metrics:
        with pytest.raises(VerificationValidationError):
            service.record(TrustedVerificationResult.create(metrics=metrics, **base))

    with pytest.raises(VerificationValidationError):
        service.record(
            TrustedVerificationResult.create(
                metrics={},
                safe_error_code="should-not-be-present",
                **{key: value for key, value in base.items() if key != "safe_error_code"},
            )
        )


def test_cross_organization_evidence_never_satisfies_readiness() -> None:
    context = _context()
    store = InMemoryProviderVerificationStore()
    service = ProviderVerificationService(store)
    service.record(_result(context))
    other_org = replace(
        context,
        organization_id="33333333-3333-3333-3333-333333333333",
    )
    assert service.current(other_org).runtime_verified is False


def test_sqlalchemy_verification_store_is_append_only_and_rehydrates_exact_evidence(
    postgres_db,
) -> None:
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.provider_connections_db import (
        SqlAlchemyProviderConnectionStore,
        SqlAlchemyProviderVerificationStore,
    )

    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(email="verify-owner@example.test", display_name="Owner")
    organization = identity.create_organization(
        name="Verification Test",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    now = datetime.now(UTC)
    connection = SqlAlchemyProviderConnectionStore(postgres_db).create(
        ProviderConnection(
            internal_id=None,
            public_id="pc_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            organization_id=organization["id"],
            label="Verification connection",
            provider_id="openai",
            connection_kind="subscription_runtime",
            auth_method_id="openai.codex-subscription",
            capabilities=frozenset({"llm"}),
            endpoint_profile_id=None,
            runtime_profile_id="openai.codex-v1",
            enabled=True,
            status="connected",
            last_error_code=None,
            credential_expires_at=None,
            version=3,
            created_by_user_id=owner["id"],
            updated_by_user_id=owner["id"],
            created_at=now,
            updated_at=now,
            secret_present=False,
        )
    )
    context = _context(
        organization_id=organization["id"],
        connection_public_id=connection.public_id,
    )
    first = ProviderVerificationService(SqlAlchemyProviderVerificationStore(postgres_db))
    assert first.record(_result(context, actor_user_id=owner["id"])).runtime_verified is True

    rehydrated = ProviderVerificationService(SqlAlchemyProviderVerificationStore(postgres_db))
    assert rehydrated.current(context).runtime_verified is True
    assert (
        rehydrated.record(
            _result(context, passed=False, actor_user_id=owner["id"])
        ).runtime_verified
        is False
    )
    assert (
        len(
            SqlAlchemyProviderVerificationStore(postgres_db).list_for_target(
                connection.public_id,
                context.target_fingerprint,
            )
        )
        == 2
    )
