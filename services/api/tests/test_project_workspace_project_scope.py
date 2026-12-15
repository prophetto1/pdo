from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import workspace_files
from app.auth.local_runtime import require_local_runtime_session
from app.auth.tenancy import resolve_project_context
from app.routes.project_workspace import project_router


def _git(repository: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )


def _repository(path: Path) -> Path:
    path.mkdir()
    _git(path, "init")
    _git(path, "config", "user.email", "project-workspace-test@example.test")
    _git(path, "config", "user.name", "Project Workspace Test")
    (path / "README.md").write_text("# Project workspace\n", encoding="utf-8")
    (path / "src").mkdir()
    (path / "src" / "app.ts").write_text("export const app = true\n", encoding="utf-8")
    _git(path, "add", "--all")
    _git(path, "commit", "-m", "fixture")
    (path / "src" / "app.ts").write_text("export const app = false\n", encoding="utf-8")
    return path.resolve()


class _ProjectCustodyStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[tuple[str, str]] = []

    def resolve_project_repository_custody(
        self,
        *,
        organization_id: str,
        project_id: str,
    ) -> dict[str, object]:
        self.calls.append((organization_id, project_id))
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
            "is_git": (self.root / ".git").exists(),
            "continuity_initialized": (self.root / ".pdo").is_dir(),
        }

    def resolve_attached_repository(self, **kwargs):  # pragma: no cover - guard
        raise AssertionError("project-scoped reads must not resolve a conversation attachment")


def _client(root: Path) -> tuple[TestClient, _ProjectCustodyStore]:
    store = _ProjectCustodyStore(root)
    app = FastAPI()
    app.state.repository_catalog_store = store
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
            project_membership_role="owner",
        )

    app.dependency_overrides[resolve_project_context] = project_context
    return TestClient(app), store


def test_project_scoped_workspace_reads_do_not_require_a_conversation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repository(tmp_path / "project-a")

    def forbidden_global_root() -> Path:
        raise AssertionError("project-scoped reads must not resolve the API host checkout")

    monkeypatch.setattr(workspace_files, "repo_root", forbidden_global_root)
    client, store = _client(root)
    base = "/api/o/org/projects/project-a/workspace"

    tree = client.get(f"{base}/tree")
    assert tree.status_code == 200, tree.text
    assert tree.json()["root"] == "project-a"
    assert tree.json()["repository_public_id"] == "repository-project-a"
    assert tree.json()["project_repository_binding_id"] == "binding-project-a"
    assert "repository_attachment_public_id" not in tree.json()
    assert "README.md" in tree.json()["files"]
    assert "src/app.ts" in tree.json()["files"]

    file = client.get(f"{base}/file", params={"path": "src/app.ts"})
    assert file.status_code == 200, file.text
    assert file.json()["content"].splitlines() == ["export const app = false"]
    assert file.json()["path"] == "src/app.ts"

    changes = client.get(f"{base}/changes")
    assert changes.status_code == 200, changes.text
    assert changes.json()["changes"] == [
        {
            "path": "src/app.ts",
            "status": "modified",
            "additions": 1,
            "deletions": 1,
        }
    ]

    diff = client.get(f"{base}/diff", params={"path": "src/app.ts"})
    assert diff.status_code == 200, diff.text
    assert diff.json()["path"] == "src/app.ts"
    assert "export const app = true" in diff.json()["original"]
    assert "export const app = false" in diff.json()["modified"]

    assert store.calls == [
        ("organization-id", "project-id-a"),
        ("organization-id", "project-id-a"),
        ("organization-id", "project-id-a"),
        ("organization-id", "project-id-a"),
    ]


def test_project_scoped_workspace_read_returns_not_found_without_custody(
    tmp_path: Path,
) -> None:
    client, store = _client(tmp_path / "missing")

    def missing(**kwargs):
        store.calls.append((kwargs["organization_id"], kwargs["project_id"]))
        raise LookupError("project repository custody not found")

    store.resolve_project_repository_custody = missing  # type: ignore[method-assign]
    response = client.get("/api/o/org/projects/project-a/workspace/tree")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "workspace_authority_not_found"
