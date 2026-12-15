from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from app.provider_catalog import ProviderCatalogService
from app.schemas.provider_catalog import (
    VoiceRuntimeManifest,
    VoiceServicesArtifact,
    catalog_schema_hash,
    validate_catalog_artifact_path,
)
from app.schemas.provider_connections import SttTarget, TtsTarget


REPO_ROOT = Path(__file__).resolve().parents[3]
VOICE_SERVICES = REPO_ROOT / "services/api/app/catalogs/voice-services.v1.json"
VOICE_RUNTIME = REPO_ROOT / "services/api/app/catalogs/voice-runtime-manifest.v1.json"
GENERATOR = REPO_ROOT / "scripts/generate-voice-service-catalog.py"


def test_production_voice_artifacts_validate_and_compose() -> None:
    services = validate_catalog_artifact_path(VOICE_SERVICES, catalog_schema_hash())
    runtime = validate_catalog_artifact_path(VOICE_RUNTIME, catalog_schema_hash())

    assert isinstance(services, VoiceServicesArtifact)
    assert isinstance(runtime, VoiceRuntimeManifest)
    assert [(item.provider_id, item.service_id, item.model_id) for item in services.stt_models] == [
        ("soniox", "soniox.streaming-stt", "stt-rt-v5")
    ]
    assert [(item.provider_id, item.service_id, tuple(item.model_ids)) for item in services.tts_services] == [
        ("cartesia", "cartesia.websocket-tts", ("sonic-3.5",))
    ]
    assert {item.adapter_id for item in runtime.adapters} == {
        "pipecat.cartesia.tts",
        "pipecat.soniox.stt",
    }

    catalog = ProviderCatalogService.from_repository()
    stt = catalog.get_target(
        SttTarget(
            capability="stt",
            provider_id="soniox",
            service_id="soniox.streaming-stt",
            model_id="stt-rt-v5",
        )
    )
    tts_voice = services.tts_voices[0]
    tts = catalog.get_target(
        TtsTarget(
            capability="tts",
            provider_id="cartesia",
            service_id="cartesia.websocket-tts",
            model_id="sonic-3.5",
            voice_id=tts_voice.voice_id,
            settings_revision=services.source_revision,
        )
    )
    assert stt.adapter is not None and stt.adapter.adapter_id == "pipecat.soniox.stt"
    assert tts.adapter is not None and tts.adapter.adapter_id == "pipecat.cartesia.tts"
    assert stt.packaged is True
    assert tts.packaged is True


def test_voice_catalog_generator_is_byte_deterministic(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    for output in (first, second):
        subprocess.run(
            [sys.executable, str(GENERATOR), "--output-dir", str(output)],
            cwd=REPO_ROOT,
            check=True,
        )

    for name in ("voice-services.v1.json", "voice-runtime-manifest.v1.json"):
        first_bytes = (first / name).read_bytes()
        second_bytes = (second / name).read_bytes()
        assert first_bytes == second_bytes
        assert first_bytes.endswith(b"\n")
        assert hashlib.sha256(first_bytes).hexdigest() == hashlib.sha256(second_bytes).hexdigest()
        json.loads(first_bytes)


def test_voice_catalog_contains_no_runtime_authority_fields() -> None:
    forbidden = {
        "base_url",
        "command",
        "credential_value",
        "endpoint",
        "env_lookup",
        "executable",
        "import",
        "import_path",
        "package",
        "secret_value",
    }

    def visit(value: object) -> None:
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        if isinstance(value, dict):
            assert forbidden.isdisjoint(value)
            for item in value.values():
                visit(item)

    visit(json.loads(VOICE_SERVICES.read_text(encoding="utf-8")))
    visit(json.loads(VOICE_RUNTIME.read_text(encoding="utf-8")))

