"""Plan 1.5 batch 1: argon2 passwords, revocable DB sessions, the tenancy seam.

Locks acceptance items 3 and 4 of the Plan 1.5 contract:
- login-issued sessions are revocable; revoked/expired tokens fail `current_session`;
- `resolve_organization_context` yields the member's context, a non-member gets 404
  (never 403 — no tenant enumeration), and `organization_scoped` pins queries to the
  authorized workspace.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import threading

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select


# --- T1: passwords -----------------------------------------------------------


def test_password_hash_roundtrip():
    from app.auth.passwords import hash_password, verify_password

    digest = hash_password("correct horse battery staple")
    assert digest.startswith("$argon2id$")
    assert verify_password(digest, "correct horse battery staple")
    assert not verify_password(digest, "wrong password")


# --- T1: sessions ------------------------------------------------------------


def test_issue_session_returns_raw_token_but_stores_hash_only(postgres_db):
    from app.auth.tokens import hash_token
    from app.stores.identity_db import AuthSession, SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="s1@example.com", display_name="S1")
    issued = store.issue_session(user_id=user["id"])

    assert issued["token"].startswith("pdo_")
    with store._sessions() as raw:  # noqa: SLF001 (white-box: prove at-rest shape)
        record = raw.scalar(select(AuthSession))
        assert record.session_token_hash == hash_token(issued["token"])
        assert issued["token"] not in record.session_token_hash


def test_validate_session_roundtrip_and_revoke(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="s2@example.com", display_name="S2")
    issued = store.issue_session(user_id=user["id"])

    session = store.validate_session(issued["token"])
    assert session is not None and session["user_id"] == user["id"]

    assert store.revoke_session(issued["token"]) is True
    assert store.validate_session(issued["token"]) is None
    assert store.validate_session("pdo_never-issued") is None


def test_authenticated_project_reads_do_not_acquire_the_global_mutation_lock(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    class RejectReadLock:
        def __enter__(self):
            raise AssertionError("authenticated Supabase reads must not use the mutation lock")

        def __exit__(self, *_args):
            return None

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="parallel-reads@example.com", display_name="Parallel Reads")
    organization = store.create_organization(
        name="Parallel Reads",
        created_by_user_id=user["id"],
    )
    store.add_membership(
        organization_id=organization["id"],
        user_id=user["id"],
        role="owner",
    )
    project = store.create_project(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        name="Read path",
    )
    chat_session = store.create_chat_session(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="Read path",
        mode="project",
    )
    issued = store.issue_session(
        user_id=user["id"],
        active_organization_id=organization["id"],
        active_project_id=project["id"],
        active_chat_session_id=chat_session["id"],
    )

    store._lock = RejectReadLock()  # noqa: SLF001 - regression guard for request serialization

    session = store.validate_session(issued["token"])
    assert session is not None
    assert store.get_user(user["id"]) is not None
    assert store.get_organization_by_id(organization["id"]) is not None
    assert store.get_organization_by_public_id(organization["public_id"]) is not None
    assert store.get_membership(
        organization_id=organization["id"], user_id=user["id"]
    ) is not None
    assert store.get_project_by_public_id(
        organization_id=organization["id"],
        project_public_id=project["project_public_id"],
    ) is not None
    assert len(
        store.list_projects_for_user(
            organization_id=organization["id"], user_id=user["id"]
        )
    ) == 1
    assert store.count_chat_sessions_by_project(
        organization_id=organization["id"]
    ) == {project["id"]: 1}
    assert store.active_project_chat_for_session(
        session,
        organization_id=organization["id"],
        user_id=user["id"],
    ) is not None


def test_concurrent_session_activity_touches_are_lock_free_and_monotonic(postgres_db):
    from app.auth.tokens import hash_token
    from app.stores.identity_db import AuthSession, SqlAlchemyIdentityStore

    class RejectReadLock:
        def __enter__(self):
            raise AssertionError("session validation must not use the global mutation lock")

        def __exit__(self, *_args):
            return None

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="parallel-touch@example.com", display_name="Parallel Touch")
    issued = store.issue_session(user_id=user["id"])
    stale_activity = datetime.now(UTC) - timedelta(minutes=5)
    with store._sessions() as raw:  # noqa: SLF001 - force the activity-touch branch
        record = raw.scalar(
            select(AuthSession).where(
                AuthSession.session_token_hash == hash_token(issued["token"])
            )
        )
        assert record is not None
        record.last_activity_at = stale_activity
        raw.commit()

    store._lock = RejectReadLock()  # noqa: SLF001 - reject global read serialization
    barrier = threading.Barrier(6)

    def validate_together():
        barrier.wait(timeout=10)
        return store.validate_session(issued["token"])

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(lambda _index: validate_together(), range(6)))

    assert all(result is not None for result in results)
    with store._sessions() as raw:  # noqa: SLF001 - verify the persisted monotonic touch
        touched = raw.scalar(
            select(AuthSession).where(
                AuthSession.session_token_hash == hash_token(issued["token"])
            )
        )
        assert touched is not None
        assert touched.last_activity_at > stale_activity


def test_completed_revoke_wins_against_an_in_flight_session_touch(postgres_db):
    from app.auth.tokens import hash_token
    from app.stores.identity_db import AuthSession, SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="revoke-touch@example.com", display_name="Revoke Touch")
    issued = store.issue_session(user_id=user["id"])
    with store._sessions() as raw:  # noqa: SLF001 - force the activity-touch branch
        record = raw.scalar(
            select(AuthSession).where(
                AuthSession.session_token_hash == hash_token(issued["token"])
            )
        )
        assert record is not None
        record.last_activity_at = datetime.now(UTC) - timedelta(minutes=5)
        raw.commit()

    touch_reached_database = threading.Event()
    revoke_completed = threading.Event()

    def pause_touch_until_revoke_finishes(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ):
        normalized = " ".join(str(statement).lower().split())
        if normalized.startswith("update auth_sessions set last_activity_at"):
            touch_reached_database.set()
            assert revoke_completed.wait(timeout=10)

    event.listen(store._engine, "before_cursor_execute", pause_touch_until_revoke_finishes)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            validation = executor.submit(store.validate_session, issued["token"])
            assert touch_reached_database.wait(timeout=10)
            assert store.revoke_session(issued["token"]) is True
            revoke_completed.set()
            assert validation.result(timeout=10) is None
    finally:
        revoke_completed.set()
        event.remove(store._engine, "before_cursor_execute", pause_touch_until_revoke_finishes)

    assert store.validate_session(issued["token"]) is None


def test_expired_session_fails_validation(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="s3@example.com", display_name="S3")
    issued = store.issue_session(user_id=user["id"], ttl_seconds=-1)
    assert store.validate_session(issued["token"]) is None


# --- T2 + T3: the FastAPI seam ------------------------------------------------


def _seam_app(store):
    from app.auth.tenancy import OrganizationContext, resolve_organization_context

    app = FastAPI()
    app.state.identity_store = store

    @app.get("/o/{organization_public_id}/ping")
    def ping(ctx: OrganizationContext = Depends(resolve_organization_context)):
        return {
            "organization_public_id": ctx.organization_public_id,
            "organization_id": ctx.organization_id,
            "role": ctx.membership_role,
        }

    return app


@pytest.fixture()
def seam(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    owner = store.create_user(email="owner@example.com", display_name="Owner")
    outsider = store.create_user(email="outsider@example.com", display_name="Outsider")
    ws = store.create_organization(name="Acme", created_by_user_id=owner["id"])
    store.add_membership(organization_id=ws["id"], user_id=owner["id"], role="owner")
    client = TestClient(_seam_app(store))
    return store, owner, outsider, ws, client


def test_member_resolves_organization_context(seam):
    store, owner, _, ws, client = seam
    token = store.issue_session(user_id=owner["id"])["token"]

    client.cookies.set("pdo_session", token)
    response = client.get(f"/o/{ws['public_id']}/ping")
    assert response.status_code == 200
    body = response.json()
    assert body["organization_public_id"] == ws["public_id"]
    assert body["organization_id"] == ws["id"]  # internal id resolved server-side
    assert body["role"] == "owner"


def test_non_member_gets_404_not_403(seam):
    store, _, outsider, ws, client = seam
    token = store.issue_session(user_id=outsider["id"])["token"]

    client.cookies.set("pdo_session", token)
    response = client.get(f"/o/{ws['public_id']}/ping")
    assert response.status_code == 404  # fail closed; no tenant enumeration


def test_unknown_organization_gets_404(seam):
    store, owner, _, _, client = seam
    token = store.issue_session(user_id=owner["id"])["token"]
    client.cookies.set("pdo_session", token)
    response = client.get("/o/doesnotexist/ping")
    assert response.status_code == 404


def test_missing_revoked_and_garbage_tokens_get_401(seam):
    store, owner, _, ws, client = seam
    url = f"/o/{ws['public_id']}/ping"

    assert client.get(url).status_code == 401  # no token
    client.cookies.set("pdo_session", "junk")
    assert client.get(url).status_code == 401

    token = store.issue_session(user_id=owner["id"])["token"]
    store.revoke_session(token)
    client.cookies.set("pdo_session", token)
    assert client.get(url).status_code == 401


def test_organization_scoped_filters_to_authorized_organization(seam):
    from app.auth.tenancy import OrganizationContext, organization_scoped
    from app.stores.identity_db import ChatSession

    store, owner, _, ws, _ = seam
    other_ws = store.create_organization(name="Other", created_by_user_id=owner["id"])
    project = store.create_project(
        organization_id=ws["id"], created_by_user_id=owner["id"], name="Tenancy project"
    )
    other_project = store.create_project(
        organization_id=other_ws["id"], created_by_user_id=owner["id"], name="Other project"
    )
    store.create_chat_session(
        organization_id=ws["id"], created_by_user_id=owner["id"], project_id=project["id"], title="mine", mode="scratch"
    )
    store.create_chat_session(
        organization_id=other_ws["id"], created_by_user_id=owner["id"], project_id=other_project["id"], title="other", mode="scratch"
    )

    membership = store.get_membership(organization_id=ws["id"], user_id=owner["id"])
    assert membership is not None
    ctx = OrganizationContext(
        user_id=owner["id"],
        organization_id=ws["id"],
        organization_public_id=ws["public_id"],
        organization_membership_id=membership["id"],
        membership_role="owner",
    )
    with store._sessions() as raw:  # noqa: SLF001
        rows = raw.scalars(organization_scoped(select(ChatSession), ChatSession, ctx)).all()
    assert [r.title for r in rows] == ["mine"]
