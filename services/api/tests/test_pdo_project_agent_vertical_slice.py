from __future__ import annotations

import importlib
import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402


def _make_client() -> tuple[TestClient, tempfile.TemporaryDirectory[str], object]:
    from app import main as app_module
    from tests.postgres_support import require_test_database_url

    app_module = importlib.reload(app_module)
    temporary_data = tempfile.TemporaryDirectory()
    data_dir = Path(temporary_data.name)
    config = {
        "server": {
            "port": 8840,
            "data_dir": str(data_dir),
            "remote_agent_token": "vertical-slice-test-token",
        },
        "database": {"mode": "postgres", "url": require_test_database_url()},
        "frontend": {"dev_host": "127.0.0.1", "dev_port": 8800},
        "agents": {},
        "routing": {"default": "none", "max_agent_hops": 4},
        "images": {"upload_dir": str(data_dir / "uploads"), "max_size_mb": 10},
        "mcp": {"http_port": 8841, "sse_port": 8842},
        "platform_operator": {"allowed_emails": [conftest.LOCAL_OWNER_EMAIL]},
    }
    app_module.configure(config, session_token="vertical-slice-server-token")
    conftest.mint_test_session(app_module)
    return TestClient(app_module.app), temporary_data, app_module


def _headers() -> dict[str, str]:
    return conftest.session_headers()


def _active_organization(app_module) -> dict:
    identity_store = app_module.app.state.identity_store
    session = identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
    user = identity_store.get_user(session["user_id"])
    return identity_store.active_organization_for_session(session, user_id=user["id"])


def _create_project(
    client: TestClient,
    organization_public_id: str,
    *,
    name: str,
    local_path: Path,
) -> dict:
    planned = client.post(
        f"/api/o/{organization_public_id}/projects/folder-plan",
        headers=_headers(),
        json={"local_path": str(local_path.resolve())},
    )
    assert planned.status_code == 200, planned.text
    plan = planned.json()
    response = client.post(
        f"/api/o/{organization_public_id}/projects",
        headers=_headers(),
        json={
            "name": name,
            "description": f"Disposable acceptance project {name}",
            "goals": "Prove project-local PDO identity and isolation.",
            "local_path": plan["selected_path"],
            "expected_operation": plan["operation"],
            "plan_token": plan["plan_token"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _agent_payload(name: str, *, role: str) -> dict:
    return {
        "name": name,
        "label": name.replace("-", " ").title(),
        "role": role,
        "provider": "openai",
        "connection_id": "openai-subscription",
        "model": "native-default",
        "harness_id": "codex-native",
        "instruction": f"Operate only inside the project owning {name}.",
    }


def _create_agent(
    client: TestClient,
    organization_public_id: str,
    project_public_id: str,
    payload: dict,
) -> dict:
    response = client.post(
        (
            f"/api/o/{organization_public_id}/projects/{project_public_id}"
            "/agent-definitions"
        ),
        headers=_headers(),
        json=payload,
    )
    assert response.status_code == 201, response.text
    return response.json()


def _manifest(repository: Path, agent_id: str) -> dict:
    return json.loads(
        (repository / ".pdo" / "agents" / agent_id / "agent.json").read_text(
            encoding="utf-8"
        )
    )


def test_project_agent_vertical_slice_reopens_identity_and_isolates_projects(tmp_path, monkeypatch):
    from tests.test_home_start_api import _provide_codex_for_discovery

    _provide_codex_for_discovery(tmp_path, monkeypatch)
    client, temporary_data, app_module = _make_client()
    try:
        organization = _active_organization(app_module)
        organization_public_id = organization["public_id"]
        root = Path(temporary_data.name)
        project_a_root = root / "project-a"
        project_b_root = root / "project-b"
        project_a_root.mkdir()
        project_b_root.mkdir()

        assert not (project_a_root / ".git").exists()
        assert not (project_b_root / ".git").exists()
        assert not (project_a_root / ".pdo").exists()
        assert not (project_b_root / ".pdo").exists()

        project_a = _create_project(
            client,
            organization_public_id,
            name="Disposable Project A",
            local_path=project_a_root,
        )
        project_b = _create_project(
            client,
            organization_public_id,
            name="Disposable Project B",
            local_path=project_b_root,
        )

        assert project_a["project_id"] != project_b["project_id"]
        assert project_a["initial_room"]["session_hash"] != project_b["initial_room"][
            "session_hash"
        ]
        for project, repository_root in (
            (project_a, project_a_root),
            (project_b, project_b_root),
        ):
            assert project["chat_count"] == 1
            assert project["pdo"] == {
                "status": "ready",
                "initialized": True,
                "schema_version": 1,
                "agent_count": 0,
                "error_code": None,
            }
            assert (repository_root / ".pdo" / "manifest.json").is_file()
            assert json.loads(
                (repository_root / ".pdo" / "fleet.json").read_text(encoding="utf-8")
            )["agents"] == []

        agent_a1_payload = _agent_payload(
            "project-a-architect",
            role="principal",
        )
        agent_a2_payload = _agent_payload(
            "project-a-reviewer",
            role="manager",
        )
        agent_b_payload = _agent_payload(
            "project-b-verifier",
            role="manager",
        )
        agent_a1 = _create_agent(
            client,
            organization_public_id,
            project_a["project_id"],
            agent_a1_payload,
        )
        agent_a2 = _create_agent(
            client,
            organization_public_id,
            project_a["project_id"],
            agent_a2_payload,
        )
        agent_b = _create_agent(
            client,
            organization_public_id,
            project_b["project_id"],
            agent_b_payload,
        )

        assert len({agent_a1["public_id"], agent_a2["public_id"], agent_b["public_id"]}) == 3
        for repository_root, agent, payload in (
            (project_a_root, agent_a1, agent_a1_payload),
            (project_a_root, agent_a2, agent_a2_payload),
            (project_b_root, agent_b, agent_b_payload),
        ):
            agent_home = repository_root / ".pdo" / "agents" / agent["public_id"]
            assert (agent_home / "agent.json").is_file()
            assert (agent_home / "instructions.md").read_text(encoding="utf-8").strip() == payload[
                "instruction"
            ]
            assert (agent_home / "memory.db").is_file()
            manifest = _manifest(repository_root, agent["public_id"])
            for field in (
                "role",
                "provider",
                "connection_id",
                "model",
                "harness_id",
            ):
                assert manifest[field] == payload[field]
                assert agent[field] == payload[field]
            assert manifest["connection_kind"] == "subscription"
            assert agent["connection_kind"] == "subscription"
            for field in (
                "permissions",
                "capabilities",
                "tools",
                "skills",
                "restrictions",
            ):
                assert manifest[field] == []
                assert agent[field] == []
            assert manifest["agent_type"] == "project-agent"
            assert agent["agent_type"] == "project-agent"
            assert manifest["harness"] == {
                "cli_base": "codex",
                "launch_profile_id": "agent.codex",
                "transport": "console",
            }
            assert "cli_base" not in agent
            assert "launch_profile_id" not in agent
            assert "transport" not in agent

        assert not (
            project_b_root / ".pdo" / "agents" / agent_a1["public_id"]
        ).exists()
        assert not (
            project_a_root / ".pdo" / "agents" / agent_b["public_id"]
        ).exists()

        list_a = client.get(
            (
                f"/api/o/{organization_public_id}/projects/{project_a['project_id']}"
                "/agent-definitions"
            ),
            headers=_headers(),
        )
        list_b = client.get(
            (
                f"/api/o/{organization_public_id}/projects/{project_b['project_id']}"
                "/agent-definitions"
            ),
            headers=_headers(),
        )
        assert list_a.status_code == 200, list_a.text
        assert list_b.status_code == 200, list_b.text
        assert {item["public_id"] for item in list_a.json()["items"]} == {
            agent_a1["public_id"],
            agent_a2["public_id"],
        }
        assert {item["public_id"] for item in list_b.json()["items"]} == {
            agent_b["public_id"]
        }

        before_a = (project_a_root / ".pdo" / "fleet.json").read_bytes()
        before_b = (project_b_root / ".pdo" / "fleet.json").read_bytes()
        cross_project_invoke = client.post(
            "/api/local-runtime/room-invocations",
            headers=_headers(),
            json={
                "organization_public_id": organization_public_id,
                "project_public_id": project_b["project_id"],
                "session_hash": project_b["initial_room"]["session_hash"],
                "actor_id": agent_a1["public_id"],
                "harness_profile_id": "codex",
                "model_profile_id": None,
                "headless": True,
            },
        )
        assert cross_project_invoke.status_code == 409, cross_project_invoke.text
        assert cross_project_invoke.json()["detail"] == {
            "code": "actor_not_available",
            "message": "Actor is not available.",
        }
        assert (project_a_root / ".pdo" / "fleet.json").read_bytes() == before_a
        assert (project_b_root / ".pdo" / "fleet.json").read_bytes() == before_b

        cross_project_publish = client.post(
            (
                f"/api/o/{organization_public_id}/projects/{project_b['project_id']}"
                f"/agent-definitions/{agent_a1['public_id']}/publish"
            ),
            headers=_headers(),
        )
        assert cross_project_publish.status_code == 404, cross_project_publish.text
        assert (project_a_root / ".pdo" / "fleet.json").read_bytes() == before_a
        assert (project_b_root / ".pdo" / "fleet.json").read_bytes() == before_b

        reopened = client.post(
            (
                f"/api/o/{organization_public_id}/projects/{project_a['project_id']}"
                "/initialize"
            ),
            headers=_headers(),
        )
        assert reopened.status_code == 200, reopened.text
        assert reopened.json()["project_id"] == project_a["project_id"]
        assert reopened.json()["initial_room"] == project_a["initial_room"]
        assert reopened.json()["pdo"]["agent_count"] == 2

        active = client.patch(
            "/api/user/active-context",
            headers=_headers(),
            json={
                "organization_public_id": organization_public_id,
                "project_public_id": project_a["project_id"],
                "session_hash": project_a["initial_room"]["session_hash"],
            },
        )
        assert active.status_code == 200, active.text
        assert active.json()["project"]["project_id"] == project_a["project_id"]
        assert active.json()["chat_session"]["session_hash"] == project_a[
            "initial_room"
        ]["session_hash"]

        account = client.get("/api/user/account", headers=_headers())
        assert account.status_code == 200, account.text
        assert account.json()["project"]["project_id"] == project_a["project_id"]
        assert account.json()["chat_session"]["session_hash"] == project_a[
            "initial_room"
        ]["session_hash"]
    finally:
        client.close()
        temporary_data.cleanup()
