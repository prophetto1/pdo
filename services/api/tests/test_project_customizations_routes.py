from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.auth.tenancy import ProjectContext, resolve_project_context
from app.pdo_repository import provision_agent_bundle


class _RepositoryPaths:
    def __init__(self, paths: dict[str, str]) -> None:
        self.paths = paths

    def list_project_repository_paths(self, _organization_id: str) -> dict[str, str]:
        return dict(self.paths)


def _context(project_id: str, project_public_id: str) -> ProjectContext:
    return ProjectContext(
        user_id="user-owner",
        organization_id="organization-internal",
        organization_public_id="org-public",
        organization_membership_id="organization-membership",
        organization_membership_role="owner",
        project_id=project_id,
        project_public_id=project_public_id,
        project_membership_id=f"membership-{project_id}",
        project_membership_role="owner",
    )


def _project(tmp_path: Path, directory: str, project_public_id: str, agent_id: str, label: str):
    repository = tmp_path / directory
    repository.mkdir()
    provision_agent_bundle(
        repository,
        organization_public_id="org-public",
        project_public_id=project_public_id,
        agent_id=agent_id,
        name=agent_id,
        label=label,
        description=f"{label} description",
        provider="codex",
        model="native-default",
        cli_base="codex",
        launch_profile_id="agent.codex",
        transport="console",
        lifecycle_state="published",
        instruction_text=f"private instructions for {label}",
        skills=[f"skill-{agent_id}"],
        tools=[f"tool-{agent_id}"],
    )
    return repository


def _harness(tmp_path: Path):
    from app.routes.project_customizations import router

    project_a = _project(tmp_path, "project-a", "project-a-public", "agent-a", "Agent A")
    project_b = _project(tmp_path, "project-b", "project-b-public", "agent-b", "Agent B")
    contexts = {
        "project-a-public": _context("project-a-internal", "project-a-public"),
        "project-b-public": _context("project-b-internal", "project-b-public"),
        "project-c-public": _context("project-c-internal", "project-c-public"),
    }

    app = FastAPI()
    app.state.repository_catalog_store = _RepositoryPaths(
        {
            "project-a-internal": str(project_a),
            "project-b-internal": str(project_b),
        }
    )

    def _resolve_context(
        organization_public_id: str,
        project_public_id: str,
    ) -> ProjectContext:
        if organization_public_id != "org-public" or project_public_id not in contexts:
            raise HTTPException(status_code=404, detail="not found")
        return contexts[project_public_id]

    app.dependency_overrides[resolve_project_context] = _resolve_context
    app.include_router(router)
    return app, project_a, project_b


def _url(project_public_id: str, suffix: str = "") -> str:
    return (
        f"/api/o/org-public/projects/{project_public_id}/customizations"
        f"{suffix}"
    )


def _all_strings(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield str(key)
            yield from _all_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _all_strings(child)
    elif isinstance(value, str):
        yield value


def test_customization_index_is_project_scoped_and_echoes_scope(tmp_path: Path):
    app, project_a, project_b = _harness(tmp_path)
    with TestClient(app) as client:
        response_a = client.get(_url("project-a-public"))
        response_b = client.get(_url("project-b-public"))

    assert response_a.status_code == 200, response_a.text
    assert response_b.status_code == 200, response_b.text
    assert response_a.json()["organization_public_id"] == "org-public"
    assert response_a.json()["project_public_id"] == "project-a-public"
    assert response_b.json()["project_public_id"] == "project-b-public"
    assert [section["id"] for section in response_a.json()["sections"]] == [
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
    response_strings = tuple(_all_strings(response_a.json()))
    assert str(project_a) not in response_strings
    assert str(project_b) not in response_strings


def test_project_a_cannot_read_project_b_customization_markers(tmp_path: Path):
    app, _project_a, _project_b = _harness(tmp_path)
    with TestClient(app) as client:
        agents_a = client.get(_url("project-a-public", "/agents"))
        agents_b = client.get(_url("project-b-public", "/agents"))
        memory_a = client.get(_url("project-a-public", "/memory"))
        harness_a = client.get(_url("project-a-public", "/harness"))

    assert agents_a.status_code == 200, agents_a.text
    assert agents_b.status_code == 200, agents_b.text
    body_a = str(agents_a.json())
    body_b = str(agents_b.json())
    assert "Agent A" in body_a and "Agent B" not in body_a
    assert "Agent B" in body_b and "Agent A" not in body_b
    assert memory_a.json()["project_public_id"] == "project-a-public"
    assert [item["agent_public_ids"] for item in memory_a.json()["items"]] == [["agent-a"]]
    assert harness_a.json()["items"][0]["description"] == "codex · agent.codex · console"


def test_customization_routes_report_unsupported_and_unknown_sections(tmp_path: Path):
    app, _project_a, _project_b = _harness(tmp_path)
    with TestClient(app) as client:
        unsupported = client.get(_url("project-a-public", "/mcp"))
        unknown = client.get(_url("project-a-public", "/unknown"))

    assert unsupported.status_code == 200, unsupported.text
    assert unsupported.json()["supported"] is False
    assert unsupported.json()["items"] == []
    assert unknown.status_code == 404
    assert unknown.json()["detail"]["code"] == "pdo_customization_section_not_found"


def test_customization_routes_fail_closed_without_attachment(tmp_path: Path):
    app, _project_a, _project_b = _harness(tmp_path)
    with TestClient(app) as client:
        response = client.get(_url("project-c-public"))

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "pdo_repository_not_attached"


def test_customization_routes_reject_a_repository_bound_to_another_project(
    tmp_path: Path,
):
    app, _project_a, project_b = _harness(tmp_path)
    app.state.repository_catalog_store.paths["project-a-internal"] = str(project_b)

    with TestClient(app) as client:
        response = client.get(_url("project-a-public"))

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "pdo_project_binding_mismatch"


def test_customization_routes_require_loopback_runtime(tmp_path: Path):
    app, _project_a, _project_b = _harness(tmp_path)
    with TestClient(app, client=("remote.example", 443)) as client:
        response = client.get(_url("project-a-public"))

    assert response.status_code == 403
