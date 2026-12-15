from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.auth.session_transport import CSRF_COOKIE_NAME, CSRF_HEADER_NAME
from app.product_routes import organization_project_session_chat_url
from app.pdo_repository import ensure_pdo_repository
from app.routes.auth import router as auth_router
from app.routes.session_chats import router as session_chats_router
from app.stores.identity_db import ChatSession, ProjectMembership, SqlAlchemyIdentityStore
from app.stores.session_chats_db import (
    ProjectSession,
    ProjectSessionChat,
    SqlAlchemySessionChatStore,
)


SIGNUP = {
    "display_name": "Session Chat Owner",
    "email": "session-chats@example.com",
    "password": "hunter2hunter2",
}


class _ProjectRepositoryPaths:
    def __init__(self, organization_id: str, project_id: str, repository: Path) -> None:
        self.organization_id = organization_id
        self.project_id = project_id
        self.repository = repository

    def list_project_repository_paths(self, organization_id: str):
        if str(organization_id) != self.organization_id:
            return {}
        return {self.project_id: str(self.repository)}


def _fixture(postgres_db, tmp_path: Path):
    identity = SqlAlchemyIdentityStore(postgres_db)
    chats = SqlAlchemySessionChatStore(postgres_db)
    app = FastAPI()
    app.state.identity_store = identity
    app.state.session_chat_store = chats
    app.include_router(auth_router)
    app.include_router(session_chats_router)
    client = TestClient(app)
    signup = client.post("/auth/signup", json=SIGNUP)
    assert signup.status_code == 201, signup.text
    csrf_token = signup.cookies.get(CSRF_COOKIE_NAME)
    assert csrf_token
    client.headers.update({CSRF_HEADER_NAME: csrf_token})
    signup_body = signup.json()
    organization = identity.get_organization_by_public_id(
        signup_body["organization"]["public_id"]
    )
    assert organization is not None
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=signup_body["user"]["id"],
        name="Session chats project",
    )
    room = identity.create_chat_session(
        organization_id=organization["id"],
        project_id=project["id"],
        created_by_user_id=signup_body["user"]["id"],
        title="Session chats room",
        mode="scratch",
    )
    ensure_pdo_repository(
        tmp_path,
        organization_public_id=organization["public_id"],
        project_public_id=project["project_public_id"],
    )
    app.state.repository_catalog_store = _ProjectRepositoryPaths(
        organization["id"],
        project["id"],
        tmp_path,
    )
    selected = client.patch(
        "/api/user/active-context",
        json={
            "organization_public_id": organization["public_id"],
            "project_public_id": project["project_public_id"],
            "session_hash": room["session_hash"],
        },
    )
    assert selected.status_code == 200, selected.text
    account = selected.json()
    scope = (
        f"/api/o/{account['organization']['public_id']}"
        f"/projects/{account['project']['project_id']}"
        f"/sessions/{account['chat_session']['session_hash']}/chats"
    )
    return client, account, scope, tmp_path


def test_session_chat_close_reopen_and_title_are_persisted(postgres_db, tmp_path):
    client, account, scope, repository = _fixture(postgres_db, tmp_path)
    try:
        initial = client.get(scope)
        assert initial.status_code == 200, initial.text
        main = initial.json()["items"][0]
        assert main["is_main"] is True
        assert main["is_open"] is True
        assert main["title"] == account["chat_session"]["title"]

        created = client.post(scope, json={"title": "Reference implementation"})
        assert created.status_code == 201, created.text
        child = created.json()
        assert child["session_hash"] == account["chat_session"]["session_hash"]
        assert child["title"] == "Reference implementation"
        with Session(postgres_db) as db:
            parent = db.scalar(
                select(ProjectSession).where(
                    ProjectSession.session_hash == account["chat_session"]["session_hash"]
                )
            )
            assert parent is not None
            memberships = list(
                db.scalars(
                    select(ProjectSessionChat).where(
                        ProjectSessionChat.project_session_id == parent.id
                    )
                ).all()
            )
            membership_by_hash = {
                membership.chat_hash: membership for membership in memberships
            }
        session_root = (
            repository
            / ".pdo"
            / "sessions"
            / str(parent.id)
        )
        main_root = session_root / "chats" / str(membership_by_hash[main["chat_hash"]].id)
        child_root = session_root / "chats" / str(membership_by_hash[child["chat_hash"]].id)
        session_manifest = json.loads(
            (session_root / "session.json").read_text(encoding="utf-8")
        )
        main_membership = membership_by_hash[main["chat_hash"]]
        assert session_manifest["project_session_id"] == str(parent.id)
        assert session_manifest["main_chat_id"] == str(main_membership.id)
        # Parent session, main membership, and message-room must not share one UUID.
        assert parent.id != main_membership.id
        assert parent.id != main_membership.chat_session_id
        assert main_membership.id != main_membership.chat_session_id
        for chat_root in (main_root, child_root):
            assert (chat_root / "chat.json").is_file()
            assert (chat_root / "artifacts").is_dir()
            assert list((chat_root / "artifacts").iterdir()) == []
            assert {item.name for item in chat_root.iterdir()} == {"artifacts", "chat.json"}
        assert not (
            repository / ".pdo" / "sessions" / account["chat_session"]["session_hash"]
        ).exists()

        renamed = client.patch(
            f"{scope}/{child['chat_hash']}",
            json={"title": "Reference vs code"},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["title"] == "Reference vs code"
        assert json.loads((child_root / "chat.json").read_text(encoding="utf-8"))[
            "title"
        ] == "Reference vs code"

        closed = client.patch(
            f"{scope}/{child['chat_hash']}",
            json={"is_open": False},
        )
        assert closed.status_code == 200, closed.text
        assert closed.json()["is_open"] is False
        catalog = client.get(scope).json()
        persisted = next(
            item for item in catalog["items"] if item["chat_hash"] == child["chat_hash"]
        )
        assert persisted["title"] == "Reference vs code"
        assert persisted["is_open"] is False
        assert child["chat_hash"] not in catalog["open_chat_hashes"]

        reopened = client.patch(
            f"{scope}/{child['chat_hash']}",
            json={"is_open": True},
        )
        assert reopened.status_code == 200, reopened.text
        assert reopened.json()["is_open"] is True

        main_close = client.patch(
            f"{scope}/{main['chat_hash']}",
            json={"is_open": False},
        )
        assert main_close.status_code == 200, main_close.text
        assert main_close.json()["is_open"] is False

        last_close = client.patch(
            f"{scope}/{child['chat_hash']}",
            json={"is_open": False},
        )
        assert last_close.status_code == 409
        assert last_close.json()["detail"]["code"] == "last_open_chat_required"

        main_reopen = client.patch(
            f"{scope}/{main['chat_hash']}",
            json={"is_open": True},
        )
        assert main_reopen.status_code == 200, main_reopen.text
    finally:
        client.close()


def test_open_chat_order_is_persisted_and_requires_the_complete_open_set(postgres_db, tmp_path):
    client, _account, scope, _repository = _fixture(postgres_db, tmp_path)
    try:
        initial = client.get(scope).json()["items"][0]
        second = client.post(scope, json={"title": "Second"}).json()
        third = client.post(scope, json={"title": "Third"}).json()
        requested_order = [third["chat_hash"], initial["chat_hash"], second["chat_hash"]]

        reordered = client.put(
            f"{scope}/order",
            json={"chat_hashes": requested_order},
        )
        assert reordered.status_code == 200, reordered.text
        assert reordered.json()["open_chat_hashes"] == requested_order
        assert [
            item["chat_hash"]
            for item in reordered.json()["items"]
            if item["is_open"]
        ] == requested_order

        persisted = client.get(scope)
        assert persisted.status_code == 200, persisted.text
        assert persisted.json()["open_chat_hashes"] == requested_order

        incomplete = client.put(
            f"{scope}/order",
            json={"chat_hashes": requested_order[:-1]},
        )
        assert incomplete.status_code == 409
        assert incomplete.json()["detail"]["code"] == "invalid_chat_order"
    finally:
        client.close()


def test_project_viewers_cannot_mutate_shared_session_chats(postgres_db, tmp_path):
    client, account, scope, _repository = _fixture(postgres_db, tmp_path)
    try:
        child = client.post(scope, json={"title": "Editor-created"})
        assert child.status_code == 201, child.text
        initial = client.get(scope).json()

        with Session(postgres_db) as db:
            membership = db.scalar(
                select(ProjectMembership).where(
                    ProjectMembership.user_id == account["user"]["id"],
                    ProjectMembership.status == "active",
                )
            )
            assert membership is not None
            membership.role = "viewer"
            db.commit()

        assert client.get(scope).status_code == 200
        mutations = (
            client.post(scope, json={"title": "Viewer-created"}),
            client.put(
                f"{scope}/order",
                json={"chat_hashes": list(reversed(initial["open_chat_hashes"]))},
            ),
            client.patch(
                f"{scope}/{child.json()['chat_hash']}",
                json={"is_open": False},
            ),
        )
        for response in mutations:
            assert response.status_code == 403, response.text
            assert response.json()["detail"] == "project write access denied"

        assert client.get(scope).json() == initial
    finally:
        client.close()


def test_archived_open_memberships_do_not_count_as_visible_tabs(postgres_db, tmp_path):
    client, _account, scope, _repository = _fixture(postgres_db, tmp_path)
    try:
        main = client.get(scope).json()["items"][0]
        archived = client.post(scope, json={"title": "Archived child"}).json()
        visible = client.post(scope, json={"title": "Visible child"}).json()

        with Session(postgres_db) as db:
            chat = db.scalar(
                select(ChatSession).where(ChatSession.session_hash == archived["chat_hash"])
            )
            assert chat is not None
            chat.archived_at = datetime.now(timezone.utc)
            db.commit()

        catalog = client.get(scope)
        assert catalog.status_code == 200, catalog.text
        assert catalog.json()["open_chat_hashes"] == [main["chat_hash"], visible["chat_hash"]]

        reordered = client.put(
            f"{scope}/order",
            json={"chat_hashes": [visible["chat_hash"], main["chat_hash"]]},
        )
        assert reordered.status_code == 200, reordered.text
        assert reordered.json()["open_chat_hashes"] == [visible["chat_hash"], main["chat_hash"]]

        closed = client.patch(
            f"{scope}/{main['chat_hash']}",
            json={"is_open": False},
        )
        assert closed.status_code == 200, closed.text
        last_visible = client.patch(
            f"{scope}/{visible['chat_hash']}",
            json={"is_open": False},
        )
        assert last_visible.status_code == 409, last_visible.text
        assert last_visible.json()["detail"]["code"] == "last_open_chat_required"
    finally:
        client.close()


def test_open_limit_and_active_child_context_are_server_authoritative(postgres_db, tmp_path):
    client, account, scope, _repository = _fixture(postgres_db, tmp_path)
    try:
        children = []
        for index in range(3):
            response = client.post(scope, json={"title": f"Chat {index + 2}"})
            assert response.status_code == 201, response.text
            children.append(response.json())
        rejected = client.post(scope, json={"title": "Chat 5"})
        assert rejected.status_code == 409
        assert rejected.json()["detail"]["code"] == "open_chat_limit"

        selected = children[1]
        active = client.patch(
            "/api/user/active-context",
            json={
                "organization_public_id": account["organization"]["public_id"],
                "project_public_id": account["project"]["project_id"],
                "session_hash": account["chat_session"]["session_hash"],
                "chat_hash": selected["chat_hash"],
            },
        )
        assert active.status_code == 200, active.text
        active_body = active.json()
        assert active_body["chat_session"]["session_hash"] == account["chat_session"]["session_hash"]
        assert active_body["chat_session"]["chat_hash"] == selected["chat_hash"]
        assert active_body["chat_session"]["title"] == selected["title"]
        assert active_body["default_route"] == organization_project_session_chat_url(
            account["chat_session"]["session_hash"],
            selected["chat_hash"],
            account["organization"]["public_id"],
            account["project"]["project_id"],
        )

        reloaded = client.get("/api/user/account")
        assert reloaded.status_code == 200, reloaded.text
        assert reloaded.json()["chat_session"]["chat_hash"] == selected["chat_hash"]
        assert reloaded.json()["default_route"] == active_body["default_route"]
    finally:
        client.close()


def test_active_child_context_uses_one_authority_lookup(postgres_db, tmp_path, monkeypatch):
    # Session idle tracking has its own queries and is exercised by the auth tests.
    monkeypatch.setattr(
        SqlAlchemyIdentityStore,
        "ACTIVITY_TOUCH_INTERVAL_SECONDS",
        SqlAlchemyIdentityStore.DEFAULT_IDLE_TIMEOUT_SECONDS,
    )
    client, account, scope, _repository = _fixture(postgres_db, tmp_path)
    try:
        created = client.post(scope, json={"title": "Bounded context lookup"})
        assert created.status_code == 201, created.text
        child = created.json()
        statements: list[str] = []

        def capture_statement(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(" ".join(statement.upper().split()))

        event.listen(postgres_db, "before_cursor_execute", capture_statement)
        try:
            active = client.patch(
                "/api/user/active-context",
                json={
                    "organization_public_id": account["organization"]["public_id"],
                    "project_public_id": account["project"]["project_id"],
                    "session_hash": account["chat_session"]["session_hash"],
                    "chat_hash": child["chat_hash"],
                },
            )
        finally:
            event.remove(postgres_db, "before_cursor_execute", capture_statement)

        assert active.status_code == 200, active.text
        assert len(statements) <= 5, statements
        authority_lookups = [
            statement
            for statement in statements
            if "FROM AUTH_SESSIONS" in statement
            and "JOIN ORGANIZATIONS" in statement
            and "JOIN PROJECT_SESSION_CHATS" in statement
        ]
        assert len(authority_lookups) == 1, statements
    finally:
        client.close()


def test_total_chat_catalog_is_server_bounded(postgres_db, monkeypatch, tmp_path):
    import app.stores.session_chats_db as session_chats_db

    monkeypatch.setattr(session_chats_db, "MAX_SESSION_CHAT_CATALOG", 3)
    client, _account, scope, _repository = _fixture(postgres_db, tmp_path)
    try:
        for index in range(2):
            created = client.post(scope, json={"title": f"Retained chat {index + 1}"})
            assert created.status_code == 201, created.text
            closed = client.patch(
                f"{scope}/{created.json()['chat_hash']}",
                json={"is_open": False},
            )
            assert closed.status_code == 200, closed.text

        catalog = client.get(scope)
        assert catalog.status_code == 200, catalog.text
        assert len(catalog.json()["items"]) == 3

        rejected = client.post(scope, json={"title": "Unbounded chat"})
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"]["code"] == "chat_catalog_limit"
        assert len(client.get(scope).json()["items"]) == 3
    finally:
        client.close()


def test_generated_peer_chat_hash_is_safe_when_random_token_starts_with_punctuation(
    monkeypatch,
):
    import app.stores.session_chats_db as session_chats_db

    monkeypatch.setattr(session_chats_db.secrets, "token_urlsafe", lambda _size: "-unsafe-token")
    assert session_chats_db._new_chat_hash() == "chat_-unsafe-token"
