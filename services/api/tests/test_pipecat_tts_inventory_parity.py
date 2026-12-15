from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app.provider_catalog import CatalogCursorError, ProviderCatalogService
from app.voice_catalog import VoiceCatalogProjection, load_tts_inventory


REPO_ROOT = Path(__file__).resolve().parents[3]
INVENTORY_PATH = REPO_ROOT / "services/api/third_party/pipecat/tts-services.source.json"
PROVENANCE_PATH = (
    REPO_ROOT / "services/api/third_party/pipecat/TTS_CATALOG_PROVENANCE.json"
)
CONSTRUCTOR_CASES_PATH = (
    REPO_ROOT / "services/api/tests/fixtures/voice/tts-service-constructor-cases.v1.json"
)

EXPECTED_EXTERNAL_IDENTITIES = {
    "asyncai",
    "aws",
    "azure",
    "camb",
    "cartesia",
    "deepdub",
    "deepgram",
    "deepgram.flux",
    "deepgram.sagemaker",
    "elevenlabs",
    "fish",
    "floe",
    "gandr",
    "gnani",
    "google",
    "gradium",
    "groq",
    "hakim",
    "hume",
    "inworld",
    "kokoro",
    "lmnt",
    "lokutor",
    "minimax",
    "mistral",
    "murf",
    "neuphonic",
    "nvidia",
    "nvidia.sagemaker",
    "openai",
    "piper",
    "pocket-tts",
    "quickdial",
    "resembleai",
    "respeecher",
    "rime",
    "rumik",
    "sarvam",
    "simplismart",
    "slng",
    "smallest",
    "sonex",
    "soniox",
    "speechify",
    "speechmatics",
    "supertonic",
    "together",
    "tts-cache",
    "typecast",
    "upliftai",
    "voiceai",
    "xai",
    "xtts",
    "xtts-vllm",
}


def _raw_inventory() -> dict[str, object]:
    return json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))


def _all_identities(payload: dict[str, object]) -> list[dict[str, object]]:
    return [*payload["identities"], *payload["pdo_local_identities"]]  # type: ignore[misc]


def _projection() -> VoiceCatalogProjection:
    return VoiceCatalogProjection(
        catalog=ProviderCatalogService.from_repository(),
        list_connections=lambda _organization_id: (),
        load_policy=lambda _organization_id, _fingerprint: None,
        load_readiness=lambda _connection, _target: None,
    )


def test_pinned_source_docs_union_matches_the_exact_parity_floor() -> None:
    payload = _raw_inventory()
    counts = payload["counts"]

    assert counts == {
        "docs_pages": 51,
        "external_identities": 54,
        "later_modules": 35,
        "pdo_local_identities": 1,
        "release_concrete_classes": 49,
        "release_modules": 34,
    }
    external = payload["identities"]
    assert isinstance(external, list)
    assert {item["identity_id"] for item in external} == EXPECTED_EXTERNAL_IDENTITIES
    assert len(external) == len(EXPECTED_EXTERNAL_IDENTITIES)
    assert load_tts_inventory().revision.startswith("pdo.pipecat-tts-inventory:v1:")


def test_every_release_constructor_is_mapped_or_explicitly_rejected() -> None:
    payload = _raw_inventory()
    external = payload["identities"]
    assert isinstance(external, list)
    release_classes = [
        constructor
        for identity in external
        if identity["release_present"] is True
        for constructor in identity["classes"]
    ]
    cases = json.loads(CONSTRUCTOR_CASES_PATH.read_text(encoding="utf-8"))

    assert len(release_classes) == 49
    assert len(cases["cases"]) == 49
    assert {item["fully_qualified_name"] for item in release_classes} == {
        item["fully_qualified_name"] for item in cases["cases"]
    }
    assert all(
        item["disposition"]
        in {"factory_mapped", "rejected", "not_live_compatible", "deprecated"}
        for item in release_classes
    )
    mapped = [item for item in release_classes if item["disposition"] == "factory_mapped"]
    assert mapped == [
        {
            "adapter_id": "pipecat.cartesia.tts",
            "adapter_kind": "websocket",
            "bases": ["WebsocketTTSService"],
            "class_name": "CartesiaTTSService",
            "constructor_parameters": [
                "api_key",
                "voice_id",
                "cartesia_version",
                "url",
                "model",
                "sample_rate",
                "encoding",
                "container",
                "max_buffer_delay_ms",
                "params",
                "settings",
                "text_aggregation_mode",
                "aggregate_sentences",
                "**kwargs",
            ],
            "disposition": "factory_mapped",
            "fully_qualified_name": "pipecat.services.cartesia.tts.CartesiaTTSService",
            "reason_code": "voice.factory_mapped",
            "service_id": "cartesia.websocket-tts",
        }
    ]


def test_special_dispositions_and_neutts_identity_are_truthful() -> None:
    entries = {item["identity_id"]: item for item in _all_identities(_raw_inventory())}

    assert entries["tts-cache"]["integration_disposition"] == "addon_not_provider"
    assert entries["tts-cache"]["identity_kind"] == "addon"
    assert entries["xtts"]["integration_disposition"] == "deprecated"
    assert entries["speechify"]["integration_disposition"] == "upstream_unreleased"
    assert entries["speechify"]["release_present"] is False
    assert entries["neutts.local"]["integration_disposition"] == "factory_mapped"
    assert entries["neutts.local"]["packaged"] is False
    assert entries["neutts.local"]["reason_code"] == "voice.local_worker_missing"
    assert entries["neuphonic"]["identity_id"] != entries["neutts.local"]["identity_id"]

    community = {
        item["identity_id"]
        for item in entries.values()
        if item["integration_disposition"] == "community_review_required"
    }
    assert community == EXPECTED_EXTERNAL_IDENTITIES - {
        item["identity_id"]
        for item in entries.values()
        if item["release_present"] is True
        or item["identity_id"] in {"speechify", "tts-cache"}
    }


def test_custody_hashes_bind_the_exact_metadata_without_vendored_source() -> None:
    provenance = json.loads(PROVENANCE_PATH.read_text(encoding="utf-8"))
    inventory_sha256 = hashlib.sha256(INVENTORY_PATH.read_bytes()).hexdigest()
    cases_sha256 = hashlib.sha256(CONSTRUCTOR_CASES_PATH.read_bytes()).hexdigest()

    assert provenance["integration"] == "metadata_only_no_copied_implementation"
    assert provenance["source_artifact_sha256"] == inventory_sha256
    assert provenance["constructor_cases_sha256"] == cases_sha256
    assert provenance["release"]["commit"] == "c49bf69df42f235c125a2602fbfe8aec005b02e9"
    assert provenance["later_source"]["commit"] == (
        "e4b50d0f9f00e456b7ea96c70186cf19edbf883d"
    )
    assert provenance["docs"]["commit"] == "e8320e5e57089ac3cd04b8981671b02c5158d6fd"
    custody_files = {
        path.name
        for path in (REPO_ROOT / "services/api/third_party/pipecat").iterdir()
        if path.is_file()
    }
    assert custody_files == {
        "LICENSE.docs.txt",
        "LICENSE.txt",
        "PROVENANCE.json",
        "TTS_CATALOG_PROVENANCE.json",
        "tts-services.source.json",
    }


def test_voice_catalog_projects_all_identities_without_promoting_discovery_to_readiness() -> None:
    projection = _projection()
    page = projection.list(
        organization_id="org-inventory",
        capability="tts",
        query=None,
        cursor=None,
        limit=100,
        show_unavailable=True,
    )

    assert len(page.items) == 57  # 55 identities; Cartesia has three exact voice targets.
    assert {item["identity_id"] for item in page.items} == {
        *EXPECTED_EXTERNAL_IDENTITIES,
        "neutts.local",
    }
    assert sum(item["packaged"] is True for item in page.items) == 3
    assert all(item["selectable"] is False for item in page.items)
    assert page.component_revisions["tts_inventory_revision"].startswith(
        "pdo.pipecat-tts-inventory:v1:"
    )

    neutts = next(item for item in page.items if item["identity_id"] == "neutts.local")
    assert neutts["target"] is None
    assert neutts["factory_mapped"] is True
    assert "voice.local_worker_missing" in neutts["reason_codes"]
    assert neutts["runtime_verified"] is False
    assert neutts["voice_verified"] is False


def test_voice_catalog_inventory_cursor_and_query_are_revision_bound() -> None:
    projection = _projection()
    first = projection.list(
        organization_id="org-inventory",
        capability="tts",
        query=None,
        cursor=None,
        limit=10,
        show_unavailable=True,
    )
    assert len(first.items) == 10
    assert first.next_cursor is not None

    second = projection.list(
        organization_id="org-inventory",
        capability="tts",
        query=None,
        cursor=first.next_cursor,
        limit=10,
        show_unavailable=True,
    )
    assert len(second.items) == 10
    assert {item["target_fingerprint"] for item in first.items}.isdisjoint(
        item["target_fingerprint"] for item in second.items
    )
    with pytest.raises(CatalogCursorError):
        projection.list(
            organization_id="org-inventory",
            capability="tts",
            query="neutts",
            cursor=first.next_cursor,
            limit=10,
            show_unavailable=True,
        )

    neutts = projection.list(
        organization_id="org-inventory",
        capability="tts",
        query="neutts",
        cursor=None,
        limit=10,
        show_unavailable=True,
    )
    assert [item["identity_id"] for item in neutts.items] == ["neutts.local"]
