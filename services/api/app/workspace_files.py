"""Working-tree file access for the workbench Changes/Code/Files docks.

All paths are repo-relative and confined to the repository working tree.
Reads reject binary and oversized files; writes additionally require the
target to already exist (the workbench edits files, it does not create them).
Git access is subprocess-based (no shell) with timeouts.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from app.repository_paths import (
    RepositoryPathError,
    is_link_or_junction,
    path_has_link_component,
    resolve_repository_relative_path,
    resolve_repository_root,
)
from app.schemas.project_workspace import WorkspaceDomainError

MAX_FILE_BYTES = 512 * 1024
MAX_TREE_ENTRIES = 8000
GIT_TIMEOUT_SECONDS = 10
MAX_DIFF_CONTEXT_LINES = 20
MAX_INTER_HUNK_CONTEXT_LINES = 20

HUNK_HEADER_RE = re.compile(
    r"^@@ -(?P<old_start>\d+)(?:,(?P<old_lines>\d+))? "
    r"\+(?P<new_start>\d+)(?:,(?P<new_lines>\d+))? @@ ?(?P<section>.*)$"
)

_repo_root: Path | None = None
_WORKSPACE_INTERNAL_PREFIXES = (
    ".pdo/.control",
    ".pdo/runtime/workspace-file-transactions",
    ".pdo/runtime/workspace-file-imports",
)


class WorkspaceFilesError(WorkspaceDomainError):
    def __init__(
        self,
        message: str,
        status: int = 400,
        *,
        code: str = "workspace_read_failed",
    ) -> None:
        super().__init__(message, status=status, code=code)


@dataclass(frozen=True)
class WorkspaceTextSnapshot:
    data: bytes
    content: str
    revision: str
    size: int


def _path_sort_key(path: str) -> tuple[str, str]:
    return (path.casefold(), path)


def _is_internal_transaction_path(relative_path: str) -> bool:
    normalized = relative_path.replace("\\", "/").strip("/").casefold()
    return normalized in set(_WORKSPACE_INTERNAL_PREFIXES) or normalized.startswith(
        tuple(f"{prefix}/" for prefix in _WORKSPACE_INTERNAL_PREFIXES)
    )


def _path_has_directory_prefix(relative_path: str, prefixes: set[str]) -> bool:
    parts = relative_path.replace("\\", "/").strip("/").split("/")
    return any("/".join(parts[:index]) in prefixes for index in range(1, len(parts) + 1))


def _git(args: list[str], cwd: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            capture_output=True,
            cwd=str(cwd),
            encoding="utf-8",
            errors="replace",
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise WorkspaceFilesError(f"git unavailable: {error}", status=500)
    if proc.returncode != 0:
        raise WorkspaceFilesError(proc.stderr.strip() or f"git {args[0]} failed", status=500)
    return proc.stdout


def _git_repository_root(cwd: Path) -> Path | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            cwd=str(cwd),
            encoding="utf-8",
            errors="replace",
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        return None
    except (OSError, subprocess.TimeoutExpired) as error:
        raise WorkspaceFilesError(f"git unavailable: {error}", status=500) from error
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return Path(value).resolve() if value else None


def _is_git_repository_root(cwd: Path) -> bool:
    git_root = _git_repository_root(cwd)
    return git_root is not None and git_root == cwd.resolve()


def _is_link_or_junction(path: Path) -> bool:
    return is_link_or_junction(path)


def _list_non_git_tree(repository_root: Path) -> tuple[list[str], list[str], bool]:
    files: list[str] = []
    directories: list[str] = []
    pending = [repository_root]
    scanned_nodes = 0

    while pending:
        directory = pending.pop()
        try:
            entries = sorted(directory.iterdir(), key=lambda entry: _path_sort_key(entry.name))
            for entry in entries:
                scanned_nodes += 1
                if scanned_nodes > MAX_TREE_ENTRIES:
                    return (
                        sorted(files, key=_path_sort_key),
                        sorted(directories, key=_path_sort_key),
                        True,
                    )
                relative = entry.relative_to(repository_root).as_posix()
                if (
                    entry.name.casefold() == ".git"
                    or _is_internal_transaction_path(relative)
                    or _is_link_or_junction(entry)
                ):
                    continue
                if entry.is_dir():
                    directories.append(relative)
                    pending.append(entry)
                elif entry.is_file():
                    files.append(relative)
        except OSError:
            continue

    return (
        sorted(files, key=_path_sort_key),
        sorted(directories, key=_path_sort_key),
        False,
    )


def _git_tree(repository_root: Path) -> tuple[list[str], list[str], bool]:
    out = _git(
        ["ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=repository_root,
    )
    candidates = sorted(
        {
            line.strip().replace("\\", "/")
            for line in out.splitlines()
            if line.strip() and not _is_internal_transaction_path(line.strip())
        },
        key=_path_sort_key,
    )
    files: list[str] = []
    directories: set[str] = set()

    for relative in candidates:
        try:
            target = resolve_workspace_path(relative, root=repository_root)
            if not target.is_file() or _path_has_link_component(repository_root, relative):
                continue
        except (OSError, WorkspaceFilesError):
            continue
        files.append(relative)
        parent = Path(relative).parent
        while parent != Path("."):
            parent_relative = parent.as_posix()
            if not _is_internal_transaction_path(parent_relative):
                directories.add(parent_relative)
            parent = parent.parent

    ignored_out = _git(
        [
            "ls-files",
            "-z",
            "--others",
            "--ignored",
            "--exclude-standard",
            "--directory",
        ],
        cwd=repository_root,
    )
    ignored_directories = {
        value.replace("\\", "/").strip("/")
        for value in ignored_out.split("\0")
        if value.endswith("/")
    }
    pending = [repository_root]
    directory_scan_truncated = False
    while pending:
        parent = pending.pop()
        try:
            children = sorted(parent.iterdir(), key=lambda entry: _path_sort_key(entry.name))
        except OSError:
            continue
        for child in children:
            relative = child.relative_to(repository_root).as_posix()
            if (
                child.name.casefold() == ".git"
                or _is_internal_transaction_path(relative)
                or _is_link_or_junction(child)
                or not child.is_dir()
                or _path_has_directory_prefix(relative, ignored_directories)
            ):
                continue
            directories.add(relative)
            if len(files) + len(directories) > MAX_TREE_ENTRIES:
                directory_scan_truncated = True
                pending.clear()
                break
            pending.append(child)

    combined_count = len(files) + len(directories)
    truncated = directory_scan_truncated or combined_count > MAX_TREE_ENTRIES
    if truncated:
        remaining = MAX_TREE_ENTRIES
        sorted_directories = sorted(directories, key=_path_sort_key)[:remaining]
        remaining -= len(sorted_directories)
        files = files[:remaining]
        directories = set(sorted_directories)
    return files, sorted(directories, key=_path_sort_key), truncated


def _path_has_link_component(repository_root: Path, relative: str) -> bool:
    return path_has_link_component(repository_root, relative)


def repo_root() -> Path:
    global _repo_root
    if _repo_root is None:
        service_dir = Path(__file__).resolve().parents[1]
        try:
            _repo_root = Path(_git(["rev-parse", "--show-toplevel"], cwd=service_dir).strip())
        except WorkspaceFilesError:
            _repo_root = service_dir.parents[0]
    return _repo_root


def _resolved_root(root: str | Path | None = None) -> Path:
    if root is None:
        return repo_root()
    try:
        return resolve_repository_root(root)
    except RepositoryPathError as exc:
        raise WorkspaceFilesError(
            "The repository attachment is unavailable.",
            status=503,
            code="workspace_attachment_unavailable",
        ) from exc


def resolve_workspace_path(raw: str, *, root: str | Path | None = None) -> Path:
    repository_root = _resolved_root(root)
    try:
        return resolve_repository_relative_path(
            repository_root,
            raw,
            deny_git=True,
            deny_prefixes=_WORKSPACE_INTERNAL_PREFIXES,
        )
    except RepositoryPathError as exc:
        if exc.reason == "invalid_relative_path":
            raise WorkspaceFilesError(
                "The path must be repository-relative.",
                code="workspace_invalid_path",
            ) from exc
        if exc.reason == "outside_root":
            message = "The path is outside the project workspace."
        elif exc.reason == "linked_path":
            message = "Linked paths are not available in the project workspace."
        else:
            message = "The path is not available in the project workspace."
        raise WorkspaceFilesError(
            message,
            status=403,
            code="workspace_path_forbidden",
        ) from exc


def list_tree(*, root: str | Path | None = None) -> dict:
    repository_root = _resolved_root(root)
    if not _is_git_repository_root(repository_root):
        files, directories, truncated = _list_non_git_tree(repository_root)
        return {
            "root": repository_root.name,
            "files": files,
            "directories": directories,
            "truncated": truncated,
        }
    files, directories, truncated = _git_tree(repository_root)
    return {
        "root": repository_root.name,
        "files": files,
        "directories": directories,
        "truncated": truncated,
    }


class WorkspaceTreeCancelled(Exception):
    """The caller stopped this finite repository enumeration."""


def _check_tree_cancel(cancel_event: threading.Event) -> None:
    if cancel_event.is_set():
        raise WorkspaceTreeCancelled()


def _tree_git(
    args: list[str], root: Path, cancel_event: threading.Event, *, optional: bool = False
) -> str | None:
    """Cancellable Git for the incremental reader; legacy callers stay unchanged."""
    _check_tree_cancel(cancel_event)
    try:
        process = subprocess.Popen(
            ["git", *args], cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", text=True,
        )
    except FileNotFoundError:
        if optional:
            return None
        raise WorkspaceFilesError("Git is unavailable for repository enumeration.", status=503)
    except OSError as exc:
        raise WorkspaceFilesError("Repository enumeration could not start.", status=503) from exc
    deadline = time.monotonic() + GIT_TIMEOUT_SECONDS
    try:
        while True:
            _check_tree_cancel(cancel_event)
            if time.monotonic() >= deadline:
                raise WorkspaceFilesError("Repository enumeration timed out.", status=503)
            try:
                stdout, _stderr = process.communicate(timeout=0.025)
                break
            except subprocess.TimeoutExpired:
                continue
        _check_tree_cancel(cancel_event)
        if process.returncode:
            if optional:
                return None
            raise WorkspaceFilesError("Repository enumeration failed.", status=503)
        return stdout
    finally:
        if process.poll() is None:
            process.kill()
        # Drain/reap only this process, including cancellation and timeout exits.
        process.communicate()


def iter_tree_pages(
    *, root: str | Path, cancel_event: threading.Event, page_size: int = 128
) -> Iterator[dict]:
    """Yield all authorized rows once, without the legacy result cap.

    Batches and cancellation bound validation work before first paint. The Git
    candidate list is metadata only; content is never opened by this reader.
    """
    if not isinstance(page_size, int) or isinstance(page_size, bool) or not 1 <= page_size <= 128:
        raise ValueError("Tree page size must be between 1 and 128.")
    _check_tree_cancel(cancel_event)
    repository_root = _resolved_root(root)
    git_root = _tree_git(["rev-parse", "--show-toplevel"], repository_root, cancel_event, optional=True)
    is_git = git_root is not None and Path(git_root.strip()).resolve() == repository_root
    seen_files: set[str] = set()
    seen_directories: set[str] = set()
    files: list[str] = []
    directories: list[str] = []

    def append(relative: str, *, directory: bool) -> Iterator[dict]:
        nonlocal files, directories
        _check_tree_cancel(cancel_event)
        seen = seen_directories if directory else seen_files
        if relative in seen:
            return
        seen.add(relative)
        (directories if directory else files).append(relative)
        if len(files) + len(directories) >= page_size:
            yield {"root": repository_root.name, "files": files, "directories": directories,
                   "file_count": len(seen_files), "directory_count": len(seen_directories)}
            files, directories = [], []

    ignored_directories: set[str] = set()
    if is_git:
        output = _tree_git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                           repository_root, cancel_event)
        candidates = sorted({value.replace("\\", "/") for value in (output or "").split("\0")
                             if value and not _is_internal_transaction_path(value)}, key=_path_sort_key)
        for relative in candidates:
            _check_tree_cancel(cancel_event)
            try:
                target = resolve_workspace_path(relative, root=repository_root)
                if not target.is_file() or _path_has_link_component(repository_root, relative):
                    continue
            except (OSError, WorkspaceFilesError):
                continue
            parents = list(Path(relative).parents)
            for parent in reversed(parents):
                if parent != Path(".") and not _is_internal_transaction_path(parent.as_posix()):
                    yield from append(parent.as_posix(), directory=True)
            yield from append(relative, directory=False)
        ignored = _tree_git(["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
                            repository_root, cancel_event)
        ignored_directories = {value.replace("\\", "/").strip("/") for value in (ignored or "").split("\0")
                               if value.endswith("/")}

    pending = [repository_root]
    while pending:
        _check_tree_cancel(cancel_event)
        parent = pending.pop()
        try:
            if parent != repository_root:
                parent = resolve_workspace_path(parent.relative_to(repository_root).as_posix(), root=repository_root)
            children = sorted(parent.iterdir(), key=lambda entry: _path_sort_key(entry.name))
        except WorkspaceFilesError:
            continue
        except OSError as exc:
            raise WorkspaceFilesError("The repository tree could not be fully read.", status=503) from exc
        for child in children:
            _check_tree_cancel(cancel_event)
            relative = child.relative_to(repository_root).as_posix()
            if child.name.casefold() == ".git" or _is_internal_transaction_path(relative) or _is_link_or_junction(child):
                continue
            try:
                if child.is_dir():
                    if is_git and _path_has_directory_prefix(relative, ignored_directories):
                        continue
                    resolved = resolve_workspace_path(relative, root=repository_root)
                    if not resolved.is_dir():
                        continue
                    yield from append(relative, directory=True)
                    pending.append(child)
                elif not is_git and child.is_file():
                    resolved = resolve_workspace_path(relative, root=repository_root)
                    if resolved.is_file():
                        yield from append(relative, directory=False)
            except (OSError, WorkspaceFilesError):
                continue
    _check_tree_cancel(cancel_event)
    if files or directories:
        yield {"root": repository_root.name, "files": files, "directories": directories,
               "file_count": len(seen_files), "directory_count": len(seen_directories)}


def _status_map(root: str | Path | None = None) -> dict[str, str]:
    repository_root = _resolved_root(root)
    out = _git(["status", "--porcelain"], cwd=repository_root)
    statuses: dict[str, str] = {}
    for line in out.splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip().strip('"')
        if not path or path.endswith("/"):
            continue
        if code == "??" or "A" in code:
            statuses[path] = "added"
        elif "D" in code:
            statuses[path] = "deleted"
        else:
            statuses[path] = "modified"
    return statuses


def list_changes(*, root: str | Path | None = None) -> dict:
    repository_root = _resolved_root(root)
    if not _is_git_repository_root(repository_root):
        return {"root": repository_root.name, "changes": []}
    statuses = _status_map(repository_root)
    numstat: dict[str, tuple[int, int]] = {}
    for line in _git(["diff", "--numstat", "HEAD", "--"], cwd=repository_root).splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        numstat[path.strip().strip('"')] = (
            int(added) if added.isdigit() else 0,
            int(deleted) if deleted.isdigit() else 0,
        )

    changes = []
    for path, status in sorted(statuses.items()):
        additions, deletions = numstat.get(path, (0, 0))
        if status == "added" and additions == 0:
            try:
                target = resolve_workspace_path(path, root=repository_root)
                if target.is_file() and target.stat().st_size <= MAX_FILE_BYTES:
                    with target.open("rb") as handle:
                        additions = sum(1 for _ in handle)
            except (WorkspaceFilesError, OSError):
                additions = 0
        changes.append(
            {"path": path, "status": status, "additions": additions, "deletions": deletions}
        )
    return {"root": repository_root.name, "changes": changes}


def _bounded_diff_option(value: int, maximum: int, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, min(parsed, maximum))


def _change_map(root: str | Path | None = None) -> dict[str, dict]:
    return {
        change["path"]: change
        for change in list_changes(root=_resolved_root(root))["changes"]
    }


def _parse_hunk_header(line: str) -> dict | None:
    match = HUNK_HEADER_RE.match(line)
    if not match:
        return None
    return {
        "oldStart": int(match.group("old_start")),
        "oldLines": int(match.group("old_lines") or "1"),
        "newStart": int(match.group("new_start")),
        "newLines": int(match.group("new_lines") or "1"),
        "section": match.group("section") or None,
        "lines": [],
    }


def _parse_git_patch(patch: str, changes: dict[str, dict]) -> list[dict]:
    files: list[dict] = []
    current_file: dict | None = None
    current_hunk: dict | None = None
    old_line = 0
    new_line = 0

    for line in patch.splitlines():
        if line.startswith("diff --git "):
            current_file = None
            current_hunk = None
            old_line = 0
            new_line = 0
            continue

        if line.startswith("+++ "):
            raw_path = line[4:].strip()
            if raw_path == "/dev/null":
                continue
            path = raw_path[2:] if raw_path.startswith("b/") else raw_path
            change = changes.get(path, {})
            current_file = {
                "path": path,
                "status": change.get("status", "modified"),
                "additions": change.get("additions", 0),
                "deletions": change.get("deletions", 0),
                "binary": False,
                "tooLarge": False,
                "hunks": [],
            }
            files.append(current_file)
            continue

        if current_file is None:
            continue

        if line.startswith("Binary files "):
            current_file["binary"] = True
            continue

        hunk = _parse_hunk_header(line)
        if hunk:
            current_hunk = hunk
            current_file["hunks"].append(current_hunk)
            old_line = hunk["oldStart"]
            new_line = hunk["newStart"]
            continue

        if current_hunk is None:
            continue

        if line.startswith("\\"):
            continue

        marker = line[:1]
        content = line[1:]
        if marker == " ":
            current_hunk["lines"].append(
                {"kind": "context", "oldLine": old_line, "newLine": new_line, "content": content}
            )
            old_line += 1
            new_line += 1
        elif marker == "-":
            current_hunk["lines"].append(
                {"kind": "delete", "oldLine": old_line, "newLine": None, "content": content}
            )
            old_line += 1
        elif marker == "+":
            current_hunk["lines"].append(
                {"kind": "add", "oldLine": None, "newLine": new_line, "content": content}
            )
            new_line += 1

    return files


def _added_file_diff(path: str, change: dict, *, root: str | Path | None = None) -> dict:
    file = {
        "path": path,
        "status": "added",
        "additions": change.get("additions", 0),
        "deletions": 0,
        "binary": False,
        "tooLarge": False,
        "hunks": [],
    }
    try:
        target = resolve_workspace_path(path, root=root)
        content = _read_text(target).content
    except WorkspaceFilesError as error:
        if error.status == 413:
            file["tooLarge"] = True
        elif error.status == 415:
            file["binary"] = True
        return file

    lines = content.splitlines()
    file["additions"] = len(lines)
    file["hunks"] = [
        {
            "oldStart": 0,
            "oldLines": 0,
            "newStart": 1,
            "newLines": len(lines),
            "section": None,
            "lines": [
                {"kind": "add", "oldLine": None, "newLine": index + 1, "content": line}
                for index, line in enumerate(lines)
            ],
        }
    ]
    return file


def read_diff_document(
    context: int = 3,
    inter_hunk_context: int = 0,
    *,
    root: str | Path | None = None,
) -> dict:
    repository_root = _resolved_root(root)
    context_lines = _bounded_diff_option(context, MAX_DIFF_CONTEXT_LINES, 3)
    inter_hunk_lines = _bounded_diff_option(
        inter_hunk_context, MAX_INTER_HUNK_CONTEXT_LINES, 0
    )
    if not _is_git_repository_root(repository_root):
        return {
            "root": repository_root.name,
            "baseRef": "NONE",
            "compareRef": "WORKTREE",
            "contextLines": context_lines,
            "interHunkContext": inter_hunk_lines,
            "files": [],
        }
    changes = _change_map(repository_root)
    patch = _git(
        [
            "diff",
            f"--unified={context_lines}",
            f"--inter-hunk-context={inter_hunk_lines}",
            "HEAD",
            "--",
        ],
        cwd=repository_root,
    )
    files = _parse_git_patch(patch, changes)
    present_paths = {file["path"] for file in files}

    for path, change in sorted(changes.items()):
        if path in present_paths:
            continue
        if change.get("status") == "added":
            files.append(_added_file_diff(path, change, root=repository_root))
        else:
            files.append(
                {
                    "path": path,
                    "status": change.get("status", "modified"),
                    "additions": change.get("additions", 0),
                    "deletions": change.get("deletions", 0),
                    "binary": False,
                    "tooLarge": False,
                    "hunks": [],
                }
            )

    files.sort(key=lambda file: file["path"])
    return {
        "root": repository_root.name,
        "baseRef": "HEAD",
        "compareRef": "WORKTREE",
        "contextLines": context_lines,
        "interHunkContext": inter_hunk_lines,
        "files": files,
    }


def _read_text(target: Path) -> WorkspaceTextSnapshot:
    try:
        with target.open("rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError as error:
        raise WorkspaceFilesError(
            "The file was not found.",
            status=404,
            code="workspace_file_not_found",
        ) from error
    except OSError as error:
        raise WorkspaceFilesError(
            "The file could not be read.",
            status=500,
            code="workspace_read_failed",
        ) from error
    if len(data) > MAX_FILE_BYTES:
        raise WorkspaceFilesError(
            "The file is too large for the text editor.",
            status=413,
            code="workspace_file_too_large",
        )
    try:
        content = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise WorkspaceFilesError(
            "The file is not valid UTF-8 text.",
            status=415,
            code="workspace_invalid_utf8",
        ) from error
    if "\x00" in content:
        raise WorkspaceFilesError(
            "The file contains binary content.",
            status=415,
            code="workspace_binary_file",
        )
    return WorkspaceTextSnapshot(
        data=data,
        content=content,
        revision=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )


def read_file(raw_path: str, *, root: str | Path | None = None) -> dict:
    target = resolve_workspace_path(raw_path, root=root)
    if not target.is_file():
        raise WorkspaceFilesError(
            "The file was not found.",
            status=404,
            code="workspace_file_not_found",
        )
    snapshot = _read_text(target)
    return {
        "path": raw_path.replace("\\", "/").strip(),
        "content": snapshot.content,
        "revision": snapshot.revision,
        "size": snapshot.size,
    }


def read_diff(raw_path: str, *, root: str | Path | None = None) -> dict:
    rel = (raw_path or "").replace("\\", "/").strip()
    repository_root = _resolved_root(root)
    target = resolve_workspace_path(rel, root=repository_root)
    if _is_git_repository_root(repository_root):
        try:
            original = _git(["show", f"HEAD:{rel}"], cwd=repository_root)
        except WorkspaceFilesError:
            original = ""
    else:
        original = ""
    modified = _read_text(target).content if target.is_file() else ""
    if not original and modified:
        status = "added"
    elif original and not target.is_file():
        status = "deleted"
    else:
        status = "modified"
    return {"path": rel, "original": original, "modified": modified, "status": status}


def write_file(
    raw_path: str,
    content: str,
    *,
    root: str | Path | None = None,
) -> dict:
    target = resolve_workspace_path(raw_path, root=root)
    if not target.is_file():
        raise WorkspaceFilesError(
            "only existing files can be saved from the workbench", status=404
        )
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise WorkspaceFilesError("file too large", status=413)
    _read_text(target)  # rejects binary targets before overwriting
    target.write_text(content, encoding="utf-8", newline="")
    return {"ok": True, "path": raw_path.replace("\\", "/").strip()}
