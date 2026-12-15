"""Membership isolation for agent-definition product routes (acceptance #6)."""

from __future__ import annotations

from pathlib import Path
import json
import re
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


class _RepositoryPaths:
    def __init__(self) -> None:
        self.paths: dict[str, str] = {}

    def list_project_repository_paths(self, _organization_id: str) -> dict[str, str]:
        return dict(self.paths)


def _public_agent_harnesses(**kwargs):
    from app.agent_harnesses import public_agent_harnesses

    return public_agent_harnesses(**kwargs)


def _harness(postgres_db, tmp_path: Path):
    from app.routes.auth import router as auth_router
    from app.routes.agent_definitions import router as agent_definitions_router
    from app.stores.agent_definitions_db import SqlAlchemyAgentDefinitionStore
    from app.stores.base import Base
    from app.stores.identity_db import SqlAlchemyIdentityStore

    Base.metadata.create_all(bind=postgres_db)
    identity = SqlAlchemyIdentityStore(postgres_db)
    definitions = SqlAlchemyAgentDefinitionStore(postgres_db)
    repositories = _RepositoryPaths()

    app = FastAPI()
    app.state.identity_store = identity
    app.state.agent_definition_store = definitions
    app.state.repository_catalog_store = repositories
    app.state.data_dir = str(tmp_path)
    app.state.object_storage = None
    app.include_router(auth_router)
    app.include_router(agent_definitions_router)
    return identity, definitions, repositories, app


def _signup(client: TestClient, email: str, name: str):
    response = client.post(
        "/auth/signup",
        json={"email": email, "password": "hunter2hunter2", "display_name": name},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return {
        **body,
        "csrf": response.cookies.get("pdo_csrf"),
        "session": response.cookies.get("pdo_session"),
    }


def _cookies(user: dict) -> dict[str, str]:
    return {
        "pdo_csrf": user["csrf"],
        "pdo_session": user["session"],
    }


def _csrf(user: dict) -> dict[str, str]:
    return {"X-CSRF-Token": user["csrf"]}


@pytest.fixture()
def world(postgres_db, tmp_path: Path):
    identity, definitions, repositories, app = _harness(postgres_db, tmp_path)
    with TestClient(app) as client:
        owner = _signup(client, "owner-agents@example.com", "Owner")
        stranger = _signup(client, "stranger-agents@example.com", "Stranger")
        owner_user_id = owner["user"]["id"]
        organization = identity.create_organization(
            name="Agents Organization",
            created_by_user_id=owner_user_id,
        )
        identity.add_membership(
            organization_id=organization["id"],
            user_id=owner_user_id,
            role="owner",
        )
        project = identity.create_project(
            organization_id=organization["id"],
            created_by_user_id=owner_user_id,
            name="Agents Project",
            is_default=True,
        )
        repository = tmp_path / "repository"
        repository.mkdir()
        repositories.paths[str(project["id"])] = str(repository)
        created = definitions.create(
            organization_id=organization["id"],
            project_id=project["id"],
            name="kathleen",
            model="native-default",
            provider="openai",
            repository_root=str(repository),
            organization_public_id=organization["public_id"],
            project_public_id=project["project_public_id"],
            created_by_user_id=owner_user_id,
        )
        yield {
            "client": client,
            "owner": owner,
            "stranger": stranger,
            "identity": identity,
            "definitions": definitions,
            "organization": organization,
            "project": project,
            "repository": repository,
            "repositories": repositories,
            "definition": created,
        }


def _install_provider_owners(world):
    from tests.provider_fakes import ProviderApiFixture

    fixture = ProviderApiFixture()
    state = world["client"].app.state
    state.provider_catalog_service = fixture.catalog
    state.provider_connection_store = fixture.connections
    state.provider_connection_resolver = fixture.resolver
    return fixture


def _verified_provider_target(world, model_id):
    from app.schemas.provider_connections import LlmTarget

    fixture = _install_provider_owners(world)
    target = LlmTarget(capability="llm", provider_id="openai", model_id=model_id, variant_id="low")
    connection = fixture.create_connected_connection(target, organization_id=world["organization"]["id"])
    fixture.enable_and_verify(connection, target, voice=False)
    return fixture, connection, target


def _definitions_url(world: dict, suffix: str = "") -> str:
    organization_public_id = world["organization"]["public_id"]
    project_public_id = world["project"]["project_public_id"]
    return f"/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions{suffix}"


def test_member_capabilities_are_server_owned_and_safe(world, monkeypatch):
    client = world["client"]
    owner = world["owner"]
    client.cookies.clear()

    # Keep executable detection deterministic: this test owns the harness
    # availability contract regardless of which CLIs the host has on PATH.
    monkeypatch.setattr(
        "app.agent_capabilities.public_agent_harnesses",
        lambda **kwargs: _public_agent_harnesses(
            **{**kwargs, "executable_lookup": lambda _name: None}
        ),
    )

    response = client.get(
        _definitions_url(world, "/capabilities"),
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )

    assert response.status_code == 200, response.text
    catalog = response.json()
    assert catalog["catalog_version"] == 1
    assert {provider["id"] for provider in catalog["providers"]} == {
        "openai",
        "anthropic",
        "xai",
    }
    for provider_id in {"openai", "anthropic", "xai"}:
        assert {
            connection["kind"]
            for connection in catalog["connections"]
            if connection["provider_id"] == provider_id
        } == {"subscription", "api"}
    assert {harness["id"] for harness in catalog["harnesses"]} == {
        "direct",
        "codex",
        "grok-build",
        "openclaw",
        "deepseek-harness",
    }
    # This suite runs without the harness CLIs installed, so only the
    # executable-free direct mode reports available.
    unavailable = [item for item in catalog["harnesses"] if not item["available"]]
    assert unavailable
    assert all(item["unavailable_reason"] for item in unavailable)
    assert [provider["id"] for provider in catalog["providers"] if provider["available"]] == [
        "openai"
    ]
    assert [
        connection["id"] for connection in catalog["connections"] if connection["available"]
    ] == ["openai-subscription"]
    assert [model["id"] for model in catalog["models"] if model["available"]] == ["native-default"]
    assert [harness["id"] for harness in catalog["harnesses"] if harness["available"]] == [
        "direct"
    ]
    for axis in ("providers", "connections", "models", "harnesses"):
        assert all(item["available"] or item["unavailable_reason"] for item in catalog[axis])
    serialized = json.dumps(catalog)
    for forbidden in (
        "cli_base",
        "launch_profile_id",
        "transport",
        "executable",
        "arguments",
        "environment",
        "credential",
    ):
        assert forbidden not in serialized


def test_non_member_capabilities_return_404(world):
    client = world["client"]
    stranger = world["stranger"]
    client.cookies.clear()

    response = client.get(
        _definitions_url(world, "/capabilities"),
        cookies=_cookies(stranger),
        headers=_csrf(stranger),
    )

    assert response.status_code == 404


def test_non_member_list_returns_404(world):
    client = world["client"]
    stranger = world["stranger"]
    client.cookies.clear()
    response = client.get(
        _definitions_url(world),
        cookies=_cookies(stranger),
        headers=_csrf(stranger),
    )
    assert response.status_code == 404


def test_member_list_returns_definition(world):
    client = world["client"]
    owner = world["owner"]
    control_root = world["repository"] / ".pdo"
    before_files = {
        path.relative_to(control_root).as_posix(): path.read_bytes()
        for path in control_root.rglob("*")
        if path.is_file()
    }
    before_row = world["definitions"].get_by_public_id(
        organization_id=world["organization"]["id"],
        project_id=world["project"]["id"],
        public_id=world["definition"]["public_id"],
    )
    client.cookies.clear()
    response = client.get(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    matching = [i for i in items if i["public_id"] == world["definition"]["public_id"]]
    assert len(matching) == 1
    assert matching[0]["id"] == world["definition"]["public_id"]
    assert matching[0]["organization_public_id"] == world["organization"]["public_id"]
    assert matching[0]["project_id"] == world["project"]["project_public_id"]
    assert re.fullmatch(r"[0-9a-f]{64}", matching[0]["manifest_sha256"])
    assert {
        "instruction_path",
        "personal_db_path",
        "personal_memory_ref",
        "instruction_object_key",
    }.isdisjoint(matching[0])
    after_files = {
        path.relative_to(control_root).as_posix(): path.read_bytes()
        for path in control_root.rglob("*")
        if path.is_file()
    }
    after_row = world["definitions"].get_by_public_id(
        organization_id=world["organization"]["id"],
        project_id=world["project"]["id"],
        public_id=world["definition"]["public_id"],
    )
    assert after_files == before_files
    assert after_row == before_row


def test_member_list_reads_repository_agent_without_mutating_database_index(world):
    from app.pdo_repository import provision_agent_bundle

    client = world["client"]
    owner = world["owner"]
    orphan = provision_agent_bundle(
        world["repository"],
        organization_public_id=world["organization"]["public_id"],
        project_public_id=world["project"]["project_public_id"],
        agent_id="orphan-agent",
        name="orphan-agent",
        label="Orphan Agent",
        description="",
        provider="openai",
        connection_id="openai-subscription",
        connection_kind="subscription",
        model="native-default",
        harness_id="codex-native",
        cli_base="codex",
        launch_profile_id="agent.codex",
        transport="console",
        lifecycle_state="published",
        instruction_text="",
    )
    assert (
        world["definitions"].get_by_public_id(
            organization_id=world["organization"]["id"],
            project_id=world["project"]["id"],
            public_id=orphan.agent_id,
        )
        is None
    )
    client.cookies.clear()

    response = client.get(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )

    assert response.status_code == 200, response.text
    assert orphan.agent_id in {item["public_id"] for item in response.json()["items"]}
    recovered = world["definitions"].get_by_public_id(
        organization_id=world["organization"]["id"],
        project_id=world["project"]["id"],
        public_id=orphan.agent_id,
    )
    assert recovered is None


def test_member_list_rejects_stale_fleet_without_repairing_it(world):
    client = world["client"]
    owner = world["owner"]
    fleet_path = world["repository"] / ".pdo" / "fleet.json"
    fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
    fleet["agents"] = []
    fleet_path.write_text(json.dumps(fleet, indent=2) + "\n", encoding="utf-8")
    tampered = fleet_path.read_bytes()
    client.cookies.clear()

    response = client.get(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "pdo_fleet_index_stale"
    assert fleet_path.read_bytes() == tampered


def test_runtime_binding_patch_is_hash_guarded_and_reconciles_repository_authority(world):
    from unittest.mock import patch

    from app.pdo_repository import agent_manifest_sha256, discover_agent_bundles

    client = world["client"]
    owner = world["owner"]
    definition = world["definition"]
    bundles = discover_agent_bundles(
        world["repository"],
        organization_public_id=world["organization"]["public_id"],
        project_public_id=world["project"]["project_public_id"],
    )
    original = next(item for item in bundles if item.agent_id == definition["public_id"])
    original_hash = agent_manifest_sha256(original)

    fixture, connection, target = _verified_provider_target(world, "gpt-5.4")
    payload = {
        "expected_manifest_sha256": original_hash,
        "provider": "openai",
        "connection_id": connection.public_id,
        "model": "gpt-5.4",
        "variant_id": "low",
        "harness_id": "direct",
    }
    client.cookies.clear()

    with patch.object(fixture.resolver, "resolve_llm", wraps=fixture.resolver.resolve_llm) as resolve:
        response = client.patch(
            _definitions_url(world, f"/{definition['public_id']}/runtime-binding"),
            json=payload,
            cookies=_cookies(owner),
            headers=_csrf(owner),
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["public_id"] == definition["public_id"]
    assert body["provider"] == "openai"
    assert body["connection_id"] == connection.public_id
    assert body["connection_kind"] == "api"
    assert body["model"] == "gpt-5.4"
    assert body["variant_id"] == "low"
    assert body["harness_id"] == "direct"
    assert body["manifest_sha256"] != original_hash
    assert body["effective_on_next_launch"] is True
    resolve.assert_called_once()
    context, resolution_request = resolve.call_args.args
    assert context.user_id == owner["user"]["id"]
    assert resolution_request.target == target
    assert context.organization_id == world["organization"]["id"]
    assert context.project_id == world["project"]["id"]
    assert context.purpose == "agent.reconcile"
    assert context.harness_id == "direct"
    assert resolution_request.connection_public_id == payload["connection_id"]

    indexed = world["definitions"].get_by_public_id(
        organization_id=world["organization"]["id"],
        project_id=world["project"]["id"],
        public_id=definition["public_id"],
    )
    assert indexed is not None
    assert indexed["manifest_sha256"] == body["manifest_sha256"]
    assert indexed["model"] == "gpt-5.4"

    replay = client.patch(
        _definitions_url(world, f"/{definition['public_id']}/runtime-binding"),
        json=payload,
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "pdo_agent_manifest_stale"

    extra = client.patch(
        _definitions_url(world, f"/{definition['public_id']}/runtime-binding"),
        json={**payload, "unexpected": True},
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )
    assert extra.status_code == 422

    missing = client.patch(
        _definitions_url(world, "/foreign-agent/runtime-binding"),
        json={**payload, "expected_manifest_sha256": body["manifest_sha256"]},
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )
    assert missing.status_code == 404


def test_runtime_binding_index_failure_restores_exact_manifest_bytes(world, monkeypatch):
    from app.pdo_repository import agent_manifest_sha256, discover_agent_bundles

    client = world["client"]
    owner = world["owner"]
    definition = world["definition"]
    bundle = next(
        item
        for item in discover_agent_bundles(
            world["repository"],
            organization_public_id=world["organization"]["public_id"],
            project_public_id=world["project"]["project_public_id"],
        )
        if item.agent_id == definition["public_id"]
    )
    original_bytes = bundle.manifest_path.read_bytes()
    original_hash = agent_manifest_sha256(bundle)
    indexed_before = world["definitions"].get_by_public_id(
        organization_id=world["organization"]["id"],
        project_id=world["project"]["id"],
        public_id=definition["public_id"],
    )
    assert indexed_before is not None

    _, connection, _ = _verified_provider_target(world, "gpt-5.4")
    original_reconcile = world["definitions"].reconcile_repository_agents

    def fail_new_binding(**kwargs):
        if any(
            item.agent_id == definition["public_id"]
            and item.manifest["model"] == "gpt-5.4"
            for item in kwargs["bundles"]
        ):
            raise ValueError("bounded reconciliation failure")
        return original_reconcile(**kwargs)

    monkeypatch.setattr(
        world["definitions"],
        "reconcile_repository_agents",
        fail_new_binding,
    )
    client.cookies.clear()
    response = client.patch(
        _definitions_url(world, f"/{definition['public_id']}/runtime-binding"),
        json={
            "expected_manifest_sha256": original_hash,
            "provider": "openai",
            "connection_id": connection.public_id,
            "model": "gpt-5.4",
            "variant_id": "low",
            "harness_id": "direct",
        },
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "pdo_agent_index_conflict"
    assert bundle.manifest_path.read_bytes() == original_bytes
    restored = next(
        item
        for item in discover_agent_bundles(
            world["repository"],
            organization_public_id=world["organization"]["public_id"],
            project_public_id=world["project"]["project_public_id"],
        )
        if item.agent_id == definition["public_id"]
    )
    assert agent_manifest_sha256(restored) == original_hash
    indexed_after = world["definitions"].get_by_public_id(
        organization_id=world["organization"]["id"],
        project_id=world["project"]["id"],
        public_id=definition["public_id"],
    )
    assert indexed_after is not None
    assert indexed_after["manifest_sha256"] == indexed_before["manifest_sha256"]
    assert indexed_after["model"] == indexed_before["model"]


def test_same_organization_wrong_project_cannot_resolve_definition(world):
    client = world["client"]
    owner = world["owner"]
    organization = world["organization"]
    sibling = world["identity"].create_project(
        organization_id=organization["id"],
        created_by_user_id=owner["user"]["id"],
        name="Sibling Project",
    )
    sibling_url = (
        f"/api/o/{organization['public_id']}/projects/{sibling['project_public_id']}"
        "/agent-definitions"
    )

    client.cookies.clear()
    listed = client.get(
        sibling_url,
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"] == []


def test_create_request_agent_key_matches_repository_contract():
    from pydantic import ValidationError

    from app.routes.agent_definitions import AgentDefinitionCreateRequest

    base = {
        "provider": "openai",
        "connection_id": "openai-subscription",
        "model": "native-default",
        "harness_id": "codex-native",
    }
    assert AgentDefinitionCreateRequest.model_validate({**base, "name": "a" * 63}).name == "a" * 63
    for invalid_name in ("1agent", "Agent", "a" * 64, "研究員"):
        with pytest.raises(ValidationError):
            AgentDefinitionCreateRequest.model_validate({**base, "name": invalid_name})


def test_provider_chat_create_resolves_exact_target_and_persists_safe_reference(world):
    _, connection, _ = _verified_provider_target(world, "gpt-5")

    owner = world["owner"]
    response = world["client"].post(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
        json={
            "name": "provider-agent",
            "provider": "openai",
            "connection_id": connection.public_id,
            "model": "gpt-5",
            "variant_id": "low",
            "harness_id": "provider-chat",
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["connection_id"] == connection.public_id
    assert body["variant_id"] == "low"
    manifest = json.loads(
        (world["repository"] / ".pdo" / "agents" / body["public_id"] / "agent.json").read_text(
            encoding="utf-8"
        )
    )
    assert body["harness_id"] == manifest["harness_id"] == "direct"
    assert manifest["harness"] == {
        "cli_base": "provider-runtime",
        "launch_profile_id": "agent.provider-runtime",
        "transport": "console",
    }
    serialized = json.dumps(manifest)
    assert "credential" not in serialized
    assert "target_fingerprint" not in serialized


def test_member_creation_persists_each_agent_under_attached_repository(world, monkeypatch):
    executable = world["repository"].parent / "test-codex"
    executable.touch()
    monkeypatch.setattr(
        "app.agent_execution_options.shutil.which",
        lambda name: str(executable) if name == "codex" else None,
    )
    client = world["client"]
    owner = world["owner"]
    client.cookies.clear()

    first = client.post(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
        json={
            "name": "ada",
            "label": "Ada",
            "role": "principal",
            "provider": "openai",
            "connection_id": "openai-subscription",
            "model": "native-default",
            "harness_id": "codex-native",
            "instruction": "Work only in this project.",
        },
    )
    second = client.post(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
        json={
            "name": "grace",
            "label": "Grace",
            "role": "manager",
            "provider": "openai",
            "connection_id": "openai-subscription",
            "model": "native-default",
            "harness_id": "codex-native",
        },
    )

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    first_id = first.json()["public_id"]
    second_id = second.json()["public_id"]
    assert first_id != second_id
    assert first.json()["role"] == "principal"
    assert first.json()["connection_id"] == "openai-subscription"
    assert first.json()["connection_kind"] == "subscription"
    assert first.json()["harness_id"] == "codex-native"
    assert second.json()["role"] == "manager"
    assert second.json()["model"] == "native-default"
    assert second.json()["connection_id"] == "openai-subscription"
    assert second.json()["connection_kind"] == "subscription"
    assert second.json()["harness_id"] == "codex-native"
    for payload in (first.json(), second.json()):
        assert "cli_base" not in payload
        assert "launch_profile_id" not in payload
        assert "transport" not in payload
    for public_id in (first_id, second_id):
        agent_root = world["repository"] / ".pdo" / "agents" / public_id
        assert (agent_root / "agent.json").is_file()
        assert (agent_root / "instructions.md").is_file()
        assert (agent_root / "memory.db").is_file()
    first_manifest = json.loads(
        (world["repository"] / ".pdo" / "agents" / first_id / "agent.json").read_text(
            encoding="utf-8"
        )
    )
    second_manifest = json.loads(
        (world["repository"] / ".pdo" / "agents" / second_id / "agent.json").read_text(
            encoding="utf-8"
        )
    )
    assert first_manifest["provider"] == "openai"
    assert first_manifest["connection_id"] == "openai-subscription"
    assert first_manifest["connection_kind"] == "subscription"
    assert first_manifest["model"] == "native-default"
    assert first_manifest["harness_id"] == "codex-native"
    assert first_manifest["harness"] == {
        "cli_base": "codex",
        "launch_profile_id": "agent.codex",
        "transport": "console",
    }
    assert second_manifest["provider"] == "openai"
    assert second_manifest["connection_id"] == "openai-subscription"
    assert second_manifest["connection_kind"] == "subscription"
    assert second_manifest["harness_id"] == "codex-native"
    assert second_manifest["harness"] == {
        "cli_base": "codex",
        "launch_profile_id": "agent.codex",
        "transport": "console",
    }
    assert "api" not in first_manifest["harness"]
    assert "credentials" not in json.dumps(first_manifest).casefold()
    assert (world["repository"] / ".pdo" / "agents" / second_id / "instructions.md").read_text(
        encoding="utf-8"
    ) == ""

    listed = client.get(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
    )
    assert listed.status_code == 200, listed.text
    by_public_id = {item["public_id"]: item for item in listed.json()["items"]}
    assert by_public_id[first_id]["connection_id"] == "openai-subscription"
    assert by_public_id[first_id]["harness_id"] == "codex-native"
    assert by_public_id[second_id]["connection_id"] == "openai-subscription"
    assert by_public_id[second_id]["harness_id"] == "codex-native"


def test_creation_rejects_client_owned_runtime_fields(world):
    client = world["client"]
    owner = world["owner"]
    before = sorted((world["repository"] / ".pdo" / "agents").iterdir())
    client.cookies.clear()

    response = client.post(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
        json={
            "name": "runtime-smuggle",
            "label": "Runtime Smuggle",
            "provider": "openai",
            "connection_id": "openai-subscription",
            "model": "native-default",
            "harness_id": "codex-native",
            "cli_base": "arbitrary-command",
        },
    )

    assert response.status_code == 422, response.text
    assert sorted((world["repository"] / ".pdo" / "agents").iterdir()) == before


def test_creation_rejects_incompatible_catalog_selection(world):
    client = world["client"]
    owner = world["owner"]
    before = sorted((world["repository"] / ".pdo" / "agents").iterdir())
    client.cookies.clear()

    response = client.post(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
        json={
            "name": "bad-combination",
            "label": "Bad Combination",
            "provider": "openai",
            "connection_id": "anthropic-api",
            "model": "native-default",
            "harness_id": "codex-native",
        },
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "execution_options.native_binding_invalid"
    assert sorted((world["repository"] / ".pdo" / "agents").iterdir()) == before


def test_creation_without_attached_repository_fails_closed(world):
    client = world["client"]
    owner = world["owner"]
    world["repositories"].paths.clear()
    before = sorted((world["repository"] / ".pdo" / "agents").iterdir())
    client.cookies.clear()

    response = client.post(
        _definitions_url(world),
        cookies=_cookies(owner),
        headers=_csrf(owner),
        json={
            "name": "unbound",
            "provider": "openai",
            "connection_id": "openai-subscription",
            "model": "native-default",
            "harness_id": "codex-native",
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "pdo_repository_not_attached"
    assert sorted((world["repository"] / ".pdo" / "agents").iterdir()) == before
