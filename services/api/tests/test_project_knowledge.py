from __future__ import annotations

import importlib
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient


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
    app_module.configure(cfg, session_token="project-knowledge-test-token")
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


def _project_kb_path(organization: dict, project: dict, suffix: str = "") -> str:
    return (
        f"/api/o/{organization['public_id']}/projects/{project['project_public_id']}"
        f"/knowledge-bases{suffix}"
    )


def test_project_knowledge_entries_crud_and_search():
    client, tmp, app_module = _make_client()
    try:
        organization, project, _user = _active_scope(app_module)
        headers = _headers()

        kb_response = client.post(
            _project_kb_path(organization, project),
            headers=headers,
            json={"name": "Project handbook", "description": "Runbooks for this project"},
        )
        assert kb_response.status_code == 201, kb_response.text
        kb = kb_response.json()
        assert kb["project_id"] == project["id"]

        folder_response = client.post(
            _project_kb_path(organization, project, f"/{kb['id']}/entries"),
            headers=headers,
            json={"kind": "folder", "title": "Guides"},
        )
        assert folder_response.status_code == 201, folder_response.text
        folder = folder_response.json()
        assert folder["kind"] == "folder"
        assert folder["slug"] == "guides"

        entry_response = client.post(
            _project_kb_path(organization, project, f"/{kb['id']}/entries"),
            headers=headers,
            json={
                "kind": "entry",
                "title": "Getting started",
                "content": "Run the setup checklist before the first session.",
                "parent_path": "guides",
            },
        )
        assert entry_response.status_code == 201, entry_response.text
        entry = entry_response.json()
        assert entry["parent_path"] == "guides"
        assert entry["slug"] == "getting-started"

        searched = client.get(
            _project_kb_path(organization, project, f"/{kb['id']}/entries?search=checklist"),
            headers=headers,
        )
        assert searched.status_code == 200, searched.text
        assert [item["id"] for item in searched.json()["items"]] == [entry["id"]]

        detail = client.get(
            _project_kb_path(organization, project, f"/{kb['id']}/entries/{entry['id']}"),
            headers=headers,
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["content"].startswith("Run the setup checklist")

        updated = client.patch(
            _project_kb_path(organization, project, f"/{kb['id']}/entries/{entry['id']}"),
            headers=headers,
            json={"title": "First session", "content": "Updated checklist."},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["title"] == "First session"
        assert updated.json()["slug"] == "getting-started"

        blocked_folder_delete = client.delete(
            _project_kb_path(organization, project, f"/{kb['id']}/entries/{folder['id']}"),
            headers=headers,
        )
        assert blocked_folder_delete.status_code == 400, blocked_folder_delete.text

        deleted = client.delete(
            _project_kb_path(organization, project, f"/{kb['id']}/entries/{entry['id']}"),
            headers=headers,
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True

        remaining = client.get(
            _project_kb_path(organization, project, f"/{kb['id']}/entries"),
            headers=headers,
        )
        assert remaining.status_code == 200, remaining.text
        assert [item["id"] for item in remaining.json()["items"]] == [folder["id"]]
    finally:
        tmp.cleanup()


def test_organization_knowledge_is_visible_but_project_knowledge_is_not_cross_project():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        headers = _headers()
        identity = app_module.app.state.identity_store
        store = app_module.app.state.knowledge_base_store

        org_kb_response = client.post(
            f"/api/o/{organization['public_id']}/knowledge-bases",
            headers=headers,
            json={"name": "Organization handbook", "description": "Shared reference"},
        )
        assert org_kb_response.status_code == 201, org_kb_response.text
        org_kb = org_kb_response.json()

        project_kb_response = client.post(
            _project_kb_path(organization, project),
            headers=headers,
            json={"name": "Alpha only", "description": "Project-private reference"},
        )
        assert project_kb_response.status_code == 201, project_kb_response.text
        project_kb = project_kb_response.json()

        project_list = client.get(_project_kb_path(organization, project), headers=headers)
        assert project_list.status_code == 200, project_list.text
        project_ids = {item["id"] for item in project_list.json()["items"]}
        assert org_kb["id"] in project_ids
        assert project_kb["id"] in project_ids

        org_list = client.get(
            f"/api/o/{organization['public_id']}/knowledge-bases",
            headers=headers,
        )
        assert org_list.status_code == 200, org_list.text
        org_ids = {item["id"] for item in org_list.json()["items"]}
        assert org_kb["id"] in org_ids
        assert project_kb["id"] not in org_ids

        sibling = identity.create_project(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            name="Beta project",
        )
        sibling_items = store.list_knowledge_bases(
            organization_id=organization["id"],
            project_id=sibling["id"],
            include_organization_wide=True,
        )
        sibling_ids = {item["id"] for item in sibling_items}
        assert org_kb["id"] in sibling_ids
        assert project_kb["id"] not in sibling_ids
        assert store.get_knowledge_base_detail(
            organization_id=organization["id"],
            project_id=sibling["id"],
            knowledge_base_id=project_kb["id"],
        ) is None
    finally:
        tmp.cleanup()


def test_project_knowledge_entry_is_not_readable_from_sibling_project():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        headers = _headers()
        identity = app_module.app.state.identity_store
        store = app_module.app.state.knowledge_base_store

        kb = client.post(
            _project_kb_path(organization, project),
            headers=headers,
            json={"name": "Alpha entries"},
        ).json()
        entry = client.post(
            _project_kb_path(organization, project, f"/{kb['id']}/entries"),
            headers=headers,
            json={"kind": "entry", "title": "Alpha secret", "content": "Alpha only"},
        ).json()

        sibling = identity.create_project(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            name="Beta project",
        )
        assert store.get_knowledge_entry(
            organization_id=organization["id"],
            project_id=sibling["id"],
            knowledge_base_id=kb["id"],
            entry_id=entry["id"],
        ) is None
        assert store.list_knowledge_entries(
            organization_id=organization["id"],
            project_id=sibling["id"],
            knowledge_base_id=kb["id"],
        ) is None
    finally:
        tmp.cleanup()
