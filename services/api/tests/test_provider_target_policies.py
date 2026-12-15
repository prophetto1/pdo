from __future__ import annotations

import pytest

from app.provider_target_policies import (
    CatalogTargetSnapshot,
    InMemoryProviderTargetPolicyStore,
    ProviderTargetPolicyService,
    TargetPolicyNotFoundError,
    TargetPolicyVersionError,
)
from app.schemas.provider_connections import CatalogTargetPolicyUpdate, LlmTarget, TtsTarget


ORG = "11111111-1111-1111-1111-111111111111"
ACTOR = "22222222-2222-2222-2222-222222222222"


def _llm_target() -> LlmTarget:
    return LlmTarget(capability="llm", provider_id="openai", model_id="gpt-5.4")


def test_enablement_requires_exact_immutable_catalog_target() -> None:
    target = _llm_target()
    service = ProviderTargetPolicyService(
        InMemoryProviderTargetPolicyStore(),
        lookup_target=lambda candidate: (
            CatalogTargetSnapshot(
                target=candidate,
                composition_revision="composition-v1",
                component_revision="models-v1",
            )
            if candidate == target
            else None
        ),
    )

    policy = service.set_enabled(
        organization_id=ORG,
        actor_user_id=ACTOR,
        request=CatalogTargetPolicyUpdate(target=target, enabled=True, expected_version=0),
    )
    assert policy.enabled is True
    assert policy.version == 1
    assert policy.target == target
    assert policy.composition_revision == "composition-v1"
    assert policy.component_revision == "models-v1"

    missing = LlmTarget(capability="llm", provider_id="openai", model_id="not-cataloged")
    with pytest.raises(TargetPolicyNotFoundError):
        service.set_enabled(
            organization_id=ORG,
            actor_user_id=ACTOR,
            request=CatalogTargetPolicyUpdate(target=missing, enabled=True, expected_version=0),
        )


def test_optimistic_version_and_organization_isolation_are_fail_closed() -> None:
    target = _llm_target()
    store = InMemoryProviderTargetPolicyStore()
    service = ProviderTargetPolicyService(
        store,
        lookup_target=lambda candidate: CatalogTargetSnapshot(
            target=candidate,
            composition_revision="composition-v1",
            component_revision="models-v1",
        ),
    )
    created = service.set_enabled(
        organization_id=ORG,
        actor_user_id=ACTOR,
        request=CatalogTargetPolicyUpdate(target=target, enabled=True, expected_version=0),
    )

    with pytest.raises(TargetPolicyVersionError) as caught:
        service.set_enabled(
            organization_id=ORG,
            actor_user_id=ACTOR,
            request=CatalogTargetPolicyUpdate(target=target, enabled=False, expected_version=0),
        )
    assert caught.value.current_version == created.version

    other_org = "33333333-3333-3333-3333-333333333333"
    assert service.get(organization_id=other_org, target=target) is None
    assert service.list(organization_id=other_org) == ()

    updated = service.set_enabled(
        organization_id=ORG,
        actor_user_id=ACTOR,
        request=CatalogTargetPolicyUpdate(
            target=target,
            enabled=False,
            expected_version=created.version,
        ),
    )
    assert updated.version == 2
    assert updated.enabled is False


def test_tts_fingerprint_changes_with_settings_revision() -> None:
    first = TtsTarget(
        capability="tts",
        provider_id="soniox",
        service_id="soniox.tts",
        model_id="soniox-tts-v1",
        voice_id="aria",
        settings_revision="voice-settings-v1",
    )
    second = first.model_copy(update={"settings_revision": "voice-settings-v2"})
    service = ProviderTargetPolicyService(
        InMemoryProviderTargetPolicyStore(),
        lookup_target=lambda target: CatalogTargetSnapshot(
            target=target,
            composition_revision="composition-v1",
            component_revision="voice-v1",
        ),
    )
    one = service.set_enabled(
        organization_id=ORG,
        actor_user_id=ACTOR,
        request=CatalogTargetPolicyUpdate(target=first, enabled=True, expected_version=0),
    )
    two = service.set_enabled(
        organization_id=ORG,
        actor_user_id=ACTOR,
        request=CatalogTargetPolicyUpdate(target=second, enabled=True, expected_version=0),
    )
    assert one.target_fingerprint != two.target_fingerprint


def test_disabling_a_retired_target_does_not_require_current_catalog_membership() -> None:
    target = _llm_target()
    store = InMemoryProviderTargetPolicyStore()
    present = True

    def lookup(candidate):
        if not present:
            return None
        return CatalogTargetSnapshot(
            target=candidate,
            composition_revision="composition-v1",
            component_revision="models-v1",
        )

    service = ProviderTargetPolicyService(store, lookup_target=lookup)
    created = service.set_enabled(
        organization_id=ORG,
        actor_user_id=ACTOR,
        request=CatalogTargetPolicyUpdate(target=target, enabled=True, expected_version=0),
    )
    present = False
    disabled = service.set_enabled(
        organization_id=ORG,
        actor_user_id=ACTOR,
        request=CatalogTargetPolicyUpdate(
            target=target,
            enabled=False,
            expected_version=created.version,
        ),
    )
    assert disabled.enabled is False


def test_sqlalchemy_target_policy_store_preserves_org_isolation_and_optimistic_revision(
    postgres_db,
) -> None:
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.provider_connections_db import SqlAlchemyProviderTargetPolicyStore

    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(email="policy-owner@example.test", display_name="Owner")
    organization = identity.create_organization(
        name="Policy Test",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    target = _llm_target()
    service = ProviderTargetPolicyService(
        SqlAlchemyProviderTargetPolicyStore(postgres_db),
        lookup_target=lambda candidate: CatalogTargetSnapshot(
            target=candidate,
            composition_revision="composition-v1",
            component_revision="models-v1",
        ),
    )
    created = service.set_enabled(
        organization_id=organization["id"],
        actor_user_id=owner["id"],
        request=CatalogTargetPolicyUpdate(target=target, enabled=True, expected_version=0),
    )
    rehydrated = ProviderTargetPolicyService(
        SqlAlchemyProviderTargetPolicyStore(postgres_db),
        lookup_target=lambda candidate: CatalogTargetSnapshot(
            target=candidate,
            composition_revision="composition-v1",
            component_revision="models-v1",
        ),
    )
    assert rehydrated.get(organization_id=organization["id"], target=target) == created
    assert rehydrated.list(organization_id="33333333-3333-3333-3333-333333333333") == ()
