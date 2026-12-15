"""Organization-owned Test ID lifecycle contracts."""

from __future__ import annotations

from contextlib import contextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.auth.session_transport import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
)
from app.stores.identity_db import (
    AuthCredential,
    OrganizationMembership,
    SqlAlchemyIdentityStore,
    User,
)


PASSWORD = "correct-horse-battery-staple"


@contextmanager
def _harness(postgres_db, *, actor_role: str = "owner"):
    from app.routes.test_ids import router

    store = SqlAlchemyIdentityStore(postgres_db)
    actor = store.create_user(
        email=f"{actor_role}-actor@example.test",
        display_name=f"{actor_role.title()} actor",
    )
    organization = store.create_organization(
        name="Test ID organization",
        created_by_user_id=actor["id"],
    )
    store.add_membership(
        organization_id=organization["id"],
        user_id=actor["id"],
        role=actor_role,
    )
    issued = store.issue_session(
        user_id=actor["id"],
        active_organization_id=organization["id"],
    )
    app = FastAPI()
    app.state.identity_store = store
    app.include_router(router)
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, issued["token"])
        client.cookies.set(CSRF_COOKIE_NAME, "test-csrf-token")
        client.headers[CSRF_HEADER_NAME] = "test-csrf-token"
        yield store, client, actor, organization


def _payload(index: int = 1, *, role: str = "member") -> dict[str, str]:
    return {
        "email": f"synthetic-{index}@example.test",
        "display_name": f"Synthetic {index}",
        "password": PASSWORD,
        "role": role,
    }


def _counts(store: SqlAlchemyIdentityStore) -> dict[str, int]:
    with store._sessions() as session:
        return {
            "users": session.scalar(select(func.count()).select_from(User)) or 0,
            "credentials": session.scalar(
                select(func.count()).select_from(AuthCredential)
            )
            or 0,
            "memberships": session.scalar(
                select(func.count()).select_from(OrganizationMembership)
            )
            or 0,
        }


def _test_user(store: SqlAlchemyIdentityStore, test_id_public_id: str) -> User:
    with store._sessions() as session:
        user = session.scalar(
            select(User).where(User.test_id_public_id == test_id_public_id)
        )
        assert user is not None
        session.expunge(user)
        return user


def test_owner_creates_and_lists_test_id_atomically(postgres_db):
    with _harness(postgres_db) as (store, client, _actor, organization):
        before = _counts(store)

        created = client.post(
            f"/api/o/{organization['public_id']}/test-ids",
            json=_payload(),
        )

        assert created.status_code == 201
        body = created.json()
        assert body == {
            "id": body["id"],
            "email": "synthetic-1@example.test",
            "display_name": "Synthetic 1",
            "role": "member",
            "status": "active",
            "created_at": body["created_at"],
        }
        user = _test_user(store, body["id"])
        assert body["id"].startswith("tid_")
        assert body["id"] != str(user.id)
        assert store.get_user(user.id)["account_kind"] == "test"
        assert store.find_password_credential(body["email"])["user_id"] == str(user.id)
        assert _counts(store) == {
            "users": before["users"] + 1,
            "credentials": before["credentials"] + 1,
            "memberships": before["memberships"] + 1,
        }

        listed = client.get(f"/api/o/{organization['public_id']}/test-ids")
        assert listed.status_code == 200
        assert listed.json() == {"items": [body]}


def test_non_owner_cannot_manage_test_ids(postgres_db):
    for role in ("admin", "member"):
        with _harness(postgres_db, actor_role=role) as (_store, client, _actor, organization):
            path = f"/api/o/{organization['public_id']}/test-ids"
            assert client.get(path).status_code == 403
            assert client.post(path, json=_payload()).status_code == 403


def test_duplicate_email_rolls_back_every_record(postgres_db):
    with _harness(postgres_db) as (store, client, _actor, organization):
        path = f"/api/o/{organization['public_id']}/test-ids"
        assert client.post(path, json=_payload()).status_code == 201
        before = _counts(store)

        duplicate = client.post(path, json=_payload())

        assert duplicate.status_code == 409
        assert _counts(store) == before


def test_invalid_email_is_rejected_before_any_record_is_created(postgres_db):
    with _harness(postgres_db) as (store, client, _actor, organization):
        before = _counts(store)
        payload = _payload()
        payload["email"] = "not-an-email"

        response = client.post(
            f"/api/o/{organization['public_id']}/test-ids",
            json=payload,
        )

        assert response.status_code == 422
        assert _counts(store) == before


def test_status_change_revokes_sessions_and_human_targets_fail_closed(postgres_db):
    with _harness(postgres_db) as (store, client, actor, organization):
        base = f"/api/o/{organization['public_id']}/test-ids"
        created = client.post(base, json=_payload()).json()
        user = _test_user(store, created["id"])
        test_session = store.issue_session(
            user_id=user.id,
            active_organization_id=organization["id"],
        )

        inactive = client.patch(
            f"{base}/{created['id']}",
            json={"status": "inactive"},
        )

        assert inactive.status_code == 200
        assert inactive.json()["status"] == "inactive"
        assert store.validate_session(test_session["token"]) is None
        assert client.patch(
            f"{base}/{actor['id']}",
            json={"status": "inactive"},
        ).status_code == 422
        assert client.delete(f"{base}/{actor['id']}").status_code == 422
        absent_public_id = "tid_00000000000000000000"
        assert client.patch(
            f"{base}/{absent_public_id}",
            json={"status": "inactive"},
        ).status_code == 404
        assert client.delete(f"{base}/{absent_public_id}").status_code == 404

        active = client.patch(
            f"{base}/{created['id']}",
            json={"status": "active"},
        )
        assert active.status_code == 200
        assert active.json()["status"] == "active"


def test_delete_rejects_other_organization_membership_then_hard_deletes(postgres_db):
    with _harness(postgres_db) as (store, client, actor, organization):
        base = f"/api/o/{organization['public_id']}/test-ids"
        created = client.post(base, json=_payload()).json()
        user = _test_user(store, created["id"])
        other = store.create_organization(
            name="Other organization",
            created_by_user_id=actor["id"],
        )
        store.add_membership(
            organization_id=other["id"],
            user_id=user.id,
            role="member",
        )

        blocked = client.delete(f"{base}/{created['id']}")

        assert blocked.status_code == 409
        assert store.get_user(user.id) is not None

        with store._sessions() as session:
            extra = session.scalar(
                select(OrganizationMembership).where(
                    OrganizationMembership.organization_id == other["id"],
                    OrganizationMembership.user_id == user.id,
                )
            )
            session.delete(extra)
            session.commit()

        deleted = client.delete(f"{base}/{created['id']}")

        assert deleted.status_code == 204
        assert store.get_user(user.id) is None
        assert store.find_password_credential(created["email"]) is None


def test_cross_organization_target_is_not_found(postgres_db):
    with _harness(postgres_db) as (store, client, actor, organization):
        other = store.create_organization(
            name="Other organization",
            created_by_user_id=actor["id"],
        )
        store.add_membership(
            organization_id=other["id"],
            user_id=actor["id"],
            role="owner",
        )
        foreign = store.create_test_id(
            organization_id=other["id"],
            created_by_user_id=actor["id"],
            email="foreign@example.test",
            display_name="Foreign",
            password_hash="not-a-real-hash",
            role="member",
        )
        base = f"/api/o/{organization['public_id']}/test-ids"

        assert client.patch(
            f"{base}/{foreign['id']}",
            json={"status": "inactive"},
        ).status_code == 404
        assert client.delete(f"{base}/{foreign['id']}").status_code == 404
