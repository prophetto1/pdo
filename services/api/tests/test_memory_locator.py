"""Personal memory provision / materialize / persist against a fake blob store."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.agent_identity.home import append_turn, recent_turns
from app.agent_identity.memory_locator import (
    BACKEND_LIBSQL,
    BACKEND_LOCAL,
    BACKEND_R2,
    MemoryLocator,
    materialize_personal_db,
    persist_personal_db,
    provision_personal_memory,
)
from app.agent_identity.tenant_keys import agent_memory_key_parts


class FakeBlobStore:
    def __init__(self, key_prefix: str = "pdo") -> None:
        self.key_prefix = key_prefix
        self.objects: dict[str, bytes] = {}

    def build_key(self, *parts: str) -> str:
        cleaned = [str(p or "").strip().strip("/") for p in parts]
        pieces = [p for p in (self.key_prefix, *cleaned) if p]
        return "/".join(pieces)

    def put_object_bytes(
        self, object_key: str, content: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        self.objects[object_key] = content
        return object_key

    def read_object(self, object_key: str) -> bytes | None:
        return self.objects.get(object_key)


def test_provision_prefer_r2_seeds_objects_and_returns_r2_locator(tmp_path: Path):
    store = FakeBlobStore()
    files, locator, instruction_path = provision_personal_memory(
        data_dir=tmp_path,
        organization_id="org-1",
        project_id="project-1",
        name="kathleen",
        instruction_text="You are Kathleen.",
        blob_store=store,
        prefer_r2=True,
    )
    assert locator.backend == BACKEND_R2
    assert "org-1" in locator.ref
    assert "project-1" in locator.ref
    assert locator.ref.endswith("agents/kathleen/memory.db")
    assert "agents" in locator.ref
    assert "kathleen" in locator.ref
    assert locator.ref.endswith("memory.db")
    assert Path(files["personal_db_path"]).is_file()
    assert Path(instruction_path).is_file()
    assert store.read_object(locator.ref) is not None
    # instruction object also seeded
    assert any(k.endswith("instructions.md") for k in store.objects)


def test_provision_without_blob_store_is_local(tmp_path: Path):
    files, locator, _ = provision_personal_memory(
        data_dir=tmp_path,
        organization_id="org-1",
        project_id="project-1",
        name="kathleen",
        prefer_r2=True,
        blob_store=None,
    )
    assert locator.backend == BACKEND_LOCAL
    assert Path(locator.ref).is_file() or Path(files["personal_db_path"]).is_file()


def test_materialize_persist_round_trip(tmp_path: Path):
    store = FakeBlobStore()
    _, locator, _ = provision_personal_memory(
        data_dir=tmp_path,
        organization_id="org-1",
        project_id="project-1",
        name="kathleen",
        blob_store=store,
        prefer_r2=True,
    )
    work = materialize_personal_db(
        locator=locator,
        data_dir=tmp_path,
        organization_id="org-1",
        project_id="project-1",
        name="kathleen",
        blob_store=store,
    )
    append_turn(work, role="user", content="hello")
    append_turn(work, role="assistant", content="hi")
    persist_personal_db(locator=locator, local_path=work, blob_store=store)

    # Corrupt local work-copy then re-materialize from blob (Windows may lock unlink).
    work.write_bytes(b"corrupted")
    restored = materialize_personal_db(
        locator=locator,
        data_dir=tmp_path,
        organization_id="org-1",
        project_id="project-1",
        name="kathleen",
        blob_store=store,
    )
    turns = recent_turns(restored)
    assert turns[-2] == {"role": "user", "content": "hello"}
    assert turns[-1] == {"role": "assistant", "content": "hi"}


def test_libsql_materialize_raises(tmp_path: Path):
    locator = MemoryLocator(backend=BACKEND_LIBSQL, ref="libsql://example")
    with pytest.raises(RuntimeError, match="libsql"):
        materialize_personal_db(
            locator=locator,
            data_dir=tmp_path,
            organization_id="org-1",
            project_id="project-1",
            name="x",
            blob_store=FakeBlobStore(),
        )


def test_build_key_order_matches_tenant_parts():
    store = FakeBlobStore(key_prefix="pdo")
    parts = agent_memory_key_parts(
        organization_id="org-1",
        project_id="project-1",
        name="kathleen",
    )
    key = store.build_key(*parts)
    assert key == "pdo/org-1/projects/project-1/agents/kathleen/memory.db"
