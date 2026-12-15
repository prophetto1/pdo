from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from app.local_directory_identity import directory_object_identity
from app.pdo_repository import (
    PDO_PROJECT_DIRECTORIES,
    PdoRepositoryError,
    agent_manifest_sha256,
    discover_agent_bundles,
    ensure_pdo_repository,
    inspect_pdo_repository,
    load_pdo_repository_state,
    provision_agent_bundle,
    read_pdo_repository_identity,
    retarget_pdo_repository_identity,
    restore_agent_bundle_manifest,
    update_agent_bundle_lifecycle,
    update_agent_bundle_runtime_binding,
)

SCHEMA_ROOT = Path(__file__).resolve().parents[1] / "schemas"


def _read_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _provision_test_agent(repository: Path, *, agent_id: str = "repair-agent"):
    return provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id=agent_id,
        name=agent_id,
        label="Repair Agent",
        description="Agent used to prove PDO repair boundaries.",
        role="worker",
        agent_type="general",
        provider="openai",
        model="gpt-test",
        cli_base="api",
        launch_profile_id="agent.api",
        transport="console",
        lifecycle_state="published",
        instruction_text="Preserve this agent exactly.",
    )


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("pdo-repository-manifest-v1.schema.json", "pdo.repository"),
        ("pdo-agent-manifest-v1.schema.json", "pdo.agent"),
        ("pdo-fleet-manifest-v1.schema.json", "pdo.fleet"),
    ],
)
def test_versioned_json_schema_documents_are_parseable_and_closed(name: str, kind: str):
    schema = json.loads((SCHEMA_ROOT / name).read_text(encoding="utf-8"))

    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["additionalProperties"] is False
    assert schema["properties"]["kind"]["const"] == kind
    assert "schema_version" in schema["required"]


def test_first_attachment_initializes_repository_without_overwriting_on_reattach(
    tmp_path: Path,
):
    repository = tmp_path / "project"
    repository.mkdir()

    initialized = ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )

    assert initialized.created is True
    assert initialized.agents == ()
    assert initialized.manifest["repository_id"].startswith("repo_")
    assert (repository / ".pdo/manifest.json").is_file()
    assert (repository / ".pdo/fleet.json").is_file()
    assert not (repository / ".pdo/Invoke-PdoAgent.ps1").exists()
    assert {item.name for item in (repository / ".pdo").iterdir()} == {
        ".gitignore",
        "agents",
        "customizations",
        "fleet.json",
        "manifest.json",
        "sessions",
    }
    for relative in PDO_PROJECT_DIRECTORIES:
        assert (repository / ".pdo" / relative).is_dir()

    before = _read_bytes(repository / ".pdo")
    reopened = ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    after = _read_bytes(repository / ".pdo")

    assert reopened.created is False
    assert reopened.manifest["repository_id"] == initialized.manifest["repository_id"]
    assert reopened.agents == ()
    assert after == before


def test_empty_existing_pdo_directory_can_be_initialized(tmp_path: Path):
    repository = tmp_path / "project"
    (repository / ".pdo").mkdir(parents=True)

    initialized = ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )

    assert initialized.created is True


def test_repository_identity_is_absent_for_preexisting_empty_pdo_directory(tmp_path: Path):
    repository = tmp_path / "project"
    control_root = repository / ".pdo"
    control_root.mkdir(parents=True)

    assert read_pdo_repository_identity(repository) is None
    assert control_root.is_dir()
    assert list(control_root.iterdir()) == []


def test_repository_identity_reads_validated_manifest_scope(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )

    assert read_pdo_repository_identity(repository) == ("org-one", "project-one")


def test_repository_inspection_distinguishes_uninitialized_ready_and_invalid(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    assert inspect_pdo_repository(repository).status == "uninitialized"

    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    ready = inspect_pdo_repository(repository)
    assert ready.status == "ready"
    assert ready.agent_count == 0
    assert ready.error_code is None

    (repository / ".pdo/fleet.json").write_text("{}\n", encoding="utf-8")
    invalid = inspect_pdo_repository(repository)
    assert invalid.status == "invalid"
    assert invalid.error_code == "pdo_manifest_invalid"


def test_zero_agent_repository_without_agents_scaffold_remains_ready_and_read_only(
    tmp_path: Path,
):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    agents_root = repository / ".pdo" / "agents"
    agents_root.rmdir()
    before = _read_bytes(repository / ".pdo")

    state = load_pdo_repository_state(repository)
    inspection = inspect_pdo_repository(repository)

    assert state.agents == ()
    assert inspection.status == "ready"
    assert inspection.agent_count == 0
    assert inspection.error_code is None
    assert not agents_root.exists()
    assert _read_bytes(repository / ".pdo") == before


def test_repository_with_declared_agent_and_missing_agents_scaffold_is_invalid(
    tmp_path: Path,
):
    repository = tmp_path / "project"
    repository.mkdir()
    _provision_test_agent(repository)
    shutil.rmtree(repository / ".pdo" / "agents")

    with pytest.raises(PdoRepositoryError) as raised:
        load_pdo_repository_state(repository)

    assert raised.value.code == "pdo_manifest_invalid"
    assert raised.value.detail == "The PDO agents directory is missing."
    inspection = inspect_pdo_repository(repository)
    assert inspection.status == "invalid"
    assert inspection.error_code == "pdo_manifest_invalid"


def test_explicit_repair_rebuilds_a_stale_derived_fleet_without_touching_agents(
    tmp_path: Path,
):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = _provision_test_agent(repository)
    agent_before = _read_bytes(bundle.manifest_path.parent)
    fleet_path = repository / ".pdo/fleet.json"
    fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
    fleet["agents"] = []
    fleet_path.write_text(json.dumps(fleet, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    invalid = inspect_pdo_repository(repository)
    assert invalid.status == "invalid"
    assert invalid.error_code == "pdo_fleet_out_of_sync"

    repaired = ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        repair_derived_state=True,
    )

    assert [agent.agent_id for agent in repaired.agents] == [bundle.agent_id]
    assert inspect_pdo_repository(repository).status == "ready"
    repaired_fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
    assert [entry["agent_id"] for entry in repaired_fleet["agents"]] == [bundle.agent_id]
    assert _read_bytes(bundle.manifest_path.parent) == agent_before

    before_repeat = _read_bytes(repository / ".pdo")
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        repair_derived_state=True,
    )
    assert _read_bytes(repository / ".pdo") == before_repeat


def test_explicit_repair_reconstructs_a_missing_derived_fleet_from_valid_agents(
    tmp_path: Path,
):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = _provision_test_agent(repository)
    fleet_path = repository / ".pdo/fleet.json"
    fleet_path.unlink()

    with pytest.raises(PdoRepositoryError) as ordinary_ensure:
        ensure_pdo_repository(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
        )
    assert ordinary_ensure.value.code == "pdo_manifest_missing"

    repaired = ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        repair_derived_state=True,
    )

    assert [agent.agent_id for agent in repaired.agents] == [bundle.agent_id]
    assert inspect_pdo_repository(repository).status == "ready"
    repaired_fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
    assert [entry["agent_id"] for entry in repaired_fleet["agents"]] == [bundle.agent_id]


def test_generic_index_repair_does_not_reconstruct_a_missing_fleet(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    _provision_test_agent(repository)
    fleet_path = repository / ".pdo/fleet.json"
    fleet_path.unlink()

    with pytest.raises(PdoRepositoryError) as raised:
        discover_agent_bundles(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
            repair_index=True,
        )

    assert raised.value.code == "pdo_manifest_missing"
    assert not fleet_path.exists()


def test_explicit_repair_fails_closed_on_a_malformed_fleet(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    fleet_path = repository / ".pdo/fleet.json"
    malformed = b"{}\n"
    fleet_path.write_bytes(malformed)

    with pytest.raises(PdoRepositoryError) as raised:
        ensure_pdo_repository(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
            repair_derived_state=True,
        )

    assert raised.value.code == "pdo_manifest_invalid"
    assert fleet_path.read_bytes() == malformed


def test_explicit_repair_does_not_reindex_an_invalid_agent_bundle(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = _provision_test_agent(repository)
    fleet_path = repository / ".pdo/fleet.json"
    fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
    fleet["agents"] = []
    fleet_path.write_text(json.dumps(fleet, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    stale_fleet = fleet_path.read_bytes()
    bundle.manifest_path.write_text("{}\n", encoding="utf-8")

    with pytest.raises(PdoRepositoryError) as raised:
        ensure_pdo_repository(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
            repair_derived_state=True,
        )

    assert raised.value.code == "pdo_agent_manifest_invalid"
    assert fleet_path.read_bytes() == stale_fleet


@pytest.mark.parametrize(
    "relative_path",
    [
        "sessions/legacy-session/session.json",
        "customizations/legacy-customization.json",
        "unknown-state.json",
    ],
)
def test_retarget_rejects_orphan_identity_with_durable_or_unknown_state(
    tmp_path: Path,
    relative_path: str,
):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    sentinel = repository / ".pdo" / relative_path
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("preserve me\n", encoding="utf-8")
    before = _read_bytes(repository / ".pdo")

    with pytest.raises(PdoRepositoryError) as raised:
        retarget_pdo_repository_identity(
            repository,
            organization_public_id="org-one",
            project_public_id="project-two",
        )

    assert raised.value.code == "pdo_retarget_requires_migration"
    assert read_pdo_repository_identity(repository) == ("org-one", "project-one")
    assert _read_bytes(repository / ".pdo") == before


def test_retarget_rejects_orphan_identity_with_an_existing_agent(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    _provision_test_agent(repository)
    before = _read_bytes(repository / ".pdo")

    with pytest.raises(PdoRepositoryError) as raised:
        retarget_pdo_repository_identity(
            repository,
            organization_public_id="org-one",
            project_public_id="project-two",
        )

    assert raised.value.code == "pdo_retarget_requires_migration"
    assert read_pdo_repository_identity(repository) == ("org-one", "project-one")
    assert _read_bytes(repository / ".pdo") == before


def test_retarget_repairs_an_empty_orphans_missing_derived_scaffold(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    pdo_root = repository / ".pdo"
    (pdo_root / "fleet.json").unlink()
    (pdo_root / ".gitignore").unlink()
    for relative in PDO_PROJECT_DIRECTORIES:
        (pdo_root / relative).rmdir()

    retargeted = retarget_pdo_repository_identity(
        repository,
        organization_public_id="org-one",
        project_public_id="project-two",
    )

    assert retargeted == ("org-one", "project-two")
    assert read_pdo_repository_identity(repository) == ("org-one", "project-two")
    assert inspect_pdo_repository(repository).status == "ready"
    assert (pdo_root / "fleet.json").is_file()
    assert (pdo_root / ".gitignore").is_file()
    assert all((pdo_root / relative).is_dir() for relative in PDO_PROJECT_DIRECTORIES)


def test_retarget_verifies_reviewed_folder_and_source_identity(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    reviewed_root = directory_object_identity(repository)

    with pytest.raises(PdoRepositoryError) as stale_source:
        retarget_pdo_repository_identity(
            repository,
            organization_public_id="org-one",
            project_public_id="project-two",
            expected_current_identity=("org-one", "another-project"),
            expected_root_object_identity=reviewed_root,
        )
    assert stale_source.value.code == "pdo_retarget_identity_changed"
    assert read_pdo_repository_identity(repository) == ("org-one", "project-one")

    with pytest.raises(PdoRepositoryError) as stale_folder:
        retarget_pdo_repository_identity(
            repository,
            organization_public_id="org-one",
            project_public_id="project-two",
            expected_current_identity=("org-one", "project-one"),
            expected_root_object_identity="reviewed-folder-was-replaced",
        )
    assert stale_folder.value.code == "pdo_retarget_identity_changed"
    assert read_pdo_repository_identity(repository) == ("org-one", "project-one")

    retargeted = retarget_pdo_repository_identity(
        repository,
        organization_public_id="org-one",
        project_public_id="project-two",
        expected_current_identity=("org-one", "project-one"),
        expected_root_object_identity=reviewed_root,
    )
    assert retargeted == ("org-one", "project-two")
    assert read_pdo_repository_identity(repository) == ("org-one", "project-two")


def test_retarget_repairs_an_empty_orphans_stale_derived_fleet(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    fleet_path = repository / ".pdo/fleet.json"
    fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
    fleet["agents"] = [
        {
            "agent_id": "missing-agent",
            "manifest": "agents/missing-agent/agent.json",
            "memory": "agents/missing-agent/memory.db",
            "instructions": "agents/missing-agent/instructions.md",
        }
    ]
    fleet_path.write_text(json.dumps(fleet, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    retarget_pdo_repository_identity(
        repository,
        organization_public_id="org-one",
        project_public_id="project-two",
    )

    repaired_fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
    assert repaired_fleet["agents"] == []
    assert inspect_pdo_repository(repository).status == "ready"


def test_retarget_does_not_repair_a_malformed_fleet(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    fleet_path = repository / ".pdo/fleet.json"
    malformed = b"{}\n"
    fleet_path.write_bytes(malformed)

    with pytest.raises(PdoRepositoryError) as raised:
        retarget_pdo_repository_identity(
            repository,
            organization_public_id="org-one",
            project_public_id="project-two",
        )

    assert raised.value.code == "pdo_manifest_invalid"
    assert read_pdo_repository_identity(repository) == ("org-one", "project-one")
    assert fleet_path.read_bytes() == malformed


def test_nonempty_unrecognized_pdo_directory_fails_closed_without_data_loss(
    tmp_path: Path,
):
    repository = tmp_path / "project"
    control_root = repository / ".pdo"
    control_root.mkdir(parents=True)
    sentinel = control_root / "keep-me.txt"
    sentinel.write_text("do not replace\n", encoding="utf-8")

    with pytest.raises(PdoRepositoryError) as identity_error:
        read_pdo_repository_identity(repository)
    assert identity_error.value.code == "pdo_manifest_missing"

    with pytest.raises(PdoRepositoryError) as raised:
        ensure_pdo_repository(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
        )

    assert raised.value.code == "pdo_manifest_missing"
    assert sentinel.read_text(encoding="utf-8") == "do not replace\n"
    assert not (control_root / "manifest.json").exists()


def test_attachment_rejects_symlinked_control_manifest_without_reading_outside_project(
    tmp_path: Path,
):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    fleet_path = repository / ".pdo/fleet.json"
    external_fleet = tmp_path / "external-fleet.json"
    external_body = fleet_path.read_bytes()
    external_fleet.write_bytes(external_body)
    fleet_path.unlink()
    try:
        fleet_path.symlink_to(external_fleet)
    except OSError as exc:
        pytest.skip(f"file symlinks are unavailable: {exc}")

    with pytest.raises(PdoRepositoryError) as raised:
        ensure_pdo_repository(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
        )

    assert raised.value.code == "pdo_path_unsafe"
    assert external_fleet.read_bytes() == external_body
    inspection = inspect_pdo_repository(repository)
    assert inspection.status == "invalid"
    assert inspection.error_code == "pdo_path_unsafe"


def test_project_binding_is_idempotent_and_rejects_a_different_project(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    first = ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    manifest_before = (repository / ".pdo/manifest.json").read_bytes()
    repeated = ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )

    assert first.manifest["organization_public_id"] == "org-one"
    assert first.manifest["project_public_id"] == "project-one"
    assert repeated.manifest == first.manifest
    assert (repository / ".pdo/manifest.json").read_bytes() == manifest_before

    with pytest.raises(PdoRepositoryError) as raised:
        ensure_pdo_repository(
            repository,
            organization_public_id="org-one",
            project_public_id="project-two",
        )
    assert raised.value.code == "pdo_project_binding_mismatch"


def test_two_agents_have_isolated_manifests_memory_and_instructions(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )

    first = provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-one",
        name="one",
        label="Agent One",
        description="First agent",
        role="principal",
        agent_type="general",
        provider="openai",
        model="gpt-test",
        cli_base="api",
        launch_profile_id="agent.api",
        transport="console",
        lifecycle_state="published",
        instruction_text="You are Agent One.",
        permissions=["read"],
        capabilities=["planning"],
        tools=["search"],
        skills=["architecture-review"],
        restrictions=["no-network"],
    )
    second = provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-two",
        name="two",
        label="Agent Two",
        description="Second agent",
        role="worker",
        agent_type="general",
        provider="openai",
        model="gpt-test",
        cli_base="api",
        launch_profile_id="agent.api",
        transport="console",
        lifecycle_state="published",
        instruction_text="You are Agent Two.",
        permissions=[],
        capabilities=[],
        tools=[],
        skills=["test-writing"],
        restrictions=["read-only"],
    )

    assert first.manifest_path.parent != second.manifest_path.parent
    assert first.memory_db_path != second.memory_db_path
    assert first.memory_db_path.is_file()
    assert second.memory_db_path.is_file()
    assert first.instructions_path.read_text(encoding="utf-8") == "You are Agent One.\n"
    assert second.instructions_path.read_text(encoding="utf-8") == "You are Agent Two.\n"
    assert first.manifest["role"] == "principal"
    assert first.manifest["skills"] == ["architecture-review"]
    assert first.manifest["restrictions"] == ["no-network"]
    assert second.manifest["role"] == "worker"
    assert second.manifest["skills"] == ["test-writing"]
    assert second.manifest["restrictions"] == ["read-only"]

    discovered = discover_agent_bundles(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        repair_index=True,
    )
    assert [agent.agent_id for agent in discovered] == ["agent-one", "agent-two"]
    fleet = json.loads((repository / ".pdo/fleet.json").read_text(encoding="utf-8"))
    assert [entry["agent_id"] for entry in fleet["agents"]] == ["agent-one", "agent-two"]


def test_legacy_agent_manifest_defaults_new_configuration_without_rewrite(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="legacy-agent",
        name="legacy",
        label="Legacy Agent",
        description="Existing schema-version-1 agent",
        provider="openai",
        model="gpt-test",
        cli_base="api",
        launch_profile_id="agent.api",
        transport="console",
        lifecycle_state="published",
        instruction_text="Preserve this agent.",
    )
    legacy_manifest = dict(bundle.manifest)
    for additive_field in (
        "connection_id",
        "connection_kind",
        "harness_id",
        "skills",
        "restrictions",
    ):
        legacy_manifest.pop(additive_field)
    bundle.manifest_path.write_text(
        json.dumps(legacy_manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    before = bundle.manifest_path.read_bytes()

    discovered = discover_agent_bundles(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )

    assert discovered[0].manifest["skills"] == []
    assert discovered[0].manifest["restrictions"] == []
    assert discovered[0].manifest["connection_id"] == "legacy"
    assert discovered[0].manifest["connection_kind"] == "legacy"
    assert discovered[0].manifest["harness_id"] == "legacy"
    assert bundle.manifest_path.read_bytes() == before


def test_historical_openai_agent_manifest_remains_readable_without_rewrite(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="historical-openai-agent",
        name="historical-openai",
        label="Historical OpenAI Agent",
        description="Created by the pre-capability-catalog OpenAI form",
        provider="openai",
        model="gpt-4o",
        cli_base="api",
        launch_profile_id="agent.api",
        transport="console",
        lifecycle_state="published",
        instruction_text="Preserve this agent.",
    )
    historical_manifest = dict(bundle.manifest)
    historical_manifest["harness"] = {
        "cli_base": "api",
        "launch_profile_id": "agent.openai",
        "transport": "console",
    }
    for additive_field in (
        "connection_id",
        "connection_kind",
        "harness_id",
        "skills",
        "restrictions",
    ):
        historical_manifest.pop(additive_field)
    bundle.manifest_path.write_text(
        json.dumps(historical_manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    before = bundle.manifest_path.read_bytes()

    discovered = discover_agent_bundles(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )

    assert discovered[0].manifest["connection_id"] == "legacy"
    assert discovered[0].manifest["connection_kind"] == "legacy"
    assert discovered[0].manifest["harness_id"] == "legacy"
    assert discovered[0].manifest["harness"]["launch_profile_id"] == "agent.openai"
    assert bundle.manifest_path.read_bytes() == before


def test_nonlegacy_agent_manifest_rejects_tampered_runtime_mapping(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="mapped-agent",
        name="mapped",
        label="Mapped Agent",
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
    tampered = dict(bundle.manifest)
    tampered["harness"] = {
        "cli_base": "grok",
        "launch_profile_id": "agent.grok",
        "transport": "console",
    }
    bundle.manifest_path.write_text(
        json.dumps(tampered, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(PdoRepositoryError) as raised:
        discover_agent_bundles(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
        )

    assert raised.value.code == "pdo_agent_runtime_mapping_invalid"


def test_legacy_marker_cannot_bypass_runtime_mapping_validation(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="mapped-agent",
        name="mapped",
        label="Mapped Agent",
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
    tampered = dict(bundle.manifest)
    tampered["connection_id"] = "legacy.forged"
    tampered["connection_kind"] = "api"
    tampered["harness_id"] = "legacy.forged"
    tampered["harness"] = {
        "cli_base": "arbitrary-command",
        "launch_profile_id": "agent.forged",
        "transport": "console",
    }
    bundle.manifest_path.write_text(
        json.dumps(tampered, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(PdoRepositoryError) as raised:
        discover_agent_bundles(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
        )

    assert raised.value.code == "pdo_agent_runtime_mapping_invalid"


def test_invalid_runtime_profile_is_rejected_before_repository_write(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()

    with pytest.raises(PdoRepositoryError) as raised:
        provision_agent_bundle(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
            agent_id="forged-agent",
            name="forged",
            label="Forged Agent",
            description="",
            provider="openai",
            connection_id="openai-subscription",
            connection_kind="subscription",
            model="native-default",
            harness_id="codex-native",
            cli_base="arbitrary-command",
            launch_profile_id="agent.forged",
            transport="console",
            lifecycle_state="published",
            instruction_text="",
        )

    assert raised.value.code == "pdo_agent_runtime_mapping_invalid"
    assert not (repository / ".pdo").exists()


def test_known_persisted_runtime_remains_readable_when_create_option_is_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from app import agent_capabilities

    repository = tmp_path / "project"
    repository.mkdir()
    provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="offline-agent",
        name="offline-agent",
        label="Offline Agent",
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
    codex_harness = next(
        item for item in agent_capabilities._HARNESSES if item["id"] == "codex-native"
    )
    monkeypatch.setitem(codex_harness, "available", False)
    monkeypatch.setitem(
        codex_harness,
        "unavailable_reason",
        "Temporarily unavailable for new agents.",
    )

    with pytest.raises(ValueError, match="Temporarily unavailable"):
        agent_capabilities.resolve_agent_runtime(
            provider_id="openai",
            connection_id="openai-subscription",
            model_id="native-default",
            harness_id="codex-native",
        )
    discovered = discover_agent_bundles(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )

    assert [bundle.agent_id for bundle in discovered] == ["offline-agent"]


def test_agent_manifest_cannot_escape_its_bundle(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    agent_root = repository / ".pdo/agents/escape-agent"
    agent_root.mkdir()
    (agent_root / "instructions.md").write_text("instructions\n", encoding="utf-8")
    (agent_root / "memory.db").write_bytes(b"")
    (agent_root / "hooks").mkdir()
    (agent_root / "agent.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "pdo.agent",
                "agent_id": "escape-agent",
                "name": "escape",
                "label": "Escape",
                "description": "",
                "role": "worker",
                "agent_type": "general",
                "provider": "openai",
                "model": "gpt-test",
                "organization_public_id": "org-one",
                "project_public_id": "project-one",
                "harness": {
                    "cli_base": "api",
                    "launch_profile_id": "agent.api",
                    "transport": "console",
                },
                "lifecycle_state": "published",
                "permissions": [],
                "capabilities": [],
                "tools": [],
                "paths": {
                    "instructions": "../../outside.md",
                    "memory": "memory.db",
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(PdoRepositoryError) as raised:
        discover_agent_bundles(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
        )
    assert raised.value.code == "pdo_agent_manifest_invalid"


def test_agent_retry_reuses_identical_state_and_rejects_conflicting_state(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    arguments = {
        "organization_public_id": "org-one",
        "project_public_id": "project-one",
        "agent_id": "agent-stable",
        "name": "stable",
        "label": "Stable Agent",
        "description": "Stable contract",
        "role": "manager",
        "agent_type": "general",
        "provider": "openai",
        "model": "gpt-test",
        "cli_base": "codex",
        "launch_profile_id": "agent.codex",
        "transport": "console",
        "lifecycle_state": "draft",
        "instruction_text": "Keep this exact instruction.",
        "permissions": ["read"],
        "capabilities": ["planning"],
        "tools": ["search"],
    }

    first = provision_agent_bundle(repository, **arguments)
    before = _read_bytes(repository / ".pdo")
    repeated = provision_agent_bundle(repository, **arguments)

    assert repeated.manifest == first.manifest
    assert _read_bytes(repository / ".pdo") == before

    with pytest.raises(PdoRepositoryError) as raised:
        provision_agent_bundle(repository, **{**arguments, "model": "different-model"})
    assert raised.value.code == "pdo_agent_conflict"
    assert _read_bytes(repository / ".pdo") == before


def test_publish_updates_only_the_target_agent_manifest(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-draft",
        name="draft",
        label="Draft Agent",
        description="",
        provider="openai",
        model="gpt-test",
        cli_base="api",
        launch_profile_id="agent.api",
        transport="console",
        lifecycle_state="draft",
        instruction_text="Draft instructions.",
    )
    memory_before = bundle.memory_db_path.read_bytes()
    instructions_before = bundle.instructions_path.read_bytes()
    fleet_before = (repository / ".pdo/fleet.json").read_bytes()

    published = update_agent_bundle_lifecycle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-draft",
        lifecycle_state="published",
    )

    assert published.manifest["lifecycle_state"] == "published"
    assert published.memory_db_path.read_bytes() == memory_before
    assert published.instructions_path.read_bytes() == instructions_before
    assert (repository / ".pdo/fleet.json").read_bytes() == fleet_before


def test_runtime_binding_compare_and_replace_is_atomic_and_manifest_only(tmp_path: Path):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-provider",
        name="provider",
        label="Provider Agent",
        description="",
        provider="openai",
        connection_id="pc_0123456789abcdef0123456789abcdef",
        connection_kind="api",
        model="gpt-5.4",
        variant_id="low",
        harness_id="provider-chat",
        cli_base="provider-runtime",
        launch_profile_id="agent.provider-runtime",
        transport="console",
        lifecycle_state="published",
        instruction_text="Persist these instructions.",
    )
    original_hash = agent_manifest_sha256(bundle)
    manifest_before = bundle.manifest_path.read_bytes()
    memory_before = bundle.memory_db_path.read_bytes()
    instructions_before = bundle.instructions_path.read_bytes()
    fleet_before = (repository / ".pdo/fleet.json").read_bytes()

    with pytest.raises(PdoRepositoryError) as stale:
        update_agent_bundle_runtime_binding(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
            agent_id="agent-provider",
            expected_manifest_sha256="0" * 64,
            provider="anthropic",
            connection_id="pc_abcdef0123456789abcdef0123456789",
            connection_kind="subscription_runtime",
            model="claude-sonnet-4-5",
            variant_id=None,
            harness_id="provider-chat",
        )
    assert stale.value.code == "pdo_agent_manifest_stale"
    assert bundle.manifest_path.read_bytes() == manifest_before

    updated = update_agent_bundle_runtime_binding(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-provider",
        expected_manifest_sha256=original_hash,
        provider="anthropic",
        connection_id="pc_abcdef0123456789abcdef0123456789",
        connection_kind="subscription_runtime",
        model="claude-sonnet-4-5",
        variant_id=None,
        harness_id="provider-chat",
    )

    assert updated.manifest["provider"] == "anthropic"
    assert updated.manifest["connection_id"] == "pc_abcdef0123456789abcdef0123456789"
    assert updated.manifest["connection_kind"] == "subscription_runtime"
    assert updated.manifest["model"] == "claude-sonnet-4-5"
    assert updated.manifest["variant_id"] is None
    assert updated.manifest["harness_id"] == "provider-chat"
    assert updated.manifest["harness"] == {
        "cli_base": "provider-runtime",
        "launch_profile_id": "agent.provider-runtime",
        "transport": "console",
    }
    assert agent_manifest_sha256(updated) != original_hash
    assert updated.memory_db_path.read_bytes() == memory_before
    assert updated.instructions_path.read_bytes() == instructions_before
    assert (repository / ".pdo/fleet.json").read_bytes() == fleet_before

    updated_bytes = updated.manifest_path.read_bytes()
    updated_hash = agent_manifest_sha256(updated)
    with pytest.raises(PdoRepositoryError) as replay:
        update_agent_bundle_runtime_binding(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
            agent_id="agent-provider",
            expected_manifest_sha256=original_hash,
            provider="openai",
            connection_id="pc_0123456789abcdef0123456789abcdef",
            connection_kind="api",
            model="gpt-5.4",
            variant_id="low",
            harness_id="provider-chat",
        )
    assert replay.value.code == "pdo_agent_manifest_stale"
    assert updated.manifest_path.read_bytes() == updated_bytes

    restored = restore_agent_bundle_manifest(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-provider",
        expected_current_sha256=updated_hash,
        previous_manifest_bytes=manifest_before,
    )
    assert restored.manifest_path.read_bytes() == manifest_before
    assert agent_manifest_sha256(restored) == original_hash

    with pytest.raises(PdoRepositoryError) as conflicting_restore:
        restore_agent_bundle_manifest(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
            agent_id="agent-provider",
            expected_current_sha256=updated_hash,
            previous_manifest_bytes=updated_bytes,
        )
    assert conflicting_restore.value.code == "pdo_agent_manifest_compensation_conflict"


def test_partial_agent_provisioning_is_typed_and_same_request_resumes(
    tmp_path: Path,
    monkeypatch,
):
    import app.pdo_repository as repository_module

    repository = tmp_path / "project"
    repository.mkdir()
    arguments = {
        "organization_public_id": "org-one",
        "project_public_id": "project-one",
        "agent_id": "agent-resume",
        "name": "resume",
        "label": "Resume Agent",
        "description": "",
        "provider": "openai",
        "model": "gpt-test",
        "cli_base": "api",
        "launch_profile_id": "agent.api",
        "transport": "console",
        "lifecycle_state": "draft",
        "instruction_text": "Resume this exact state.",
    }
    original_ensure_memory = repository_module._ensure_personal_db

    def fail_memory_once(_path: Path) -> None:
        raise OSError("simulated interrupted memory initialization")

    monkeypatch.setattr(repository_module, "_ensure_personal_db", fail_memory_once)
    with pytest.raises(PdoRepositoryError) as interrupted:
        provision_agent_bundle(repository, **arguments)
    assert interrupted.value.code == "pdo_agent_write_failed"
    marker = repository / ".pdo/agents/agent-resume/.provisioning"
    assert marker.is_file()
    assert json.loads((repository / ".pdo/fleet.json").read_text(encoding="utf-8"))["agents"] == []

    with pytest.raises(PdoRepositoryError) as attachment_check:
        ensure_pdo_repository(
            repository,
            organization_public_id="org-one",
            project_public_id="project-one",
        )
    assert attachment_check.value.code == "pdo_agent_provisioning_incomplete"

    monkeypatch.setattr(repository_module, "_ensure_personal_db", original_ensure_memory)
    with pytest.raises(PdoRepositoryError) as conflict:
        provision_agent_bundle(repository, **{**arguments, "model": "different-model"})
    assert conflict.value.code == "pdo_agent_conflict"
    assert marker.is_file()

    resumed = provision_agent_bundle(repository, **arguments)
    assert resumed.agent_id == "agent-resume"
    assert resumed.memory_db_path.is_file()
    assert not marker.exists()
    assert inspect_pdo_repository(repository).status == "ready"


def test_platform_adapter_discovers_only_repository_launchable_agents(tmp_path: Path):
    from app.runtime_invocation import _platform_adapter_path, load_invocation_options

    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        pytest.skip("PowerShell is required for the PDO repository adapter")

    repository = tmp_path / "project"
    repository.mkdir()
    ensure_pdo_repository(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
    )
    adapter = _platform_adapter_path()
    assert not (repository / ".pdo/Invoke-PdoAgent.ps1").exists()

    def inventory() -> dict:
        completed = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(adapter),
                "-RepositoryRoot",
                str(repository),
                "-List",
            ],
            cwd=repository,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        assert completed.returncode == 0, completed.stderr
        return json.loads(completed.stdout)

    assert inventory()["actors"] == []
    assert load_invocation_options(repository) == {
        "continuity_status": "compatible",
        "actors": [],
    }
    provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-api",
        name="api",
        label="API-only Agent",
        description="",
        provider="openai",
        model="gpt-test",
        cli_base="api",
        launch_profile_id="agent.api",
        transport="console",
        lifecycle_state="published",
        instruction_text=None,
    )
    provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-codex",
        name="codex",
        label="Codex Agent",
        description="",
        provider="openai",
        model="gpt-test",
        cli_base="codex",
        launch_profile_id="agent.codex",
        transport="console",
        lifecycle_state="published",
        instruction_text=None,
    )

    loaded = inventory()
    assert loaded["harnessProfiles"] == ["codex"]
    assert [actor["actorId"] for actor in loaded["actors"]] == ["agent-codex"]
    assert loaded["actors"][0]["memoryDb"] == str(repository / ".pdo/agents/agent-codex/memory.db")
    runtime_options = load_invocation_options(repository)
    assert [actor["actor_id"] for actor in runtime_options["actors"]] == ["agent-codex"]
    assert [
        harness["harness_profile_id"] for harness in runtime_options["actors"][0]["harnesses"]
    ] == ["codex"]
