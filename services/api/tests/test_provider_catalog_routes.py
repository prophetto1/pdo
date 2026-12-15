from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.provider_catalog import (
    CatalogCursorError,
    CatalogQuery,
    CatalogTargetNotFoundError,
    ProviderCatalogService,
)
from app.schemas.provider_catalog import validate_catalog_artifact_path
from app.schemas.provider_connections import LlmTarget, SttTarget, TtsTarget
from provider_fakes import ORG, ORG_PUBLIC, ProviderApiFixture


REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = REPO_ROOT / "packages/provider-catalog/test/fixtures"


def _catalog() -> ProviderCatalogService:
    return ProviderCatalogService(
        llm_catalog=validate_catalog_artifact_path(FIXTURES / "llm-catalog.v1.json"),
        llm_runtime=validate_catalog_artifact_path(FIXTURES / "llm-runtime.v1.json"),
        voice_services=validate_catalog_artifact_path(FIXTURES / "voice-services.v1.json"),
        voice_runtime=validate_catalog_artifact_path(FIXTURES / "voice-runtime.v1.json"),
    )


def test_python_composition_matches_the_typescript_contract_revision() -> None:
    catalog = _catalog()
    assert catalog.composition_revision() == (
        "a61593feb593b6830d565489b824a6e66dd8f33b1de5ba7f442ec37b4702b6eb"
    )
    assert catalog.component_hashes == {
        "llm_catalog": "e6b6457079baaa9aa10c8fc1753d6d5d708868b1536dab76fe784688f10aeb2d",
        "llm_runtime": "f0e52a3cba63731b6cc750da646af68ba601796843e34059d49349b172628ab6",
        "voice_services": "78087551f6905e9c11a6ca9b958e30b8ac4ba387779b2b6a0fa41e539fc202fd",
        "voice_runtime": "1a390bfc7311305f23ba7cd2380336557c064bb9be2bae6456410fcffae875d4",
    }


def test_catalog_pagination_cursor_is_opaque_revision_and_filter_bound() -> None:
    catalog = _catalog()
    first = catalog.list_targets(CatalogQuery(limit=1))
    assert len(first.items) == 1
    assert first.next_cursor
    second = catalog.list_targets(CatalogQuery(limit=1, cursor=first.next_cursor))
    assert len(second.items) == 1
    assert second.items != first.items

    with pytest.raises(CatalogCursorError):
        catalog.list_targets(CatalogQuery(capability="llm", limit=1, cursor=first.next_cursor))
    with pytest.raises(CatalogCursorError):
        catalog.list_targets(CatalogQuery(limit=1, cursor="not-a-cursor"))


def test_cataloged_and_packaged_are_distinct_exact_target_facts() -> None:
    catalog = _catalog()
    llm = catalog.get_target(
        LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5",
            variant_id="low",
        )
    )
    assert llm.packaged is True
    assert [adapter.adapter_id for adapter in llm.adapters] == ["opencode.http.openai"]

    multi = catalog.get_target(
        LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5.4",
            variant_id="low",
        )
    )
    assert [adapter.adapter_id for adapter in multi.adapters] == [
        "openai.codex-subscription",
        "opencode.http.openai",
    ]
    assert multi.adapter is None

    repository_catalog = ProviderCatalogService.from_repository()
    descriptor = repository_catalog.get_llm_model("302ai", "MiniMax-M1")
    variants = [variant.variant_id for variant in descriptor.variants]
    target = LlmTarget(
        capability="llm",
        provider_id="302ai",
        model_id="MiniMax-M1",
        variant_id=variants[0] if variants else None,
    )
    assert repository_catalog.get_target(target).packaged is False
    page = repository_catalog.list_llm_models(CatalogQuery(provider_id="openai", limit=2))
    assert len(page.items) == 2
    assert page.next_cursor is not None


def test_voice_targets_are_exact_and_stale_tts_settings_revision_fails() -> None:
    catalog = _catalog()
    stt = catalog.get_target(
        SttTarget(
            capability="stt",
            provider_id="soniox",
            service_id="soniox.streaming-stt",
            model_id="stt-rt-v5",
        )
    )
    assert stt.packaged is True

    tts = catalog.get_target(
        TtsTarget(
            capability="tts",
            provider_id="soniox",
            service_id="soniox.streaming-tts",
            model_id="soniox-tts-v1",
            voice_id="soniox.default",
            settings_revision="voice:test-fixture",
        )
    )
    assert tts.packaged is True
    with pytest.raises(CatalogTargetNotFoundError):
        catalog.get_target(tts.target.model_copy(update={"settings_revision": "stale-settings"}))


def test_provider_connection_facts_map_metadata_to_closed_pdo_shapes() -> None:
    catalog = _catalog()
    facts = catalog.connection_facts("openai")
    assert facts is not None
    assert facts.connection_kinds == frozenset({"api", "subscription_runtime"})
    assert facts.endpoint_profile_ids == frozenset({"openai.official"})
    assert facts.runtime_profile_ids == frozenset({"openai.codex-v1"})
    assert facts.auth_methods["openai.api-key"].credential_schema is not None
    assert facts.auth_methods["openai.codex-subscription"].credential_schema is None
    assert catalog.connection_facts("not-a-provider") is None


def test_catalog_api_is_org_scoped_etagged_private_and_bounded() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    base = f"/api/organizations/{ORG_PUBLIC}/provider-catalog"

    providers = client.get(f"{base}/providers", params={"limit": 1})
    assert providers.status_code == 200
    assert len(providers.json()["items"]) == 1
    assert providers.json()["next_cursor"]
    assert providers.headers["cache-control"] == "private, no-store"
    assert providers.headers["vary"] == "Authorization"
    etag = providers.headers["etag"]
    assert (
        client.get(
            f"{base}/providers",
            params={"limit": 1},
            headers={"If-None-Match": etag},
        ).status_code
        == 304
    )

    stale_filter = client.get(
        f"{base}/providers",
        params={
            "capability": "llm",
            "limit": 1,
            "cursor": providers.json()["next_cursor"],
        },
    )
    assert stale_filter.status_code == 400
    assert stale_filter.json()["code"] == "provider.catalog_cursor_invalid"


def test_catalog_api_keeps_catalog_packaging_policy_and_readiness_distinct() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    response = client.get(
        f"/api/organizations/{ORG_PUBLIC}/provider-catalog/targets",
        params={"capability": "llm", "provider_id": "openai", "limit": 5},
    )
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["cataloged"] is True
    assert item["packaged"] is True
    assert item["policy"] is None
    assert item["connections"] == []
    assert item["readiness"]["runtime_verified"] is False


def test_catalog_reads_project_zero_one_multiple_and_foreign_org_connections() -> None:
    fixture = ProviderApiFixture()
    client = TestClient(fixture.app)
    base = f"/api/organizations/{ORG_PUBLIC}/provider-catalog"
    target = LlmTarget(
        capability="llm",
        provider_id="openai",
        model_id="gpt-5",
        variant_id="low",
    )

    def read_catalog() -> tuple[dict[str, object], dict[str, object]]:
        providers = client.get(f"{base}/providers", params={"query": "openai", "limit": 100})
        targets = client.get(
            f"{base}/targets",
            params={"capability": "llm", "provider_id": "openai", "limit": 100},
        )
        models = client.get(
            f"{base}/llm-models",
            params={"provider_id": "openai", "limit": 100},
        )
        detail = client.get(
            f"{base}/llm-model",
            params={"provider_id": "openai", "model_id": "gpt-5"},
        )
        assert [response.status_code for response in (providers, targets, models, detail)] == [
            200,
            200,
            200,
            200,
        ]
        provider = next(
            item for item in providers.json()["items"] if item["provider_id"] == "openai"
        )
        selected_target = next(
            item for item in targets.json()["items"] if item["target"] == target.model_dump()
        )
        return provider, selected_target

    provider, selected_target = read_catalog()
    assert provider["availability"]["connection_count"] == 0
    assert selected_target["connections"] == []

    foreign = fixture.create_connected_connection(
        target,
        public_id="pc_ffffffffffffffffffffffffffffffff",
        organization_id="33333333-3333-3333-3333-333333333333",
    )
    provider, selected_target = read_catalog()
    assert provider["availability"]["connection_count"] == 0
    assert selected_target["connections"] == []

    first = fixture.connections.create(
        replace(
            foreign,
            internal_id=None,
            public_id="pc_11111111111111111111111111111111",
            organization_id=ORG,
            label="OpenAI fixture one",
        )
    )
    provider, selected_target = read_catalog()
    assert provider["availability"]["connection_count"] == 1
    assert selected_target["connections"] == [first.safe_dict()]

    second = fixture.connections.create(
        replace(
            first,
            internal_id=None,
            public_id="pc_22222222222222222222222222222222",
            label="OpenAI fixture two",
        )
    )
    provider, selected_target = read_catalog()
    assert provider["availability"]["connection_count"] == 2
    assert {item["public_id"] for item in selected_target["connections"]} == {
        first.public_id,
        second.public_id,
    }
    assert {item["organization_id"] for item in selected_target["connections"]} == {ORG}
    assert foreign.public_id not in {item["public_id"] for item in selected_target["connections"]}


def test_catalog_members_can_read_and_cross_org_is_not_found() -> None:
    member = TestClient(ProviderApiFixture(role="member").app)
    assert (
        member.get(f"/api/organizations/{ORG_PUBLIC}/provider-catalog/providers").status_code == 200
    )
    assert member.get("/api/organizations/org-other/provider-catalog/providers").status_code == 404
