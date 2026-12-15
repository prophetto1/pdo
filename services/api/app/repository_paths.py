"""Shared repository-root and repository-relative path authority.

This module owns filesystem containment and link/junction rejection. Product
surfaces provide their own denied prefixes and translate ``RepositoryPathError``
into their public error vocabulary.
"""

from __future__ import annotations

import stat
from collections.abc import Callable, Iterable
from pathlib import Path


class RepositoryPathError(ValueError):
    """A repository root or relative path failed a bounded safety check."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def normalize_repository_relative_path(raw_path: str) -> str:
    """Return a normalized slash-delimited relative path or fail closed."""

    relative = str(raw_path or "").replace("\\", "/").strip()
    if (
        not relative
        or relative.startswith(("/", "~"))
        # Reject drive prefixes and NTFS alternate-data-stream syntax in any
        # component; neither is a repository-relative file identity.
        or ":" in relative
        or "\x00" in relative
    ):
        raise RepositoryPathError(
            "The path must be repository-relative.",
            reason="invalid_relative_path",
        )
    return relative


def resolve_repository_root(root: str | Path) -> Path:
    """Resolve one existing repository directory without accepting a file."""

    try:
        resolved = Path(root).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise RepositoryPathError(
            "The repository attachment is unavailable.",
            reason="root_unavailable",
        ) from exc
    if not resolved.is_dir():
        raise RepositoryPathError(
            "The repository attachment is unavailable.",
            reason="root_unavailable",
        )
    return resolved


def is_link_or_junction(path: Path) -> bool:
    """Treat unreadable metadata, symlinks, and Windows reparse points as links."""

    try:
        metadata = path.lstat()
    except OSError:
        return True
    if stat.S_ISLNK(metadata.st_mode):
        return True
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    file_attributes = getattr(metadata, "st_file_attributes", 0)
    if reparse_point and file_attributes & reparse_point:
        return True
    is_junction = getattr(path, "is_junction", None)
    try:
        return bool(callable(is_junction) and is_junction())
    except OSError:
        return True


def path_has_link_component(repository_root: Path, relative_path: str) -> bool:
    """Return true when any existing component is a link or junction."""

    current = repository_root
    for part in Path(relative_path).parts:
        current = current / part
        try:
            current.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            return True
        if is_link_or_junction(current):
            return True
    return False


def _has_denied_prefix(relative_path: str, denied_prefixes: Iterable[str]) -> bool:
    normalized = relative_path.replace("\\", "/").strip("/").casefold()
    for raw_prefix in denied_prefixes:
        prefix = str(raw_prefix or "").replace("\\", "/").strip("/").casefold()
        if prefix and (normalized == prefix or normalized.startswith(f"{prefix}/")):
            return True
    return False


def resolve_repository_relative_path(
    root: str | Path,
    raw_path: str,
    *,
    deny_git: bool = True,
    deny_prefixes: Iterable[str] = (),
    deny_relative_path: Callable[[str], bool] | None = None,
) -> Path:
    """Resolve a repository-relative path under explicit caller policy.

    The target may be absent so create/rename workflows can validate their
    destination. Existing link or junction components are always rejected.
    """

    relative = normalize_repository_relative_path(raw_path)
    repository_root = resolve_repository_root(root)
    try:
        candidate = (repository_root / relative).resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise RepositoryPathError(
            "The path is outside the repository.",
            reason="outside_root",
        ) from exc
    if candidate == repository_root or repository_root not in candidate.parents:
        raise RepositoryPathError(
            "The path is outside the repository.",
            reason="outside_root",
        )

    resolved_relative = candidate.relative_to(repository_root).as_posix()
    relative_parts = candidate.relative_to(repository_root).parts
    if deny_git and any(part.casefold() == ".git" for part in relative_parts):
        raise RepositoryPathError(
            "The path is denied by repository policy.",
            reason="denied_path",
        )
    if _has_denied_prefix(resolved_relative, deny_prefixes) or (
        deny_relative_path is not None and deny_relative_path(resolved_relative)
    ):
        raise RepositoryPathError(
            "The path is denied by repository policy.",
            reason="denied_path",
        )
    if path_has_link_component(repository_root, relative):
        raise RepositoryPathError(
            "Linked paths are not available in the repository.",
            reason="linked_path",
        )
    return candidate
