import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _seed_cloud_repositories(postgres_db, *, organization_id=None):
    from app.stores.home_start_db import HomeRepository, HomeRepositoryBranch

    now = "2026-06-11T00:00:00Z"
    repository_kwargs = {"organization_id": organization_id} if organization_id is not None else {}
    with postgres_db.begin() as conn:
        from sqlalchemy.orm import Session

        session = Session(bind=conn)
        github = HomeRepository(
            **repository_kwargs,
            repository_id="github:propreheto/platform-operations",
            full_name="propreheto/platform-operations",
            git_provider="github",
            is_public=False,
            main_branch="main",
            created_at=now,
            updated_at=now,
        )
        gitlab = HomeRepository(
            **repository_kwargs,
            repository_id="gitlab:propreheto/platform-operations",
            full_name="propreheto/platform-operations",
            git_provider="gitlab",
            is_public=False,
            main_branch="trunk",
            created_at=now,
            updated_at=now,
        )
        session.add(github)
        session.add(gitlab)
        session.flush()
        session.add(
            HomeRepositoryBranch(
                repository_id=github.id,
                name="main",
                commit_sha="abc123",
                protected=True,
                last_push_date=now,
            )
        )
        session.add(
            HomeRepositoryBranch(
                repository_id=gitlab.id,
                name="trunk",
                commit_sha="def456",
                protected=False,
                last_push_date=None,
            )
        )
        session.commit()


def _make_client(config_overrides=None, *, postgres_db=None):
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
    if config_overrides:
        cfg.update(config_overrides)
    app_module.configure(cfg, session_token="home-test-token")
    import conftest

    conftest.mint_test_session(app_module)

    client = TestClient(app_module.app)
    return client, tmp, app_module


def _headers():
    import conftest

    return conftest.session_headers()


def _conversation_project() -> dict[str, str]:
    from conftest import board_scope_params

    return {"project_id": board_scope_params()["project_public_id"]}


def _reviewed_project_payload(
    client,
    organization_public_id: str,
    *,
    name: str,
    local_path: str | Path,
    expected_project_id: str | None = None,
    description: str = "",
    goals: str = "",
):
    plan_request = {"local_path": str(local_path)}
    if expected_project_id is not None:
        plan_request["expected_project_id"] = expected_project_id
    planned = client.post(
        f"/api/o/{organization_public_id}/projects/folder-plan",
        json=plan_request,
        headers=_headers(),
    )
    assert planned.status_code == 200, planned.text
    plan = planned.json()
    payload = {
        "name": name,
        "description": description,
        "goals": goals,
        "local_path": plan["selected_path"],
        "expected_operation": (
            plan["operation"] if plan["operation"] != "blocked" else "create"
        ),
        "plan_token": plan["plan_token"],
    }
    if expected_project_id is not None:
        payload["expected_project_id"] = expected_project_id
    return payload


def _active_workspace(app_module):
    import conftest

    identity_store = app_module.app.state.identity_store
    session = identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
    user = identity_store.get_user(session["user_id"])
    return identity_store.active_organization_for_session(session, user_id=user["id"])


def _active_user(app_module):
    import conftest

    identity_store = app_module.app.state.identity_store
    session = identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
    return identity_store.get_user(session["user_id"])


def _active_project_session_scope(app_module):
    identity_store = app_module.app.state.identity_store
    workspace = _active_workspace(app_module)
    user = _active_user(app_module)
    chat_session = identity_store.get_primary_chat_session(
        organization_id=workspace["id"],
        user_id=user["id"],
    )
    assert chat_session is not None
    project = identity_store.get_project(
        organization_id=workspace["id"],
        project_id=chat_session["project_id"],
    )
    assert project is not None
    scope = (
        f"/api/o/{workspace['public_id']}"
        f"/projects/{project['project_public_id']}"
        f"/sessions/{chat_session['session_hash']}/chats"
    )
    return identity_store, workspace, user, chat_session, project, scope


def _create_other_workspace(app_module, *, public_id="other-home-workspace"):
    identity_store = app_module.app.state.identity_store
    user = _active_user(app_module)
    return identity_store.create_organization(
        name="Other Workspace",
        created_by_user_id=user["id"],
        public_id=public_id,
    )


def _provide_codex_for_discovery(directory: Path, monkeypatch) -> None:
    # Registration checks PATH without launching a runtime.
    tools_dir = directory / "codex-discovery"
    tools_dir.mkdir()
    marker = tools_dir / ("codex.exe" if os.name == "nt" else "codex")
    marker.touch()
    marker.chmod(0o700)
    monkeypatch.setenv("PATH", str(tools_dir), prepend=os.pathsep)
    found = shutil.which("codex")
    assert found is not None and marker.samefile(found)


def _init_local_git_repository(path: Path, *, branch: str = "main") -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "checkout", "-b", branch],
        cwd=path,
        check=True,
        capture_output=True,
        text=True,
    )
    return path.resolve()


def test_cloud_repository_endpoints_require_active_session():
    client, tmp, _ = _make_client()
    try:
        assert client.get("/api/repositories").status_code == 401
        assert client.get("/api/repositories/search?query=pdo").status_code == 401
        assert client.get("/api/git/repositories/search?provider=github").status_code == 401
        assert (
            client.get(
                "/api/repositories/propreheto/platform-operations/branches",
            ).status_code
            == 401
        )
        assert (
            client.get(
                "/api/git/branches/search?provider=github&repository=propreheto/platform-operations",
            ).status_code
            == 401
        )
        assert client.get("/api/suggested-tasks").status_code == 401
    finally:
        client.close()
        tmp.cleanup()


def test_home_start_endpoints_return_typed_empty_states():
    client, tmp, _ = _make_client()
    try:
        assert client.get("/api/repositories", headers=_headers()).json() == {
            "items": [],
            "next_page_id": None,
        }
        assert client.get(
            "/api/repositories/search?query=pdo",
            headers=_headers(),
        ).json() == {"items": [], "next_page_id": None}
        assert client.get(
            "/api/git/repositories/search?provider=github&query=pdo",
            headers=_headers(),
        ).json() == {"items": [], "next_page_id": None}
        assert client.get(
            "/api/repositories/propreheto/platform-operations/branches",
            headers=_headers(),
        ).json() == {"items": [], "next_page_id": None}
        assert client.get(
            "/api/git/branches/search?provider=github&repository=propreheto/platform-operations",
            headers=_headers(),
        ).json() == {"items": [], "next_page_id": None}
        assert client.get("/api/suggested-tasks", headers=_headers()).json() == {
            "items": [],
            "next_page_id": None,
        }
        recent = client.get("/api/conversations/recent", headers=_headers()).json()
        assert recent["next_page_id"] is None
        assert isinstance(recent["items"], list)
        # local-session bootstrap ensures at least the owner's default chat session.
        assert len(recent["items"]) >= 1
    finally:
        client.close()
        tmp.cleanup()


def test_home_start_catalog_endpoints_accept_browser_session_cookie():
    client, tmp, _ = _make_client()
    try:
        login = client.post("/auth/local-session", json={})
        assert login.status_code == 200
        response = client.get("/api/git/repositories/search?provider=github&query=pdo")
        assert response.status_code == 200
        assert response.json() == {"items": [], "next_page_id": None}
        tasks = client.get("/api/suggested-tasks")
        assert tasks.status_code == 200
        assert tasks.json() == {"items": [], "next_page_id": None}
    finally:
        client.close()
        tmp.cleanup()


def test_create_conversation_persists_to_recent_conversations(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        response = client.post(
            "/api/conversations",
            json={
                **_conversation_project(),
                "repository": {
                    "name": "propreheto/platform-operations",
                    "branch": "main",
                    "gitProvider": "github",
                }
            },
            headers=_headers(),
        )

        assert response.status_code == 200
        created = response.json()
        assert not created["conversation_id"].startswith("sess_")
        assert created["status"] == "ready"
        from app.product_routes import organization_project_session_url

        workspace = _active_workspace(app_module)
        assert workspace["public_id"] != "local"
        assert created["conversation"]["selected_repository"] == "propreheto/platform-operations"
        assert created["conversation"]["selected_branch"] == "main"

        identity_store = app_module.app.state.identity_store
        chat_session = identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=created["conversation_id"],
        )
        assert chat_session is not None
        project = identity_store.get_project(
            organization_id=workspace["id"],
            project_id=chat_session["project_id"],
        )
        assert project is not None
        assert created["url"] == organization_project_session_url(
            created["conversation_id"],
            workspace["public_id"],
            project["project_public_id"],
        )
        assert chat_session["title"] == "propreheto/platform-operations"

        recent = client.get("/api/conversations/recent", headers=_headers()).json()
        assert recent["items"][0]["id"] == created["conversation_id"]
        assert created["conversation_id"] in [item["id"] for item in recent["items"]]
    finally:
        client.close()
        tmp.cleanup()


def test_scoped_create_uses_the_displayed_organization_and_project(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        store, active_org, user, _, active_project, _ = _active_project_session_scope(app_module)
        other_org = store.create_organization(name="Also authorized", created_by_user_id=user["id"])
        store.add_membership(organization_id=other_org["id"], user_id=user["id"], role="member")
        project = store.create_project(
            organization_id=other_org["id"], created_by_user_id=user["id"], name="Displayed project",
        )
        body = {"organization_public_id": other_org["public_id"], "project_id": project["project_public_id"]}
        response = client.post("/api/conversations", json=body, headers=_headers())
        assert response.status_code == 200, response.text
        room = response.json()["conversation_id"]
        assert response.json()["conversation"]["project_id"] == project["project_public_id"]
        assert store.get_chat_session_by_hash(organization_id=other_org["id"], session_hash=room)["project_id"] == project["id"]
        assert store.get_chat_session_by_hash(organization_id=active_org["id"], session_hash=room) is None

        for denied in (
            {**body, "organization_public_id": active_org["public_id"]},
            {**body, "organization_public_id": "nonexistent-org", "project_id": active_project["project_public_id"]},
        ):
            assert client.post("/api/conversations", json=denied, headers=_headers()).status_code == 404

        missing_project = client.post(
            "/api/conversations", json={"organization_public_id": other_org["public_id"]}, headers=_headers(),
        )
        assert missing_project.status_code == 422
    finally:
        client.close()
        tmp.cleanup()


def test_bound_chat_requires_a_folder_and_preserves_legacy_recent(postgres_db):
    from sqlalchemy import text

    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        _, org, _, _, project, _ = _active_project_session_scope(app_module)
        endpoint = "/api/conversations"
        payload = {"organization_public_id": org["public_id"], "project_id": project["project_public_id"]}
        legacy = client.post(endpoint, headers=_headers(), json={"projectId": project["project_public_id"]})
        assert legacy.status_code == 200, legacy.text
        room = legacy.json()["conversation_id"]
        tables = ["chat_sessions", "home_conversations", "project_sessions", "project_session_chats", "repository_attachments"]
        with postgres_db.connect() as db:
            before = [db.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() for table in tables]
        for _ in range(2):
            denied = client.post(endpoint, headers=_headers(), json={**payload, "require_project_binding": True})
            assert denied.status_code == 409
            assert denied.json()["detail"]["code"] == "pdo_repository_not_attached"
        with postgres_db.connect() as db:
            after = [db.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() for table in tables]
        assert after == before
        detail = client.get(
            f"/api/o/{org['public_id']}/projects/{project['project_public_id']}/conversations/{room}",
            headers=_headers(),
        )
        assert detail.status_code == 200 and detail.json()["id"] == room
    finally:
        client.close()
        tmp.cleanup()


def test_new_chat_rechecks_binding_inside_room_transaction(postgres_db, tmp_path, monkeypatch):
    from uuid import UUID

    from sqlalchemy import delete, func, select

    from app.stores.identity_db import ChatSession
    from app.stores.repository_catalog_db import ProjectRepositoryBinding, RepositoryAttachment

    folder = tmp_path / "bound-chat"
    folder.mkdir()
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}}, postgres_db=postgres_db,
    )
    try:
        identity, org, _, _, _, _ = _active_project_session_scope(app_module)
        created = client.post(
            f"/api/o/{org['public_id']}/projects",
            json=_reviewed_project_payload(client, org["public_id"], name="Bound chat", local_path=folder),
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        public_id = created.json()["project_id"]
        project = identity.get_project_by_public_id(organization_id=org["id"], project_public_id=public_id)
        project_id = UUID(project["id"])
        repository = app_module.app.state.repository_catalog_store
        write_room = repository.create_repository_conversation
        rooms = select(func.count()).select_from(ChatSession).where(ChatSession.project_id == project_id)
        bindings = select(func.count()).select_from(ProjectRepositoryBinding).where(ProjectRepositoryBinding.project_id == project_id)
        with postgres_db.connect() as db:
            before = db.execute(rooms).scalar_one()
            assert db.execute(bindings).scalar_one() == 1

        def after_binding_lookup(**kwargs):
            with postgres_db.begin() as db:
                # A committed detach must release the attachment that references this binding.
                attachment = db.execute(delete(RepositoryAttachment).where(RepositoryAttachment.project_id == project_id))
                assert attachment.rowcount == 1
                removed = db.execute(delete(ProjectRepositoryBinding).where(ProjectRepositoryBinding.project_id == project_id))
                assert removed.rowcount == 1
            return write_room(**kwargs)

        monkeypatch.setattr(repository, "create_repository_conversation", after_binding_lookup)
        denied = client.post(
            "/api/conversations",
            json={"organization_public_id": org["public_id"], "project_id": public_id, "require_project_binding": True},
            headers=_headers(),
        )
        assert denied.status_code == 409, denied.text
        assert denied.json()["detail"]["code"] == "pdo_repository_not_attached"
        with postgres_db.connect() as db:
            assert db.execute(rooms).scalar_one() == before
            assert db.execute(bindings).scalar_one() == 0
    finally:
        client.close()
        tmp.cleanup()


def test_update_conversation_title_syncs_identity_and_recent_index(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        created = client.post(
            "/api/conversations",
            json={**_conversation_project(), "initial_message": "Rename me later"},
            headers=_headers(),
        ).json()
        session_hash = created["conversation_id"]

        response = client.patch(
            f"/api/conversations/{session_hash}",
            json={"title": "Planning session"},
            headers=_headers(),
        )
        assert response.status_code == 200
        updated = response.json()
        assert updated["id"] == session_hash
        assert updated["title"] == "Planning session"

        identity_store = app_module.app.state.identity_store
        workspace = _active_workspace(app_module)
        chat_session = identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=session_hash,
        )
        assert chat_session is not None
        assert chat_session["title"] == "Planning session"

        recent = client.get("/api/conversations/recent", headers=_headers()).json()
        assert recent["items"][0]["title"] == "Planning session"
    finally:
        client.close()
        tmp.cleanup()


def test_recent_conversations_uses_bulk_home_metadata_lookup(postgres_db):
    client, tmp, _app_module = _make_client(postgres_db=postgres_db)
    try:
        for index in range(3):
            client.post(
                "/api/conversations",
                json={**_conversation_project(), "initial_message": f"Bulk recent chat {index}"},
                headers=_headers(),
            )

        from app.routes import home_start

        home_store = home_start._store()
        original_get_conversation = home_store.get_conversation

        def fail_per_row_lookup(*_args, **_kwargs):
            raise AssertionError(
                "recent conversations must not perform per-row home metadata lookups"
            )

        home_store.get_conversation = fail_per_row_lookup
        try:
            response = client.get("/api/conversations/recent?limit=3", headers=_headers())
        finally:
            home_store.get_conversation = original_get_conversation

        assert response.status_code == 200, response.text
        payload = response.json()
        assert len(payload["items"]) == 3
    finally:
        client.close()
        tmp.cleanup()


def test_chat_sessions_have_recent_ordering_indexes(postgres_db):
    from sqlalchemy import inspect

    indexes = {index["name"] for index in inspect(postgres_db).get_indexes("chat_sessions")}
    assert "ix_chat_sessions_workspace_updated_recent" in indexes
    assert "ix_chat_sessions_workspace_archived_recent" in indexes


def test_archived_conversations_query_returns_only_archived_sessions(postgres_db):
    client, tmp, _app_module = _make_client(postgres_db=postgres_db)
    try:
        created = client.post(
            "/api/conversations",
            json={**_conversation_project(), "initial_message": "Archive me later"},
            headers=_headers(),
        ).json()
        session_hash = created["conversation_id"]

        archive_response = client.patch(
            f"/api/conversations/{session_hash}",
            json={"archived": True},
            headers=_headers(),
        )
        assert archive_response.status_code == 200

        active = client.get("/api/conversations/recent", headers=_headers()).json()
        assert session_hash not in [item["id"] for item in active["items"]]

        archived = client.get(
            "/api/conversations/recent?archived=true",
            headers=_headers(),
        ).json()
        assert session_hash in [item["id"] for item in archived["items"]]

        restore = client.patch(
            f"/api/conversations/{session_hash}",
            json={"archived": False},
            headers=_headers(),
        )
        assert restore.status_code == 200
        active_after_restore = client.get("/api/conversations/recent", headers=_headers()).json()
        assert session_hash in [item["id"] for item in active_after_restore["items"]]
    finally:
        client.close()
        tmp.cleanup()


def test_session_child_conversation_metadata_requires_project_editor(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        from app.stores.identity_db import ProjectMembership

        identity_store, workspace, user, _parent, project, scope = (
            _active_project_session_scope(app_module)
        )
        child = client.post(
            scope,
            json={"title": "Protected child"},
            headers=_headers(),
        )
        assert child.status_code == 201, child.text
        child_hash = child.json()["chat_hash"]

        with Session(postgres_db) as db:
            membership = db.scalar(
                select(ProjectMembership).where(
                    ProjectMembership.organization_id == workspace["id"],
                    ProjectMembership.project_id == project["id"],
                    ProjectMembership.user_id == user["id"],
                )
            )
            assert membership is not None
            membership.role = "viewer"
            db.commit()

        canonical = (
            f"/api/o/{workspace['public_id']}"
            f"/projects/{project['project_public_id']}"
            f"/conversations/{child_hash}"
        )
        for path in (f"/api/conversations/{child_hash}", canonical):
            response = client.patch(
                path,
                json={"title": "Viewer mutation"},
                headers=_headers(),
            )
            assert response.status_code == 403, response.text
            assert response.json()["detail"] == "project write access denied"

        persisted = identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=child_hash,
        )
        assert persisted is not None
        assert persisted["title"] == "Protected child"
        assert persisted["archived_at"] is None
    finally:
        client.close()
        tmp.cleanup()


def test_session_child_archive_obeys_shared_open_tab_invariants(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        _identity, workspace, _user, _parent, project, scope = (
            _active_project_session_scope(app_module)
        )
        initial = client.get(scope, headers=_headers())
        assert initial.status_code == 200, initial.text
        main = next(item for item in initial.json()["items"] if item["is_main"])
        child = client.post(
            scope,
            json={"title": "Archive-safe child"},
            headers=_headers(),
        )
        assert child.status_code == 201, child.text
        child_hash = child.json()["chat_hash"]

        close_main = client.patch(
            f"{scope}/{main['chat_hash']}",
            json={"is_open": False},
            headers=_headers(),
        )
        assert close_main.status_code == 200, close_main.text

        conversation_path = (
            f"/api/o/{workspace['public_id']}"
            f"/projects/{project['project_public_id']}"
            f"/conversations/{child_hash}"
        )
        rejected = client.patch(
            conversation_path,
            json={"archived": True},
            headers=_headers(),
        )
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"]["code"] == "last_open_chat_required"

        reopen_main = client.patch(
            f"{scope}/{main['chat_hash']}",
            json={"is_open": True},
            headers=_headers(),
        )
        assert reopen_main.status_code == 200, reopen_main.text
        archived = client.patch(
            conversation_path,
            json={"archived": True},
            headers=_headers(),
        )
        assert archived.status_code == 200, archived.text
        catalog = client.get(scope, headers=_headers()).json()
        archived_child = next(
            item for item in catalog["items"] if item["chat_hash"] == child_hash
        )
        assert archived_child["is_open"] is False
        assert archived_child["archived_at"] is not None
        assert catalog["open_chat_hashes"] == [main["chat_hash"]]

        restored = client.patch(
            conversation_path,
            json={"archived": False},
            headers=_headers(),
        )
        assert restored.status_code == 200, restored.text
        restored_catalog = client.get(scope, headers=_headers()).json()
        assert restored_catalog["open_chat_hashes"] == [
            main["chat_hash"],
            child_hash,
        ]
    finally:
        client.close()
        tmp.cleanup()


def test_session_child_cannot_move_out_of_its_parent_project(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        identity, workspace, user, _parent, project, scope = (
            _active_project_session_scope(app_module)
        )
        child = client.post(
            scope,
            json={"title": "Project-owned child"},
            headers=_headers(),
        )
        assert child.status_code == 201, child.text
        child_hash = child.json()["chat_hash"]
        target = identity.create_project(
            organization_id=workspace["id"],
            created_by_user_id=user["id"],
            name="Invalid child destination",
        )

        for path in (
            f"/api/conversations/{child_hash}",
            (
                f"/api/o/{workspace['public_id']}"
                f"/projects/{project['project_public_id']}"
                f"/conversations/{child_hash}"
            ),
        ):
            rejected = client.patch(
                path,
                json={"project_id": target["project_public_id"]},
                headers=_headers(),
            )
            assert rejected.status_code == 409, rejected.text
            assert rejected.json()["detail"]["code"] == "session_chat_project_owned"

        persisted = identity.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=child_hash,
        )
        assert persisted is not None
        assert persisted["project_id"] == project["id"]
        catalog = client.get(scope, headers=_headers())
        assert catalog.status_code == 200, catalog.text
        assert child_hash in {
            item["chat_hash"] for item in catalog.json()["items"]
        }
    finally:
        client.close()
        tmp.cleanup()


def test_archived_conversation_cannot_materialize_an_empty_project_session(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        created = client.post(
            "/api/conversations",
            json={**_conversation_project(), "initial_message": "Archive before opening tabs"},
            headers=_headers(),
        )
        assert created.status_code == 200, created.text
        session_hash = created.json()["conversation_id"]
        archived = client.patch(
            f"/api/conversations/{session_hash}",
            json={"archived": True},
            headers=_headers(),
        )
        assert archived.status_code == 200, archived.text

        identity = app_module.app.state.identity_store
        workspace = _active_workspace(app_module)
        chat_session = identity.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=session_hash,
        )
        assert chat_session is not None
        project = identity.get_project(
            organization_id=workspace["id"],
            project_id=chat_session["project_id"],
        )
        assert project is not None
        scope = (
            f"/api/o/{workspace['public_id']}"
            f"/projects/{project['project_public_id']}"
            f"/sessions/{session_hash}/chats"
        )
        rejected = client.get(scope, headers=_headers())
        assert rejected.status_code == 404, rejected.text
        assert app_module.app.state.session_chat_store.ensure_project_session(
            organization_id=workspace["id"],
            project_id=project["id"],
            session_hash=session_hash,
        ) is None
    finally:
        client.close()
        tmp.cleanup()


def test_recent_history_lists_parent_session_not_child_as_parent(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        _identity, workspace, _user, parent, project, scope = (
            _active_project_session_scope(app_module)
        )
        child = client.post(
            scope,
            json={"title": "History child"},
            headers=_headers(),
        )
        assert child.status_code == 201, child.text
        child_hash = child.json()["chat_hash"]

        recent = client.get(
            (
                f"/api/o/{workspace['public_id']}"
                f"/projects/{project['project_public_id']}"
                "/conversations/recent?limit=50"
            ),
            headers=_headers(),
        )
        assert recent.status_code == 200, recent.text
        recent_ids = {item["id"] for item in recent.json()["items"]}
        assert parent["session_hash"] in recent_ids
        assert child_hash not in recent_ids

        child_as_parent = client.get(
            (
                f"/api/o/{workspace['public_id']}"
                f"/projects/{project['project_public_id']}"
                f"/sessions/{child_hash}/chats"
            ),
            headers=_headers(),
        )
        assert child_as_parent.status_code == 404, child_as_parent.text
        assert client.get(scope, headers=_headers()).status_code == 200
    finally:
        client.close()
        tmp.cleanup()


def test_first_session_materialization_waits_for_chat_project_lock(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        import threading
        import uuid
        from concurrent.futures import ThreadPoolExecutor

        from sqlalchemy import event, select
        from sqlalchemy.orm import Session

        from app.stores.identity_db import ChatSession
        from app.stores.session_chats_db import ProjectSessionChat

        created = client.post(
            "/api/conversations",
            json={**_conversation_project(), "initial_message": "Race first session materialization"},
            headers=_headers(),
        )
        assert created.status_code == 200, created.text
        session_hash = created.json()["conversation_id"]
        identity = app_module.app.state.identity_store
        workspace = _active_workspace(app_module)
        user = _active_user(app_module)
        chat_session = identity.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=session_hash,
        )
        assert chat_session is not None
        source_project_id = chat_session["project_id"]
        target = identity.create_project(
            organization_id=workspace["id"],
            created_by_user_id=user["id"],
            name="Concurrent move target",
        )
        query_attempted = threading.Event()
        worker_thread_id: dict[str, int] = {}

        def observe_lock_query(_conn, _cursor, statement, _params, _context, _many):
            normalized = " ".join(str(statement).lower().split())
            if (
                threading.get_ident() == worker_thread_id.get("value")
                and "from chat_sessions" in normalized
                and "for update" in normalized
            ):
                query_attempted.set()

        def materialize():
            worker_thread_id["value"] = threading.get_ident()
            return app_module.app.state.session_chat_store.ensure_project_session(
                organization_id=workspace["id"],
                project_id=source_project_id,
                session_hash=session_hash,
            )

        session_chat_engine = app_module.app.state.session_chat_store._engine
        event.listen(session_chat_engine, "before_cursor_execute", observe_lock_query)
        try:
            # Exit the database session before the executor. If an assertion
            # fails while the worker is waiting on this row lock, releasing the
            # transaction lets the worker finish instead of making executor
            # shutdown wait forever on the still-held lock.
            with ThreadPoolExecutor(max_workers=1) as pool, Session(postgres_db) as db:
                locked_chat = db.scalar(
                    select(ChatSession)
                    .where(ChatSession.id == uuid.UUID(chat_session["id"]))
                    .with_for_update()
                )
                assert locked_chat is not None
                future = pool.submit(materialize)
                assert query_attempted.wait(timeout=5)
                threading.Event().wait(0.2)
                assert not future.done(), "materialization did not wait for ChatSession lock"
                locked_chat.project_id = uuid.UUID(target["id"])
                db.commit()
                assert future.result(timeout=5) is None
        finally:
            event.remove(session_chat_engine, "before_cursor_execute", observe_lock_query)

        with Session(postgres_db) as db:
            membership = db.scalar(
                select(ProjectSessionChat.id).where(
                    ProjectSessionChat.chat_session_id == uuid.UUID(chat_session["id"])
                )
            )
            assert membership is None
    finally:
        client.close()
        tmp.cleanup()


def test_archive_and_first_session_adoption_share_one_chat_lock(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        import threading
        import uuid
        from concurrent.futures import ThreadPoolExecutor

        import pytest
        from sqlalchemy import event, select
        from sqlalchemy.orm import Session

        from app.stores.identity_db import ChatSession
        from app.stores.session_chats_db import (
            ProjectSessionChat,
            SessionChatError,
            SqlAlchemySessionChatStore,
        )

        identity = app_module.app.state.identity_store
        workspace = _active_workspace(app_module)
        user = _active_user(app_module)
        primary = identity.get_primary_chat_session(
            organization_id=workspace["id"],
            user_id=user["id"],
        )
        assert primary is not None
        project_id = primary["project_id"]

        def create_standalone(title):
            return identity.create_chat_session(
                organization_id=workspace["id"],
                project_id=project_id,
                created_by_user_id=user["id"],
                title=title,
                mode="scratch",
            )

        def run_with_first_chat_lock(first_operation, second_operation):
            first_locked = threading.Event()
            release_first = threading.Event()
            second_attempted = threading.Event()
            thread_roles: dict[int, str] = {}
            first_lock_observed = False

            def is_chat_lock(statement):
                normalized = " ".join(str(statement).lower().split())
                return "from chat_sessions" in normalized and "for update" in normalized

            def before_cursor(_conn, _cursor, statement, _params, _context, _many):
                if (
                    thread_roles.get(threading.get_ident()) == "second"
                    and is_chat_lock(statement)
                ):
                    second_attempted.set()

            def after_cursor(_conn, _cursor, statement, _params, _context, _many):
                nonlocal first_lock_observed
                if (
                    not first_lock_observed
                    and thread_roles.get(threading.get_ident()) == "first"
                    and is_chat_lock(statement)
                ):
                    first_lock_observed = True
                    first_locked.set()
                    if not release_first.wait(timeout=5):
                        raise AssertionError("timed out while holding the first ChatSession lock")

            def invoke(role, operation):
                thread_roles[threading.get_ident()] = role
                return operation()

            event.listen(postgres_db, "before_cursor_execute", before_cursor)
            event.listen(postgres_db, "after_cursor_execute", after_cursor)
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first_future = pool.submit(invoke, "first", first_operation)
                    assert first_locked.wait(timeout=5)
                    second_future = pool.submit(invoke, "second", second_operation)
                    assert second_attempted.wait(timeout=5)
                    threading.Event().wait(0.2)
                    assert not second_future.done(), "second operation bypassed the chat lock"
                    release_first.set()
                    first_result = first_future.result(timeout=5)
                    try:
                        second_result = second_future.result(timeout=5)
                    except Exception as exc:  # asserted by the adoption-first case below
                        second_result = exc
                    return first_result, second_result
            finally:
                release_first.set()
                event.remove(postgres_db, "before_cursor_execute", before_cursor)
                event.remove(postgres_db, "after_cursor_execute", after_cursor)

        archive_first = create_standalone("Archive wins")
        archive_store = SqlAlchemySessionChatStore(postgres_db)
        adoption_store = SqlAlchemySessionChatStore(postgres_db)
        archived, adoption = run_with_first_chat_lock(
            lambda: archive_store.update_chat_session_metadata(
                organization_id=workspace["id"],
                project_id=project_id,
                chat_session_hash=archive_first["session_hash"],
                archived=True,
            ),
            lambda: adoption_store.ensure_project_session(
                organization_id=workspace["id"],
                project_id=project_id,
                session_hash=archive_first["session_hash"],
            ),
        )
        assert archived is not None and archived["archived_at"] is not None
        assert adoption is None

        adoption_first = create_standalone("Adoption wins")
        adoption_store = SqlAlchemySessionChatStore(postgres_db)
        archive_store = SqlAlchemySessionChatStore(postgres_db)
        adopted, archive_error = run_with_first_chat_lock(
            lambda: adoption_store.ensure_project_session(
                organization_id=workspace["id"],
                project_id=project_id,
                session_hash=adoption_first["session_hash"],
            ),
            lambda: archive_store.update_chat_session_metadata(
                organization_id=workspace["id"],
                project_id=project_id,
                chat_session_hash=adoption_first["session_hash"],
                archived=True,
            ),
        )
        assert adopted is not None
        with pytest.raises(SessionChatError, match="at least one chat open"):
            raise archive_error

        with Session(postgres_db) as db:
            archive_first_membership = db.scalar(
                select(ProjectSessionChat.id).where(
                    ProjectSessionChat.chat_session_id == uuid.UUID(archive_first["id"])
                )
            )
            adopted_row = db.scalar(
                select(ProjectSessionChat).where(
                    ProjectSessionChat.chat_session_id == uuid.UUID(adoption_first["id"])
                )
            )
            adopted_chat = db.scalar(
                select(ChatSession).where(ChatSession.id == uuid.UUID(adoption_first["id"]))
            )
            assert archive_first_membership is None
            assert adopted_row is not None and adopted_row.is_open is True
            assert adopted_chat is not None and adopted_chat.archived_at is None
    finally:
        client.close()
        tmp.cleanup()


def test_recent_orders_chat_with_new_message_first(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        created_a = client.post(
            "/api/conversations",
            json={**_conversation_project(), "initial_message": "Chat A seed"},
            headers=_headers(),
        ).json()
        created_b = client.post(
            "/api/conversations",
            json={**_conversation_project(), "initial_message": "Chat B seed"},
            headers=_headers(),
        ).json()
        hash_a = created_a["conversation_id"]
        hash_b = created_b["conversation_id"]

        recent_before = client.get("/api/conversations/recent?limit=10", headers=_headers()).json()
        assert recent_before["items"][0]["id"] == hash_b

        identity_store = app_module.app.state.identity_store
        workspace = _active_workspace(app_module)
        chat_a = identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=hash_a,
        )
        app_module.store.add(chat_a["id"], "user", "New activity in A", channel="general")

        recent_after = client.get("/api/conversations/recent?limit=10", headers=_headers()).json()
        assert recent_after["items"][0]["id"] == hash_a
    finally:
        client.close()
        tmp.cleanup()


def test_recent_conversations_pagination_returns_next_page_id(postgres_db):
    client, tmp, _ = _make_client(postgres_db=postgres_db)
    try:
        created_ids: list[str] = []
        for index in range(12):
            created = client.post(
                "/api/conversations",
                json={**_conversation_project(), "initial_message": f"Pagination chat {index}"},
                headers=_headers(),
            ).json()
            created_ids.append(created["conversation_id"])

        page_one = client.get("/api/conversations/recent?limit=5", headers=_headers()).json()
        assert len(page_one["items"]) == 5
        assert page_one["next_page_id"]

        page_two = client.get(
            f"/api/conversations/recent?limit=5&page_id={page_one['next_page_id']}",
            headers=_headers(),
        ).json()
        assert len(page_two["items"]) == 5
        assert {item["id"] for item in page_one["items"]}.isdisjoint(
            {item["id"] for item in page_two["items"]}
        )
    finally:
        client.close()
        tmp.cleanup()


def test_recent_conversation_url_recovers_identity_only_chat_session(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        import conftest

        identity_store = app_module.app.state.identity_store
        session = identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
        user = identity_store.get_user(session["user_id"])
        workspace = identity_store.active_organization_for_session(session, user_id=user["id"])
        project = identity_store.list_projects(organization_id=workspace["id"])[0]
        chat_session = identity_store.create_chat_session(
            organization_id=workspace["id"],
            created_by_user_id=user["id"],
            project_id=project["id"],
            title="Identity only session",
            mode="scratch",
        )

        recent = client.get("/api/conversations/recent", headers=_headers()).json()
        item = next(
            entry for entry in recent["items"] if entry["id"] == chat_session["session_hash"]
        )

        from app.product_routes import organization_project_session_url

        assert item["url"] == organization_project_session_url(
            chat_session["session_hash"],
            workspace["public_id"],
            item["project_id"],
        )
    finally:
        client.close()
        tmp.cleanup()


def test_recent_conversation_url_uses_current_workspace_after_public_id_repair(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        created = client.post(
            "/api/conversations",
            json={**_conversation_project(), "initial_message": "Stale URL must be repaired"},
            headers=_headers(),
        ).json()
        identity_store = app_module.app.state.identity_store
        original_workspace = _active_workspace(app_module)
        assert original_workspace["public_id"] != "local"
        repaired_workspace = identity_store.reissue_organization_public_id(
            organization_id=original_workspace["id"],
        )

        recent = client.get("/api/conversations/recent", headers=_headers()).json()
        item = next(entry for entry in recent["items"] if entry["id"] == created["conversation_id"])

        from app.product_routes import organization_project_session_url

        assert item["url"] == organization_project_session_url(
            created["conversation_id"],
            repaired_workspace["public_id"],
            item["project_id"],
        )
        assert original_workspace["public_id"] not in item["url"]
    finally:
        client.close()
        tmp.cleanup()


def test_create_conversation_persists_initial_message_to_chat_session(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        response = client.post(
            "/api/conversations",
            json={**_conversation_project(), "initial_message": "Ship session scope foundation"},
            headers=_headers(),
        )
        assert response.status_code == 200
        created = response.json()
        identity_store = app_module.app.state.identity_store
        workspace = _active_workspace(app_module)
        chat_session = identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=created["conversation_id"],
        )
        messages = app_module.store.get_recent(chat_session["id"], count=10)
        assert len(messages) == 1
        assert messages[0]["sender"] == "user"
        assert messages[0]["text"] == "Ship session scope foundation"
    finally:
        client.close()
        tmp.cleanup()


def test_home_start_cloud_repository_list_does_not_use_configured_local_roots(tmp_path):
    if shutil.which("git") is None:
        return

    workspace = tmp_path / "workspace"
    repo = workspace / "sample"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "checkout", "-b", "main"], cwd=repo, check=True, capture_output=True, text=True
    )

    client, tmp, _ = _make_client({"home": {"local_repository_roots": [str(workspace)]}})
    try:
        repositories = client.get("/api/repositories", headers=_headers()).json()
        assert repositories == {"items": [], "next_page_id": None}

        search = client.get("/api/repositories/search?query=sample", headers=_headers()).json()
        assert search == {"items": [], "next_page_id": None}

        branches = client.get(
            "/api/repositories/local/sample/branches",
            headers=_headers(),
        ).json()
        assert branches == {"items": [], "next_page_id": None}
    finally:
        client.close()
        tmp.cleanup()


def test_open_repository_cloud_endpoints_do_not_surface_local_repositories(tmp_path):
    if shutil.which("git") is None:
        return

    workspace = tmp_path / "workspace"
    repo = workspace / "sample"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "checkout", "-b", "main"], cwd=repo, check=True, capture_output=True, text=True
    )

    client, tmp, _ = _make_client({"home": {"local_repository_roots": [str(workspace)]}})
    try:
        assert client.get(
            "/api/git/repositories/search?provider=github",
            headers=_headers(),
        ).json() == {"items": [], "next_page_id": None}
        assert client.get(
            "/api/git/branches/search?provider=github&repository=local/sample",
            headers=_headers(),
        ).json() == {"items": [], "next_page_id": None}
    finally:
        client.close()
        tmp.cleanup()


def test_open_repository_cloud_endpoints_filter_by_provider(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        workspace = _active_workspace(app_module)
        _seed_cloud_repositories(postgres_db, organization_id=workspace["id"])

        repositories = client.get(
            "/api/git/repositories/search?provider=github&query=platform",
            headers=_headers(),
        ).json()
        assert repositories == {
            "items": [
                {
                    "id": "github:propreheto/platform-operations",
                    "full_name": "propreheto/platform-operations",
                    "git_provider": "github",
                    "is_public": False,
                    "main_branch": "main",
                }
            ],
            "next_page_id": None,
        }

        branches = client.get(
            "/api/git/branches/search?provider=github&repository=propreheto/platform-operations",
            headers=_headers(),
        ).json()
        assert branches == {
            "items": [
                {
                    "name": "main",
                    "commit_sha": "abc123",
                    "protected": True,
                    "last_push_date": "2026-06-11T00:00:00Z",
                }
            ],
            "next_page_id": None,
        }
    finally:
        client.close()
        tmp.cleanup()


def test_open_repository_catalog_is_scoped_to_active_workspace(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        other_workspace = _create_other_workspace(app_module)
        _seed_cloud_repositories(postgres_db, organization_id=other_workspace["id"])

        repositories = client.get(
            "/api/git/repositories/search?provider=github&query=pdo",
            headers=_headers(),
        )
        assert repositories.status_code == 200
        assert repositories.json() == {"items": [], "next_page_id": None}

        branches = client.get(
            "/api/git/branches/search?provider=github&repository=propreheto/platform-operations",
            headers=_headers(),
        )
        assert branches.status_code == 200
        assert branches.json() == {"items": [], "next_page_id": None}
    finally:
        client.close()
        tmp.cleanup()


def test_recent_conversation_ignores_other_workspace_home_metadata(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        from app.stores.home_start_db import HomeConversation

        identity_store = app_module.app.state.identity_store
        user = _active_user(app_module)
        active_workspace = _active_workspace(app_module)
        other_workspace = _create_other_workspace(app_module)
        project = identity_store.create_project(
            organization_id=active_workspace["id"],
            created_by_user_id=user["id"],
            name="Active workspace project",
        )
        chat_session = identity_store.create_chat_session(
            organization_id=active_workspace["id"],
            created_by_user_id=user["id"],
            project_id=project["id"],
            title="Active workspace title",
            mode="scratch",
        )

        with postgres_db.begin() as conn:
            from sqlalchemy.orm import Session

            session = Session(bind=conn)
            session.add(
                HomeConversation(
                    organization_id=other_workspace["id"],
                    uid=chat_session["session_hash"],
                    title="Wrong workspace title",
                    selected_repository="wrong/repo",
                    selected_branch="wrong-branch",
                    git_provider="github",
                    status="ready",
                    url="/w/wrong/chat/wrong",
                    suggested_task_json="{}",
                    initial_message="",
                    created_at="2026-06-11T00:00:00Z",
                    updated_at="2026-06-11T00:00:00Z",
                )
            )
            session.commit()

        recent = client.get("/api/conversations/recent", headers=_headers())
        assert recent.status_code == 200
        item = next(
            entry for entry in recent.json()["items"] if entry["id"] == chat_session["session_hash"]
        )
        assert item["title"] == "Active workspace title"
        assert item["selected_repository"] is None
        assert item["selected_branch"] is None
    finally:
        client.close()
        tmp.cleanup()


def test_create_conversation_rejects_invalid_manual_repository_path(postgres_db):
    client, tmp, _app_module = _make_client(postgres_db=postgres_db)
    try:
        response = client.post(
            "/api/conversations",
            json={
                **_conversation_project(),
                "repository": {
                    "name": "https://github.com/propreheto/platform-operations",
                    "branch": "main",
                    "gitProvider": "github",
                }
            },
            headers=_headers(),
        )

        assert response.status_code == 400
        assert "repository" in response.json()["detail"].lower()
    finally:
        client.close()
        tmp.cleanup()


def test_create_conversation_rejects_invalid_manual_branch(postgres_db):
    client, tmp, _app_module = _make_client(postgres_db=postgres_db)
    try:
        response = client.post(
            "/api/conversations",
            json={
                **_conversation_project(),
                "repository": {
                    "name": "propreheto/platform-operations",
                    "branch": "feature branch",
                    "gitProvider": "github",
                }
            },
            headers=_headers(),
        )

        assert response.status_code == 400
        assert "branch" in response.json()["detail"].lower()
    finally:
        client.close()
        tmp.cleanup()


def test_create_conversation_rejects_catalog_branch_mismatch(postgres_db):
    client, tmp, app_module = _make_client(postgres_db=postgres_db)
    try:
        workspace = _active_workspace(app_module)
        _seed_cloud_repositories(postgres_db, organization_id=workspace["id"])

        response = client.post(
            "/api/conversations",
            json={
                **_conversation_project(),
                "repository": {
                    "name": "propreheto/platform-operations",
                    "branch": "does-not-exist",
                    "gitProvider": "github",
                }
            },
            headers=_headers(),
        )

        assert response.status_code == 400
        assert "branch" in response.json()["detail"].lower()
    finally:
        client.close()
        tmp.cleanup()


def test_home_start_sqlalchemy_store_and_migration_exist(postgres_db, tmp_path):
    from app.stores.factory import create_home_start_store
    from app.stores.home_start_db import SqlAlchemyHomeStartStore
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from tests.postgres_support import postgres_database_config

    migration_dir = ROOT / "migrations" / "versions"
    assert any(
        path.name.endswith("_create_home_start_tables.py") for path in migration_dir.iterdir()
    )
    assert (migration_dir / "20260804_0031_platform_repositories_and_attachments.py").is_file()

    identity_store = SqlAlchemyIdentityStore(postgres_db)
    user = identity_store.create_user(email="owner@example.com", display_name="Owner")
    workspace = identity_store.create_organization(
        name="Local",
        created_by_user_id=user["id"],
        public_id="local",
    )
    identity_store.add_membership(organization_id=workspace["id"], user_id=user["id"], role="owner")

    project = identity_store.create_project(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        name="Home start project",
    )

    store = create_home_start_store(
        postgres_database_config(),
        str(tmp_path / "home-start.json"),
    )

    assert isinstance(store, SqlAlchemyHomeStartStore)
    created = store.create_conversation(
        identity_store=identity_store,
        organization_id=workspace["id"],
        organization_public_id=workspace["public_id"],
        user_id=user["id"],
        project_id=project["id"],
        repository={
            "name": "propreheto/platform-operations",
            "branch": "main",
            "gitProvider": "github",
        },
    )
    assert not created["id"].startswith("sess_")
    from app.product_routes import organization_project_session_url

    assert created["url"] == organization_project_session_url(
        created["id"],
        "local",
        created["project_id"],
    )
    assert created["selected_repository"] == "propreheto/platform-operations"
    assert store.list_recent_conversations()["items"][0]["id"] == created["id"]
    assert (
        identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=created["id"],
        )
        is not None
    )


def test_local_repository_catalog_is_local_runtime_only(postgres_db, tmp_path):
    repository = _init_local_git_repository(tmp_path / "sample")
    client, tmp, _app_module = _make_client(
        {
            "home": {"local_repository_roots": [str(repository)]},
        },
        postgres_db=postgres_db,
    )
    try:
        # The session on this machine is the proof; another host is not the
        # local runtime and must not read the host repository catalog.
        remote = TestClient(client.app, client=("203.0.113.11", 45000))
        try:
            response = remote.get(
                "/api/local-runtime/local-repositories",
                headers=_headers(),
            )
            assert response.status_code == 403
        finally:
            remote.close()
    finally:
        client.close()
        tmp.cleanup()


def test_local_repository_catalog_discovers_and_persists_configured_git_roots(
    postgres_db,
    tmp_path,
):
    repository = _init_local_git_repository(tmp_path / "sample")
    (repository / ".pdo").mkdir()
    client, tmp, app_module = _make_client(
        {
            "home": {"local_repository_roots": [str(repository)]},
            "platform_operator": {"allowed_emails": ["owner@local.pdo"]},
        },
        postgres_db=postgres_db,
    )
    try:
        response = client.get(
            "/api/local-runtime/local-repositories",
            headers=_headers(),
        )
        assert response.status_code == 200
        body = response.json()
        assert body["next_page_id"] is None
        assert len(body["items"]) == 1
        item = body["items"][0]
        assert item["id"].startswith("prep_")
        assert item == {
            "id": item["id"],
            "name": "sample",
            "path": str(repository),
            "branch": "main",
            "is_git": True,
            "status": "ready",
            "continuity_initialized": False,
            "continuity_status": "uninitialized",
            "continuity_agent_count": 0,
            "continuity_error_code": None,
            "available": True,
            "registered": False,
        }

        repeated = client.get(
            "/api/local-runtime/local-repositories",
            headers=_headers(),
        ).json()
        assert repeated["items"][0]["id"] == item["id"]

        from app.stores.repository_catalog_db import PlatformRepository
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        workspace = _active_workspace(app_module)
        with Session(postgres_db) as session:
            rows = session.scalars(
                select(PlatformRepository).where(
                    PlatformRepository.organization_id == workspace["id"],
                )
            ).all()
        assert rows == []
    finally:
        client.close()
        tmp.cleanup()


def test_register_local_repository_and_open_repository_bound_room(postgres_db, tmp_path):
    repository = _init_local_git_repository(tmp_path / "client-work")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(repository)},
            headers=_headers(),
        )
        assert registered.status_code == 201
        local_repository = registered.json()
        assert local_repository["name"] == "client-work"
        assert local_repository["path"] == str(repository)
        assert local_repository["branch"] == "main"
        assert local_repository["registered"] is True

        duplicate = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(repository)},
            headers=_headers(),
        )
        assert duplicate.status_code == 201
        assert duplicate.json()["id"] == local_repository["id"]

        opened = client.post(
            f"/api/local-runtime/local-repositories/{local_repository['id']}/conversations",
            headers=_headers(),
        )
        assert opened.status_code == 200
        conversation = opened.json()["conversation"]
        assert conversation["title"] == "client-work"
        assert conversation["selected_repository"] == local_repository["id"]
        assert conversation["selected_branch"] == "main"
        assert conversation["git_provider"] == "local"
        assert str(repository) not in opened.text
        assert (repository / ".pdo/manifest.json").is_file()
        assert (repository / ".pdo/fleet.json").is_file()
        assert (repository / ".pdo/customizations").is_dir()
        assert not (repository / ".pdo/Invoke-PdoAgent.ps1").exists()
        refreshed_catalog = client.get(
            "/api/local-runtime/local-repositories",
            headers=_headers(),
        )
        assert refreshed_catalog.status_code == 200, refreshed_catalog.text
        refreshed_repository = next(
            item
            for item in refreshed_catalog.json()["items"]
            if item["id"] == local_repository["id"]
        )
        assert refreshed_repository["continuity_status"] == "ready"
        assert refreshed_repository["continuity_initialized"] is True
        assert refreshed_repository["continuity_agent_count"] == 0

        fetched = client.get(
            f"/api/conversations/{conversation['id']}",
            headers=_headers(),
        )
        assert fetched.status_code == 200
        assert fetched.json()["selected_repository"] == local_repository["id"]
        assert fetched.json()["git_provider"] == "local"
        assert str(repository) not in fetched.text

        ordinary_catalog = client.get(
            "/api/repositories?provider=local",
            headers=_headers(),
        )
        assert ordinary_catalog.status_code == 200
        assert ordinary_catalog.json()["items"] == []

        workspace = _active_workspace(app_module)
        chat_session = app_module.app.state.identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=conversation["id"],
        )
        assert chat_session is not None
        assert chat_session["title"] == "client-work"

        from app.stores.repository_catalog_db import PlatformRepository, RepositoryAttachment
        from sqlalchemy import select
        from sqlalchemy.orm import Session
        import uuid

        with Session(postgres_db) as session:
            attachment = session.scalar(
                select(RepositoryAttachment).where(
                    RepositoryAttachment.chat_session_id == uuid.UUID(chat_session["id"]),
                )
            )
            assert attachment is not None
            attached_repository = session.get(PlatformRepository, attachment.repository_id)
            assert attached_repository is not None
            assert attached_repository.public_id == local_repository["id"]
            assert attached_repository.pdo_schema_version == 1
    finally:
        client.close()
        tmp.cleanup()


def test_project_scoped_repository_attach_is_idempotent_and_listed(postgres_db, tmp_path):
    repository = _init_local_git_repository(tmp_path / "project-bound")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        workspace = _active_workspace(app_module)
        created = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Project Bound",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        project = created.json()

        registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(repository)},
            headers=_headers(),
        )
        assert registered.status_code == 201, registered.text
        repository_id = registered.json()["id"]
        attach_path = (
            f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
            f"/local-repositories/{repository_id}/conversations"
        )

        attached = client.post(attach_path, headers=_headers())
        assert attached.status_code == 200, attached.text
        conversation = attached.json()["conversation"]
        assert conversation["project_id"] == project["project_id"]
        assert conversation["selected_repository"] == repository_id
        assert f"/o/{workspace['public_id']}/p/{project['project_id']}/" in conversation["url"]

        canonical_conversation_path = (
            f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
            f"/conversations/{conversation['id']}"
        )
        canonical_read = client.get(canonical_conversation_path, headers=_headers())
        assert canonical_read.status_code == 200, canonical_read.text
        canonical_rename = client.patch(
            canonical_conversation_path,
            json={"title": "Canonical project conversation"},
            headers=_headers(),
        )
        assert canonical_rename.status_code == 200, canonical_rename.text
        assert canonical_rename.json()["title"] == "Canonical project conversation"

        initial_chat_session = app_module.app.state.identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=conversation["id"],
        )
        assert initial_chat_session is not None

        import uuid

        from app.stores.repository_catalog_db import RepositoryAttachment
        from app.stores.session_chats_db import ProjectSession
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        with Session(postgres_db) as session:
            initial_project_session = session.scalar(
                select(ProjectSession).where(
                    ProjectSession.organization_id == uuid.UUID(workspace["id"]),
                    ProjectSession.project_id == uuid.UUID(initial_chat_session["project_id"]),
                    ProjectSession.session_hash == conversation["id"],
                )
            )
        assert initial_project_session is not None
        session_root = repository / ".pdo" / "sessions" / str(initial_project_session.id)
        assert session_root.is_dir()
        shutil.rmtree(repository / ".pdo" / "sessions")

        other_project_root = _init_local_git_repository(tmp_path / "other-project")
        other_project = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Other Project",
                local_path=other_project_root,
            ),
            headers=_headers(),
        )
        assert other_project.status_code == 201, other_project.text
        repository_reuse = client.post(
            (
                f"/api/o/{workspace['public_id']}/projects/"
                f"{other_project.json()['project_id']}"
                f"/local-repositories/{repository_id}/conversations"
            ),
            headers=_headers(),
        )
        assert repository_reuse.status_code == 409, repository_reuse.text
        assert repository_reuse.json()["detail"] == {
            "code": "repository_owned_by_another_project",
            "message": "The selected folder is already bound to another project.",
        }
        wrong_project_read = client.get(
            (
                f"/api/o/{workspace['public_id']}/projects/"
                f"{other_project.json()['project_id']}/conversations/{conversation['id']}"
            ),
            headers=_headers(),
        )
        assert wrong_project_read.status_code == 404

        repeated = client.post(attach_path, headers=_headers())
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["conversation_id"] == conversation["id"]
        reconstructed = session_root / "session.json"
        assert reconstructed.is_file()
        session_manifest = json.loads(reconstructed.read_text(encoding="utf-8"))
        assert session_manifest["project_session_id"] == str(initial_project_session.id)
        reconstructed_chat_root = (
            session_root / "chats" / session_manifest["main_chat_id"]
        )
        assert (reconstructed_chat_root / "chat.json").is_file()
        assert (reconstructed_chat_root / "artifacts").is_dir()
        assert list((reconstructed_chat_root / "artifacts").iterdir()) == []
        assert {item.name for item in reconstructed_chat_root.iterdir()} == {
            "artifacts",
            "chat.json",
        }

        new_session = client.post(
            "/api/conversations",
            json={"project_id": project["project_id"]},
            headers=_headers(),
        )
        assert new_session.status_code == 200, new_session.text
        new_conversation = new_session.json()["conversation"]
        assert new_conversation["id"] != conversation["id"]
        assert new_conversation["selected_repository"] == repository_id
        assert new_conversation["git_provider"] == "local"

        new_chat_session = app_module.app.state.identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=new_conversation["id"],
        )
        assert new_chat_session is not None
        with Session(postgres_db) as session:
            new_attachment = session.scalar(
                select(RepositoryAttachment).where(
                    RepositoryAttachment.chat_session_id
                    == uuid.UUID(new_chat_session["id"]),
                )
            )
            assert new_attachment is not None
            assert new_attachment.state == "active"

        other_repository = _init_local_git_repository(tmp_path / "other-project-bound")
        other_registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(other_repository)},
            headers=_headers(),
        )
        assert other_registered.status_code == 201, other_registered.text
        conflicting_attach = client.post(
            (
                f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
                f"/local-repositories/{other_registered.json()['id']}/conversations"
            ),
            headers=_headers(),
        )
        assert conflicting_attach.status_code == 409, conflicting_attach.text
        assert conflicting_attach.json()["detail"] == {
            "code": "project_repository_copy_conflict",
            "message": (
                "This project is already available from its current folder. "
                "Open that folder instead of reconnecting a copy."
            ),
        }

        projects = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert projects.status_code == 200, projects.text
        listed = next(
            item for item in projects.json()["items"] if item["project_id"] == project["project_id"]
        )
        assert listed["local_path"] == str(repository)
        assert listed["chat_count"] == 2

        # local_path is host state. The local runtime is the authority that may
        # see it, so a cloud caller on another host must never receive it.
        remote = TestClient(client.app, client=("203.0.113.7", 45000))
        try:
            remote_projects = remote.get(
                f"/api/o/{workspace['public_id']}/projects",
                headers=_headers(),
            )
            assert remote_projects.status_code == 200, remote_projects.text
            remote_project = next(
                item
                for item in remote_projects.json()["items"]
                if item["project_id"] == project["project_id"]
            )
            assert remote_project["local_path"] is None
            assert remote_project["pdo"]["status"] == "ready"
            assert remote_project["pdo"]["initialized"] is True

            remote_room = remote.get(canonical_conversation_path, headers=_headers())
            assert remote_room.status_code == 200, remote_room.text

            remote_initialize = remote.post(
                (
                    f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
                    "/initialize"
                ),
                headers=_headers(),
            )
            assert remote_initialize.status_code == 403, remote_initialize.text
            assert (
                remote_initialize.json()["detail"]
                == "project filesystem control requires the loopback runtime"
            )
        finally:
            remote.close()
    finally:
        client.close()
        tmp.cleanup()


def test_project_recovery_relocates_only_an_unavailable_same_identity_folder(
    postgres_db,
    tmp_path,
):
    repository = _init_local_git_repository(tmp_path / "project-before-move")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        import uuid

        from app.pdo_repository import ensure_pdo_repository
        from app.stores.repository_catalog_db import (
            PlatformRepository,
            ProjectRepositoryBinding,
            RepositoryAttachment,
        )
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        workspace = _active_workspace(app_module)
        created = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Moved Project",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        project = created.json()
        stored_project = app_module.app.state.identity_store.get_project_by_public_id(
            organization_id=workspace["id"],
            project_public_id=project["project_id"],
        )
        assert stored_project is not None
        project_uuid = uuid.UUID(stored_project["id"])

        registered_before = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(repository)},
            headers=_headers(),
        )
        assert registered_before.status_code == 201, registered_before.text
        original_repository_public_id = registered_before.json()["id"]

        with Session(postgres_db) as session:
            binding_before = session.scalar(
                select(ProjectRepositoryBinding).where(
                    ProjectRepositoryBinding.organization_id == workspace["id"],
                    ProjectRepositoryBinding.project_id == project_uuid,
                )
            )
            assert binding_before is not None
            original_repository_id = binding_before.repository_id
            attachment_ids_before = frozenset(
                session.scalars(
                    select(RepositoryAttachment.id).where(
                        RepositoryAttachment.organization_id == workspace["id"],
                        RepositoryAttachment.project_id == project_uuid,
                    )
                ).all()
            )
        assert attachment_ids_before

        relocated = repository.with_name("project-after-move")
        repository.rename(relocated)
        relocated = relocated.resolve()

        unavailable = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert unavailable.status_code == 200, unavailable.text
        unavailable_project = next(
            item
            for item in unavailable.json()["items"]
            if item["project_id"] == project["project_id"]
        )
        assert unavailable_project["local_path"] == str(repository)
        assert unavailable_project["pdo"] == {
            "status": "unavailable",
            "initialized": False,
            "schema_version": None,
            "agent_count": 0,
            "error_code": "pdo_repository_unavailable",
        }

        # local_path is host state; a cloud caller never receives it.
        remote = TestClient(client.app, client=("203.0.113.8", 45000))
        try:
            member_view = remote.get(
                f"/api/o/{workspace['public_id']}/projects",
                headers=_headers(),
            )
            assert member_view.status_code == 200, member_view.text
            unavailable_member_project = next(
                item
                for item in member_view.json()["items"]
                if item["project_id"] == project["project_id"]
            )
            assert unavailable_member_project["local_path"] is None
            assert unavailable_member_project["pdo"]["status"] == "unavailable"
        finally:
            remote.close()

        foreign = _init_local_git_repository(tmp_path / "different-pdo-project")
        ensure_pdo_repository(
            foreign,
            organization_public_id=workspace["public_id"],
            project_public_id="differentproject01",
        )
        foreign_registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(foreign)},
            headers=_headers(),
        )
        assert foreign_registered.status_code == 201, foreign_registered.text
        foreign_recovery = client.post(
            (
                f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
                f"/local-repositories/{foreign_registered.json()['id']}/conversations"
                "?recover_unavailable=true"
            ),
            headers=_headers(),
        )
        assert foreign_recovery.status_code == 409, foreign_recovery.text
        assert foreign_recovery.json()["detail"]["code"] == "pdo_project_binding_mismatch"

        relocated_registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(relocated)},
            headers=_headers(),
        )
        assert relocated_registered.status_code == 201, relocated_registered.text
        candidate_repository_public_id = relocated_registered.json()["id"]
        assert candidate_repository_public_id != original_repository_public_id
        attach_path = (
            f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
            f"/local-repositories/{candidate_repository_public_id}/conversations"
        )

        ordinary_attach = client.post(attach_path, headers=_headers())
        assert ordinary_attach.status_code == 409, ordinary_attach.text
        assert ordinary_attach.json()["detail"] == {
            "code": "project_folder_reconnect_confirmation_required",
            "message": "Confirm recovery before reconnecting an unavailable project folder.",
        }

        with Session(postgres_db) as session:
            disabled_repository = session.get(
                PlatformRepository,
                original_repository_id,
            )
            assert disabled_repository is not None
            disabled_repository.status = "disabled"
            session.commit()
        try:
            disabled_recovery = client.post(
                f"{attach_path}?recover_unavailable=true",
                headers=_headers(),
            )
            assert disabled_recovery.status_code == 409, disabled_recovery.text
            assert disabled_recovery.json()["detail"] == {
                "code": "project_repository_conflict",
                "message": (
                    "The project folder binding changed while this operation was running. "
                    "Review the folder again."
                ),
            }
        finally:
            with Session(postgres_db) as session:
                disabled_repository = session.get(
                    PlatformRepository,
                    original_repository_id,
                )
                assert disabled_repository is not None
                disabled_repository.status = "ready"
                session.commit()

        recovered = client.post(
            f"{attach_path}?recover_unavailable=true",
            headers=_headers(),
        )
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["conversation"]["selected_repository"] == (
            original_repository_public_id
        )

        ready = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert ready.status_code == 200, ready.text
        ready_project = next(
            item for item in ready.json()["items"] if item["project_id"] == project["project_id"]
        )
        assert ready_project["local_path"] == str(relocated)
        assert ready_project["pdo"]["status"] == "ready"

        with Session(postgres_db) as session:
            binding_after = session.scalar(
                select(ProjectRepositoryBinding).where(
                    ProjectRepositoryBinding.organization_id == workspace["id"],
                    ProjectRepositoryBinding.project_id == project_uuid,
                )
            )
            assert binding_after is not None
            assert binding_after.repository_id == original_repository_id
            preserved_repository = session.get(PlatformRepository, original_repository_id)
            assert preserved_repository is not None
            assert preserved_repository.public_id == original_repository_public_id
            assert preserved_repository.canonical_root == str(relocated)
            assert session.scalar(
                select(PlatformRepository).where(
                    PlatformRepository.public_id == candidate_repository_public_id
                )
            ) is None
            attachments_after = session.scalars(
                select(RepositoryAttachment).where(
                    RepositoryAttachment.organization_id == workspace["id"],
                    RepositoryAttachment.project_id == project_uuid,
                )
            ).all()
            assert {item.id for item in attachments_after} == attachment_ids_before
            assert all(item.repository_id == original_repository_id for item in attachments_after)
    finally:
        client.close()
        tmp.cleanup()


def test_existing_project_initialization_preserves_identity_and_is_idempotent(
    postgres_db,
    tmp_path,
):
    repository = _init_local_git_repository(tmp_path / "existing-project")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        workspace = _active_workspace(app_module)
        created = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Existing Project",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        project = created.json()
        project_id = project["project_id"]
        initial_room = project["initial_room"]

        before = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert before.status_code == 200, before.text
        project_ids_before = [item["project_id"] for item in before.json()["items"]]

        shutil.rmtree(repository / ".pdo")
        uninitialized = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        listed = next(
            item for item in uninitialized.json()["items"] if item["project_id"] == project_id
        )
        assert listed["pdo"] == {
            "status": "uninitialized",
            "initialized": False,
            "schema_version": None,
            "agent_count": 0,
            "error_code": None,
        }

        initialize_path = (
            f"/api/o/{workspace['public_id']}/projects/{project_id}/initialize"
        )
        remote_client = TestClient(
            app_module.app,
            client=("203.0.113.10", 55123),
        )
        try:
            remote_initialize = remote_client.post(initialize_path, headers=_headers())
            assert remote_initialize.status_code == 403, remote_initialize.text
            assert "loopback" in remote_initialize.json()["detail"]
            assert not (repository / ".pdo").exists()
        finally:
            remote_client.close()

        initialized = client.post(initialize_path, headers=_headers())
        assert initialized.status_code == 200, initialized.text
        assert initialized.json()["project_id"] == project_id
        assert initialized.json()["operation"] == "initialized"
        assert initialized.json()["initial_room"] == initial_room
        assert initialized.json()["pdo"] == {
            "status": "ready",
            "initialized": True,
            "schema_version": 1,
            "agent_count": 0,
            "error_code": None,
        }
        assert (repository / ".pdo" / "manifest.json").is_file()

        repeated = client.post(initialize_path, headers=_headers())
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["project_id"] == project_id
        assert repeated.json()["operation"] == "opened"
        assert repeated.json()["initial_room"] == initial_room

        minimal = client.post(
            initialize_path,
            headers={**_headers(), "Prefer": "return=minimal"},
        )
        assert minimal.status_code == 204, minimal.text
        assert minimal.content == b""

        after = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert after.status_code == 200, after.text
        project_ids_after = [item["project_id"] for item in after.json()["items"]]
        assert project_ids_after == project_ids_before
    finally:
        client.close()
        tmp.cleanup()


def test_project_command_rejects_missing_review_confirmation(postgres_db, tmp_path):
    repository = _init_local_git_repository(tmp_path / "unreviewed-command")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        workspace = _active_workspace(app_module)
        response = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json={
                "name": "Unreviewed Command",
                "description": "",
                "goals": "",
                "local_path": str(repository),
            },
            headers=_headers(),
        )

        assert response.status_code == 422, response.text
        missing_fields = {
            error["loc"][-1]
            for error in response.json()["detail"]
            if error["type"] == "missing"
        }
        assert missing_fields == {"expected_operation", "plan_token"}
        assert not (repository / ".pdo").exists()
    finally:
        client.close()
        tmp.cleanup()


def test_invalid_existing_pdo_does_not_commit_project_binding(postgres_db, tmp_path):
    repository = _init_local_git_repository(tmp_path / "invalid-pdo")
    pdo_root = repository / ".pdo"
    pdo_root.mkdir()
    sentinel = pdo_root / "keep-me.txt"
    sentinel.write_text("preserve me\n", encoding="utf-8")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        workspace = _active_workspace(app_module)
        fresh_repository = _init_local_git_repository(tmp_path / "read-only-plan")
        projects_before_plan = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert projects_before_plan.status_code == 200, projects_before_plan.text
        project_ids_before_plan = [
            item["project_id"] for item in projects_before_plan.json()["items"]
        ]
        planned = client.post(
            f"/api/o/{workspace['public_id']}/projects/folder-plan",
            json={"local_path": str(fresh_repository)},
            headers=_headers(),
        )
        assert planned.status_code == 200, planned.text
        plan = planned.json()
        assert plan["operation"] == "create"
        assert plan["allowed"] is True
        assert len(plan["plan_token"]) == 64
        assert not (fresh_repository / ".pdo").exists()
        projects_after_plan = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert projects_after_plan.status_code == 200, projects_after_plan.text
        assert [
            item["project_id"] for item in projects_after_plan.json()["items"]
        ] == project_ids_before_plan

        stale_pdo = fresh_repository / ".pdo"
        stale_pdo.mkdir()
        (stale_pdo / "appeared-after-review.json").write_text(
            "{}",
            encoding="utf-8",
        )
        stale_command = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json={
                "name": "Must not be created",
                "description": "",
                "goals": "",
                "local_path": str(fresh_repository),
                "expected_operation": plan["operation"],
                "plan_token": plan["plan_token"],
            },
            headers=_headers(),
        )
        assert stale_command.status_code == 409, stale_command.text
        assert stale_command.json()["detail"]["code"] == "pdo_manifest_missing"
        assert not (stale_pdo / "manifest.json").exists()

        project_response = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Invalid PDO",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert project_response.status_code == 409, project_response.text
        assert project_response.json()["detail"]["code"] == "pdo_manifest_missing"
        assert sentinel.read_text(encoding="utf-8") == "preserve me\n"
        assert not (pdo_root / "manifest.json").exists()

        from app.stores.repository_catalog_db import ProjectRepositoryBinding
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        with Session(postgres_db) as session:
            bindings = session.scalars(
                select(ProjectRepositoryBinding).where(
                    ProjectRepositoryBinding.organization_id == workspace["id"]
                )
            ).all()
        assert bindings == []

        sentinel.unlink()
        recovered = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Invalid PDO",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert recovered.status_code == 201, recovered.text
        assert (pdo_root / "manifest.json").is_file()
    finally:
        client.close()
        tmp.cleanup()


def test_project_create_preclaim_database_failure_does_not_claim_attachment(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    repository = _init_local_git_repository(tmp_path / "preclaim-database-failure")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        from sqlalchemy.exc import OperationalError

        workspace = _active_workspace(app_module)
        repository_store = app_module.app.state.repository_catalog_store

        def fail_claim(**_kwargs):
            raise OperationalError(
                "forced preclaim database failure",
                {},
                RuntimeError("forced preclaim database failure"),
            )

        payload = _reviewed_project_payload(
            client,
            workspace["public_id"],
            name="Preclaim Database Failure",
            local_path=repository,
        )
        monkeypatch.setattr(
            repository_store,
            "create_or_resume_project_lifecycle_claim",
            fail_claim,
        )
        failed = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=payload,
            headers=_headers(),
        )

        assert failed.status_code == 503, failed.text
        detail = failed.json()["detail"]
        assert detail["code"] == "project_lifecycle_database_failed"
        assert "No attachment outcome was confirmed" in detail["message"]
        assert "attached" not in detail["message"].lower()
        assert not (repository / ".pdo").exists()

        listed = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert listed.status_code == 200, listed.text
        assert all(
            item["name"] != payload["name"]
            for item in listed.json()["items"]
        )
    finally:
        client.close()
        tmp.cleanup()


def test_project_create_retry_reuses_pdo_after_attachment_commit_failure(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    repository = _init_local_git_repository(tmp_path / "attachment-commit-failure")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        from sqlalchemy.exc import OperationalError
        from sqlalchemy.orm import Session, sessionmaker

        workspace = _active_workspace(app_module)
        repository_store = app_module.app.state.repository_catalog_store
        original_sessions = repository_store._sessions
        pdo_manifest = repository / ".pdo" / "manifest.json"

        class FailAttachmentCommitSession(Session):
            failure_armed = True

            def commit(self) -> None:
                if pdo_manifest.exists() and type(self).failure_armed:
                    type(self).failure_armed = False
                    raise OperationalError(
                        "forced attachment commit failure",
                        {},
                        RuntimeError("forced attachment commit failure"),
                    )
                super().commit()

        monkeypatch.setattr(
            repository_store,
            "_sessions",
            sessionmaker(
                bind=postgres_db,
                class_=FailAttachmentCommitSession,
                autoflush=False,
                expire_on_commit=False,
                future=True,
            ),
        )
        payload = _reviewed_project_payload(
            client,
            workspace["public_id"],
            name="Attachment Commit Recovery",
            local_path=repository,
        )
        failed = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=payload,
            headers=_headers(),
        )
        assert failed.status_code == 503, failed.text
        detail = failed.json()["detail"]
        assert detail["code"] == "repository_attachment_commit_failed"
        assert "could not confirm whether the project attachment committed" in detail[
            "message"
        ]

        manifest_before_retry = pdo_manifest.read_bytes()
        listed_after_failure = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert listed_after_failure.status_code == 200, listed_after_failure.text
        retained_project = next(
            item
            for item in listed_after_failure.json()["items"]
            if item["name"] == payload["name"]
        )

        monkeypatch.setattr(repository_store, "_sessions", original_sessions)
        payload = _reviewed_project_payload(
            client,
            workspace["public_id"],
            name="Attachment Commit Recovery",
            local_path=repository,
        )
        recovered = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=payload,
            headers=_headers(),
        )
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["project_id"] == retained_project["project_id"]
        assert recovered.json()["operation"] == "initialized"
        assert pdo_manifest.read_bytes() == manifest_before_retry
    finally:
        client.close()
        tmp.cleanup()


def test_project_create_retry_reuses_committed_attachment_after_reconcile_failure(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    repository = _init_local_git_repository(tmp_path / "reconcile-commit-failure")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        from sqlalchemy.exc import OperationalError

        workspace = _active_workspace(app_module)
        agent_store = app_module.app.state.agent_definition_store
        original_reconcile = agent_store.reconcile_repository_agents

        def fail_reconcile_once(**_kwargs):
            raise OperationalError(
                "forced agent-index reconciliation failure",
                {},
                RuntimeError("forced agent-index reconciliation failure"),
            )

        monkeypatch.setattr(agent_store, "reconcile_repository_agents", fail_reconcile_once)
        payload = _reviewed_project_payload(
            client,
            workspace["public_id"],
            name="Reconcile Commit Recovery",
            local_path=repository,
        )
        failed = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=payload,
            headers=_headers(),
        )
        assert failed.status_code == 503, failed.text
        detail = failed.json()["detail"]
        assert detail["code"] == "project_index_commit_failed"
        assert "The project and selected folder are attached" in detail["message"]
        assert "will not create a duplicate" in detail["message"]

        listed_after_failure = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert listed_after_failure.status_code == 200, listed_after_failure.text
        retained_project = next(
            item
            for item in listed_after_failure.json()["items"]
            if item["name"] == payload["name"]
        )
        manifest_before_retry = (repository / ".pdo" / "manifest.json").read_bytes()

        monkeypatch.setattr(agent_store, "reconcile_repository_agents", original_reconcile)
        payload = _reviewed_project_payload(
            client,
            workspace["public_id"],
            name="Reconcile Commit Recovery",
            local_path=repository,
        )
        recovered = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=payload,
            headers=_headers(),
        )
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["project_id"] == retained_project["project_id"]
        assert recovered.json()["operation"] == "opened"
        assert (repository / ".pdo" / "manifest.json").read_bytes() == manifest_before_retry
    finally:
        client.close()
        tmp.cleanup()


def test_project_initialize_reconciles_repository_agents_into_postgres(postgres_db, tmp_path, monkeypatch):
    _provide_codex_for_discovery(tmp_path, monkeypatch)
    repository = _init_local_git_repository(tmp_path / "reattach-agents")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        workspace = _active_workspace(app_module)
        project_response = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Reattach Agents",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert project_response.status_code == 201, project_response.text
        project = project_response.json()
        registered = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(repository)},
            headers=_headers(),
        )
        assert registered.status_code == 201, registered.text
        attach_path = (
            f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
            f"/local-repositories/{registered.json()['id']}/conversations"
        )
        attached = client.post(attach_path, headers=_headers())
        assert attached.status_code == 200, attached.text

        definitions_path = (
            f"/api/o/{workspace['public_id']}/projects/{project['project_id']}/agent-definitions"
        )
        created = client.post(
            definitions_path,
            headers=_headers(),
            json={
                "name": "continuity",
                "label": "Continuity",
                "provider": "openai",
                "connection_id": "openai-subscription",
                "model": "native-default",
                "harness_id": "codex-native",
                "instruction": "Remember this repository.",
            },
        )
        assert created.status_code == 201, created.text
        public_id = created.json()["public_id"]
        agent_root = repository / ".pdo" / "agents" / public_id
        before = {path.name: path.read_bytes() for path in agent_root.iterdir() if path.is_file()}

        from app.stores.agent_definitions_db import AgentDefinition
        from sqlalchemy import delete, select
        from sqlalchemy.orm import Session

        definition_engine = app_module.app.state.agent_definition_store._engine
        with Session(definition_engine) as session:
            deleted = session.execute(
                delete(AgentDefinition).where(AgentDefinition.public_id == public_id)
            )
            session.commit()
        assert deleted.rowcount == 1

        with Session(definition_engine) as session:
            assert (
                session.scalar(
                    select(AgentDefinition).where(AgentDefinition.public_id == public_id)
                )
                is None
            )

        reattached = client.post(
            (
                f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
                "/initialize"
            ),
            headers=_headers(),
        )
        assert reattached.status_code == 200, reattached.text
        restored = client.get(definitions_path, headers=_headers())
        assert restored.status_code == 200, restored.text
        assert [
            item["public_id"] for item in restored.json()["items"] if item["public_id"] == public_id
        ] == [public_id]
        after = {path.name: path.read_bytes() for path in agent_root.iterdir() if path.is_file()}
        assert after == before
    finally:
        client.close()
        tmp.cleanup()


def test_project_list_is_read_only_and_initialize_repairs_derived_fleet(
    postgres_db,
    tmp_path,
    monkeypatch,
):
    _provide_codex_for_discovery(tmp_path, monkeypatch)
    repository = _init_local_git_repository(tmp_path / "repair-derived-fleet")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        workspace = _active_workspace(app_module)
        project_response = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Repair Derived Fleet",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert project_response.status_code == 201, project_response.text
        project = project_response.json()
        definitions_path = (
            f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
            "/agent-definitions"
        )
        created = client.post(
            definitions_path,
            headers=_headers(),
            json={
                "name": "repair-source",
                "label": "Repair Source",
                "provider": "openai",
                "connection_id": "openai-subscription",
                "model": "native-default",
                "harness_id": "codex-native",
                "instruction": "This bundle is source state and must remain unchanged.",
            },
        )
        assert created.status_code == 201, created.text
        public_id = created.json()["public_id"]
        agent_root = repository / ".pdo" / "agents" / public_id
        agent_before = {
            path.name: path.read_bytes() for path in agent_root.iterdir() if path.is_file()
        }

        fleet_path = repository / ".pdo" / "fleet.json"
        fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
        fleet["agents"] = []
        fleet_path.write_text(
            json.dumps(fleet, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        stale_fleet = fleet_path.read_bytes()

        listed_response = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert listed_response.status_code == 200, listed_response.text
        listed = next(
            item
            for item in listed_response.json()["items"]
            if item["project_id"] == project["project_id"]
        )
        assert listed["pdo"]["status"] == "invalid"
        assert listed["pdo"]["error_code"] == "pdo_fleet_out_of_sync"
        assert fleet_path.read_bytes() == stale_fleet
        assert {
            path.name: path.read_bytes() for path in agent_root.iterdir() if path.is_file()
        } == agent_before

        initialized = client.post(
            (
                f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
                "/initialize"
            ),
            headers=_headers(),
        )
        assert initialized.status_code == 200, initialized.text
        assert initialized.json()["pdo"]["status"] == "ready"
        repaired_fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
        assert [item["agent_id"] for item in repaired_fleet["agents"]] == [public_id]
        assert {
            path.name: path.read_bytes() for path in agent_root.iterdir() if path.is_file()
        } == agent_before

        fleet_after_repair = fleet_path.read_bytes()
        repeated = client.post(
            (
                f"/api/o/{workspace['public_id']}/projects/{project['project_id']}"
                "/initialize"
            ),
            headers=_headers(),
        )
        assert repeated.status_code == 200, repeated.text
        assert fleet_path.read_bytes() == fleet_after_repair
    finally:
        client.close()
        tmp.cleanup()


def test_register_local_working_folder_accepts_non_git_directory(postgres_db, tmp_path):
    project_folder = tmp_path / "ordinary-folder"
    project_folder.mkdir()
    client, tmp, _app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        response = client.post(
            "/api/local-runtime/local-repositories",
            json={"path": str(project_folder)},
            headers=_headers(),
        )
        assert response.status_code == 201
        body = response.json()
        assert body["name"] == "ordinary-folder"
        assert body["path"] == str(project_folder)
        assert body["branch"] is None
        assert body["is_git"] is False
        assert body["registered"] is True
        assert body["available"] is True

        opened = client.post(
            f"/api/local-runtime/local-repositories/{body['id']}/conversations",
            headers=_headers(),
        )
        assert opened.status_code == 200
        conversation = opened.json()["conversation"]
        assert conversation["selected_repository"] == body["id"]
        assert conversation["selected_branch"] is None
        assert conversation["git_provider"] == "local"
    finally:
        client.close()
        tmp.cleanup()


def test_pick_local_working_folder_returns_forced_path(postgres_db, tmp_path, monkeypatch):
    project_folder = tmp_path / "picked-folder"
    project_folder.mkdir()
    monkeypatch.setenv("PDO_FOLDER_PICKER_PATH", str(project_folder))
    client, tmp, _app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        response = client.post(
            "/api/local-runtime/local-repositories/pick-folder",
            headers=_headers(),
        )
        assert response.status_code == 200
        body = response.json()
        assert body["cancelled"] is False
        assert body["path"] == str(project_folder)
    finally:
        client.close()
        tmp.cleanup()


def test_pick_local_working_folder_cancelled(postgres_db, monkeypatch):
    monkeypatch.setenv("PDO_FOLDER_PICKER_CANCEL", "1")
    client, tmp, _app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        response = client.post(
            "/api/local-runtime/local-repositories/pick-folder",
            headers=_headers(),
        )
        assert response.status_code == 200
        assert response.json() == {"path": None, "cancelled": True}
    finally:
        client.close()
        tmp.cleanup()


def test_create_project_reclaims_folder_when_existing_project_is_not_listed(
    postgres_db, tmp_path
):
    repository = _init_local_git_repository(tmp_path / "orphan-membership")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        from app.stores.identity_db import ProjectMembership
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        workspace = _active_workspace(app_module)
        user = _active_user(app_module)
        created = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Orphan Membership",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        project_id = created.json()["project_id"]
        stored = app_module.app.state.identity_store.get_project_by_public_id(
            organization_id=workspace["id"],
            project_public_id=project_id,
        )
        assert stored is not None

        with Session(postgres_db) as session:
            membership = session.scalar(
                select(ProjectMembership).where(
                    ProjectMembership.organization_id == workspace["id"],
                    ProjectMembership.project_id == stored["id"],
                    ProjectMembership.user_id == user["id"],
                )
            )
            assert membership is not None
            membership.status = "disabled"
            session.commit()

        listed = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert listed.status_code == 200, listed.text
        assert project_id not in [item["project_id"] for item in listed.json()["items"]]

        reclaimed = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Orphan Membership",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert reclaimed.status_code == 200, reclaimed.text
        assert reclaimed.json()["project_id"] == project_id
        assert reclaimed.json()["operation"] == "opened"
        assert reclaimed.json()["access_restored"] is True

        visible = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert visible.status_code == 200, visible.text
        restored = next(
            item for item in visible.json()["items"] if item["project_id"] == project_id
        )
        assert restored["local_path"] == str(repository)
        assert restored["pdo"]["status"] == "ready"
    finally:
        client.close()
        tmp.cleanup()


def test_create_project_recovers_moved_folder_for_existing_pdo_identity(
    postgres_db, tmp_path
):
    repository = _init_local_git_repository(tmp_path / "before")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        import uuid

        from app.stores.repository_catalog_db import (
            PlatformRepository,
            ProjectRepositoryBinding,
            RepositoryAttachment,
        )
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        workspace = _active_workspace(app_module)
        created = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Existing Moved Project",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        created_project = created.json()
        stored_project = app_module.app.state.identity_store.get_project_by_public_id(
            organization_id=workspace["id"],
            project_public_id=created_project["project_id"],
        )
        assert stored_project is not None
        project_uuid = uuid.UUID(stored_project["id"])

        with Session(postgres_db) as session:
            binding_before = session.scalar(
                select(ProjectRepositoryBinding).where(
                    ProjectRepositoryBinding.organization_id == workspace["id"],
                    ProjectRepositoryBinding.project_id == project_uuid,
                )
            )
            assert binding_before is not None
            original_repository_id = binding_before.repository_id
            original_repository = session.get(PlatformRepository, original_repository_id)
            assert original_repository is not None
            original_repository_public_id = original_repository.public_id
            attachment_ids_before = frozenset(
                session.scalars(
                    select(RepositoryAttachment.id).where(
                        RepositoryAttachment.organization_id == workspace["id"],
                        RepositoryAttachment.project_id == project_uuid,
                    )
                ).all()
            )
        assert attachment_ids_before

        listed_before = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert listed_before.status_code == 200, listed_before.text
        project_ids_before = [item["project_id"] for item in listed_before.json()["items"]]

        available_copy = tmp_path / "copy"
        shutil.copytree(repository, available_copy)
        rejected_copy = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Must Not Replace An Available Binding",
                local_path=available_copy,
            ),
            headers=_headers(),
        )
        assert rejected_copy.status_code == 409, rejected_copy.text
        assert rejected_copy.json()["detail"] == {
            "code": "project_repository_copy_conflict",
            "message": (
                "This project is already available from its current folder. "
                "Open that folder instead of reconnecting a copy."
            ),
        }

        relocated = repository.with_name("after")
        repository.rename(relocated)
        relocated = relocated.resolve()

        recovered = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Must Not Create A Duplicate",
                local_path=relocated,
            ),
            headers=_headers(),
        )
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["project_id"] == created_project["project_id"]
        assert recovered.json()["name"] == "Existing Moved Project"
        assert recovered.json()["pdo"]["status"] == "ready"
        assert recovered.json()["operation"] == "reconnected"
        assert recovered.json()["repository_continuity"] == {
            "preserved": True,
            "previous_path": str(repository.resolve()),
            "current_path": str(relocated),
        }

        listed_after = client.get(
            f"/api/o/{workspace['public_id']}/projects",
            headers=_headers(),
        )
        assert listed_after.status_code == 200, listed_after.text
        assert [item["project_id"] for item in listed_after.json()["items"]] == project_ids_before
        restored = next(
            item
            for item in listed_after.json()["items"]
            if item["project_id"] == created_project["project_id"]
        )
        assert restored["local_path"] == str(relocated)
        assert restored["pdo"]["status"] == "ready"

        with Session(postgres_db) as session:
            binding_after = session.scalar(
                select(ProjectRepositoryBinding).where(
                    ProjectRepositoryBinding.organization_id == workspace["id"],
                    ProjectRepositoryBinding.project_id == project_uuid,
                )
            )
            assert binding_after is not None
            assert binding_after.repository_id == original_repository_id
            preserved_repository = session.get(PlatformRepository, original_repository_id)
            assert preserved_repository is not None
            assert preserved_repository.public_id == original_repository_public_id
            assert preserved_repository.canonical_root == str(relocated)
            attachments_after = session.scalars(
                select(RepositoryAttachment).where(
                    RepositoryAttachment.organization_id == workspace["id"],
                    RepositoryAttachment.project_id == project_uuid,
                )
            ).all()
            assert {item.id for item in attachments_after} == attachment_ids_before
            assert all(item.repository_id == original_repository_id for item in attachments_after)
    finally:
        client.close()
        tmp.cleanup()


def test_create_project_adopts_folder_when_bound_project_no_longer_exists(
    postgres_db, tmp_path
):
    repository = _init_local_git_repository(tmp_path / "dead-project-pdo")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        from app.pdo_repository import ensure_pdo_repository, read_pdo_repository_identity

        workspace = _active_workspace(app_module)
        leftover_project_id = "deadproject00001"
        ensure_pdo_repository(
            repository,
            organization_public_id=workspace["public_id"],
            project_public_id=leftover_project_id,
        )
        (repository / ".pdo" / "fleet.json").unlink()
        (repository / ".pdo" / "sessions").rmdir()
        (repository / ".pdo" / "customizations").rmdir()

        adopted = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Dead Binding",
                local_path=repository,
            ),
            headers=_headers(),
        )
        assert adopted.status_code == 201, adopted.text
        assert adopted.json()["project_id"] != leftover_project_id
        assert adopted.json()["operation"] == "adopted"
        assert adopted.json()["pdo"]["status"] == "ready"
        assert read_pdo_repository_identity(repository) == (
            workspace["public_id"],
            adopted.json()["project_id"],
        )
        assert (repository / ".pdo" / "fleet.json").is_file()
        assert (repository / ".pdo" / "sessions").is_dir()
        assert (repository / ".pdo" / "customizations").is_dir()
    finally:
        client.close()
        tmp.cleanup()


def test_create_project_refuses_to_retarget_orphan_with_project_state(
    postgres_db,
    tmp_path,
):
    repository = _init_local_git_repository(tmp_path / "dead-project-with-state")
    client, tmp, app_module = _make_client(
        {"platform_operator": {"allowed_emails": ["owner@local.pdo"]}},
        postgres_db=postgres_db,
    )
    try:
        from app.pdo_repository import ensure_pdo_repository, read_pdo_repository_identity
        from app.stores.repository_catalog_db import ProjectRepositoryBinding
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        workspace = _active_workspace(app_module)
        leftover_project_id = "deadprojectstate01"
        ensure_pdo_repository(
            repository,
            organization_public_id=workspace["public_id"],
            project_public_id=leftover_project_id,
        )
        sentinel = repository / ".pdo" / "sessions" / "legacy" / "session.json"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text("preserve me\n", encoding="utf-8")
        manifest_before = (repository / ".pdo" / "manifest.json").read_bytes()

        rejected = client.post(
            f"/api/o/{workspace['public_id']}/projects",
            json=_reviewed_project_payload(
                client,
                workspace["public_id"],
                name="Blocked Dead Binding",
                local_path=repository,
            ),
            headers=_headers(),
        )

        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"]["code"] == "pdo_retarget_requires_migration"
        assert read_pdo_repository_identity(repository) == (
            workspace["public_id"],
            leftover_project_id,
        )
        assert (repository / ".pdo" / "manifest.json").read_bytes() == manifest_before
        assert sentinel.read_text(encoding="utf-8") == "preserve me\n"
        with Session(postgres_db) as session:
            bindings = session.scalars(
                select(ProjectRepositoryBinding).where(
                    ProjectRepositoryBinding.organization_id == workspace["id"]
                )
            ).all()
        assert bindings == []
    finally:
        client.close()
        tmp.cleanup()
