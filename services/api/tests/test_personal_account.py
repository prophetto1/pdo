"""End-to-end account security with the existing FastAPI routes and PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.auth.passwords import hash_password
from app.routes.auth import router
from app.stores.identity_db import AuthCredential, RECOVERY_KEY_PROVIDER, SqlAlchemyIdentityStore


EMAIL = "account@example.test"
PASSWORD = "first fixture password"
NEW_PASSWORD = "second fixture password"


@pytest.fixture
def account_app(postgres_db, monkeypatch):
    monkeypatch.setenv("PDO_SINGLE_OWNER", "1")
    store = SqlAlchemyIdentityStore(postgres_db)
    store.configure_single_owner_credentials(
        email=EMAIL, display_name="Owner", password_hash=hash_password(PASSWORD)
    )
    app = FastAPI()
    app.state.identity_store = store
    app.include_router(router)
    return app


def login(client, email=EMAIL, password=PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password})


def change(client, path, data, method="POST"):
    return client.request(
        method, path, json=data, headers={"X-CSRF-Token": client.cookies.get("pdo_csrf", "")}
    )


def key_for(client):
    result = change(client, "/api/user/account/recovery-key", {"current_password": PASSWORD})
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    return result.json()["recovery_key"]


def test_profile_reopen_email_and_wrong_password_are_scoped(account_app):
    with TestClient(account_app) as client, TestClient(account_app) as peer:
        owner = login(client).json()["user"]["id"]
        assert login(peer).status_code == 200
        data = {"display_name": "Updated Owner"}
        assert client.patch("/api/user/account", json=data).status_code == 403
        assert (
            change(
                client, "/api/user/account", {**data, "user_id": "someone-else"}, "PATCH"
            ).status_code
            == 422
        )
        assert (
            change(client, "/api/user/account", data, "PATCH").json()["user"]["display_name"]
            == "Updated Owner"
        )
        assert client.get("/api/user/account").json()["user"]["display_name"] == "Updated Owner"
        fields = {"email": "NEW@example.test", "current_password": "incorrect"}
        assert change(client, "/api/user/account", fields, "PATCH").status_code == 400
        assert client.get("/api/user/account").json()["user"]["email"] == EMAIL
        key = key_for(client)
        fields["current_password"] = PASSWORD
        result = change(client, "/api/user/account", fields, "PATCH")
        assert result.status_code == 200
        assert result.json()["user"]["id"] == owner
        assert result.json()["user"]["email"] == "new@example.test"
        assert peer.get("/api/user/account").status_code == 401
        with TestClient(account_app) as fresh:
            assert login(fresh).status_code == 401
            assert login(fresh, "new@example.test").json()["user"]["id"] == owner
        with TestClient(account_app) as logged_out:
            old = {"email": EMAIL, "new_password": NEW_PASSWORD, "recovery_key": key}
            assert logged_out.post("/auth/reset-password", json=old).status_code == 400
            assert (
                logged_out.post(
                    "/auth/reset-password", json={**old, "email": "new@example.test"}
                ).status_code
                == 200
            )


def test_password_change_revokes_other_sessions_and_requires_current_password(account_app):
    with TestClient(account_app) as client, TestClient(account_app) as peer:
        login(client)
        login(peer)
        key = key_for(client)
        request = {"current_password": "wrong", "new_password": NEW_PASSWORD}
        assert change(client, "/api/user/account/password", request).status_code == 400
        assert (
            change(
                client,
                "/api/user/account/password",
                {"current_password": PASSWORD, "new_password": PASSWORD},
            ).status_code
            == 400
        )
        assert (
            change(
                client, "/api/user/account/password", {**request, "current_password": PASSWORD}
            ).status_code
            == 200
        )
        assert client.get("/api/user/account").status_code == 200
        assert not client.get("/api/user/account/security").json()["recovery_key_enabled"]
        with TestClient(account_app) as visitor:
            assert (
                visitor.post(
                    "/auth/reset-password",
                    json={
                        "email": EMAIL,
                        "recovery_key": key,
                        "new_password": "unused fixture password",
                    },
                ).status_code
                == 400
            )
        assert peer.get("/api/user/account").status_code == 401
        with TestClient(account_app) as fresh:
            assert login(fresh).status_code == 401
            assert login(fresh, password=NEW_PASSWORD).status_code == 200


def test_recovery_key_one_use_replacement_and_ordinary_login(account_app):
    with TestClient(account_app) as client, TestClient(account_app) as visitor:
        login(client)
        security = "/api/user/account/security"
        assert client.get(security).json() == {
            "profile_edit_enabled": True,
            "password_enabled": True,
            "email_change_enabled": True,
            "recovery_key_enabled": False,
        }
        old_key = key_for(client)
        key = key_for(client)
        assert key != old_key
        assert client.get(security).json()["recovery_key_enabled"]
        with account_app.state.identity_store._sessions() as db:
            saved = db.scalar(
                select(AuthCredential).where(AuthCredential.provider == RECOVERY_KEY_PROVIDER)
            )
            assert saved.password_hash and key not in str(saved.__dict__.values())
        fields = {"email": EMAIL, "new_password": NEW_PASSWORD, "recovery_key": old_key}
        rejected = visitor.post("/auth/reset-password", json=fields)
        assert rejected.status_code == 400
        unknown = visitor.post(
            "/auth/reset-password", json={**fields, "email": "absent@example.test"}
        )
        assert rejected.json() == unknown.json()
        fields["recovery_key"] = key
        assert visitor.post("/auth/reset-password", json=fields).status_code == 200
        assert visitor.post("/auth/reset-password", json=fields).status_code == 400
        assert client.get(security).status_code == 401
        assert login(visitor).status_code == 401
        assert login(visitor, password=NEW_PASSWORD).status_code == 200
        assert visitor.get(security).json()["recovery_key_enabled"] is False


def test_only_one_concurrent_reset_can_consume_the_key(account_app):
    with TestClient(account_app) as client:
        login(client)
        key = key_for(client)

    def change_once(value):
        with TestClient(account_app) as visitor:
            return visitor.post(
                "/auth/reset-password",
                json={
                    "email": EMAIL,
                    "recovery_key": key,
                    "new_password": value,
                },
            ).status_code

    guesses = ["first concurrent replacement", "other concurrent replacement"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(change_once, guesses))
    assert sorted(results) == [200, 400]
    with TestClient(account_app) as fresh:
        assert login(fresh, password=guesses[results.index(200)]).status_code == 200


def test_other_account_inactive_or_unverified_inputs(account_app, monkeypatch):
    store = account_app.state.identity_store
    other = store.create_user(email="other@example.test", display_name="Other")
    with TestClient(account_app) as client:
        assert client.get("/api/user/account/security").status_code == 401
        assert (
            client.post(
                "/api/user/account/password",
                json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            ).status_code
            == 401
        )
        login(client)
        assert (
            change(
                client,
                "/api/user/account",
                {
                    "email": other["email_normalized"],
                    "display_name": "Discard",
                    "current_password": PASSWORD,
                },
                "PATCH",
            ).status_code
            == 409
        )
        assert client.get("/api/user/account").json()["user"]["display_name"] == "Owner"
        assert store.get_user(other["id"])["display_name"] == "Other"
        invalid = change(
            client,
            "/api/user/account/recovery-key",
            {"current_password": PASSWORD, "unknown": PASSWORD},
        )
        assert invalid.status_code == 422 and PASSWORD not in invalid.text
        monkeypatch.setenv("PDO_SINGLE_OWNER", "0")
        assert client.get("/api/user/account/security").json()["email_change_enabled"] is False
        assert (
            change(
                client,
                "/api/user/account",
                {"email": "third@example.test", "current_password": PASSWORD},
                "PATCH",
            ).status_code
            == 403
        )


def test_organization_managed_test_id_cannot_replace_its_identity(account_app):
    store = account_app.state.identity_store
    with TestClient(account_app) as owner:
        account = login(owner).json()
        organization = store.list_organizations_for_user(account["user"]["id"])[0]
        store.create_test_id(
            organization_id=organization["id"],
            created_by_user_id=account["user"]["id"],
            email="fixture-test@example.test",
            display_name="Managed",
            role="member",
            password_hash=hash_password(PASSWORD),
        )
    with TestClient(account_app) as managed:
        assert login(managed, "fixture-test@example.test").status_code == 200
        assert not any(managed.get("/api/user/account/security").json().values())
        assert (
            change(managed, "/api/user/account", {"display_name": "Other"}, "PATCH").status_code
            == 403
        )
        assert (
            change(
                managed,
                "/api/user/account/password",
                {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            ).status_code
            == 403
        )
        assert (
            change(
                managed, "/api/user/account/recovery-key", {"current_password": PASSWORD}
            ).status_code
            == 403
        )


def test_email_rename_invalidates_old_login_and_requires_the_sole_owner(account_app):
    from app.stores.identity_db import CredentialChangedDuringLogin

    store = account_app.state.identity_store
    with TestClient(account_app) as client:
        owner = login(client).json()["user"]["id"]

        def rename(email):
            return change(
                client, "/api/user/account", {"email": email, "current_password": PASSWORD}, "PATCH"
            )

        old = store.find_password_credential(EMAIL)
        assert rename("changed@example.test").status_code == 200
        assert store.get_user(owner)["email_normalized"] == "changed@example.test"
        with pytest.raises(CredentialChangedDuringLogin):
            store.issue_session(
                user_id=owner,
                expected_password_credential_id=old["id"],
                expected_password_hash=old["password_hash"],
            )

    member = store.create_user(email="member@example.test", display_name="Member")
    store.add_password_credential(
        user_id=member["id"],
        email_normalized=member["email_normalized"],
        password_hash=hash_password(PASSWORD),
    )
    with TestClient(account_app) as member_client:
        # This legacy human has a password, but is not the designated sole owner.
        raw = store.issue_session(user_id=member["id"])["token"]
        member_client.cookies.set("pdo_session", raw)
        member_client.cookies.set("pdo_csrf", "test-csrf")
        assert not member_client.get("/api/user/account/security").json()["email_change_enabled"]
        assert (
            change(
                member_client,
                "/api/user/account",
                {"email": "move@example.test", "current_password": PASSWORD},
                "PATCH",
            ).status_code
            == 403
        )


@pytest.mark.parametrize("private_state", ["busy", "inactive", "managed_account"])
def test_public_recovery_returns_one_message_before_key_verification(
    account_app, monkeypatch, private_state
):
    from app.stores.identity_db import PersonalAccountError

    store = account_app.state.identity_store

    def changed_concurrently(**fields):
        raise PersonalAccountError(private_state)

    with TestClient(account_app) as client:
        fields = {
            "email": "absent@example.test",
            "recovery_key": "unused",
            "new_password": NEW_PASSWORD,
        }
        ordinary = client.post("/auth/reset-password", json=fields)
        monkeypatch.setattr(store, "reset_personal_password", changed_concurrently)
        pending = client.post("/auth/reset-password", json={**fields, "email": EMAIL})
        assert pending.status_code == ordinary.status_code == 400
        assert pending.json() == ordinary.json()
