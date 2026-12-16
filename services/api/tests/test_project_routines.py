from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.tenancy import ProjectContext, resolve_project_context
from app.routes.routines import router
from app.security import create_security_middleware


def test_run_now_browser_preflight_allows_the_idempotency_header():
    origin = "https://pdo-web.example.test"
    app = FastAPI()
    app.include_router(router)
    app.add_middleware(create_security_middleware(
        get_config=lambda: {"security": {"allowed_origins": [origin]}},
        get_session_token=lambda: "",
        resolve_authenticated_agent=lambda _request: None,
    ))
    client = TestClient(app, base_url="https://pdo-api.example.test")
    path = "/api/o/org_public/projects/project_public/routines/00000000-0000-0000-0000-000000000101/run"
    preflight_headers = {
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "idempotency-key,x-csrf-token",
    }
    response = client.options(path, headers=preflight_headers)
    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"
    allowed = {header.strip().lower() for header in response.headers["access-control-allow-headers"].split(",")}
    assert {"idempotency-key", "x-csrf-token"} <= allowed

    rejected = client.options(path, headers={**preflight_headers, "Origin": "https://unlisted.example.test"})
    assert rejected.status_code == 403
    assert "access-control-allow-origin" not in rejected.headers
    unauthenticated = client.post(path, headers={"Origin": origin, "Idempotency-Key": "test-run"})
    assert unauthenticated.status_code == 401


def test_background_workers_are_owned_by_application_lifespan() -> None:
    from app.main import _start_background_workers, _stop_background_workers

    started = threading.Event()
    stopped = threading.Event()

    def worker(stop: threading.Event) -> None:
        started.set()
        if stop.wait(5):
            stopped.set()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        _start_background_workers(application)
        try:
            yield
        finally:
            await _stop_background_workers(application)

    application = FastAPI(lifespan=lifespan)
    application.state.background_worker_targets = (worker,)

    for _ in range(2):
        started.clear()
        stopped.clear()
        with TestClient(application):
            assert started.wait(2)
            assert not stopped.is_set()
            worker_thread = application.state.background_workers[1][0]
        assert stopped.is_set()
        assert not worker_thread.is_alive()
        assert application.state.background_workers is None


def _routine(**overrides: Any) -> dict[str, Any]:
    routine = {
        "id": "00000000-0000-0000-0000-000000000101",
        "name": "Morning review",
        "instructions": "Review open changes.",
        "agent": {"public_id": "agent_public", "name": "reviewer", "label": "Reviewer"},
        "schedule": {
            "kind": "daily",
            "interval_minutes": None,
            "hour": 9,
            "minute": 0,
            "days": [1, 2, 3, 4, 5],
            "timezone": "UTC",
        },
        "status": "active",
        "next_run_at": "2026-12-12T09:00:00+00:00",
        "last_run_at": None,
        "last_error": "",
        "created_at": "2026-12-11T09:00:00+00:00",
        "updated_at": "2026-12-11T09:00:00+00:00",
        "target_session_hash": "room_hash",
        "target_room_title": "Project room",
    }
    routine.update(overrides)
    return routine


def _run(**overrides: Any) -> dict[str, Any]:
    run = {
        "id": "00000000-0000-0000-0000-000000000201",
        "status": "queued",
        "waiting_reason": "agent_runtime_offline",
        "trigger": "manual",
        "error_code": "",
        "error": "",
        "scheduled_for": None,
        "created_at": "2026-12-11T09:00:00+00:00",
        "dispatched_at": "2026-12-11T09:00:01+00:00",
        "delivered_at": None,
        "completed_at": None,
        "expires_at": "2026-12-11T10:00:00+00:00",
        "delivery_id": "00000000-0000-0000-0000-000000000201",
    }
    run.update(overrides)
    return run


class FakeRoutineStore:
    def __init__(self) -> None:
        self.routine = _routine()
        self.created: dict[str, Any] | None = None

    def list_for_project(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [self.routine]

    def get(self, **_kwargs: Any) -> dict[str, Any] | None:
        return self.routine

    def list_runs(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [_run()]

    def create(self, **kwargs: Any) -> dict[str, Any]:
        self.created = kwargs
        return self.routine

    def cancel(self, **_kwargs: Any) -> bool:
        return True


class FakeAgentStore:
    def get_by_public_id(self, **_kwargs: Any) -> dict[str, Any]:
        return {
            "id": "00000000-0000-0000-0000-000000000301",
            "public_id": "agent_public",
            "name": "reviewer",
            "label": "Reviewer",
            "lifecycle_state": "published",
        }


class FakeRepositoryStore:
    def __init__(self, *, room: bool = True) -> None:
        self.room = room

    def resolve_project_room(self, **_kwargs: Any) -> dict[str, Any] | None:
        if not self.room:
            return None
        return {
            "chat_session_id": "00000000-0000-0000-0000-000000000401",
            "session_hash": "room_hash",
            "title": "Project room",
        }


def _client(role: str = "owner", *, room: bool = True) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.state.routine_store = FakeRoutineStore()
    app.state.agent_definition_store = FakeAgentStore()
    app.state.repository_catalog_store = FakeRepositoryStore(room=room)
    ctx = ProjectContext(
        user_id="00000000-0000-0000-0000-000000000001",
        organization_id="00000000-0000-0000-0000-000000000002",
        organization_public_id="org_public",
        organization_membership_id="00000000-0000-0000-0000-000000000003",
        organization_membership_role="owner",
        project_id="00000000-0000-0000-0000-000000000004",
        project_public_id="project_public",
        project_membership_id="00000000-0000-0000-0000-000000000005",
        project_membership_role=role,
    )
    app.dependency_overrides[resolve_project_context] = lambda: ctx
    return TestClient(app)


def test_list_routines_is_project_scoped_and_returns_room_url() -> None:
    client = _client()
    response = client.get("/api/o/org_public/projects/project_public/routines")
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["id"].endswith("101")
    assert item["target_room"]["session_hash"] == "room_hash"
    assert item["target_room"]["url"].startswith("/o/org_public/p/project_public/")
    assert response.json()["primary_room"]["session_hash"] == "room_hash"


def test_create_requires_editor_and_resolves_agent_and_room() -> None:
    response = _client().post(
        "/api/o/org_public/projects/project_public/routines",
        json={
            "name": "Morning review",
            "instructions": "Review open changes.",
            "agent_public_id": "agent_public",
            "schedule": {"kind": "daily", "hour": 9, "minute": 0, "days": [1], "timezone": "UTC"},
        },
    )
    assert response.status_code == 201
    assert response.json()["name"] == "Morning review"


def test_create_without_room_returns_target_room_required() -> None:
    response = _client(room=False).post(
        "/api/o/org_public/projects/project_public/routines",
        json={
            "name": "Morning review",
            "instructions": "Review open changes.",
            "agent_public_id": "agent_public",
            "schedule": {"kind": "daily", "hour": 9, "minute": 0, "days": [1], "timezone": "UTC"},
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "routine.target_room_required"


def test_viewer_cannot_create() -> None:
    response = _client("viewer").post(
        "/api/o/org_public/projects/project_public/routines",
        json={
            "name": "Morning review",
            "instructions": "Review open changes.",
            "agent_public_id": "agent_public",
            "schedule": {"kind": "interval", "interval_minutes": 30, "timezone": "UTC"},
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "routine.forbidden"


def test_detail_includes_recent_runs() -> None:
    response = _client().get(
        "/api/o/org_public/projects/project_public/routines/00000000-0000-0000-0000-000000000101"
    )
    assert response.status_code == 200
    assert response.json()["recent_runs"][0]["delivery_id"].endswith("201")


def test_malformed_routine_id_is_not_a_server_error() -> None:
    response = _client().get("/api/o/org_public/projects/project_public/routines/not-a-uuid")
    assert response.status_code == 404


def test_explicit_null_edit_fields_are_rejected() -> None:
    response = _client().patch(
        "/api/o/org_public/projects/project_public/routines/00000000-0000-0000-0000-000000000101",
        json={"name": None},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "routine.content_required"
