from __future__ import annotations

import importlib
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def _process_telemetry_output(tmp_path_factory):
    from app.observability import runtime

    # The periodic metric reader outlives each client and its repository directory.
    output_dir = tmp_path_factory.mktemp("project-session-telemetry")
    set_export_paths = runtime.set_export_paths
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runtime, "set_export_paths", lambda _case_dir: set_export_paths(output_dir))
        yield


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
        "platform_operator": {"allowed_emails": [conftest.LOCAL_OWNER_EMAIL]},
    }
    app_module.configure(cfg, session_token="project-session-test-token")
    conftest.mint_test_session(app_module)

    client = TestClient(app_module.app)
    return client, tmp, app_module


def _headers() -> dict[str, str]:
    return conftest.session_headers()


def _active_workspace(app_module):
    identity_store = app_module.app.state.identity_store
    session = identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
    user = identity_store.get_user(session["user_id"])
    workspace = identity_store.active_organization_for_session(session, user_id=user["id"])
    return workspace, user


def _ready_project_payload(
    client: TestClient,
    organization_public_id: str,
    tmp,
    name: str,
    description: str = "",
    goals: str = "",
    *,
    local_path: str | Path | None = None,
) -> dict[str, str]:
    project_path = (
        Path(local_path)
        if local_path is not None
        else Path(tmp.name) / f"project-{uuid.uuid4().hex}"
    )
    project_path.mkdir(exist_ok=True)
    planned = client.post(
        f"/api/o/{organization_public_id}/projects/folder-plan",
        json={"local_path": str(project_path.resolve())},
        headers=_headers(),
    )
    assert planned.status_code == 200, planned.text
    plan = planned.json()
    return {
        "name": name,
        "description": description,
        "goals": goals,
        "local_path": plan["selected_path"],
        "expected_operation": plan["operation"],
        "plan_token": plan["plan_token"],
    }


def _expires_at() -> datetime:
    return datetime.now(UTC) + timedelta(minutes=15)


def test_new_conversation_requires_an_explicit_project_even_after_an_existing_room():
    client, tmp, app_module = _make_client()
    try:
        workspace, _user = _active_workspace(app_module)
        scope = conftest.board_scope_params()
        for body in ({}, {"project_id": None}, {"organization_public_id": workspace["public_id"]}):
            response = client.post("/api/conversations", json=body, headers=_headers())
            assert response.status_code == 422, response.text
        created = client.post(
            "/api/conversations", json={"projectId": scope["project_public_id"]}, headers=_headers(),
        )
        assert created.status_code == 200, created.text
        assert created.json()["conversation"]["project_id"] == scope["project_public_id"]
        projects = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert projects.status_code == 200, projects.text
        project, = projects.json()["items"]
        assert project["project_id"] == scope["project_public_id"]
        assert project["is_default"] is False
        assert project["chat_count"] == 2
    finally:
        client.close()
        tmp.cleanup()


def test_project_creation_is_atomic_and_retry_safe():
    client, tmp, app_module = _make_client()
    try:
        workspace, _user = _active_workspace(app_module)
        payload = _ready_project_payload(
            client,
            workspace["public_id"],
            tmp,
            "Atomic Project",
            "One operation creates a usable project.",
            "Initialize durable project state and its first room.",
        )

        first_response = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=payload,
            headers=_headers(),
        )
        stale_retry = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=payload,
            headers=_headers(),
        )
        assert first_response.status_code == 201, first_response.text
        assert stale_retry.status_code == 409, stale_retry.text
        assert stale_retry.json()["detail"]["code"] == "project_folder_plan_changed"

        retry_payload = _ready_project_payload(
            client,
            workspace["public_id"],
            tmp,
            "Atomic Project",
            "One operation creates a usable project.",
            "Initialize durable project state and its first room.",
            local_path=payload["local_path"],
        )
        retry_response = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=retry_payload,
            headers=_headers(),
        )
        assert retry_response.status_code == 200, retry_response.text

        first = first_response.json()
        retry = retry_response.json()
        assert first["id"] == retry["id"]
        assert first["initial_room"]["url"] == retry["initial_room"]["url"]
        assert first["pdo"]["status"] == "ready"
        assert first["pdo"]["initialized"] is True
        assert first["chat_count"] == 1
        assert Path(payload["local_path"], ".pdo").is_dir()

        projects = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert projects.status_code == 200, projects.text
        matching = [item for item in projects.json()["items"] if item["id"] == first["id"]]
        assert len(matching) == 1
    finally:
        client.close()
        tmp.cleanup()


def test_conversation_moves_between_explicit_projects_and_rejects_null():
    client, tmp, app_module = _make_client()
    try:
        workspace, _user = _active_workspace(app_module)
        created = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_ready_project_payload(
                client,
                workspace["public_id"],
                tmp,
                "Delivery Project",
                "Scoped delivery work",
                "Keep session scope explicit",
            ),
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        project = created.json()
        assert project["goals"] == "Keep session scope explicit"
        assert project["chat_count"] == 1
        assert project["asset_count"] == 0
        assert project["pdo"]["status"] == "ready"
        assert project["initial_room"]["url"]

        stale_objectives = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json={
                **_ready_project_payload(
                    client,
                    workspace["public_id"],
                    tmp,
                    "Old Contract",
                ),
                "objectives": "Do not accept",
            },
            headers=_headers(),
        )
        assert stale_objectives.status_code == 422

        source_project_id = conftest.board_scope_params()["project_public_id"]
        response = client.post(
            "/api/conversations", json={"project_id": source_project_id}, headers=_headers(),
        )
        assert response.status_code == 200, response.text
        session_hash = response.json()["conversation_id"]
        assert response.json()["conversation"]["project_id"] == source_project_id

        moved = client.patch(
            f"/api/conversations/{session_hash}",
            json={"project_id": project["id"]},
            headers=_headers(),
        )
        assert moved.status_code == 200, moved.text
        assert moved.json()["project_id"] == project["id"]

        for url in (
            f"/api/conversations/{session_hash}",
            f"/api/o/{workspace['public_id']}/projects/{project['id']}/conversations/{session_hash}",
        ):
            denied = client.patch(url, json={"projectId": None}, headers=_headers())
            assert denied.status_code == 422, denied.text
        moved_back = client.patch(
            f"/api/conversations/{session_hash}", json={"projectId": source_project_id}, headers=_headers(),
        )
        assert moved_back.status_code == 200, moved_back.text
        assert moved_back.json()["project_id"] == source_project_id
    finally:
        client.close()
        tmp.cleanup()


def test_conversation_move_requires_source_and_destination_project_membership():
    client, tmp, app_module = _make_client()
    try:
        workspace, _owner = _active_workspace(app_module)
        source = conftest.board_scope_params()["project_public_id"]
        created = client.post("/api/conversations", json={"project_id": source}, headers=_headers())
        assert created.status_code == 200, created.text
        session_hash = created.json()["conversation_id"]

        identity_store = app_module.app.state.identity_store
        other_user = identity_store.create_user(
            email="other-project-member@local.pdo",
            display_name="Other Project Member",
        )
        identity_store.add_membership(
            organization_id=workspace["id"],
            user_id=other_user["id"],
            role="member",
        )
        other_project = identity_store.create_project(
            organization_id=workspace["id"],
            created_by_user_id=other_user["id"],
            name="Other Member Project",
        )
        other_session = identity_store.issue_session(
            user_id=other_user["id"],
            active_organization_id=workspace["id"],
        )
        other_headers = conftest.session_headers(other_session["token"])

        unauthorized_read = client.get(
            f"/api/conversations/{session_hash}",
            headers=other_headers,
        )
        assert unauthorized_read.status_code == 404

        unauthorized_metadata_update = client.patch(
            f"/api/conversations/{session_hash}",
            json={"title": "Cross-project rename", "archived": True},
            headers=other_headers,
        )
        assert unauthorized_metadata_update.status_code == 404

        unauthorized_move = client.patch(
            f"/api/conversations/{session_hash}",
            json={"project_id": other_project["project_public_id"]},
            headers=other_headers,
        )
        assert unauthorized_move.status_code == 404

        unchanged = identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=session_hash,
        )
        assert unchanged is not None
        assert unchanged["project_id"] != other_project["id"]
    finally:
        client.close()
        tmp.cleanup()


def test_disabled_project_membership_cannot_create_a_room():
    from sqlalchemy import update

    from app.stores.identity_db import ProjectMembership

    client, tmp, app_module = _make_client()
    try:
        organization, user = _active_workspace(app_module)
        store = app_module.app.state.identity_store
        project_public_id = conftest.board_scope_params()["project_public_id"]
        project = store.get_project_by_public_id(
            organization_id=organization["id"], project_public_id=project_public_id,
        )
        with store._sessions.begin() as db:
            db.execute(
                update(ProjectMembership)
                .where(
                    ProjectMembership.project_id == uuid.UUID(project["id"]),
                    ProjectMembership.user_id == uuid.UUID(user["id"]),
                )
                .values(status="disabled")
            )
        before = store.count_chat_sessions_by_project(organization_id=organization["id"])
        explicit = client.post(
            "/api/conversations", json={"projectId": project_public_id}, headers=_headers(),
        )
        implicit = client.post("/api/conversations", json={}, headers=_headers())
        assert explicit.status_code == 404, explicit.text
        assert implicit.status_code == 422, implicit.text
        assert store.count_chat_sessions_by_project(organization_id=organization["id"]) == before
    finally:
        client.close()
        tmp.cleanup()


def test_repository_attachment_cannot_move_across_project_boundary():
    client, tmp, app_module = _make_client()
    try:
        workspace, user = _active_workspace(app_module)
        repository_path = Path(tmp.name) / "attached-project"
        repository_path.mkdir()
        registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(repository_path.resolve())},
            headers=_headers(),
        )
        assert registered.status_code == 201, registered.text
        opened = client.post(
            f"/api/local-runtime/local-repositories/{registered.json()['id']}/conversations",
            headers=_headers(),
        )
        assert opened.status_code == 200, opened.text
        conversation = opened.json()["conversation"]

        identity_store = app_module.app.state.identity_store
        stored_target_project = identity_store.create_project(
            organization_id=workspace["id"],
            created_by_user_id=user["id"],
            name="Repository Project",
            description="",
            goals="",
        )
        target_project = {"id": stored_target_project["project_public_id"]}

        chat_session = identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=conversation["id"],
        )
        default_project = identity_store.get_project_by_public_id(
            organization_id=workspace["id"],
            project_public_id=conversation["project_id"],
        )
        assert chat_session is not None
        assert default_project is not None
        manifest_path = repository_path / ".pdo" / "manifest.json"
        manifest_before = manifest_path.read_bytes()

        repository_store = app_module.app.state.repository_catalog_store
        attachment = repository_store.resolve_attached_repository(
            organization_id=workspace["id"],
            project_id=default_project["id"],
            chat_session_id=chat_session["id"],
        )
        runtime_store = app_module.app.state.runtime_invocation_store
        runtime = runtime_store.create_resolving(
            organization_id=workspace["id"],
            project_id=default_project["id"],
            repository_id=attachment["repository_id"],
            repository_attachment_id=attachment["repository_attachment_id"],
            chat_session_id=chat_session["id"],
            actor_id="agent-general-01",
            harness_profile_id="codex",
            model_profile_id=None,
            provider_base="codex",
            created_by_user_id=user["id"],
        )

        blocked = client.patch(
            f"/api/conversations/{conversation['id']}",
            json={"project_id": target_project["id"]},
            headers=_headers(),
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["detail"]["code"] == "session_chat_project_owned"
        runtime_store.mark_failed(
            runtime["public_id"],
            code="test_complete",
            detail="Release the project move guard.",
        )

        blocked_by_repository = client.patch(
            f"/api/conversations/{conversation['id']}",
            json={"project_id": target_project["id"]},
            headers=_headers(),
        )
        assert blocked_by_repository.status_code == 409, blocked_by_repository.text
        assert blocked_by_repository.json()["detail"]["code"] == "session_chat_project_owned"

        from app.routes.home_start import _store

        attachment = repository_store.resolve_attached_repository(
            organization_id=workspace["id"],
            project_id=default_project["id"],
            chat_session_id=chat_session["id"],
        )
        assert attachment["project_id"] == default_project["id"]
        with pytest.raises(LookupError):
            repository_store.resolve_attached_repository(
                organization_id=workspace["id"],
                project_id=stored_target_project["id"],
                chat_session_id=chat_session["id"],
            )
        persisted = _store().get_conversation(workspace["id"], conversation["id"])
        assert persisted is not None
        assert persisted["url"] == conversation["url"]
        unchanged_runtime = runtime_store.get_by_public_id(runtime["public_id"])
        assert unchanged_runtime is not None
        assert unchanged_runtime["project_id"] == default_project["id"]
        assert manifest_path.read_bytes() == manifest_before
    finally:
        client.close()
        tmp.cleanup()


def test_repository_attachment_move_rejects_conflicting_project_repository():
    client, tmp, app_module = _make_client()
    try:
        workspace, _user = _active_workspace(app_module)
        source_path = Path(tmp.name) / "source-repository"
        target_path = Path(tmp.name) / "target-repository"
        source_path.mkdir()
        target_path.mkdir()

        source_repository = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(source_path.resolve())},
            headers=_headers(),
        )
        target_repository = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(target_path.resolve())},
            headers=_headers(),
        )
        assert source_repository.status_code == 201, source_repository.text
        assert target_repository.status_code == 201, target_repository.text

        source_conversation = client.post(
            (
                "/api/local-runtime/local-repositories/"
                f"{source_repository.json()['id']}/conversations"
            ),
            headers=_headers(),
        )
        assert source_conversation.status_code == 200, source_conversation.text
        source = source_conversation.json()["conversation"]

        target_project_response = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_ready_project_payload(
                client,
                workspace["public_id"],
                tmp,
                "Target Repository Project",
                local_path=target_path,
            ),
            headers=_headers(),
        )
        assert target_project_response.status_code == 201, target_project_response.text
        target_project = target_project_response.json()

        conflicting_move = client.patch(
            f"/api/conversations/{source['id']}",
            json={"project_id": target_project["project_id"]},
            headers=_headers(),
        )
        assert conflicting_move.status_code == 409, conflicting_move.text
        assert conflicting_move.json()["detail"]["code"] == "session_chat_project_owned"

        unchanged = app_module.app.state.identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=source["id"],
        )
        assert unchanged is not None
        assert unchanged["project_id"] != target_project["id"]
    finally:
        client.close()
        tmp.cleanup()


def test_runtime_database_rejects_attachment_from_another_project():
    client, tmp, app_module = _make_client()
    try:
        workspace, user = _active_workspace(app_module)
        repository_path = Path(tmp.name) / "runtime-project-integrity"
        repository_path.mkdir()
        registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(repository_path.resolve())},
            headers=_headers(),
        )
        assert registered.status_code == 201, registered.text
        opened = client.post(
            f"/api/local-runtime/local-repositories/{registered.json()['id']}/conversations",
            headers=_headers(),
        )
        assert opened.status_code == 200, opened.text
        conversation = opened.json()["conversation"]

        other_project = app_module.app.state.identity_store.create_project(
            organization_id=workspace["id"],
            created_by_user_id=user["id"],
            name="Other Runtime Project",
            description="",
            goals="",
        )
        chat_session = app_module.app.state.identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=conversation["id"],
        )
        assert other_project is not None
        assert chat_session is not None
        attachment = app_module.app.state.repository_catalog_store.resolve_attached_repository(
            organization_id=workspace["id"],
            project_id=chat_session["project_id"],
            chat_session_id=chat_session["id"],
        )

        from app.stores.repository_catalog_db import RepositoryAttachment
        from app.stores.runtime_invocations_db import AgentRuntimeSession
        from sqlalchemy.exc import IntegrityError
        from sqlalchemy.orm import Session

        with Session(app_module.app.state.runtime_invocation_store._engine) as session:
            attachment_row = session.get(
                RepositoryAttachment,
                uuid.UUID(attachment["repository_attachment_id"]),
            )
            assert attachment_row is not None
            attachment_row.project_id = uuid.UUID(other_project["id"])
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        runtime = AgentRuntimeSession(
            public_id=f"rt_{uuid.uuid4().hex}",
            organization_id=uuid.UUID(workspace["id"]),
            project_id=uuid.UUID(other_project["id"]),
            repository_id=uuid.UUID(attachment["repository_id"]),
            repository_attachment_id=uuid.UUID(attachment["repository_attachment_id"]),
            chat_session_id=uuid.UUID(chat_session["id"]),
            actor_id="agent-project-integrity-01",
            harness_profile_id="codex",
            provider_base="codex",
            created_by_user_id=uuid.UUID(user["id"]),
        )
        with Session(app_module.app.state.runtime_invocation_store._engine) as session:
            session.add(runtime)
            with pytest.raises(IntegrityError):
                session.commit()
    finally:
        client.close()
        tmp.cleanup()


def test_project_list_includes_real_chat_and_asset_counts():
    client, tmp, app_module = _make_client()
    try:
        workspace, user = _active_workspace(app_module)
        created = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_ready_project_payload(
                client,
                workspace["public_id"],
                tmp,
                "Counts Project",
                "Count real assigned state",
                "Keep project rows honest",
            ),
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        project = created.json()
        assert project["goals"] == "Keep project rows honest"

        source = conftest.board_scope_params()["project_public_id"]
        conversation = client.post("/api/conversations", json={"project_id": source}, headers=_headers())
        assert conversation.status_code == 200, conversation.text
        session_hash = conversation.json()["conversation_id"]
        moved = client.patch(
            f"/api/conversations/{session_hash}",
            json={"project_id": project["id"]},
            headers=_headers(),
        )
        assert moved.status_code == 200, moved.text

        library_store = app_module.app.state.library_store
        stored_project = app_module.app.state.identity_store.get_project_by_public_id(
            organization_id=workspace["id"],
            project_public_id=project["id"],
        )
        assert stored_project is not None
        reservation = library_store.create_upload_reservation(
            reservation_id=uuid.uuid4(),
            organization_id=workspace["id"],
            created_by_user_id=user["id"],
            filename="project-counts.txt",
            mime_type="text/plain",
            expected_bytes=32,
            bucket="r2",
            object_key=f"library/test/{uuid.uuid4().hex}/project-counts.txt",
            expires_at=_expires_at(),
            project_id=stored_project["id"],
        )
        asset = library_store.complete_upload(
            organization_id=workspace["id"],
            reservation_id=reservation["reservation_id"],
            byte_size=32,
            checksum_sha256=None,
        )
        assert asset is not None

        projects = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert projects.status_code == 200, projects.text
        matching = [item for item in projects.json()["items"] if item["id"] == project["id"]]
        assert len(matching) == 1
        assert matching[0]["chat_count"] == 2
        assert matching[0]["asset_count"] == 1
    finally:
        client.close()
        tmp.cleanup()


def test_project_can_be_renamed_and_empty_legacy_default_deleted():
    client, tmp, app_module = _make_client()
    try:
        workspace, user = _active_workspace(app_module)
        created = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_ready_project_payload(
                client,
                workspace["public_id"],
                tmp,
                "Old Name",
            ),
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        project = created.json()

        renamed = client.patch(
            f"/api/o/{workspace['public_id']}/projects/{project['id']}",
            json={"name": "New Name"},
            headers=_headers(),
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["name"] == "New Name"
        assert renamed.json()["chat_count"] == 1
        assert renamed.json()["asset_count"] == 0

        stale_update = client.patch(
            f"/api/o/{workspace['public_id']}/projects/{project['id']}",
            json={"name": "Newer Name", "objectives": "Do not accept"},
            headers=_headers(),
        )
        assert stale_update.status_code == 422

        guarded_durable = client.delete(
            f"/api/o/{workspace['public_id']}/projects/{project['id']}",
            headers=_headers(),
        )
        assert guarded_durable.status_code == 409, guarded_durable.text
        assert guarded_durable.json()["detail"] == {
            "code": "project_not_empty",
            "message": "A project with durable rooms or assets cannot be deleted.",
            "chat_count": 1,
            "asset_count": 0,
        }

        projects = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert projects.status_code == 200, projects.text
        assert project["id"] in [item["id"] for item in projects.json()["items"]]

        identity = app_module.app.state.identity_store
        legacy_project = identity.create_project(
            organization_id=workspace["id"],
            created_by_user_id=user["id"],
            name="Legacy default",
            is_default=True,
        )
        deleted = client.delete(
            f"/api/o/{workspace['public_id']}/projects/{legacy_project['project_public_id']}",
            headers=_headers(),
        )
        assert deleted.status_code == 204, deleted.text
        assert identity.get_project(organization_id=workspace["id"], project_id=legacy_project["id"]) is None
    finally:
        client.close()
        tmp.cleanup()
