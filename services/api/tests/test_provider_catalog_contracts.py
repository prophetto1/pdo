from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.provider_catalog import (
    PROVIDER_CATALOG_SCHEMA_VERSION,
    VOICE_RUNTIME_INGRESS_PATH,
    VOICE_SERVICES_INGRESS_PATH,
    catalog_schema_hash,
    validate_catalog_artifact,
    validate_present_voice_artifacts,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE_ROOT = REPO_ROOT / "packages" / "provider-catalog" / "test" / "fixtures"
GENERATED_LLM_CATALOG = (
    REPO_ROOT / "packages" / "provider-catalog" / "generated" / "llm-catalog.v1.json"
)


def fixture(name: str) -> dict:
    return json.loads((FIXTURE_ROOT / name).read_text(encoding="utf-8"))


def test_all_four_catalog_artifacts_validate_with_the_committed_schema_hash() -> None:
    expected_hash = catalog_schema_hash()
    for name in (
        "llm-catalog.v1.json",
        "llm-runtime.v1.json",
        "voice-services.v1.json",
        "voice-runtime.v1.json",
    ):
        payload = fixture(name)
        assert payload["schema_version"] == PROVIDER_CATALOG_SCHEMA_VERSION
        assert payload["schema_hash"] == expected_hash
        validate_catalog_artifact(payload, expected_hash)


def test_full_generated_models_dev_catalog_validates_in_python() -> None:
    payload = json.loads(GENERATED_LLM_CATALOG.read_text(encoding="utf-8"))
    validated = validate_catalog_artifact(payload, catalog_schema_hash())
    assert len(validated.providers) == 204
    assert len(validated.llm_models) == 7188


@pytest.mark.parametrize("provider_id", ["OpenAI", "open ai", "../openai", ""])
def test_stable_provider_ids_fail_closed(provider_id: str) -> None:
    payload = fixture("llm-catalog.v1.json")
    payload["providers"][0]["provider_id"] = provider_id
    with pytest.raises((ValidationError, ValueError)):
        validate_catalog_artifact(payload, catalog_schema_hash())


def test_model_ids_preserve_slashes_without_becoming_paths() -> None:
    payload = fixture("llm-catalog.v1.json")
    payload["llm_models"][0]["model_id"] = "meta/llama-4-maverick"
    validate_catalog_artifact(payload, catalog_schema_hash())

    payload["llm_models"][0]["model_id"] = "meta/../secret"
    with pytest.raises((ValidationError, ValueError)):
        validate_catalog_artifact(payload, catalog_schema_hash())


def test_unknown_and_runtime_authority_fields_are_rejected() -> None:
    payload = fixture("voice-runtime.v1.json")
    payload["adapters"][0]["endpoint"] = "https://example.invalid"
    with pytest.raises((ValidationError, ValueError), match="forbidden|extra"):
        validate_catalog_artifact(payload, catalog_schema_hash())


def test_duplicate_stable_ids_are_rejected() -> None:
    payload = fixture("voice-services.v1.json")
    payload["tts_services"].append(copy.deepcopy(payload["tts_services"][0]))
    with pytest.raises((ValidationError, ValueError), match="duplicate"):
        validate_catalog_artifact(payload, catalog_schema_hash())


def test_schema_version_and_hash_are_exact() -> None:
    payload = fixture("llm-catalog.v1.json")
    payload["schema_version"] = "pdo.provider-catalog.v2"
    with pytest.raises(ValueError, match="schema_version"):
        validate_catalog_artifact(payload, catalog_schema_hash())

    payload = fixture("llm-catalog.v1.json")
    payload["schema_hash"] = "f" * 64
    with pytest.raises(ValueError, match="schema_hash"):
        validate_catalog_artifact(payload, catalog_schema_hash())


def test_voice_ingress_paths_are_exact_and_absence_does_not_claim_packaging() -> None:
    assert VOICE_SERVICES_INGRESS_PATH == (
        REPO_ROOT / "services" / "api" / "app" / "catalogs" / "voice-services.v1.json"
    )
    assert VOICE_RUNTIME_INGRESS_PATH == (
        REPO_ROOT
        / "services"
        / "api"
        / "app"
        / "catalogs"
        / "voice-runtime-manifest.v1.json"
    )
    present = validate_present_voice_artifacts()
    assert all(path.exists() for path in present)
