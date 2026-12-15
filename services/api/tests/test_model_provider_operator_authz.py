"""Authorization contract for model-provider registry mutations.

Model-provider configuration is a host action of the signed-in local runtime on
loopback. There is no platform-operator role to grant.
"""

from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient

from app.auth.session_transport import SESSION_COOKIE_NAME
from app.routes import model_providers as model_provider_routes


class _LocalRuntimeIdentityStore:
    def validate_session(self, token: str):
        if token == "model-provider-route-test-session":
            return {"user_id": "local-user"}
        return None

    def get_user(self, user_id: str):
        if user_id == "local-user":
            return {
                "id": user_id,
                "status": "active",
                "email_normalized": "owner@example.test",
            }
        return None


def _model_provider_handlers():
    async def list_providers():
        return []

    async def create_provider(request: Request):
        return {"id": 1}

    async def get_provider(provider_id: int):
        return {"id": provider_id}

    async def update_provider(provider_id: int, request: Request):
        return {"id": provider_id}

    async def delete_provider(provider_id: int):
        return {"ok": True, "removed_id": provider_id}

    return SimpleNamespace(
        get_model_providers=list_providers,
        create_model_provider=create_provider,
        get_model_provider=get_provider,
        update_model_provider=update_provider,
        delete_model_provider=delete_provider,
    )


MUTATION_CASES = [
    ("POST", "/api/model-providers", {"name": "Provider"}),
    ("PATCH", "/api/model-providers/1", {"enabled": False}),
    ("DELETE", "/api/model-providers/1", None),
]


@pytest.fixture()
def local_runtime_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(model_provider_routes, "router", APIRouter())
    monkeypatch.setattr(model_provider_routes, "_registered", False)
    model_provider_routes.register_routes(_model_provider_handlers())

    app = FastAPI()
    app.state.identity_store = _LocalRuntimeIdentityStore()
    app.include_router(model_provider_routes.router)

    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, "model-provider-route-test-session")
    return client


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    MUTATION_CASES,
)
def test_model_provider_mutations_allow_signed_in_local_runtime(
    local_runtime_client: TestClient,
    method: str,
    path: str,
    json_body: dict | None,
):
    response = local_runtime_client.request(method, path, json=json_body)
    assert response.status_code == 200


def test_model_provider_reads_remain_available(local_runtime_client: TestClient):
    listed = local_runtime_client.get("/api/model-providers")
    found = local_runtime_client.get("/api/model-providers/1")

    assert listed.status_code == 200
    assert found.status_code == 200
