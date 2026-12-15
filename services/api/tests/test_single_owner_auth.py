"""Single-owner local setup and email/password login contracts."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import secrets
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.auth.bootstrap import build_session_payload
from app.auth.passwords import hash_password
from app.auth.session_transport import SESSION_COOKIE_NAME
from app.auth.tokens import hash_token
from app.stores.identity_db import (
    AuthCredential,
    HostedOwnerActivationGrant,
    Organization,
    OrganizationMembership,
    SqlAlchemyIdentityStore,
    SingleOwnerSetupConflict,
    User,
)


SETUP = {
    "email": "owner@example.com",
    "password": "correct-horse-battery-staple",
    "display_name": "Jon",
}


@pytest.fixture
def hosted_owner(monkeypatch):
    monkeypatch.setenv("FLY_APP_NAME", "pdo-leg10bench-api")
    monkeypatch.setenv("PDO_PUBLIC_WEB_ORIGIN", "https://pdo101.pages.dev")
    token = secrets.token_urlsafe(32)
    return token, {"Origin": "https://pdo101.pages.dev", "Authorization": "PDO-Owner-Activation " + token}


def test_hosted_owner_activates_once_even_after_prior_guesses_then_signs_in_normally(postgres_db, hosted_owner):
    from app.auth import throttle
    token, headers = hosted_owner
    with _harness(postgres_db, remote=True) as (store, client):
        assert client.post("/auth/login", json=SETUP).status_code == 401
        store.issue_hosted_owner_activation(hash_token(token))
        for _ in range(store.LOGIN_ATTEMPT_THRESHOLD):
            throttle.note_login_failure(store, SETUP["email"])
        assert client.post("/auth/login", json=SETUP).status_code == 429
        activated = client.post("/auth/login", json=SETUP, headers=headers)
        assert activated.status_code == 200
        assert token not in activated.text and "token" not in activated.json()
        assert SESSION_COOKIE_NAME in activated.cookies
        assert client.get("/api/user/account").json()["user"]["id"] == activated.json()["user"]["id"]
        client.cookies.clear()
        assert client.post("/auth/login", json=SETUP, headers=headers).status_code == 403
        assert client.post("/auth/login", json=SETUP).json()["user"]["id"] == activated.json()["user"]["id"]
        assert _row_counts(store)["owners"] == _row_counts(store)["password_credentials"] == 1
        with pytest.raises(SingleOwnerSetupConflict):
            store.issue_hosted_owner_activation(hash_token(secrets.token_urlsafe(32)))


def test_grant_absent_invalid_replaced_expired_or_wrong_origin_cannot_activate(postgres_db, hosted_owner, monkeypatch):
    token, headers = hosted_owner
    wrong = secrets.token_urlsafe(32)
    with _harness(postgres_db, remote=True) as (store, client):
        def denied(h):
            response = client.post("/auth/login", json=SETUP, headers=h)
            assert response.status_code == 403 and response.json() == {"detail": "owner activation is unavailable"}
            assert not response.cookies

        denied(headers)
        store.issue_hosted_owner_activation(hash_token(wrong))
        store.issue_hosted_owner_activation(hash_token(token))
        with store._sessions() as db:
            grant = db.get(HostedOwnerActivationGrant, 1)
            assert grant.token_digest == hash_token(token) and grant.token_digest != token
            assert datetime.now(UTC) + timedelta(minutes=14) < grant.expires_at < datetime.now(UTC) + timedelta(minutes=16)
        denied({**headers, "Authorization": "PDO-Owner-Activation " + wrong})
        denied({**headers, "Authorization": "PDO-Owner-Activation malformed"})
        denied({**headers, "Origin": "https://other.invalid"})
        denied({"Authorization": headers["Authorization"]})
        with monkeypatch.context() as context:
            context.setenv("FLY_APP_NAME", "another-app")
            denied(headers)
        assert client.post("/auth/login", json={"email": SETUP["email"], "password": "short"},
                           headers=headers).status_code == 422
        assert store.hosted_owner_grant_is_valid(hash_token(token))
        with store._sessions.begin() as db:
            db.get(HostedOwnerActivationGrant, 1).expires_at = datetime.now(UTC) - timedelta(seconds=1)
        denied(headers)
        assert _row_counts(store)["users"] == 0


def test_hosted_grant_preserves_existing_human_identity(postgres_db, hosted_owner):
    token, headers = hosted_owner
    with _harness(postgres_db, remote=True) as (store, client):
        existing, _, _ = _create_passwordless_owner(store, email=SETUP["email"])
        store.issue_hosted_owner_activation(hash_token(token))
        assert client.post("/auth/login", json={**SETUP, "email": "someone-else@example.test"},
                           headers=headers).status_code == 403
        assert _row_counts(store)["password_credentials"] == 0
        assert client.post("/auth/login", json=SETUP, headers=headers).json()["user"]["id"] == existing["id"]


def test_two_passwordless_owners_refuse_both_issue_and_redemption(postgres_db, hosted_owner):
    token, headers = hosted_owner
    with _harness(postgres_db, remote=True) as (store, client):
        store.issue_hosted_owner_activation(hash_token(token))
        _create_passwordless_owner(store, email=SETUP["email"])
        _create_passwordless_owner(store, email="other@example.test")
        with pytest.raises(SingleOwnerSetupConflict):
            store.issue_hosted_owner_activation(hash_token(secrets.token_urlsafe(32)))
        assert client.post("/auth/login", json=SETUP, headers=headers).status_code == 403
        assert _row_counts(store)["password_credentials"] == 0


def test_ordinary_password_recovers_if_session_creation_fails_after_activation(postgres_db, hosted_owner, monkeypatch):
    from app.routes import auth
    from fastapi import HTTPException
    token, headers = hosted_owner
    with _harness(postgres_db, remote=True) as (store, client):
        store.issue_hosted_owner_activation(hash_token(token))
        with monkeypatch.context() as context:
            def unavailable(*args, **kwargs):
                raise HTTPException(status_code=503, detail="session unavailable")
            context.setattr(auth, "build_session_payload", unavailable)
            assert client.post("/auth/login", json=SETUP, headers=headers).status_code == 503
        assert not store.hosted_owner_grant_is_valid(hash_token(token))
        assert client.post("/auth/login", json=SETUP).status_code == 200
        assert _row_counts(store)["password_credentials"] == 1


def test_concurrent_hosted_redemption_has_one_winner_and_no_partial_identity(postgres_db):
    digest = hash_token(secrets.token_urlsafe(32))
    stores = [SqlAlchemyIdentityStore(postgres_db), SqlAlchemyIdentityStore(postgres_db)]
    stores[0].issue_hosted_owner_activation(digest)
    hashed = hash_password("synthetic fixture password")

    def redeem(index):
        try:
            stores[index].configure_single_owner_credentials(email=f"fixture{index}@example.test",
                display_name="", password_hash=hashed, hosted_grant_digest=digest)
            return True
        except SingleOwnerSetupConflict:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(redeem, [0, 1])) == [False, True]
    assert _row_counts(stores[0]) == {"users": 1, "organizations": 1, "memberships": 1, "owners": 1, "password_credentials": 1}
    assert not stores[0].hosted_owner_grant_is_valid(digest)


@pytest.fixture(autouse=True)
def _single_owner_mode(monkeypatch):
    monkeypatch.setenv("PDO_SINGLE_OWNER", "1")


def test_single_owner_detection_fails_closed_when_config_is_unavailable(monkeypatch):
    from app.auth import single_owner

    def unavailable_config() -> bool:
        raise RuntimeError("configuration unavailable")

    monkeypatch.delenv("PDO_SINGLE_OWNER")
    monkeypatch.setattr(single_owner, "_configured_single_owner", unavailable_config)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    assert single_owner.single_owner_enabled(request) is True


@contextmanager
def _harness(postgres_db, *, runtime_mode: str = "local", remote: bool = False):
    from app.routes.auth import router

    store = SqlAlchemyIdentityStore(postgres_db)
    app = FastAPI()
    app.state.identity_store = store
    app.state.runtime_mode = runtime_mode

    if remote:

        @app.middleware("http")
        async def _force_remote_client(request: Request, call_next):
            request.scope["client"] = ("203.0.113.10", 55123)
            return await call_next(request)

    app.include_router(router)
    with TestClient(app) as client:
        yield store, client


def _row_counts(store: SqlAlchemyIdentityStore) -> dict[str, int]:
    with store._sessions() as session:
        return {
            "users": session.scalar(select(func.count()).select_from(User)) or 0,
            "organizations": session.scalar(select(func.count()).select_from(Organization)) or 0,
            "memberships": session.scalar(
                select(func.count()).select_from(OrganizationMembership)
            )
            or 0,
            "owners": session.scalar(
                select(func.count(func.distinct(OrganizationMembership.user_id))).where(
                    OrganizationMembership.role == "owner",
                    OrganizationMembership.status == "active",
                )
            )
            or 0,
            "password_credentials": session.scalar(
                select(func.count()).select_from(AuthCredential).where(
                    AuthCredential.provider == "password"
                )
            )
            or 0,
        }


def _create_passwordless_owner(
    store: SqlAlchemyIdentityStore,
    *,
    email: str = "owner@local.pdo",
    account_kind: str = "human",
):
    user = store.create_user(
        email=email,
        display_name="PDO Internal",
        account_kind=account_kind,
    )
    organization = store.create_organization(
        name=f"{email} organization",
        created_by_user_id=user["id"],
    )
    membership = store.add_membership(
        organization_id=organization["id"],
        user_id=user["id"],
        role="owner",
    )
    return user, organization, membership


def test_user_account_kind_defaults_to_human_and_accepts_explicit_test(postgres_db):
    store = SqlAlchemyIdentityStore(postgres_db)

    human = store.create_user(email="human@example.com", display_name="Human")
    test_id = store.create_user(
        email="synthetic@example.com",
        display_name="Synthetic",
        account_kind="test",
    )

    assert human["account_kind"] == "human"
    assert test_id["account_kind"] == "test"


def test_user_account_kind_rejects_unsupported_values(postgres_db):
    store = SqlAlchemyIdentityStore(postgres_db)

    with pytest.raises(ValueError, match="account_kind"):
        store.create_user(
            email="application-invalid@example.com",
            display_name="Invalid",
            account_kind="robot",
        )

    with store._sessions() as session:
        session.add(
            User(
                email_normalized="database-invalid@example.com",
                display_name="Invalid",
                status="active",
                account_kind="robot",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_setup_status_is_guarded_by_mode_loopback_and_single_owner_flag(
    postgres_db, monkeypatch
):
    with _harness(postgres_db) as (_, client):
        assert client.get("/auth/local-owner/setup-status").status_code == 200

    with _harness(postgres_db, runtime_mode="production") as (_, client):
        assert client.get("/auth/local-owner/setup-status").status_code == 403

    with _harness(postgres_db, remote=True) as (_, client):
        assert client.get("/auth/local-owner/setup-status").status_code == 403

    monkeypatch.setenv("PDO_SINGLE_OWNER", "0")
    with _harness(postgres_db) as (_, client):
        assert client.get("/auth/local-owner/setup-status").status_code == 403


def test_first_setup_creates_one_owner_credential_and_cookie_session(postgres_db):
    with _harness(postgres_db) as (store, client):
        assert client.get("/auth/local-owner/setup-status").json() == {
            "setup_required": True
        }

        response = client.post("/auth/local-owner/setup", json=SETUP)

        assert response.status_code == 200
        assert response.cookies.get(SESSION_COOKIE_NAME, "").startswith("pdo_")
        assert response.json()["user"]["email"] == "owner@example.com"
        assert response.json().get("project") is None
        assert response.json().get("chat_session") is None
        assert client.get("/api/user/account").json().get("project") is None
        assert _row_counts(store) == {
            "users": 1,
            "organizations": 1,
            "memberships": 1,
            "owners": 1,
            "password_credentials": 1,
        }
        credential = store.find_password_credential(SETUP["email"])
        assert credential is not None
        assert credential["password_hash"].startswith("$argon2")
        assert client.get("/auth/local-owner/setup-status").json() == {
            "setup_required": False
        }


def test_existing_passwordless_owner_keeps_identity_and_workspace_context(postgres_db):
    with _harness(postgres_db) as (store, client):
        user, organization, membership = _create_passwordless_owner(
            store, email=SETUP["email"]
        )
        before = build_session_payload(store, user=user, organization=organization)

        response = client.post("/auth/local-owner/setup", json=SETUP)

        assert response.status_code == 200
        body = response.json()
        assert body["user"]["id"] == user["id"]
        assert body["organization"]["public_id"] == organization["public_id"]
        assert body.get("project") is None
        assert body.get("chat_session") is None
        assert before.get("project") is None
        assert before.get("chat_session") is None
        after_membership = store.get_membership(
            organization_id=organization["id"], user_id=user["id"]
        )
        assert after_membership["id"] == membership["id"]
        assert store.get_user(user["id"])["email_normalized"] == "owner@example.com"


def test_configured_password_is_hashed_and_normal_login_succeeds(postgres_db, monkeypatch):
    from app.routes import auth as auth_routes

    rejection_events: list[tuple[str, dict[str, str]]] = []

    def capture_rejection(event_format, reason, *, extra):
        assert event_format == "auth.login_rejected reason=%s"
        rejection_events.append((reason, extra["auth_login_rejection"]))

    monkeypatch.setattr(auth_routes.log, "warning", capture_rejection)

    with _harness(postgres_db) as (store, client):
        setup = client.post("/auth/local-owner/setup", json=SETUP)
        assert setup.status_code == 200

        credential = store.find_password_credential("OWNER@example.com")
        assert credential is not None
        assert credential["password_hash"] != SETUP["password"]
        assert credential["password_hash"].startswith("$argon2")

        client.cookies.clear()
        login = client.post(
            "/auth/login",
            json={"email": "OWNER@example.com", "password": SETUP["password"]},
        )
        assert login.status_code == 200
        assert login.json()["user"]["id"] == setup.json()["user"]["id"]

        wrong = client.post(
            "/auth/login",
            json={"email": SETUP["email"], "password": "definitely-wrong"},
        )
        unknown = client.post(
            "/auth/login",
            json={"email": "missing@example.com", "password": "definitely-wrong"},
        )
        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json() == unknown.json() == {"detail": "invalid credentials"}
        rejection_reasons = [reason for reason, _ in rejection_events]
        assert rejection_reasons == ["password_mismatch", "credential_missing"]
        assert all(reason == event["reason"] for reason, event in rejection_events)
        assert all(set(event) == {"reason"} for _, event in rejection_events)


def test_setup_replay_is_409_without_a_second_owner_or_credential(postgres_db):
    with _harness(postgres_db) as (store, client):
        assert client.post("/auth/local-owner/setup", json=SETUP).status_code == 200
        replay = client.post(
            "/auth/local-owner/setup",
            json=SETUP,
        )
        assert replay.status_code == 409
        assert _row_counts(store)["owners"] == 1
        assert _row_counts(store)["password_credentials"] == 1
        assert store.find_password_credential(SETUP["email"]) is not None


def test_concurrent_store_setup_commits_exactly_once(postgres_db):
    stores = [
        SqlAlchemyIdentityStore(postgres_db),
        SqlAlchemyIdentityStore(postgres_db),
    ]

    def configure(store: SqlAlchemyIdentityStore, email: str):
        return store.configure_single_owner_credentials(
            email=email,
            display_name="Owner",
            password_hash=hash_password("correct-horse-battery-staple"),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(configure, stores[0], "first@example.com"),
            pool.submit(configure, stores[1], "second@example.com"),
        ]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(("ok", future.result()))
            except Exception as exc:  # exact error type is an implementation detail
                outcomes.append(("error", exc))

    assert [kind for kind, _ in outcomes].count("ok") == 1
    assert [kind for kind, _ in outcomes].count("error") == 1
    assert _row_counts(stores[0])["owners"] == 1
    assert _row_counts(stores[0])["password_credentials"] == 1


def test_duplicate_email_rolls_back_without_mutating_passwordless_owner(postgres_db):
    with _harness(postgres_db) as (store, client):
        owner, _, _ = _create_passwordless_owner(store)
        store.create_user(email="taken@example.com", display_name="Taken")
        before = _row_counts(store)

        response = client.post(
            "/auth/local-owner/setup",
            json={**SETUP, "email": "taken@example.com"},
        )

        assert response.status_code == 409
        assert _row_counts(store) == before
        assert store.get_user(owner["id"])["email_normalized"] == "owner@local.pdo"
        assert store.find_password_credential("taken@example.com") is None


def test_multiple_human_owners_select_submitted_owner_without_partial_writes(postgres_db):
    with _harness(postgres_db) as (store, client):
        first, _, _ = _create_passwordless_owner(store)
        second = store.create_user(email=SETUP["email"], display_name="Second")
        second_org = store.create_organization(
            name="Second organization", created_by_user_id=second["id"]
        )
        store.add_membership(
            organization_id=second_org["id"], user_id=second["id"], role="owner"
        )
        before = _row_counts(store)

        status = client.get("/auth/local-owner/setup-status")
        assert status.status_code == 200
        assert status.json() == {"setup_required": True}

        response = client.post("/auth/local-owner/setup", json=SETUP)

        assert response.status_code == 200
        assert response.json()["user"]["id"] == second["id"]
        assert store.find_password_credential(SETUP["email"])["user_id"] == second["id"]
        assert store.find_password_credential(first["email_normalized"]) is None
        assert _row_counts(store) == {**before, "password_credentials": 1}
        assert client.get("/auth/local-owner/setup-status").json() == {
            "setup_required": False
        }


def test_test_id_owners_are_ignored_and_cannot_be_setup_targets(postgres_db):
    test_id_emails = tuple(
        f"synthetic-owner-{index}@example.test" for index in range(4)
    )
    with _harness(postgres_db) as (store, client):
        for email in test_id_emails:
            _create_passwordless_owner(store, email=email, account_kind="test")
        before = _row_counts(store)

        status = client.get("/auth/local-owner/setup-status")
        assert status.status_code == 200
        assert status.json() == {"setup_required": True}

        response = client.post(
            "/auth/local-owner/setup",
            json={**SETUP, "email": test_id_emails[0]},
        )

        assert response.status_code == 409
        assert _row_counts(store) == before
        assert store.find_password_credential(test_id_emails[0]) is None


def test_single_owner_mode_disables_self_service_signup(postgres_db):
    with _harness(postgres_db) as (_, client):
        response = client.post(
            "/auth/signup",
            json={"email": "new@example.com", "password": "long-enough-password"},
        )
        assert response.status_code == 403
        assert response.json() == {"detail": "self-service signup is disabled"}
