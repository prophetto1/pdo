from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.routes.tasker_authorization import router
from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.tasker_authority import SqlAlchemyTaskerAuthorityStore

BRIDGE = "tasker-fixture-secret-only-for-test-6063"
REDEEM = "/api/tasker/authorization-codes/redeem"


@pytest.fixture
def tasker(postgres_db, monkeypatch):
    monkeypatch.setenv("PDO_TASKER_BRIDGE_SECRET", BRIDGE)
    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(email="owner@tasker.test", display_name="Owner")
    viewer = identity.create_user(email="viewer@tasker.test", display_name="Viewer")
    organization = identity.create_organization(name="Tasker test", created_by_user_id=owner["id"])
    identity.add_membership(organization_id=organization["id"], user_id=owner["id"], role="owner")
    identity.add_membership(organization_id=organization["id"], user_id=viewer["id"], role="member")
    project = identity.create_project(
        organization_id=organization["id"], created_by_user_id=owner["id"], name="Tasks test"
    )
    other = identity.create_project(
        organization_id=organization["id"], created_by_user_id=owner["id"], name="Another project"
    )
    identity.ensure_project_membership(
        organization_id=organization["id"], project_id=project["id"], user_id=viewer["id"], role="viewer"
    )
    session = identity.issue_session(user_id=viewer["id"])
    viewer_path = f"/api/o/{organization['public_id']}/projects/{project['project_public_id']}/tasker"
    app = FastAPI()
    app.state.identity_store = identity
    app.state.tasker_authority_store = SqlAlchemyTaskerAuthorityStore(postgres_db)
    app.include_router(router)
    with TestClient(app) as client:
        client.cookies.set("pdo_session", session["token"])
        client.cookies.set("pdo_csrf", "test-csrf")
        yield client, viewer_path, other, identity, session, postgres_db


def _mint(client, path):
    response = client.post(path + "/authorization-codes", headers={"X-CSRF-Token": "test-csrf"})
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    return response.json()["authorization_code"]


def _redeem(client, code):
    return client.post(REDEEM, headers={"Authorization": f"Bearer {BRIDGE}"}, json={"authorization_code": code})


def test_tasker_viewer_is_project_bound_and_code_is_consumed_once(tasker):
    client, path, other, _, _, engine = tasker
    assert client.post(path + "/authorization-codes").status_code == 403
    assert client.post(path.replace(path.split("/")[-2], other["project_public_id"]) + "/authorization-codes",
                       headers={"X-CSRF-Token": "test-csrf"}).status_code == 404
    code = _mint(client, path)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT code_hash FROM pdo_tasker_authorization_codes")) != code
    assert client.post(REDEEM, json={"authorization_code": code}).status_code == 401
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda _: _redeem(client, code), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 401]
    assert next(response for response in responses if response.is_success).json()["membership_role"] == "viewer"


def test_tasker_code_revocation_and_expiration(tasker):
    client, path, _, identity, session, engine = tasker
    expired = _mint(client, path)
    with engine.begin() as database:
        database.execute(text("""
            UPDATE pdo_tasker_authorization_codes
            SET expires_at = clock_timestamp() - interval '1 second'
        """))
    assert _redeem(client, expired).status_code == 401
    revoked = _mint(client, path)
    identity.revoke_session(session["token"])
    assert _redeem(client, revoked).status_code == 401
    assert client.get(path + "/members").status_code == 401
