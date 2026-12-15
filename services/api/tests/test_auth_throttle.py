"""Phase 0 auth plan v2 — Task 4: login attempt throttling.

10 failures inside the 15-minute window lock the identifier for 15 minutes
(429 + Retry-After), success resets the counter, and unknown emails throttle
identically (no account enumeration via throttle behavior). Uses its own
auth_login_attempts table; auth_oauth_attempts is untouched.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

SIGNUP = {"email": "jon@example.com", "password": "hunter2hunter2", "display_name": "Jon"}


@pytest.fixture
def auth_client(postgres_db):
    from app.routes.auth import router
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    app = FastAPI()
    app.state.identity_store = store
    app.include_router(router)
    with TestClient(app) as client:
        yield store, client


def _fail_login(client, n: int, email: str = SIGNUP["email"]) -> None:
    for _ in range(n):
        response = client.post("/auth/login", json={"email": email, "password": "wrong-password"})
        assert response.status_code == 401


def test_lockout_after_threshold_even_with_correct_password(auth_client):
    _store, client = auth_client
    client.post("/auth/signup", json=SIGNUP)

    _fail_login(client, 10)

    locked = client.post(
        "/auth/login", json={"email": SIGNUP["email"], "password": SIGNUP["password"]}
    )
    assert locked.status_code == 429
    assert int(locked.headers.get("retry-after", "0")) > 0


def test_success_resets_failure_counter(auth_client):
    _store, client = auth_client
    client.post("/auth/signup", json=SIGNUP)

    _fail_login(client, 5)
    ok = client.post(
        "/auth/login", json={"email": SIGNUP["email"], "password": SIGNUP["password"]}
    )
    assert ok.status_code == 200

    # Counter was cleared: 9 more failures stay under the threshold.
    _fail_login(client, 9)
    ok_again = client.post(
        "/auth/login", json={"email": SIGNUP["email"], "password": SIGNUP["password"]}
    )
    assert ok_again.status_code == 200


def test_unknown_email_throttles_identically(auth_client):
    _store, client = auth_client
    _fail_login(client, 10, email="ghost@example.com")
    locked = client.post(
        "/auth/login", json={"email": "ghost@example.com", "password": "whatever1"}
    )
    assert locked.status_code == 429
