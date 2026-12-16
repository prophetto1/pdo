"""Cloud project creation: owner/admin authority and R2 namespace provisioning."""

from __future__ import annotations

import json
from typing import Any, Literal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.tenancy import OrganizationContext, resolve_organization_context
from app.object_storage import provision_project_namespace
from app.routes import projects as project_routes


class FakeObjectStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def build_key(self, *parts: str) -> str:
        return "/".join(str(part).strip("/") for part in parts if str(part).strip("/"))

    def read_object(self, object_key: str) -> bytes | None:
        return self.objects.get(object_key)

    def put_object_if_absent(self, object_key: str, content: bytes) -> bool:
        if object_key in self.objects:
            return False
        self.objects[object_key] = content
        return True

    def put_object_bytes(
        self,
        object_key: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        self.objects[object_key] = content
        return object_key


class FailingObjectStorage(FakeObjectStorage):
    def put_object_bytes(
        self,
        object_key: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        raise RuntimeError("R2 unavailable")


class FakeIdentityStore:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.deleted: list[str] = []

    def create_project(self, **kwargs: Any) -> dict[str, Any]:
        project = {
            "id": "project-internal-1",
            "project_public_id": "project-1",
            "name": kwargs["name"],
            "description": kwargs.get("description", ""),
            "goals": kwargs.get("goals", ""),
            "status": "active",
            "working_location": kwargs.get("working_location"),
            "created_at": "2026-12-13T00:00:00+00:00",
            "updated_at": "2026-12-13T00:00:00+00:00",
        }
        self.created.append(project)
        return project

    def delete_project(self, *, organization_id: str, project_id: str) -> bool:
        self.deleted.append(project_id)
        return True


def _context(role: Literal["owner", "admin", "member"] = "owner") -> OrganizationContext:
    return OrganizationContext(
        user_id="user-1",
        organization_id="org-1",
        organization_public_id="org-public-1",
        organization_membership_id="membership-1",
        membership_role=role,
    )


def _client(
    *,
    role: Literal["owner", "admin", "member"] = "owner",
    storage: Any | None = None,
) -> tuple[TestClient, FakeIdentityStore]:
    app = FastAPI()
    store = FakeIdentityStore()
    app.state.identity_store = store
    app.state.object_storage = storage if storage is not None else FakeObjectStorage()
    app.include_router(project_routes.router)
    app.dependency_overrides[resolve_organization_context] = lambda: _context(role)
    return TestClient(app), store


def test_owner_creates_cloud_project_with_r2_namespace():
    storage = FakeObjectStorage()
    client, store = _client(role="owner", storage=storage)

    response = client.post(
        "/api/o/org-public-1/projects/cloud",
        json={"name": "Alpha", "description": "Cloud project", "goals": "Ship"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["working_location"] == "cloud"
    assert body["local_path"] is None
    assert body["membership_role"] == "owner"
    assert body["project_id"] == "project-1"
    assert body["namespace_keys"] == [
        "orgs/org-1/.pdo-namespace.json",
        "orgs/org-1/projects/project-1/.pdo-namespace.json",
    ]
    assert store.created[0]["working_location"] == "cloud"
    assert storage.objects["orgs/org-1/projects/project-1/.pdo-namespace.json"]
    assert json.loads(storage.objects["orgs/org-1/projects/project-1/.pdo/project.json"]) == {
        "organization_public_id": "org-public-1", "project_public_id": "project-1", "schema_version": 1,
    }


def test_admin_can_create_cloud_project():
    client, store = _client(role="admin")
    response = client.post(
        "/api/o/org-public-1/projects/cloud",
        json={"name": "Admin project"},
    )
    assert response.status_code == 201, response.text
    assert len(store.created) == 1


def test_member_cannot_create_cloud_project():
    client, store = _client(role="member")
    response = client.post(
        "/api/o/org-public-1/projects/cloud",
        json={"name": "Member project"},
    )
    assert response.status_code == 403
    assert store.created == []


def test_cloud_project_creation_fails_closed_without_storage():
    client, store = _client(role="owner", storage=FailingObjectStorage())
    response = client.post(
        "/api/o/org-public-1/projects/cloud",
        json={"name": "No storage"},
    )
    assert response.status_code == 503
    assert store.created
    assert store.deleted == ["project-internal-1"]


def test_provision_project_namespace_is_idempotent_and_org_first():
    storage = FakeObjectStorage()
    first = provision_project_namespace("org-1", "project-1", storage=storage)
    second = provision_project_namespace("org-1", "project-1", storage=storage)

    assert first == second
    assert first == [
        "orgs/org-1/.pdo-namespace.json",
        "orgs/org-1/projects/project-1/.pdo-namespace.json",
    ]
    assert all(key.startswith("orgs/org-1/") for key in storage.objects)


def test_provision_project_namespace_requires_storage():
    with pytest.raises(Exception):
        provision_project_namespace("org-1", "project-1", storage=None)
