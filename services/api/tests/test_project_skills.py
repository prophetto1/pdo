from __future__ import annotations

import importlib
import sys
import tempfile
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402


def _make_client():
    from app import main as app_module
    from tests.postgres_support import require_test_database_url

    app_module = importlib.reload(app_module)
    tmp = tempfile.TemporaryDirectory()
    data_dir = Path(tmp.name)
    cfg = {
        "server": {
            "port": 8840,
            "data_dir": str(data_dir),
            "remote_agent_token": "remote-test-token",
        },
        "database": {"mode": "postgres", "url": require_test_database_url()},
        "frontend": {"dev_host": "127.0.0.1", "dev_port": 8800},
        "agents": {},
        "routing": {"default": "none", "max_agent_hops": 4},
        "images": {"upload_dir": str(data_dir / "uploads"), "max_size_mb": 10},
        "mcp": {"http_port": 8841, "sse_port": 8842},
    }
    app_module.configure(cfg, session_token="project-skills-test-token")
    conftest.mint_test_session(app_module)
    return TestClient(app_module.app), tmp, app_module


def _headers() -> dict[str, str]:
    return conftest.session_headers()


def _active_scope(app_module):
    identity = app_module.app.state.identity_store
    session = identity.validate_session(conftest.TEST_SESSION_TOKEN)
    user = identity.get_user(session["user_id"])
    organization = identity.active_organization_for_session(
        session,
        user_id=user["id"],
    )
    project = identity.get_project_by_public_id(
        organization_id=organization["id"],
        project_public_id=conftest.board_scope_params()["project_public_id"],
    )
    assert project is not None
    return organization, project, user


def _skills_path(organization: dict, project: dict, suffix: str = "") -> str:
    return (
        f"/api/o/{organization['public_id']}/projects/{project['project_public_id']}"
        f"/skills{suffix}"
    )


def _seed_agent(app_module, organization: dict, project: dict, public_id: str = "agent-alpha"):
    from app.stores.agent_definitions_db import AgentDefinition

    engine = app_module.app.state.agent_definition_store._engine
    with Session(engine) as session:
        session.add(
            AgentDefinition(
                organization_id=uuid.UUID(organization["id"]),
                project_id=uuid.UUID(project["id"]),
                public_id=public_id,
                name=public_id,
                label=public_id,
                cli_base="codex",
                launch_profile_id="codex",
                lifecycle_state="published",
            )
        )
        session.commit()
    return public_id


def test_skill_catalog_versions_search_and_install_state():
    client, tmp, app_module = _make_client()
    try:
        organization, project, _user = _active_scope(app_module)
        headers = _headers()
        agent_public_id = _seed_agent(app_module, organization, project)

        created = client.post(
            _skills_path(organization, project),
            headers=headers,
            json={
                "name": "Release notes",
                "summary": "Write a concise release note from a diff.",
                "category": "documentation",
                "tags": ["release", "docs"],
                "content": "# Release notes\n\nSummarize user-visible changes.",
                "version": "0.1.0",
            },
        )
        assert created.status_code == 201, created.text
        skill = created.json()
        assert skill["slug"] == "release-notes"
        assert skill["latest_version"]["version"] == "0.1.0"
        assert skill["latest_version"]["content_sha256"]

        listed = client.get(
            _skills_path(organization, project, "?search=release&category=documentation"),
            headers=headers,
        )
        assert listed.status_code == 200, listed.text
        assert [item["id"] for item in listed.json()["items"]] == [skill["id"]]

        version = client.post(
            _skills_path(organization, project, f"/{skill['id']}/versions"),
            headers=headers,
            json={
                "content": "# Release notes\n\nAdd a migration note.",
                "version": "0.2.0",
                "changelog": "Add migration note",
            },
        )
        assert version.status_code == 201, version.text
        assert version.json()["version"] == "0.2.0"

        detail = client.get(
            _skills_path(organization, project, f"/{skill['id']}"),
            headers=headers,
        )
        assert detail.status_code == 200, detail.text
        detail_body = detail.json()
        assert detail_body["latest_version"]["version"] == "0.2.0"
        assert len(detail_body["versions"]) == 2
        assert detail_body["installations"] == []

        installed = client.post(
            _skills_path(organization, project, f"/{skill['id']}/install"),
            headers=headers,
            json={"agent_public_id": agent_public_id, "version_id": version.json()["id"]},
        )
        assert installed.status_code == 201, installed.text
        installation = installed.json()
        assert installation["state"] == "installed"
        assert installation["agent_public_id"] == agent_public_id
        assert installation["skill_version_id"] == version.json()["id"]

        detail = client.get(
            _skills_path(organization, project, f"/{skill['id']}"),
            headers=headers,
        )
        assert detail.status_code == 200, detail.text
        assert len(detail.json()["installations"]) == 1

        removed = client.delete(
            _skills_path(
                organization,
                project,
                f"/{skill['id']}/install/{agent_public_id}",
            ),
            headers=headers,
        )
        assert removed.status_code == 200, removed.text
        assert removed.json()["uninstalled"] is True

        detail = client.get(
            _skills_path(organization, project, f"/{skill['id']}"),
            headers=headers,
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["installations"] == []
    finally:
        tmp.cleanup()


def test_skill_search_matches_individual_tags_within_project_and_category():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        headers = _headers()
        route = _skills_path(organization, project)

        def create(name: str, category: str, tags: list[str]) -> str:
            response = client.post(
                route,
                headers=headers,
                json={"name": name, "category": category, "tags": tags},
            )
            assert response.status_code == 201, response.text
            return response.json()["id"]

        matching = create("Review outline", "frontend", ["A11Y_review", "a11y_review checklist"])
        other_category = create("Verification", "testing", ["a11y_review"])
        create("Component contract", "frontend", ["a11yzreview"])
        create("Brief retention", "frontend", [])
        archived = create("Old guidance", "frontend", ["a11y_review"])
        removed = client.delete(f"{route}/{archived}", headers=headers)
        assert removed.status_code == 200, removed.text

        sibling = app_module.app.state.identity_store.create_project(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            name="Sibling project",
        )
        app_module.app.state.skill_store.create_skill(
            organization_id=organization["id"],
            project_id=sibling["id"],
            created_by_user_id=user["id"],
            name="Sibling guidance",
            category="frontend",
            tags=["a11y_review"],
        )

        listed = client.get(route, headers=headers, params={"search": "a11y_review"})
        assert listed.status_code == 200, listed.text
        assert sorted(item["id"] for item in listed.json()["items"]) == sorted(
            [matching, other_category]
        )

        filtered = client.get(
            route,
            headers=headers,
            params={"search": "A11Y_REVIEW", "category": "frontend", "limit": 1},
        )
        assert filtered.status_code == 200, filtered.text
        assert [item["id"] for item in filtered.json()["items"]] == [matching]
    finally:
        tmp.cleanup()


def test_skill_is_project_scoped_and_unknown_agent_is_rejected():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        headers = _headers()
        identity = app_module.app.state.identity_store
        store = app_module.app.state.skill_store

        created = client.post(
            _skills_path(organization, project),
            headers=headers,
            json={
                "name": "Alpha-only skill",
                "content": "Alpha content",
                "version": "1.0.0",
            },
        )
        assert created.status_code == 201, created.text
        skill = created.json()

        sibling = identity.create_project(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            name="Beta project",
        )
        assert store.list_skills(
            organization_id=organization["id"],
            project_id=sibling["id"],
        ) == []
        assert store.get_skill(
            organization_id=organization["id"],
            project_id=sibling["id"],
            skill_id=skill["id"],
        ) is None

        rejected = client.post(
            _skills_path(organization, project, f"/{skill['id']}/install"),
            headers=headers,
            json={"agent_public_id": "agent-does-not-exist"},
        )
        assert rejected.status_code == 400, rejected.text
        assert "agent" in rejected.json()["detail"].lower()
    finally:
        tmp.cleanup()


def test_archiving_skill_removes_it_from_the_catalog():
    client, tmp, app_module = _make_client()
    try:
        organization, project, _user = _active_scope(app_module)
        headers = _headers()
        created = client.post(
            _skills_path(organization, project),
            headers=headers,
            json={"name": "Temporary skill", "content": "Temporary"},
        )
        assert created.status_code == 201, created.text
        skill = created.json()

        archived = client.delete(
            _skills_path(organization, project, f"/{skill['id']}"),
            headers=headers,
        )
        assert archived.status_code == 200, archived.text
        assert archived.json()["archived"] is True

        listed = client.get(_skills_path(organization, project), headers=headers)
        assert listed.status_code == 200, listed.text
        assert listed.json()["items"] == []

        detail = client.get(
            _skills_path(organization, project, f"/{skill['id']}"),
            headers=headers,
        )
        assert detail.status_code == 404, detail.text
    finally:
        tmp.cleanup()
