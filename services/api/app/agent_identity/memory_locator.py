"""Personal memory locators: local file, R2 object, or Turso/libSQL URL.

Postgres stores:
  personal_memory_backend: local | r2 | libsql
  personal_memory_ref: path | object key | libsql/turso URL

R2 model A (default for multi-tenant now):
  shared bucket, agent keys always include organization_id and project_id.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.agent_identity.home import ensure_agent_files
from app.agent_identity.tenant_keys import agent_instruction_key_parts, agent_memory_key_parts

BACKEND_LOCAL = "local"
BACKEND_R2 = "r2"
BACKEND_LIBSQL = "libsql"
VALID_BACKENDS = frozenset({BACKEND_LOCAL, BACKEND_R2, BACKEND_LIBSQL})


class BlobStore(Protocol):
    def build_key(self, *parts: str) -> str: ...
    def put_object_bytes(
        self, object_key: str, content: bytes, content_type: str = "application/octet-stream"
    ) -> str: ...
    def read_object(self, object_key: str) -> bytes | None: ...


@dataclass(frozen=True)
class MemoryLocator:
    backend: str
    ref: str  # local path | r2 key | libsql URL

    def as_dict(self) -> dict[str, str]:
        return {"personal_memory_backend": self.backend, "personal_memory_ref": self.ref}


def build_r2_memory_key(
    blob_store: BlobStore, *, organization_id: str, project_id: str, name: str
) -> str:
    return blob_store.build_key(
        *agent_memory_key_parts(
            organization_id=organization_id,
            project_id=project_id,
            name=name,
        )
    )


def build_r2_instruction_key(
    blob_store: BlobStore, *, organization_id: str, project_id: str, name: str
) -> str:
    return blob_store.build_key(
        *agent_instruction_key_parts(
            organization_id=organization_id,
            project_id=project_id,
            name=name,
        )
    )


def provision_personal_memory(
    *,
    data_dir: str | Path,
    organization_id: str,
    project_id: str,
    name: str,
    instruction_text: str | None = None,
    blob_store: BlobStore | None = None,
    prefer_r2: bool = True,
) -> tuple[dict[str, str], MemoryLocator, str]:
    """Create local work files; if R2 available, seed objects and return r2 locator.

    Returns:
      files dict (local paths for work copy),
      MemoryLocator for Postgres,
      instruction_path (local path always usable for reading).
    """
    files = ensure_agent_files(
        data_dir,
        organization_id=organization_id,
        project_id=project_id,
        name=name,
        instruction_text=instruction_text,
    )
    local_db = Path(files["personal_db_path"])
    local_instruction = Path(files["instruction_path"])

    if prefer_r2 and blob_store is not None:
        memory_key = build_r2_memory_key(
            blob_store,
            organization_id=organization_id,
            project_id=project_id,
            name=name,
        )
        instruction_key = build_r2_instruction_key(
            blob_store,
            organization_id=organization_id,
            project_id=project_id,
            name=name,
        )
        # Seed only if missing (idempotent).
        if blob_store.read_object(memory_key) is None:
            blob_store.put_object_bytes(
                memory_key,
                local_db.read_bytes(),
                content_type="application/x-sqlite3",
            )
        if blob_store.read_object(instruction_key) is None:
            blob_store.put_object_bytes(
                instruction_key,
                local_instruction.read_bytes(),
                content_type="text/markdown; charset=utf-8",
            )
        return files, MemoryLocator(backend=BACKEND_R2, ref=memory_key), files["instruction_path"]

    return (
        files,
        MemoryLocator(backend=BACKEND_LOCAL, ref=files["personal_db_path"]),
        files["instruction_path"],
    )


def materialize_personal_db(
    *,
    locator: MemoryLocator,
    data_dir: str | Path,
    organization_id: str,
    project_id: str,
    name: str,
    blob_store: BlobStore | None = None,
) -> Path:
    """Ensure a local work-copy SQLite path for this turn (download from R2 if needed)."""
    if locator.backend == BACKEND_LIBSQL:
        raise RuntimeError(
            "libsql/Turso personal memory is configured but not opened in this process yet; "
            "store the URL in personal_memory_ref and open with libsql client in the host."
        )

    if locator.backend == BACKEND_LOCAL:
        # Repository-bound agents keep their canonical database under the
        # attached repository's .pdo directory. Do not create a second copy
        # under the API service data directory when that durable path exists.
        ref_path = Path(locator.ref).resolve() if locator.ref else None
        if ref_path is not None and ref_path.is_file():
            return ref_path
        files = ensure_agent_files(
            data_dir,
            organization_id=organization_id,
            project_id=project_id,
            name=name,
        )
        work = Path(files["personal_db_path"])
        # Prefer stored path if it still exists.
        ref_path = Path(locator.ref) if locator.ref else work
        return ref_path if ref_path.is_file() else work

    if locator.backend == BACKEND_R2:
        if blob_store is None:
            raise RuntimeError("R2 personal memory requires object storage")
        # Write object bytes before opening SQLite so a corrupt local work-copy
        # cannot block materialize (opening a non-db file would fail).
        from app.agent_identity.home import (
            DEFAULT_INSTRUCTION,
            _ensure_personal_db,
            agent_home_dir,
        )

        home = agent_home_dir(
            data_dir,
            organization_id=organization_id,
            project_id=project_id,
            name=name,
        )
        home.mkdir(parents=True, exist_ok=True)
        work = home / "memory.db"
        instruction_path = home / "instructions.md"
        if not instruction_path.is_file():
            instruction_path.write_text(DEFAULT_INSTRUCTION.strip() + "\n", encoding="utf-8")
        key = locator.ref or build_r2_memory_key(
            blob_store,
            organization_id=organization_id,
            project_id=project_id,
            name=name,
        )
        body = blob_store.read_object(key)
        if body is not None:
            work.write_bytes(body)
        _ensure_personal_db(work)
        return work

    raise ValueError(f"unknown personal_memory_backend: {locator.backend!r}")


def persist_personal_db(
    *,
    locator: MemoryLocator,
    local_path: Path,
    blob_store: BlobStore | None = None,
) -> None:
    """Push work-copy back to object store when backend is r2."""
    if locator.backend != BACKEND_R2:
        return
    if blob_store is None:
        raise RuntimeError("R2 personal memory requires object storage")
    key = locator.ref
    if not key:
        raise ValueError("personal_memory_ref (R2 key) is required")
    blob_store.put_object_bytes(
        key,
        local_path.read_bytes(),
        content_type="application/x-sqlite3",
    )


def locator_from_definition(definition: dict[str, Any]) -> MemoryLocator:
    backend = str(definition.get("personal_memory_backend") or BACKEND_LOCAL).strip().casefold()
    if backend not in VALID_BACKENDS:
        backend = BACKEND_LOCAL
    ref = str(definition.get("personal_memory_ref") or definition.get("personal_db_path") or "")
    return MemoryLocator(backend=backend, ref=ref)
