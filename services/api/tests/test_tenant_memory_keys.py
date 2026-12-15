"""Tenant-prefixed agent blob key parts (R2 multi-tenant model A)."""

from __future__ import annotations

from app.agent_identity.tenant_keys import (
    agent_collective_key_parts,
    agent_instruction_key_parts,
    agent_memory_key_parts,
    safe_segment,
)


def test_memory_key_parts_include_organization_project_and_agent_name():
    parts = agent_memory_key_parts(
        organization_id="org-abc-123",
        project_id="project-123",
        name="Kathleen",
    )
    assert parts == (
        "org-abc-123",
        "projects",
        "project-123",
        "agents",
        "kathleen",
        "memory.db",
    )


def test_instruction_key_parts_parallel_shape():
    parts = agent_instruction_key_parts(
        organization_id="org-1",
        project_id="project-1",
        name="bob",
    )
    assert parts == (
        "org-1",
        "projects",
        "project-1",
        "agents",
        "bob",
        "instructions.md",
    )


def test_organization_and_project_never_omitted_even_when_empty_input():
    parts = agent_memory_key_parts(organization_id="", project_id="", name="")
    assert parts[0] == "organization"
    assert parts[1] == "projects"
    assert parts[2] == "project"
    assert parts[3] == "agents"
    assert parts[-1] == "memory.db"


def test_unsafe_characters_sanitized():
    assert safe_segment("a/b\\c space!") == "a-b-c-space"
    parts = agent_memory_key_parts(
        organization_id="org/1",
        project_id="project/1",
        name="my agent!",
    )
    assert "/" not in parts[0]
    assert parts[0] == "org-1"
    assert parts[2] == "project-1"
    assert parts[4] == "my-agent"


def test_collective_prefix_includes_organization():
    parts = agent_collective_key_parts("org-9", "notes", "a.md")
    assert parts[0] == "org-9"
    assert parts[1] == "collective"
