from __future__ import annotations

import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import workspace_files
from app.auth.local_runtime import require_local_runtime_session
from app.routes.project_workspace import router as project_workspace_router
from app.session_scope import resolve_session_scope


def _git(repository: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )


def _repository(path: Path, marker: str) -> Path:
    path.mkdir()
    _git(path, "init")
    _git(path, "config", "user.email", "workspace-test@example.test")
    _git(path, "config", "user.name", "Workspace Test")
    (path / "scope.txt").write_text(f"{marker} original\n", encoding="utf-8")
    (path / "deleted.txt").write_text(f"{marker} deleted\n", encoding="utf-8")
    _git(path, "add", "--all")
    _git(path, "commit", "-m", "fixture")
    (path / "scope.txt").write_text(f"{marker} modified\n", encoding="utf-8")
    (path / "deleted.txt").unlink()
    (path / "added.txt").write_text(f"{marker} added\n", encoding="utf-8")
    return path.resolve()


class _RepositoryStore:
    def __init__(self, roots: dict[str, Path]):
        self.roots = roots
        self.calls: list[tuple[str, str, str]] = []

    def resolve_attached_repository(
        self,
        *,
        organization_id: str,
        project_id: str,
        chat_session_id: str,
    ):
        self.calls.append((organization_id, project_id, chat_session_id))
        try:
            root = self.roots[chat_session_id]
        except KeyError as exc:
            raise LookupError("room repository attachment not found") from exc
        return {
            "organization_id": organization_id,
            "project_id": project_id,
            "chat_session_id": chat_session_id,
            "repository_id": f"repository-internal-{chat_session_id}",
            "repository_public_id": f"repository-{chat_session_id}",
            "project_repository_binding_id": f"binding-{project_id}",
            "repository_attachment_id": f"attachment-internal-{chat_session_id}",
            "repository_attachment_public_id": f"attachment-{chat_session_id}",
            "repository_root": str(root),
            "is_git": (root / ".git").exists(),
        }


def _client(roots: dict[str, Path]) -> tuple[TestClient, _RepositoryStore]:
    store = _RepositoryStore(roots)
    app = FastAPI()
    app.state.repository_catalog_store = store
    app.include_router(project_workspace_router)

    def scope(
        organization_public_id: str,
        project_public_id: str,
        session_hash: str,
    ):
        suffix = project_public_id.rsplit("-", 1)[-1]
        return SimpleNamespace(
            organization_id="organization-id",
            organization_public_id=organization_public_id,
            project_id=f"project-id-{suffix}",
            project_public_id=project_public_id,
            chat_session_id=f"chat-{suffix}",
            session_hash=session_hash,
        )

    app.dependency_overrides[resolve_session_scope] = scope
    app.dependency_overrides[require_local_runtime_session] = lambda: {"user_id": "operator"}
    return TestClient(app), store


def _base(project: str) -> str:
    suffix = project.rsplit("-", 1)[-1]
    return f"/api/o/org/projects/{project}/conversations/session-{suffix}/workspace"


def test_canonical_workspace_reads_exact_room_attachment_without_global_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository_a = _repository(tmp_path / "repository-a", "A")
    repository_b = _repository(tmp_path / "repository-b", "B")

    def forbidden_global_root() -> Path:
        raise AssertionError("canonical workspace reads must not resolve the API host checkout")

    monkeypatch.setattr(workspace_files, "repo_root", forbidden_global_root)
    client, store = _client({"chat-a": repository_a, "chat-b": repository_b})
    try:
        tree_a = client.get(f"{_base('project-a')}/tree")
        tree_b = client.get(f"{_base('project-b')}/tree")
        assert tree_a.status_code == 200, tree_a.text
        assert tree_b.status_code == 200, tree_b.text
        assert tree_a.json()["root"] == "repository-a"
        assert tree_b.json()["root"] == "repository-b"
        assert tree_a.json()["repository_public_id"] == "repository-chat-a"
        assert tree_a.json()["repository_attachment_public_id"] == "attachment-chat-a"
        assert tree_b.json()["repository_public_id"] == "repository-chat-b"
        assert tree_b.json()["repository_attachment_public_id"] == "attachment-chat-b"
        assert "scope.txt" in tree_a.json()["files"]

        changes_a = client.get(f"{_base('project-a')}/changes")
        assert changes_a.status_code == 200, changes_a.text
        assert {item["status"] for item in changes_a.json()["changes"]} == {
            "added",
            "deleted",
            "modified",
        }

        file_a = client.get(f"{_base('project-a')}/file", params={"path": "scope.txt"})
        file_b = client.get(f"{_base('project-b')}/file", params={"path": "scope.txt"})
        assert file_a.json()["content"].splitlines() == ["A modified"]
        assert file_b.json()["content"].splitlines() == ["B modified"]
        assert file_a.json()["repository_public_id"] == "repository-chat-a"
        assert file_a.json()["repository_attachment_public_id"] == "attachment-chat-a"
        assert file_a.json()["size"] == (repository_a / "scope.txt").stat().st_size
        assert len(file_a.json()["revision"]) == 64

        modified = client.get(
            f"{_base('project-a')}/diff",
            params={"path": "scope.txt"},
        ).json()
        added = client.get(
            f"{_base('project-a')}/diff",
            params={"path": "added.txt"},
        ).json()
        deleted = client.get(
            f"{_base('project-a')}/diff",
            params={"path": "deleted.txt"},
        ).json()
        assert modified["path"] == "scope.txt"
        assert modified["original"].splitlines() == ["A original"]
        assert modified["modified"].splitlines() == ["A modified"]
        assert modified["status"] == "modified"
        assert added["original"] == "" and added["modified"].splitlines() == ["A added"]
        assert added["status"] == "added"
        assert deleted["original"].splitlines() == ["A deleted"]
        assert deleted["modified"] == ""
        assert deleted["status"] == "deleted"

        assert store.calls == [
            ("organization-id", "project-id-a", "chat-a"),
            ("organization-id", "project-id-b", "chat-b"),
            ("organization-id", "project-id-a", "chat-a"),
            ("organization-id", "project-id-a", "chat-a"),
            ("organization-id", "project-id-b", "chat-b"),
            ("organization-id", "project-id-a", "chat-a"),
            ("organization-id", "project-id-a", "chat-a"),
            ("organization-id", "project-id-a", "chat-a"),
        ]
    finally:
        client.close()


def test_canonical_workspace_shape_failure_and_attachment_failures_do_not_enumerate(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path / "repository-a", "A")
    client, _store = _client({"chat-a": repository})
    try:
        missing = client.get(f"{_base('project-b')}/tree")
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "workspace_authority_not_found"

        put = client.put(
            f"{_base('project-a')}/file",
            params={"path": "scope.txt"},
            json={"content": "must not write"},
        )
        assert put.status_code == 422
        assert (repository / "scope.txt").read_text(encoding="utf-8").splitlines() == [
            "A modified"
        ]
    finally:
        client.close()


def test_non_git_workspace_tree_and_changes_remain_usable(tmp_path: Path) -> None:
    repository = tmp_path / "plain-project"
    repository.mkdir()
    (repository / "notes.txt").write_text("plain project\n", encoding="utf-8")
    nested = repository / "nested"
    nested.mkdir()
    (nested / "todo.md").write_text("- verify\n", encoding="utf-8")
    (nested / "empty").mkdir()
    pdo = repository / ".pdo"
    pdo.mkdir()
    (pdo / "manifest.json").write_text("{}\n", encoding="utf-8")
    transactions = pdo / "runtime" / "workspace-file-transactions" / "hidden"
    transactions.mkdir(parents=True)
    (transactions / "original.bin").write_bytes(b"secret-original")
    imports = pdo / "runtime" / "workspace-file-imports" / "hidden"
    imports.mkdir(parents=True)
    (imports / "payload.bin").write_bytes(b"secret-import")
    control = pdo / ".control" / "workspace-files" / "workspace-file-imports" / "hidden"
    control.mkdir(parents=True)
    (control / "payload.bin").write_bytes(b"secret-current-import")

    client, _store = _client({"chat-plain": repository.resolve()})
    try:
        tree = client.get(f"{_base('project-plain')}/tree")
        assert tree.status_code == 200, tree.text
        assert tree.json() == {
            "repository_public_id": "repository-chat-plain",
            "repository_attachment_public_id": "attachment-chat-plain",
            "root": "plain-project",
            "files": [".pdo/manifest.json", "nested/todo.md", "notes.txt"],
            "directories": [".pdo", ".pdo/runtime", "nested", "nested/empty"],
            "truncated": False,
        }

        changes = client.get(f"{_base('project-plain')}/changes")
        assert changes.status_code == 200, changes.text
        assert changes.json() == {
            "repository_public_id": "repository-chat-plain",
            "repository_attachment_public_id": "attachment-chat-plain",
            "root": "plain-project",
            "changes": [],
        }

        file_response = client.get(
            f"{_base('project-plain')}/file",
            params={"path": "notes.txt"},
        )
        assert file_response.status_code == 200, file_response.text
        assert file_response.json()["content"].splitlines() == ["plain project"]
    finally:
        client.close()


def test_git_workspace_tree_includes_nested_directory_only_branches(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path / "repository", "A")
    (repository / "empty" / "nested" / "leaf").mkdir(parents=True)
    (repository / "ignored-root" / "nested").mkdir(parents=True)
    (repository / ".gitignore").write_text("ignored-root/\n", encoding="utf-8")

    tree = workspace_files.list_tree(root=repository)

    assert tree["truncated"] is False
    assert {"empty", "empty/nested", "empty/nested/leaf"} <= set(tree["directories"])
    assert all(not path.startswith("ignored-root") for path in tree["directories"])


def test_non_git_workspace_does_not_require_git_binary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "plain-project"
    repository.mkdir()
    (repository / "notes.txt").write_text("plain project\n", encoding="utf-8")

    def git_not_installed(*_args: object, **_kwargs: object) -> object:
        raise FileNotFoundError("git")

    monkeypatch.setattr(workspace_files.subprocess, "run", git_not_installed)

    assert workspace_files.list_tree(root=repository) == {
        "root": "plain-project",
        "files": ["notes.txt"],
        "directories": [],
        "truncated": False,
    }
    assert workspace_files.list_changes(root=repository) == {
        "root": "plain-project",
        "changes": [],
    }


def test_link_detection_handles_python_311_windows_reparse_points() -> None:
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    python_311_junction = SimpleNamespace(
        lstat=lambda: SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_file_attributes=reparse_point,
        ),
    )

    assert workspace_files._is_link_or_junction(python_311_junction)


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("../outside.txt", 403),
        (".git/config", 403),
        ("C:/Windows/win.ini", 400),
        ("/absolute.txt", 400),
        ("missing.txt", 404),
    ],
)
def test_explicit_root_file_reader_confines_paths(
    tmp_path: Path,
    path: str,
    status: int,
) -> None:
    repository = _repository(tmp_path / "repository", "A")
    with pytest.raises(workspace_files.WorkspaceFilesError) as raised:
        workspace_files.read_file(path, root=repository)
    assert raised.value.status == status


def test_explicit_root_reader_rejects_binary_and_oversized_content(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "repository", "A")
    (repository / "binary.bin").write_bytes(b"binary\x00content")
    (repository / "oversized.txt").write_bytes(b"x" * (workspace_files.MAX_FILE_BYTES + 1))

    with pytest.raises(workspace_files.WorkspaceFilesError) as binary:
        workspace_files.read_file("binary.bin", root=repository)
    assert binary.value.status == 415

    with pytest.raises(workspace_files.WorkspaceFilesError) as oversized:
        workspace_files.read_file("oversized.txt", root=repository)
    assert oversized.value.status == 413


def test_explicit_root_reader_rejects_invalid_utf8_without_replacement(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "repository", "A")
    (repository / "invalid.txt").write_bytes(b"valid-prefix\xff")

    with pytest.raises(workspace_files.WorkspaceFilesError) as invalid:
        workspace_files.read_file("invalid.txt", root=repository)
    assert invalid.value.status == 415
    assert invalid.value.code == "workspace_invalid_utf8"


def test_tree_sorting_is_casefolded_and_stable(tmp_path: Path) -> None:
    del tmp_path
    paths = ["z.txt", "A.txt", "a.txt", "B.txt"]

    assert sorted(paths, key=workspace_files._path_sort_key) == [
        "A.txt",
        "a.txt",
        "B.txt",
        "z.txt",
    ]


def test_canonical_workspace_rejects_non_loopback_client(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "repository-a", "A")
    client, _store = _client({"chat-a": repository})
    remote = TestClient(client.app, client=("203.0.113.10", 55123))
    try:
        response = remote.get(f"{_base('project-a')}/tree")
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "loopback_runtime_required"
    finally:
        remote.close()
        client.close()
