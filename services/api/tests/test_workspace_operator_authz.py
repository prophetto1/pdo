"""Authorization contract for host-workspace filesystem read routes.

Host workspace reads belong to the signed-in user's local runtime on loopback.
There is no platform-operator role to grant.
"""

from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient

from app.auth.session_transport import SESSION_COOKIE_NAME
from app.routes import workspace as workspace_routes


class _LocalRuntimeIdentityStore:
    def validate_session(self, token: str):
        if token == "workspace-route-test-session":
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


def _workspace_handlers():
    async def tree():
        return {"ok": True}

    async def changes():
        return {"ok": True}

    async def file(path: str = ""):
        return {"path": path}

    async def save_file(request: Request):
        return {"ok": True}

    async def diff(path: str = ""):
        return {"path": path}

    async def diff_document(context: int = 3, interHunkContext: int = 0):
        return {"context": context, "interHunkContext": interHunkContext}

    return SimpleNamespace(
        get_workspace_tree=tree,
        get_workspace_changes=changes,
        get_workspace_file=file,
        save_workspace_file=save_file,
        get_workspace_diff=diff,
        get_workspace_diff_document=diff_document,
    )


@pytest.fixture()
def local_runtime_client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(workspace_routes, "router", APIRouter())
    monkeypatch.setattr(workspace_routes, "_registered", False)
    workspace_routes.register_routes(_workspace_handlers())

    app = FastAPI()
    app.state.identity_store = _LocalRuntimeIdentityStore()
    app.include_router(workspace_routes.router)

    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, "workspace-route-test-session")
        yield client


@pytest.mark.parametrize(
    "path",
    [
        "/api/workspace/tree",
        "/api/workspace/changes",
        "/api/workspace/file?path=README.md",
        "/api/workspace/diff?path=README.md",
        "/api/workspace/diff-document",
    ],
)
def test_workspace_host_read_routes_allow_signed_in_local_runtime(
    local_runtime_client: TestClient,
    path: str,
):
    response = local_runtime_client.get(path)
    assert response.status_code == 200
