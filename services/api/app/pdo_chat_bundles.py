"""Project-local session and child-chat metadata under an attached ``.pdo``.

PostgreSQL remains the tenant and transactional projection. This module writes
only the durable session/chat identity manifests and reserves one empty flat
``artifacts`` directory for each exact child chat. It does not write a
transcript, copy uploads, or create public-hash directory names.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from secrets import token_urlsafe
import stat
import threading
from typing import Any
import uuid

from app.pdo_repository import (
    PdoRepositoryError,
    ensure_pdo_repository,
    read_pdo_repository_identity,
)


SESSION_BUNDLE_SCHEMA_VERSION = 1
CHAT_BUNDLE_SCHEMA_VERSION = 1
_ROOT_LOCKS: dict[str, threading.RLock] = {}
_ROOT_LOCKS_GUARD = threading.Lock()


def _root_lock(repository_root: Path) -> threading.RLock:
    key = os.path.normcase(str(repository_root))
    with _ROOT_LOCKS_GUARD:
        lock = _ROOT_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ROOT_LOCKS[key] = lock
        return lock


def _is_link_or_junction(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise PdoRepositoryError("pdo_path_unsafe", f"{path.name} is unsafe.") from exc
    if stat.S_ISLNK(metadata.st_mode):
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse_flag and int(getattr(metadata, "st_file_attributes", 0)) & reparse_flag:
        return True
    is_junction = getattr(path, "is_junction", None)
    try:
        return bool(callable(is_junction) and is_junction())
    except OSError as exc:
        raise PdoRepositoryError("pdo_path_unsafe", f"{path.name} is unsafe.") from exc


def _ensure_real_directory(path: Path, *, parent: Path, label: str) -> Path:
    if _is_link_or_junction(path) or (path.exists() and not path.is_dir()):
        raise PdoRepositoryError(
            "pdo_path_unsafe",
            f"{label} must be a real directory inside the attached repository.",
        )
    try:
        path.mkdir(exist_ok=True)
        if _is_link_or_junction(path):
            raise PdoRepositoryError(
                "pdo_path_unsafe",
                f"{label} must be a real directory inside the attached repository.",
            )
        resolved_parent = parent.resolve(strict=True)
        resolved_path = path.resolve(strict=True)
        common = Path(os.path.commonpath((str(resolved_parent), str(resolved_path))))
    except PdoRepositoryError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise PdoRepositoryError("pdo_write_failed", f"PDO could not create {label}.") from exc
    if os.path.normcase(str(common)) != os.path.normcase(str(resolved_parent)):
        raise PdoRepositoryError("pdo_path_unsafe", f"{label} escapes the attached repository.")
    return resolved_path


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")


def _atomic_replace(path: Path, body: bytes) -> None:
    if (
        _is_link_or_junction(path.parent)
        or not path.parent.is_dir()
        or _is_link_or_junction(path)
        or (path.exists() and not path.is_file())
    ):
        raise PdoRepositoryError("pdo_path_unsafe", f"{path.name} is unsafe.")
    existing_body: bytes | None = None
    try:
        with path.open("rb") as existing:
            existing_body = existing.read(len(body) + 1)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise PdoRepositoryError(
            "pdo_write_failed", f"PDO could not read {path.name} before updating it."
        ) from exc
    if _is_link_or_junction(path) or (path.exists() and not path.is_file()):
        raise PdoRepositoryError("pdo_path_unsafe", f"{path.name} is unsafe.")
    if existing_body == body:
        return
    temp: Path | None = None
    try:
        # Nine characters fit wherever the shorter destination, chat.json, fits.
        for _ in range(16):
            candidate = path.with_name("." + token_urlsafe(6))
            try:
                handle = candidate.open("xb")
            except FileExistsError:
                continue
            temp = candidate
            break
        else:
            raise FileExistsError("Could not reserve a temporary manifest file.")
        with handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        temp = None
    except PdoRepositoryError:
        raise
    except OSError as exc:
        raise PdoRepositoryError(
            "pdo_write_failed", f"PDO could not update {path.name}."
        ) from exc
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def _uuid_text(value: Any, *, label: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (AttributeError, TypeError, ValueError) as exc:
        raise PdoRepositoryError("pdo_chat_id_invalid", f"{label} is invalid.") from exc


def _required_text(value: Any, *, label: str, maximum: int = 240) -> str:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > maximum:
        raise PdoRepositoryError("pdo_chat_catalog_invalid", f"{label} is invalid.")
    return normalized


def _optional_timestamp(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _session_manifest(
    *,
    organization_public_id: str,
    project_public_id: str,
    catalog: dict[str, Any],
    main_chat: dict[str, Any],
) -> dict[str, Any]:
    status = _required_text(catalog.get("status"), label="The session status", maximum=32)
    archived_at = _optional_timestamp(catalog.get("archived_at"))
    if status not in {"active", "archived"} or (status == "active") != (archived_at is None):
        raise PdoRepositoryError(
            "pdo_chat_catalog_invalid", "The project session lifecycle is inconsistent."
        )
    return {
        "schema_version": SESSION_BUNDLE_SCHEMA_VERSION,
        "organization_public_id": organization_public_id,
        "project_public_id": project_public_id,
        "project_session_id": _uuid_text(
            catalog.get("project_session_id"), label="The project session ID"
        ),
        "session_hash": _required_text(
            catalog.get("session_hash"), label="The session hash", maximum=80
        ),
        "main_chat_id": _uuid_text(
            main_chat.get("project_session_chat_id"), label="The main chat ID"
        ),
        "created_by_user_id": _uuid_text(
            catalog.get("created_by_user_id"), label="The session creator ID"
        ),
        "status": status,
        "archived_at": archived_at,
        "manifest_revision": 1,
        "created_at": _required_text(
            catalog.get("created_at"), label="The session creation timestamp", maximum=80
        ),
        "updated_at": _required_text(
            catalog.get("updated_at"), label="The session update timestamp", maximum=80
        ),
    }


def _chat_manifest(
    *,
    organization_public_id: str,
    project_public_id: str,
    project_session_id: str,
    session_hash: str,
    item: dict[str, Any],
) -> dict[str, Any]:
    status = "archived" if _optional_timestamp(item.get("archived_at")) else "active"
    chat_hash = _required_text(item.get("chat_hash"), label="The chat hash", maximum=80)
    chat_session_hash = _required_text(
        item.get("chat_session_hash"), label="The message-room hash", maximum=80
    )
    is_main = bool(item.get("is_main"))
    if (is_main and chat_session_hash != session_hash) or (
        not is_main and chat_session_hash != chat_hash
    ):
        raise PdoRepositoryError(
            "pdo_chat_catalog_invalid", "The child chat message-room mapping is inconsistent."
        )
    position = item.get("position")
    if not isinstance(position, int) or isinstance(position, bool) or position < 0:
        raise PdoRepositoryError(
            "pdo_chat_catalog_invalid", "The child chat sort index is invalid."
        )
    return {
        "schema_version": CHAT_BUNDLE_SCHEMA_VERSION,
        "organization_public_id": organization_public_id,
        "project_public_id": project_public_id,
        "project_session_id": project_session_id,
        "session_hash": session_hash,
        "project_session_chat_id": _uuid_text(
            item.get("project_session_chat_id"), label="The project session chat ID"
        ),
        "chat_hash": chat_hash,
        "chat_session_id": _uuid_text(
            item.get("chat_session_id"), label="The message-room ID"
        ),
        "chat_session_hash": chat_session_hash,
        "created_by_user_id": _uuid_text(
            item.get("created_by_user_id"), label="The chat creator ID"
        ),
        "kind": "main" if is_main else "peer",
        "title": _required_text(item.get("title"), label="The chat title", maximum=240),
        "sort_index": position,
        "is_open": bool(item.get("is_open")),
        "status": status,
        "archived_at": _optional_timestamp(item.get("archived_at")),
        "manifest_revision": 1,
        "created_at": _required_text(
            item.get("created_at"), label="The chat creation timestamp", maximum=80
        ),
        "updated_at": _required_text(
            item.get("updated_at"), label="The chat update timestamp", maximum=80
        ),
    }


class PdoChatBundleWriter:
    """Materialize one project-local UUID-addressed session/chat metadata tree."""

    def __init__(self, repository_root: str | Path) -> None:
        self.repository_root = Path(repository_root).resolve(strict=True)

    def reconcile(
        self,
        *,
        organization_public_id: str,
        project_public_id: str,
        catalog: dict[str, Any],
        active_chat_hash: str | None = None,
    ) -> Path:
        identity = read_pdo_repository_identity(self.repository_root)
        expected = (str(organization_public_id).strip(), str(project_public_id).strip())
        if identity != expected:
            raise PdoRepositoryError(
                "pdo_project_scope_mismatch",
                "The repository PDO identity does not match the requested project.",
            )
        state = ensure_pdo_repository(
            self.repository_root,
            organization_public_id=expected[0],
            project_public_id=expected[1],
        )
        chat_rows = [dict(item) for item in catalog.get("items") or ()]
        main_rows = [item for item in chat_rows if bool(item.get("is_main"))]
        if not chat_rows or len(main_rows) != 1:
            raise PdoRepositoryError(
                "pdo_chat_catalog_invalid", "A project session must own exactly one main chat."
            )
        session_manifest = _session_manifest(
            organization_public_id=expected[0],
            project_public_id=expected[1],
            catalog=catalog,
            main_chat=main_rows[0],
        )
        project_session_id = session_manifest["project_session_id"]
        session_hash = session_manifest["session_hash"]

        chat_manifests = [
            _chat_manifest(
                organization_public_id=expected[0],
                project_public_id=expected[1],
                project_session_id=project_session_id,
                session_hash=session_hash,
                item=item,
            )
            for item in chat_rows
        ]
        chat_ids = [manifest["project_session_chat_id"] for manifest in chat_manifests]
        message_room_ids = [manifest["chat_session_id"] for manifest in chat_manifests]
        chat_hashes = [manifest["chat_hash"] for manifest in chat_manifests]
        sort_indexes = [manifest["sort_index"] for manifest in chat_manifests]
        if (
            len(set(chat_ids)) != len(chat_ids)
            or len(set(message_room_ids)) != len(message_room_ids)
            or len(set(chat_hashes)) != len(chat_hashes)
            or len(set(sort_indexes)) != len(sort_indexes)
        ):
            raise PdoRepositoryError(
                "pdo_chat_catalog_invalid", "The child chat catalog contains duplicate identities."
            )
        if active_chat_hash is not None and active_chat_hash not in set(chat_hashes):
            raise PdoRepositoryError(
                "pdo_chat_catalog_invalid", "The active chat is outside the project session."
            )

        with _root_lock(self.repository_root):
            sessions_root = _ensure_real_directory(
                state.pdo_root / "sessions",
                parent=state.pdo_root,
                label="PDO sessions directory",
            )
            session_root = _ensure_real_directory(
                sessions_root / project_session_id,
                parent=sessions_root,
                label="PDO session directory",
            )
            chats_root = _ensure_real_directory(
                session_root / "chats",
                parent=session_root,
                label="PDO session chats directory",
            )
            _atomic_replace(session_root / "session.json", _json_bytes(session_manifest))

            selected_root: Path | None = None
            for manifest in sorted(
                chat_manifests,
                key=lambda item: (item["sort_index"], item["project_session_chat_id"]),
            ):
                chat_root = _ensure_real_directory(
                    chats_root / manifest["project_session_chat_id"],
                    parent=chats_root,
                    label="PDO chat directory",
                )
                _atomic_replace(chat_root / "chat.json", _json_bytes(manifest))
                _ensure_real_directory(
                    chat_root / "artifacts",
                    parent=chat_root,
                    label="PDO chat artifacts directory",
                )
                if active_chat_hash == manifest["chat_hash"]:
                    selected_root = chat_root
                if selected_root is None and manifest["kind"] == "main":
                    selected_root = chat_root
            assert selected_root is not None
            return selected_root


__all__ = ["PdoChatBundleWriter"]
