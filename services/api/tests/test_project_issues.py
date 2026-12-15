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
    app_module.configure(cfg, session_token="project-issues-test-token")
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


def _issues_path(organization: dict, project: dict, suffix: str = "") -> str:
    return (
        f"/api/o/{organization['public_id']}/projects/{project['project_public_id']}"
        f"/issues{suffix}"
    )


def test_issue_create_list_detail_and_comment():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        headers = _headers()

        created = client.post(
            _issues_path(organization, project),
            headers=headers,
            json={
                "title": "Investigate the attachment leak",
                "description": "The last upload kept the previous project's path.",
                "status": "open",
                "labels": ["bug", "attachments"],
            },
        )
        assert created.status_code == 201, created.text
        issue = created.json()
        assert issue["title"] == "Investigate the attachment leak"
        assert issue["status"] == "open"
        assert issue["labels"] == ["bug", "attachments"]
        assert issue["number"] >= 1
        assert issue["created_by_user_id"] == user["id"]

        listed = client.get(_issues_path(organization, project), headers=headers)
        assert listed.status_code == 200, listed.text
        payload = listed.json()
        assert [item["id"] for item in payload["items"]] == [issue["id"]]

        detail = client.get(
            _issues_path(organization, project, f"/{issue['id']}"),
            headers=headers,
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["issue"]["id"] == issue["id"]
        assert detail.json()["comments"] == []

        comment = client.post(
            _issues_path(organization, project, f"/{issue['id']}/comments"),
            headers=headers,
            json={"content": "Reproduced with the second project."},
        )
        assert comment.status_code == 201, comment.text
        assert comment.json()["content"] == "Reproduced with the second project."

        detail = client.get(
            _issues_path(organization, project, f"/{issue['id']}"),
            headers=headers,
        )
        assert detail.status_code == 200, detail.text
        assert len(detail.json()["comments"]) == 1
    finally:
        tmp.cleanup()


def test_issue_from_another_project_is_not_readable():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        identity = app_module.app.state.identity_store
        sibling = identity.create_project(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            name="Sibling issue project",
        )
        sibling_issue = app_module.app.state.issue_store.create_issue(
            organization_id=organization["id"],
            project_id=sibling["id"],
            created_by_user_id=user["id"],
            title="Sibling-only issue",
            description="",
            status="open",
            assignee_user_id=None,
            due_date=None,
            board_id=None,
            labels=[],
        )

        response = client.get(
            _issues_path(
                organization,
                project,
                f"/{sibling_issue['id']}",
            ),
            headers=_headers(),
        )
        assert response.status_code == 404, response.text
    finally:
        tmp.cleanup()


def test_issue_boards_default_and_delete_moves_issues_to_default():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        headers = _headers()

        boards = client.get(_issues_path(organization, project, "/boards"), headers=headers)
        assert boards.status_code == 200, boards.text
        assert boards.json()["items"][0]["is_default"] is True

        created_board = client.post(
            _issues_path(organization, project, "/boards"),
            headers=headers,
            json={"name": "Release blockers"},
        )
        assert created_board.status_code == 201, created_board.text
        board = created_board.json()

        issue = client.post(
            _issues_path(organization, project),
            headers=headers,
            json={"title": "Release blocker", "board_id": board["id"]},
        )
        assert issue.status_code == 201, issue.text
        issue_body = issue.json()
        assert issue_body["board_id"] == board["id"]

        deleted = client.delete(
            _issues_path(organization, project, f"/boards/{board['id']}"),
            headers=headers,
        )
        assert deleted.status_code == 200, deleted.text

        detail = client.get(
            _issues_path(organization, project, f"/{issue_body['id']}"),
            headers=headers,
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["issue"]["board_id"] is None
    finally:
        tmp.cleanup()
