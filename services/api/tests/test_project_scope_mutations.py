from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.local_runtime import require_local_runtime_session
from app.auth.tenancy import resolve_project_context
from app.routes.project_workspace import project_router


class _ProjectCustodyStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def resolve_project_repository_custody(
        self,
        *,
        organization_id: str,
        project_id: str,
    ) -> dict[str, object]:
        return {
            "project_repository_binding_id": "binding-project-a",
            "organization_id": organization_id,
            "organization_public_id": "org",
            "project_id": project_id,
            "project_public_id": "project-a",
            "repository_id": "repository-internal-a",
            "repository_public_id": "repository-project-a",
            "repository_name": "Project A",
            "repository_root": str(self.root),
            "is_git": False,
            "continuity_initialized": False,
        }


class _MutationService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def capabilities(self, authority):
        del authority
        return {
            "state": "available",
            "adapter": "windows-local-v1",
            "supports_rename": True,
            "supports_delete": True,
            "supports_recursive_delete": False,
            "recovery_items": [],
        }

    def create_file(self, authority, **kwargs):
        del authority
        self.calls.append(("create_file", kwargs))
        return {"path": f"{kwargs['parent']}/{kwargs['name']}".strip("/"), "kind": "file"}

    def create_directory(self, authority, **kwargs):
        del authority
        self.calls.append(("create_directory", kwargs))
        return {"path": f"{kwargs['parent']}/{kwargs['name']}".strip("/"), "kind": "directory"}

    def rename_entry(self, authority, **kwargs):
        del authority
        self.calls.append(("rename_entry", kwargs))
        return {"path": kwargs["path"], "new_path": "renamed.md", "kind": "file"}

    def delete_entry(self, authority, **kwargs):
        del authority
        self.calls.append(("delete_entry", kwargs))
        return {"path": kwargs["path"], "kind": "file"}


def _client(root: Path, *, role: str = "owner"):
    app = FastAPI()
    app.state.repository_catalog_store = _ProjectCustodyStore(root)
    service = _MutationService()
    app.state.workspace_mutation_service = service
    app.include_router(project_router)
    app.dependency_overrides[require_local_runtime_session] = lambda: {"user_id": "operator"}

    def project_context() -> SimpleNamespace:
        return SimpleNamespace(
            user_id="user-a",
            organization_id="organization-id",
            organization_public_id="org",
            organization_membership_id="organization-membership-id",
            organization_membership_role="owner",
            project_id="project-id-a",
            project_public_id="project-a",
            project_membership_id="project-membership-id",
            project_membership_role=role,
        )

    app.dependency_overrides[resolve_project_context] = project_context
    return TestClient(app), service


def _authority() -> dict[str, str]:
    return {
        "repository_public_id": "repository-project-a",
        "project_repository_binding_id": "binding-project-a",
    }


def test_project_capabilities_and_mutations_use_project_custody(tmp_path: Path) -> None:
    client, service = _client(tmp_path)
    base = "/api/o/org/projects/project-a/workspace"

    capabilities = client.get(f"{base}/capabilities")
    assert capabilities.status_code == 200, capabilities.text
    assert capabilities.json()["mutation"]["supports_rename"] is True
    assert capabilities.json()["project_repository_binding_id"] == "binding-project-a"

    created = client.post(
        f"{base}/file",
        json={"parent": "docs", "name": "readme.md", **_authority()},
    )
    assert created.status_code == 201, created.text
    assert created.json()["path"] == "docs/readme.md"
    assert created.json()["project_repository_binding_id"] == "binding-project-a"

    directory = client.post(
        f"{base}/directory",
        json={"parent": "", "name": "assets", **_authority()},
    )
    assert directory.status_code == 201, directory.text
    assert directory.json()["kind"] == "directory"

    renamed = client.patch(
        f"{base}/entry",
        json={
            "path": "docs/readme.md",
            "new_name": "renamed.md",
            "expected_revision": "a" * 64,
            **_authority(),
        },
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["new_path"] == "renamed.md"

    deleted = client.request(
        "DELETE",
        f"{base}/entry",
        json={"path": "docs/readme.md", **_authority()},
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["path"] == "docs/readme.md"

    assert [name for name, _ in service.calls] == [
        "create_file",
        "create_directory",
        "rename_entry",
        "delete_entry",
    ]
    assert service.calls[2][1]["expected_revision"] == "a" * 64


def test_project_mutations_reject_viewers_and_changed_authority(tmp_path: Path) -> None:
    viewer, _ = _client(tmp_path, role="viewer")
    response = viewer.post(
        "/api/o/org/projects/project-a/workspace/file",
        json={"parent": "", "name": "blocked.md", **_authority()},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "project_write_forbidden"

    client, _ = _client(tmp_path)
    changed = client.post(
        "/api/o/org/projects/project-a/workspace/file",
        json={
            "parent": "",
            "name": "blocked.md",
            "repository_public_id": "repository-project-a",
            "project_repository_binding_id": "stale-binding",
        },
    )
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "workspace_authority_changed"
