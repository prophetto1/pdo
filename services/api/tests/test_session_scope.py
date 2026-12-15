"""Phase 1: SessionScope resolver contract.

Locks the workspace-session seam:
- valid workspace + session hash resolves internal ids for an active member;
- wrong workspace, wrong hash, non-member, and missing session all fail closed
  with 404 (never 403, never global fallback).
"""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient


def _seam_app(store):
    from app.session_scope import SessionScope, resolve_session_scope

    app = FastAPI()
    app.state.identity_store = store

    @app.get("/o/{organization_public_id}/p/{project_public_id}/s/{session_hash}/ping")
    def ping(scope: SessionScope = Depends(resolve_session_scope)):
        return {
            "organization_public_id": scope.organization_public_id,
            "organization_id": scope.organization_id,
            "project_public_id": scope.project_public_id,
            "project_id": scope.project_id,
            "chat_session_id": scope.chat_session_id,
            "session_hash": scope.session_hash,
            "role": scope.membership_role,
            "channel": scope.channel,
        }

    return app


@pytest.fixture()
def world(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    owner = store.create_user(email="owner@example.com", display_name="Owner")
    outsider = store.create_user(email="outsider@example.com", display_name="Outsider")
    workspace = store.create_organization(name="Acme", created_by_user_id=owner["id"])
    other_workspace = store.create_organization(name="Beta", created_by_user_id=owner["id"])
    store.add_membership(organization_id=workspace["id"], user_id=owner["id"], role="owner")
    store.add_membership(organization_id=other_workspace["id"], user_id=owner["id"], role="owner")
    project = store.create_project(
        organization_id=workspace["id"], created_by_user_id=owner["id"], name="Primary project"
    )
    other_project = store.create_project(
        organization_id=other_workspace["id"], created_by_user_id=owner["id"], name="Other project"
    )
    chat_session = store.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=owner["id"],
        project_id=project["id"],
        title="Primary",
        mode="scratch",
    )
    other_chat_session = store.create_chat_session(
        organization_id=other_workspace["id"],
        created_by_user_id=owner["id"],
        project_id=other_project["id"],
        title="Other",
        mode="scratch",
    )
    with TestClient(_seam_app(store)) as client:
        yield store, owner, outsider, workspace, other_workspace, chat_session, other_chat_session, client


def _session_headers(store, user_id: str) -> dict[str, str]:
    from app.auth.session_transport import SESSION_COOKIE_NAME

    token = store.issue_session(user_id=user_id)["token"]
    return {"Cookie": f"{SESSION_COOKIE_NAME}={token}"}


def _project_for(store, workspace, chat_session):
    project = store.get_project(
        organization_id=workspace["id"],
        project_id=chat_session["project_id"],
    )
    assert project is not None
    return project


def test_valid_scope_resolves_workspace_and_chat_session(world):
    store, owner, _, workspace, _, chat_session, _, client = world
    project = _project_for(store, workspace, chat_session)
    response = client.get(
        (
            f"/o/{workspace['public_id']}/p/{project['project_public_id']}"
            f"/s/{chat_session['session_hash']}/ping"
        ),
        headers=_session_headers(store, owner["id"]),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["organization_public_id"] == workspace["public_id"]
    assert body["organization_id"] == workspace["id"]
    assert body["project_public_id"] == project["project_public_id"]
    assert body["project_id"] == project["id"]
    assert body["chat_session_id"] == chat_session["id"]
    assert body["session_hash"] == chat_session["session_hash"]
    assert body["role"] == "owner"
    assert body["channel"] == "general"


def test_legacy_prefixed_scope_resolves_to_canonical_ids(world):
    store, owner, _, workspace, _, chat_session, _, client = world
    project = _project_for(store, workspace, chat_session)
    response = client.get(
        (
            f"/o/wsp_{workspace['public_id']}/p/{project['project_public_id']}"
            f"/s/sess_{chat_session['session_hash']}/ping"
        ),
        headers=_session_headers(store, owner["id"]),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["organization_public_id"] == workspace["public_id"]
    assert body["session_hash"] == chat_session["session_hash"]


def test_wrong_workspace_for_existing_session_hash_returns_404(world):
    store, owner, _, workspace, other_workspace, chat_session, _, client = world
    project = _project_for(store, workspace, chat_session)
    response = client.get(
        (
            f"/o/{other_workspace['public_id']}/p/{project['project_public_id']}"
            f"/s/{chat_session['session_hash']}/ping"
        ),
        headers=_session_headers(store, owner["id"]),
    )
    assert response.status_code == 404


def test_wrong_session_hash_returns_404(world):
    store, owner, _, workspace, _, chat_session, _, client = world
    project = _project_for(store, workspace, chat_session)
    response = client.get(
        f"/o/{workspace['public_id']}/p/{project['project_public_id']}/s/doesnotexist/ping",
        headers=_session_headers(store, owner["id"]),
    )
    assert response.status_code == 404


def test_non_member_gets_404_not_403(world):
    store, _, outsider, workspace, _, chat_session, _, client = world
    project = _project_for(store, workspace, chat_session)
    response = client.get(
        (
            f"/o/{workspace['public_id']}/p/{project['project_public_id']}"
            f"/s/{chat_session['session_hash']}/ping"
        ),
        headers=_session_headers(store, outsider["id"]),
    )
    assert response.status_code == 404


def test_unknown_workspace_returns_404(world):
    store, owner, _, workspace, _, chat_session, _, client = world
    project = _project_for(store, workspace, chat_session)
    response = client.get(
        f"/o/doesnotexist/p/{project['project_public_id']}/s/{chat_session['session_hash']}/ping",
        headers=_session_headers(store, owner["id"]),
    )
    assert response.status_code == 404


def test_missing_bearer_token_returns_401(world):
    store, _, _, workspace, _, chat_session, _, client = world
    project = _project_for(store, workspace, chat_session)
    response = client.get(
        (
            f"/o/{workspace['public_id']}/p/{project['project_public_id']}"
            f"/s/{chat_session['session_hash']}/ping"
        ),
    )
    assert response.status_code == 401


def test_build_session_scope_rejects_archived_chat_session(world):
    import uuid

    from app.session_scope import SessionScopeError, build_session_scope

    store, owner, _, workspace, _, chat_session, _, _ = world
    project = _project_for(store, workspace, chat_session)
    with store._lock, store._sessions() as session:  # noqa: SLF001
        from app.stores.identity_db import ChatSession

        record = session.get(ChatSession, uuid.UUID(chat_session["id"]))
        record.status = "archived"
        session.commit()

    with pytest.raises(SessionScopeError):
        build_session_scope(
            store,
            user_id=owner["id"],
            organization_public_id=workspace["public_id"],
            project_public_id=project["project_public_id"],
            session_hash=chat_session["session_hash"],
        )


def test_build_session_scope_accepts_custom_channel(world):
    from app.session_scope import build_session_scope

    store, owner, _, workspace, _, chat_session, _, _ = world
    project = _project_for(store, workspace, chat_session)
    scope = build_session_scope(
        store,
        user_id=owner["id"],
        organization_public_id=workspace["public_id"],
        project_public_id=project["project_public_id"],
        session_hash=chat_session["session_hash"],
        channel="ops",
    )
    assert scope.channel == "ops"


def test_existing_session_in_different_project_returns_404(world):
    store, owner, _, workspace, _, chat_session, _, client = world
    other_project = store.create_project(
        organization_id=workspace["id"],
        created_by_user_id=owner["id"],
        name="Private project",
    )

    response = client.get(
        (
            f"/o/{workspace['public_id']}/p/{other_project['project_public_id']}"
            f"/s/{chat_session['session_hash']}/ping"
        ),
        headers=_session_headers(store, owner["id"]),
    )

    assert response.status_code == 404


def test_organization_member_without_project_membership_gets_404(world):
    store, _, outsider, workspace, _, chat_session, _, client = world
    project = _project_for(store, workspace, chat_session)
    store.add_membership(
        organization_id=workspace["id"],
        user_id=outsider["id"],
        role="member",
    )

    response = client.get(
        (
            f"/o/{workspace['public_id']}/p/{project['project_public_id']}"
            f"/s/{chat_session['session_hash']}/ping"
        ),
        headers=_session_headers(store, outsider["id"]),
    )

    assert response.status_code == 404
