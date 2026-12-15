from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import sqlite3

import pytest

from app.pdo_repository import (
    PdoRepositoryError,
    ensure_pdo_repository,
    provision_agent_bundle,
)


def _build_project(tmp_path: Path):
    from app.pdo_customizations import read_project_customization_sections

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
        provider="openai",
        model="gpt-test",
        cli_base="codex",
        launch_profile_id="agent.codex",
        transport="console",
        lifecycle_state="published",
        instruction_text="instruction body one",
        role="principal",
        agent_type="general",
        tools=["search", "shared-tool"],
        skills=["architecture-review", "shared-skill"],
    )
    second = provision_agent_bundle(
        repository,
        organization_public_id="org-one",
        project_public_id="project-one",
        agent_id="agent-two",
        name="two",
        label="Agent Two",
        description="Second agent",
        provider="anthropic",
        model="claude-test",
        cli_base="claude",
        launch_profile_id="agent.anthropic",
        transport="console",
        lifecycle_state="published",
        instruction_text="instruction body two",
        role="worker",
        agent_type="general",
        tools=["shared-tool"],
        skills=["shared-skill"],
    )

    skill_root = repository / ".pdo" / "skills" / "architecture-review"
    skill_root.mkdir(parents=True)
    (skill_root / "SKILL.md").write_text("project skill secret body", encoding="utf-8")
    hooks_root = repository / ".pdo" / "hooks"
    hooks_root.mkdir()
    (hooks_root / "pre-commit.json").write_text(
        '{"private": "hook secret body"}',
        encoding="utf-8",
    )
    with sqlite3.connect(first.memory_db_path) as connection:
        connection.execute("CREATE TABLE customization_probe (value TEXT NOT NULL)")
        connection.execute(
            "INSERT INTO customization_probe(value) VALUES (?)",
            ("private memory marker",),
        )
        connection.commit()

    return repository, first, second, read_project_customization_sections


def test_project_customization_sections_are_truthful_metadata_only(tmp_path: Path):
    repository, first, second, read_sections = _build_project(tmp_path)

    ordered = read_sections(repository)
    assert [section.id for section in ordered] == [
        "overview",
        "agents",
        "skills",
        "instructions",
        "memory",
        "hooks",
        "mcp",
        "plugins",
        "tools",
        "harness",
    ]
    sections = {section.id: section for section in ordered}
    assert sections["agents"].count == 2
    assert sections["skills"].supported is True
    assert sections["instructions"].count == 2
    assert sections["memory"].count == 2
    assert sections["hooks"].count == 1
    assert sections["mcp"].supported is False
    assert sections["plugins"].supported is False
    assert sections["harness"].count == 2
    assert sections["harness"].items[0].description == "codex · agent.codex · console"
    assert sections["harness"].items[1].description == "claude · agent.anthropic · console"

    shared_skill = next(
        item
        for item in sections["skills"].items
        if item.origin == "agent-declaration" and item.name == "shared-skill"
    )
    assert shared_skill.agent_public_ids == (first.agent_id, second.agent_id)
    shared_tool = next(item for item in sections["tools"].items if item.name == "shared-tool")
    assert shared_tool.agent_public_ids == (first.agent_id, second.agent_id)
    assert any(item.origin == "pdo-project" for item in sections["skills"].items)

    for section in ordered:
        for item in section.items:
            if item.relative_path is None:
                continue
            assert not Path(item.relative_path).is_absolute()
            assert ".." not in Path(item.relative_path).parts

    serialized = json.dumps([asdict(section) for section in ordered])
    for forbidden in (
        "instruction body one",
        "instruction body two",
        "private memory marker",
        "project skill secret body",
        "hook secret body",
        str(repository),
    ):
        assert forbidden not in serialized


def test_project_customization_discovery_is_deterministic_and_read_only(tmp_path: Path):
    repository, _first, _second, read_sections = _build_project(tmp_path)
    pdo_root = repository / ".pdo"
    before = {
        path.relative_to(pdo_root).as_posix(): path.read_bytes()
        for path in pdo_root.rglob("*")
        if path.is_file()
    }

    first_read = read_sections(repository)
    second_read = read_sections(repository)

    assert first_read == second_read
    after = {
        path.relative_to(pdo_root).as_posix(): path.read_bytes()
        for path in pdo_root.rglob("*")
        if path.is_file()
    }
    assert after == before


def test_customization_reader_rejects_uninitialized_repository(tmp_path: Path):
    from app.pdo_customizations import read_project_customization_sections

    repository = tmp_path / "project"
    repository.mkdir()
    with pytest.raises(PdoRepositoryError) as raised:
        read_project_customization_sections(repository)
    assert raised.value.code == "pdo_manifest_missing"


def test_customization_reader_rejects_symlink_escape(tmp_path: Path):
    repository, _first, _second, read_sections = _build_project(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text('{"outside": true}', encoding="utf-8")
    link = repository / ".pdo" / "hooks" / "escape.json"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation is unavailable on this Windows host")

    with pytest.raises(PdoRepositoryError) as raised:
        read_sections(repository)
    assert raised.value.code == "pdo_customization_path_unsafe"


def test_customization_reader_enforces_item_limit(tmp_path: Path, monkeypatch):
    import app.pdo_customizations as customizations

    repository, _first, _second, _read_sections = _build_project(tmp_path)
    hooks_root = repository / ".pdo" / "hooks"
    (hooks_root / "second.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(customizations, "_MAX_CUSTOMIZATION_ITEMS", 1)

    with pytest.raises(PdoRepositoryError) as raised:
        customizations.read_project_customization_section(repository, "hooks")
    assert raised.value.code == "pdo_customization_limit_exceeded"


def test_customization_reader_bounds_empty_directory_scans(tmp_path: Path, monkeypatch):
    import app.pdo_customizations as customizations

    repository, _first, _second, _read_sections = _build_project(tmp_path)
    (repository / ".pdo" / "hooks" / "empty").mkdir()
    monkeypatch.setattr(customizations, "_MAX_CUSTOMIZATION_SCAN_NODES", 1)

    with pytest.raises(PdoRepositoryError) as raised:
        customizations.read_project_customization_section(repository, "hooks")
    assert raised.value.code == "pdo_customization_limit_exceeded"
