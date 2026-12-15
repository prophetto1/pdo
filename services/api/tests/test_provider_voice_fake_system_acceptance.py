from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.auth.tenancy import ProjectContext, resolve_project_context
from app.pdo_repository import PdoAgentBundle, discover_agent_bundles, provision_agent_bundle
from app.provider_actions import (
    ProviderConnectionActionService,
    ProviderTargetVerificationActionRunner,
    TargetProbeResult,
)
from app.provider_catalog import ProviderCatalogService
from app.routes.agent_definitions import (
    _read_only_repository_item,
    router as agent_definitions_router,
)
from app.routes.organization_voice import router as organization_voice_router
from app.schemas.provider_catalog import validate_catalog_artifact_path
from app.schemas.provider_connections import LlmTarget, SttTarget, TtsTarget
from app.voice_profiles import (
    InMemoryVoiceProfileStore,
    VoiceProfileService,
    VoiceVerificationMeasurements,
    build_voice_role_snapshot_loader,
)
from app.voice_verification import VoiceVerificationProducer
from provider_fakes import (
    FIXTURES,
    ORG,
    ORG_PUBLIC,
    OWNER,
    PROJECT,
    ProviderApiFixture,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
VOICE_SERVICES = REPO_ROOT / "services/api/app/catalogs/voice-services.v1.json"
VOICE_RUNTIME = REPO_ROOT / "services/api/app/catalogs/voice-runtime-manifest.v1.json"
SENTINELS = (
    "pdo-fake-openai-secret-never-return",
    "pdo-fake-soniox-secret-never-return",
    "pdo-fake-cartesia-secret-never-return",
)


def _joined_catalog() -> ProviderCatalogService:
    """Use the small LLM fixture and the exact production speech artifacts."""

    return ProviderCatalogService(
        llm_catalog=validate_catalog_artifact_path(FIXTURES / "llm-catalog.v1.json"),
        llm_runtime=validate_catalog_artifact_path(FIXTURES / "llm-runtime.v1.json"),
        voice_services=validate_catalog_artifact_path(VOICE_SERVICES),
        voice_runtime=validate_catalog_artifact_path(VOICE_RUNTIME),
    )


def _connection_payload(
    *,
    label: str,
    provider_id: str,
    auth_method_id: str,
    capability: str,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "label": label,
        "provider_id": provider_id,
        "connection_kind": "api",
        "auth_method_id": auth_method_id,
        "capabilities": [capability],
        "enabled": True,
    }
    if capability == "llm":
        payload["endpoint_profile_id"] = "openai.official"
    return payload


def _consume_sse(client: TestClient, event_path: str) -> str:
    with client.stream("GET", event_path) as response:
        assert response.status_code == 200, response.text
        body = "".join(response.iter_text())
    assert body.count("event: accepted") == 1
    assert body.count("event: started") == 1
    assert body.count("event: succeeded") == 1
    assert "event: failed" not in body
    assert "event: cancelled" not in body
    return body


class _RepositoryPaths:
    def __init__(self, project_id: str, repository_root: Path) -> None:
        self._paths = {project_id: str(repository_root)}

    def list_project_repository_paths(self, organization_id: str) -> dict[str, str]:
        assert organization_id == ORG
        return dict(self._paths)


class _RepositoryAgentIndex:
    """Test-only query index; real repository bundle code remains durable authority."""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, object]] = {}

    @staticmethod
    def _item(bundle: PdoAgentBundle) -> dict[str, object]:
        return _read_only_repository_item(bundle)

    def create(self, **values) -> dict[str, object]:  # noqa: ANN003
        bundle = provision_agent_bundle(
            values["repository_root"],
            organization_public_id=values["organization_public_id"],
            project_public_id=values["project_public_id"],
            agent_id="agent-fake-system",
            name=values["name"],
            label=values["label"] or values["name"],
            description=values["description"],
            provider=values["provider"],
            connection_id=values["connection_id"],
            connection_kind=values["connection_kind"],
            model=values["model"],
            variant_id=values["variant_id"],
            harness_id=values["harness_id"],
            voice_profile_public_id=values["voice_profile_public_id"],
            cli_base=values["cli_base"],
            launch_profile_id=values["launch_profile_id"],
            transport=values["transport"],
            lifecycle_state=values["lifecycle_state"],
            instruction_text=values["instruction_text"],
            role=values["role"],
            agent_type=values["agent_type"],
            permissions=values["permissions"],
            capabilities=values["capabilities"],
            tools=values["tools"],
            skills=values["skills"],
            restrictions=values["restrictions"],
        )
        item = self._item(bundle)
        self._items[bundle.agent_id] = item
        return item

    def list_for_project(self, **_scope) -> list[dict[str, object]]:  # noqa: ANN003
        return list(self._items.values())

    def reconcile_repository_agents(
        self,
        *,
        bundles: tuple[PdoAgentBundle, ...] | list[PdoAgentBundle],
        **_scope,
    ) -> list[dict[str, object]]:  # noqa: ANN003
        self._items = {bundle.agent_id: self._item(bundle) for bundle in bundles}
        return list(self._items.values())


def test_public_fake_system_builds_one_verified_three_role_voice_profile() -> None:
    """Join the public provider and Voice Profile control planes without network I/O."""

    catalog = _joined_catalog()
    fixture = ProviderApiFixture(catalog=catalog)
    probe_calls: list[tuple[str, str, str]] = []

    async def deterministic_probe(request, cancelled):  # noqa: ANN001
        assert not cancelled.is_set()
        probe_calls.append(
            (
                request.descriptor.target.provider_id,
                request.descriptor.target.capability,
                request.verification_kind,
            )
        )
        return TargetProbeResult(
            passed=True,
            metrics={
                "stream_chunk_count": 2,
                "session_affinity_ok": True,
                "cancellation_latency_ms": 5,
            },
            safe_error_code=None,
        )

    fixture.action_service = ProviderConnectionActionService(
        fixture.actions,
        runner=ProviderTargetVerificationActionRunner(
            connections=fixture.connections,
            connection_service=fixture.connection_service,
            catalog=fixture.catalog,
            policies=fixture.policies,
            verifications=fixture.verification_service,
            voice_verification=VoiceVerificationProducer(fixture.verification_service),
            probe=deterministic_probe,
        ),
    )
    fixture.app.state.provider_action_service = fixture.action_service

    async def verify_profile(_profile, _snapshots):  # noqa: ANN001
        return VoiceVerificationMeasurements(
            passed=True,
            safe_reason=None,
            first_transcript_latency_ms=100,
            first_audio_latency_ms=200,
            cancellation_latency_ms=50,
            session_affinity_turns=20,
        )

    fixture.voice_profiles = InMemoryVoiceProfileStore()
    fixture.voice_profile_service = VoiceProfileService(
        fixture.voice_profiles,
        load_role_snapshot=build_voice_role_snapshot_loader(
            resolver=fixture.resolver,
        ),
        verifier=verify_profile,
    )
    fixture.app.state.voice_profile_service = fixture.voice_profile_service
    fixture.app.include_router(organization_voice_router)

    assert catalog.voice_services is not None
    tts_voice = catalog.voice_services.tts_voices[0]
    targets = {
        "voice.response": LlmTarget(
            capability="llm",
            provider_id="openai",
            model_id="gpt-5",
            variant_id="low",
        ),
        "voice.transcription": SttTarget(
            capability="stt",
            provider_id="soniox",
            service_id="soniox.streaming-stt",
            model_id="stt-rt-v5",
        ),
        "voice.synthesis": TtsTarget(
            capability="tts",
            provider_id="cartesia",
            service_id="cartesia.websocket-tts",
            model_id="sonic-3.5",
            voice_id=tts_voice.voice_id,
            settings_revision=catalog.voice_services.source_revision,
        ),
    }
    connection_specs = {
        "voice.response": (
            _connection_payload(
                label="Fake OpenAI API",
                provider_id="openai",
                auth_method_id="openai.api-key",
                capability="llm",
            ),
            "openai.api-key.v1",
            SENTINELS[0],
        ),
        "voice.transcription": (
            _connection_payload(
                label="Fake Soniox",
                provider_id="soniox",
                auth_method_id="soniox.api-key",
                capability="stt",
            ),
            "soniox.api-key.v1",
            SENTINELS[1],
        ),
        "voice.synthesis": (
            _connection_payload(
                label="Fake Cartesia",
                provider_id="cartesia",
                auth_method_id="cartesia.api-key",
                capability="tts",
            ),
            "cartesia.api-key.v1",
            SENTINELS[2],
        ),
    }
    base = f"/api/organizations/{ORG_PUBLIC}"
    public_ids: dict[str, str] = {}
    safe_wire: list[str] = []

    with TestClient(fixture.app) as client:
        for role_id in ("voice.response", "voice.transcription", "voice.synthesis"):
            connection_payload, credential_schema_id, sentinel = connection_specs[role_id]
            created = client.post(f"{base}/provider-connections", json=connection_payload)
            assert created.status_code == 201, created.text
            public_id = created.json()["public_id"]
            public_ids[role_id] = public_id
            safe_wire.append(created.text)

            credential = client.put(
                f"{base}/provider-connections/{public_id}/credential",
                json={
                    "credential_schema_id": credential_schema_id,
                    "credential_schema_version": 1,
                    "fields": {"api_key": sentinel},
                    "expected_version": created.json()["version"],
                },
            )
            assert credential.status_code == 200, credential.text
            assert credential.json()["secret_present"] is True
            safe_wire.append(credential.text)

            target = targets[role_id]
            policy = client.put(
                f"{base}/provider-target-policies",
                json={
                    "target": target.model_dump(mode="json", exclude_none=True),
                    "enabled": True,
                    "expected_version": 0,
                },
            )
            assert policy.status_code == 200, policy.text
            safe_wire.append(policy.text)

            for verification_kind in ("runtime", "voice"):
                current = client.get(f"{base}/provider-connections/{public_id}")
                assert current.status_code == 200, current.text
                action = client.post(
                    f"{base}/provider-connections/{public_id}/actions",
                    json={
                        "action": "verify",
                        "capability": target.capability,
                        "expected_version": current.json()["version"],
                        "target": target.model_dump(mode="json", exclude_none=True),
                        "verification_kind": verification_kind,
                    },
                )
                assert action.status_code == 202, action.text
                safe_wire.extend((action.text, _consume_sse(client, action.json()["event_path"])))

            role_settings = {"max_output_tokens": 640} if role_id == "voice.response" else {}
            assigned = client.put(
                f"{base}/service-roles/{role_id}/assignment",
                json={
                    "connection_public_id": public_id,
                    "target": target.model_dump(mode="json", exclude_none=True),
                    "settings": role_settings,
                    "expected_version": 0,
                },
            )
            assert assigned.status_code == 200, assigned.text
            assert assigned.json()["version"] == 1
            safe_wire.append(assigned.text)

        roles = client.get(f"{base}/service-roles")
        assert roles.status_code == 200, roles.text
        assert all(item["resolution"]["eligible"] for item in roles.json()["items"])
        assert {
            item["definition"]["role_id"]: item["assignment"]["connection_public_id"]
            for item in roles.json()["items"]
        } == public_ids
        safe_wire.append(roles.text)

        profile = client.post(
            f"{base}/voice/profiles",
            json={
                "name": "Fake joined voice",
                "enabled": True,
                "behavior": {"orb_theme": "bars"},
                "expected_assignment_versions": {
                    "voice.transcription": 1,
                    "voice.response": 1,
                    "voice.synthesis": 1,
                },
            },
        )
        assert profile.status_code == 201, profile.text
        assert profile.json()["verified"] is False
        profile_public_id = profile.json()["public_id"]
        safe_wire.append(profile.text)

        with client.stream(
            "POST",
            f"{base}/voice/profiles/{profile_public_id}/verify",
            json={"expected_profile_revision": 1},
        ) as verification:
            assert verification.status_code == 200, verification.text
            verification_body = "".join(verification.iter_text())
        assert verification_body.count("event: started") == 1
        assert verification_body.count("event: measurement") == 1
        assert verification_body.count("event: passed") == 1
        safe_wire.append(verification_body)

        default = client.put(
            f"{base}/voice/default-profile",
            json={
                "profile_public_id": profile_public_id,
                "expected_profile_revision": 1,
                "expected_default_revision": 0,
            },
        )
        assert default.status_code == 200, default.text
        assert default.json()["profile_public_id"] == profile_public_id
        safe_wire.append(default.text)

        listed = client.get(f"{base}/voice/profiles")
        assert listed.status_code == 200, listed.text
        assert listed.json()["items"][0]["verified"] is True
        assert listed.json()["items"][0]["default"] is True
        safe_wire.append(listed.text)

        for capability, provider_id in (("stt", "soniox"), ("tts", "cartesia")):
            voice_catalog = client.get(f"{base}/voice/catalog/{capability}")
            assert voice_catalog.status_code == 200, voice_catalog.text
            items = voice_catalog.json()["items"]
            assert items
            assert all(item["selectable"] is True for item in items)
            assert all(item["target"]["provider_id"] == provider_id for item in items)
            safe_wire.append(voice_catalog.text)

    assert probe_calls == [
        ("openai", "llm", "runtime"),
        ("openai", "llm", "voice"),
        ("soniox", "stt", "runtime"),
        ("soniox", "stt", "voice"),
        ("cartesia", "tts", "runtime"),
        ("cartesia", "tts", "voice"),
    ]
    rendered = json.dumps(safe_wire).casefold()
    assert all(sentinel.casefold() not in rendered for sentinel in SENTINELS)
    assert '"api_key"' not in rendered
    assert '"prompt"' not in rendered
    assert '"transcript"' not in rendered
    assert '"audio"' not in rendered


def test_public_provider_chat_agent_persists_and_rebinds_exact_ready_target(
    tmp_path: Path,
) -> None:
    fixture = ProviderApiFixture()
    initial_target = LlmTarget(
        capability="llm",
        provider_id="openai",
        model_id="gpt-5",
        variant_id="low",
    )
    next_target = LlmTarget(
        capability="llm",
        provider_id="openai",
        model_id="gpt-5.4",
        variant_id="low",
    )
    connection = fixture.create_connected_connection(initial_target)
    fixture.enable_and_verify(connection, initial_target, voice=False)
    fixture.enable_and_verify(connection, next_target, voice=False)

    repository_root = tmp_path / "attached-repository"
    repository_root.mkdir()
    project_public_id = "project_fixture"
    context = ProjectContext(
        user_id=OWNER,
        organization_id=ORG,
        organization_public_id=ORG_PUBLIC,
        organization_membership_id="organization-membership-fixture",
        organization_membership_role="owner",
        project_id=PROJECT,
        project_public_id=project_public_id,
        project_membership_id="project-membership-fixture",
        project_membership_role="owner",
    )

    def project_context(
        organization_public_id: str,
        project_public_id: str,
    ) -> ProjectContext:
        if (
            organization_public_id != context.organization_public_id
            or project_public_id != context.project_public_id
        ):
            raise HTTPException(status_code=404, detail="not found")
        return context

    app = FastAPI()
    app.include_router(agent_definitions_router)
    app.dependency_overrides[resolve_project_context] = project_context
    app.state.agent_definition_store = _RepositoryAgentIndex()
    app.state.repository_catalog_store = _RepositoryPaths(PROJECT, repository_root)
    app.state.provider_catalog_service = fixture.catalog
    app.state.provider_connection_store = fixture.connections
    app.state.provider_connection_resolver = fixture.resolver
    base = f"/api/o/{ORG_PUBLIC}/projects/{project_public_id}/agent-definitions"

    with TestClient(app) as client:
        created = client.post(
            base,
            json={
                "name": "provider-agent",
                "label": "Provider Agent",
                "provider": "openai",
                "connection_id": connection.public_id,
                "model": initial_target.model_id,
                "variant_id": initial_target.variant_id,
                "harness_id": "provider-chat",
                "voice_profile_public_id": "vp_fake_joined",
                "instruction": "Use only the persisted provider binding.",
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["public_id"] == "agent-fake-system"
        assert body["connection_id"] == connection.public_id
        assert body["connection_kind"] == "api"
        assert body["model"] == initial_target.model_id
        assert body["harness_id"] == "direct"
        assert body["voice_profile_public_id"] == "vp_fake_joined"

        listed = client.get(base)
        assert listed.status_code == 200, listed.text
        assert listed.json()["items"] == [body]

        rebound = client.patch(
            f"{base}/{body['public_id']}/runtime-binding",
            json={
                "expected_manifest_sha256": body["manifest_sha256"],
                "provider": "openai",
                "connection_id": connection.public_id,
                "model": next_target.model_id,
                "variant_id": next_target.variant_id,
                "harness_id": "provider-chat",
            },
        )
        assert rebound.status_code == 200, rebound.text
        rebound_body = rebound.json()
        assert rebound_body["model"] == next_target.model_id
        assert rebound_body["harness_id"] == "direct"
        assert rebound_body["manifest_sha256"] != body["manifest_sha256"]
        assert rebound_body["effective_on_next_launch"] is True

        stale = client.patch(
            f"{base}/{body['public_id']}/runtime-binding",
            json={
                "expected_manifest_sha256": body["manifest_sha256"],
                "provider": "openai",
                "connection_id": connection.public_id,
                "model": initial_target.model_id,
                "variant_id": initial_target.variant_id,
                "harness_id": "provider-chat",
            },
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "pdo_agent_manifest_stale"

        assert (
            client.get(
                f"/api/o/{ORG_PUBLIC}/projects/project_foreign/agent-definitions"
            ).status_code
            == 404
        )

    bundles = discover_agent_bundles(
        repository_root,
        organization_public_id=ORG_PUBLIC,
        project_public_id=project_public_id,
        repair_index=False,
    )
    assert len(bundles) == 1
    manifest = bundles[0].manifest
    assert manifest["harness_id"] == "direct"
    assert manifest["model"] == next_target.model_id
    assert manifest["variant_id"] == next_target.variant_id
    assert manifest["connection_id"] == connection.public_id
    assert manifest["harness"] == {
        "cli_base": "provider-runtime",
        "launch_profile_id": "agent.provider-runtime",
        "transport": "console",
    }
    serialized = json.dumps(manifest).casefold()
    assert "credential" not in serialized
    assert "api_key" not in serialized
    assert "adapter" not in serialized
