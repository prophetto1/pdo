from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from app.pdo_chat_bundles import PdoChatBundleWriter
from app.pdo_repository import PdoRepositoryError, ensure_pdo_repository, load_pdo_repository_state
from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.messages_db import SqlAlchemyMessageStore


ORG = "org-chat-bundle"
PROJECT = "project-chat-bundle"
SESSION_ID = "00000000-0000-0000-0000-000000000101"
MAIN_CHAT_ID = "00000000-0000-0000-0000-000000000111"
PEER_CHAT_ID = "00000000-0000-0000-0000-000000000112"
CREATOR_ID = "00000000-0000-0000-0000-000000000120"


def _catalog(*chat_hashes: str) -> dict:
    items = []
    for index, chat_hash in enumerate(chat_hashes):
        chat_id = MAIN_CHAT_ID if index == 0 else PEER_CHAT_ID
        items.append(
            {
                "project_session_id": SESSION_ID,
                "project_session_chat_id": chat_id,
                "chat_session_id": chat_id,
                "chat_session_hash": "session-alpha" if index == 0 else chat_hash,
                "created_by_user_id": CREATOR_ID,
                "chat_hash": chat_hash,
                "title": "Main chat" if index == 0 else f"Peer chat {index}",
                "position": index,
                "is_main": index == 0,
                "is_open": True,
                "status": "active",
                "archived_at": None,
                "created_at": "2026-08-12T00:00:00+00:00",
                "updated_at": "2026-08-12T00:00:00+00:00",
            }
        )
    return {
        "project_session_id": SESSION_ID,
        "session_hash": "session-alpha",
        "created_by_user_id": CREATOR_ID,
        "status": "active",
        "archived_at": None,
        "created_at": "2026-08-12T00:00:00+00:00",
        "updated_at": "2026-08-12T00:00:00+00:00",
        "items": items,
    }


def test_repository_bootstrap_creates_only_product_roots(tmp_path: Path) -> None:
    state = ensure_pdo_repository(
        tmp_path,
        organization_public_id=ORG,
        project_public_id=PROJECT,
    )

    assert {item.name for item in state.pdo_root.iterdir()} == {
        ".gitignore",
        "agents",
        "customizations",
        "fleet.json",
        "manifest.json",
        "sessions",
    }
    assert load_pdo_repository_state(tmp_path).pdo_root == state.pdo_root


def test_reconcile_uses_internal_uuids_and_reserves_only_flat_artifacts(tmp_path: Path) -> None:
    ensure_pdo_repository(tmp_path, organization_public_id=ORG, project_public_id=PROJECT)
    writer = PdoChatBundleWriter(tmp_path)

    selected = writer.reconcile(
        organization_public_id=ORG,
        project_public_id=PROJECT,
        catalog=_catalog("chat-main", "chat-peer"),
        active_chat_hash="chat-peer",
    )

    session_root = tmp_path / ".pdo" / "sessions" / SESSION_ID
    assert selected == session_root / "chats" / PEER_CHAT_ID
    session_manifest = json.loads((session_root / "session.json").read_text(encoding="utf-8"))
    assert session_manifest == {
        "schema_version": 1,
        "organization_public_id": ORG,
        "project_public_id": PROJECT,
        "project_session_id": SESSION_ID,
        "session_hash": "session-alpha",
        "main_chat_id": MAIN_CHAT_ID,
        "created_by_user_id": CREATOR_ID,
        "status": "active",
        "archived_at": None,
        "manifest_revision": 1,
        "created_at": "2026-08-12T00:00:00+00:00",
        "updated_at": "2026-08-12T00:00:00+00:00",
    }
    for chat_id, chat_hash, kind in (
        (MAIN_CHAT_ID, "chat-main", "main"),
        (PEER_CHAT_ID, "chat-peer", "peer"),
    ):
        chat_root = session_root / "chats" / chat_id
        chat_manifest = json.loads((chat_root / "chat.json").read_text(encoding="utf-8"))
        assert chat_manifest["project_session_chat_id"] == chat_id
        assert chat_manifest["chat_hash"] == chat_hash
        assert chat_manifest["kind"] == kind
        assert {item.name for item in chat_root.iterdir()} == {"artifacts", "chat.json"}
        assert list((chat_root / "artifacts").iterdir()) == []

    assert not (tmp_path / ".pdo" / "sessions" / "session-alpha").exists()
    forbidden = {"transcript.jsonl", "artifacts.jsonl", "files"}
    assert not any(path.name in forbidden for path in session_root.rglob("*"))


def test_reconcile_is_idempotent_and_preserves_unknown_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_pdo_repository(tmp_path, organization_public_id=ORG, project_public_id=PROJECT)
    writer = PdoChatBundleWriter(tmp_path)
    catalog = _catalog("chat-main")
    writer.reconcile(
        organization_public_id=ORG,
        project_public_id=PROJECT,
        catalog=catalog,
    )
    chat_root = tmp_path / ".pdo" / "sessions" / SESSION_ID / "chats" / MAIN_CHAT_ID
    unknown = chat_root / "owner.txt"
    unknown.write_bytes(b"preserve-me")
    before_manifest = (chat_root / "chat.json").read_bytes()
    replace = Mock(side_effect=AssertionError("unchanged manifests must not be replaced"))
    monkeypatch.setattr("app.pdo_chat_bundles.os.replace", replace)

    writer.reconcile(
        organization_public_id=ORG,
        project_public_id=PROJECT,
        catalog=catalog,
    )

    assert unknown.read_bytes() == b"preserve-me"
    assert (chat_root / "chat.json").read_bytes() == before_manifest
    replace.assert_not_called()


def test_reconcile_stages_within_the_manifest_path_budget_and_keeps_prior_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_pdo_repository(tmp_path, organization_public_id=ORG, project_public_id=PROJECT)
    writer = PdoChatBundleWriter(tmp_path)
    catalog = _catalog("chat-main")
    chat = catalog["items"][0]
    chat["title"] = "Initial " + "雪" * 175
    real_replace = os.replace
    stages = []
    fail_chat_replace = False

    def observe_replace(source, destination):
        stage, target = Path(source), Path(destination)
        if target.name in {"session.json", "chat.json"}:
            assert stage.parent == target.parent
            assert len(stage.name) <= len(target.name)
            stages.append((stage, target, stage.read_bytes()))
            if fail_chat_replace and target.name == "chat.json":
                raise PermissionError("fixture could not replace chat.json")
        return real_replace(source, destination)

    monkeypatch.setattr(os, "replace", observe_replace)
    scope = {"organization_public_id": ORG, "project_public_id": PROJECT, "catalog": catalog}
    chat_root = writer.reconcile(**scope)
    manifest = chat_root / "chat.json"
    initial = manifest.read_bytes()
    assert [target.name for _, target, _ in stages] == ["session.json", "chat.json"]
    for stage, target, staged in stages:
        assert not stage.exists()
        assert target.read_bytes() == staged
    content = json.loads(initial)
    assert content["title"] == chat["title"]

    chat["title"] = "Changed é"
    expected = (
        json.dumps(
            {**content, "title": chat["title"]},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ) + "\n"
    ).encode("utf-8")
    fail_chat_replace = True
    with pytest.raises(PdoRepositoryError) as failed:
        writer.reconcile(**scope)
    assert failed.value.code == "pdo_write_failed"
    assert isinstance(failed.value.__cause__, PermissionError)
    failed_stage, failed_target, failed_payload = stages[-1]
    assert failed_target == manifest and failed_payload == expected
    assert not failed_stage.exists()
    assert manifest.read_bytes() == initial

    fail_chat_replace = False
    writer.reconcile(**scope)
    assert manifest.read_bytes() == expected
    assert {entry.name for entry in chat_root.iterdir()} == {"chat.json", "artifacts"}


def test_reconcile_retries_stage_collisions_and_preserves_occupied_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_pdo_repository(tmp_path, organization_public_id=ORG, project_public_id=PROJECT)
    writer = PdoChatBundleWriter(tmp_path)
    catalog = _catalog("chat-main")
    scope = {"organization_public_id": ORG, "project_public_id": PROJECT, "catalog": catalog}
    chat_root = writer.reconcile(**scope)
    occupied = chat_root / ".occupied"
    occupied.write_bytes(b"existing sibling")
    manifest = chat_root / "chat.json"
    catalog["items"][0]["title"] = "Updated with a collision"
    candidates = iter(("occupied", "unused01"))
    monkeypatch.setattr("app.pdo_chat_bundles.token_urlsafe", lambda _: next(candidates))
    writer.reconcile(**scope)
    assert occupied.read_bytes() == b"existing sibling"
    assert not (chat_root / ".unused01").exists()
    preserved = manifest.read_bytes()
    assert json.loads(preserved)["title"] == catalog["items"][0]["title"]

    attempts = 0

    def occupied_name(_):
        nonlocal attempts
        attempts += 1
        assert attempts < 100, "temporary-file collision retries must be bounded"
        return "occupied"

    monkeypatch.setattr("app.pdo_chat_bundles.token_urlsafe", occupied_name)
    catalog["items"][0]["title"] = "A later revision"
    with pytest.raises(PdoRepositoryError) as failed:
        writer.reconcile(**scope)
    assert failed.value.code == "pdo_write_failed"
    assert isinstance(failed.value.__cause__, FileExistsError)
    assert attempts > 1
    assert occupied.read_bytes() == b"existing sibling"
    assert manifest.read_bytes() == preserved
    assert {entry.name for entry in chat_root.iterdir()} == {"chat.json", "artifacts", ".occupied"}


def test_reconcile_rejects_non_uuid_or_inconsistent_catalog_identity(tmp_path: Path) -> None:
    ensure_pdo_repository(tmp_path, organization_public_id=ORG, project_public_id=PROJECT)
    writer = PdoChatBundleWriter(tmp_path)
    invalid_session = _catalog("chat-main")
    invalid_session["project_session_id"] = "../escape"
    with pytest.raises(PdoRepositoryError, match="project session ID is invalid"):
        writer.reconcile(
            organization_public_id=ORG,
            project_public_id=PROJECT,
            catalog=invalid_session,
        )

    invalid_mapping = _catalog("chat-main", "chat-peer")
    invalid_mapping["items"][1]["chat_session_hash"] = "different-room"
    with pytest.raises(PdoRepositoryError, match="message-room mapping is inconsistent"):
        writer.reconcile(
            organization_public_id=ORG,
            project_public_id=PROJECT,
            catalog=invalid_mapping,
        )


def test_reconcile_rejects_linked_session_root(tmp_path: Path) -> None:
    ensure_pdo_repository(tmp_path, organization_public_id=ORG, project_public_id=PROJECT)
    outside = tmp_path / "outside"
    outside.mkdir()
    sessions = tmp_path / ".pdo" / "sessions"
    sessions.rmdir()
    try:
        sessions.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable on this host")

    with pytest.raises(PdoRepositoryError, match="real directory"):
        PdoChatBundleWriter(tmp_path).reconcile(
            organization_public_id=ORG,
            project_public_id=PROJECT,
            catalog=_catalog("chat-main"),
        )


def test_committed_transcript_mutations_emit_exact_chat_refresh(postgres_db) -> None:
    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(email="bundle-events@example.com", display_name="Bundle Events")
    organization = identity.create_organization(
        name="Bundle Events",
        created_by_user_id=user["id"],
    )
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        name="Bundle project",
    )
    chat = identity.create_chat_session(
        organization_id=organization["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="Bundle events",
        mode="scratch",
    )
    messages = SqlAlchemyMessageStore(postgres_db)
    changed: list[str] = []
    messages.on_transcript_change(changed.append)

    imported = messages.bulk_import_messages(
        chat["id"],
        [{"sender": "user", "text": "Imported"}],
    )
    assert changed == [chat["id"]]

    messages.update_message(chat["id"], imported[0]["id"], {"text": "Edited"})
    messages.delete(chat["id"], [imported[0]["id"]])
    assert changed == [chat["id"], chat["id"], chat["id"]]


def test_message_routing_failure_still_reconciles_session_metadata(monkeypatch) -> None:
    from app import main as app_module

    route = AsyncMock(side_effect=RuntimeError("routing failed"))
    reconcile = Mock()
    monkeypatch.setattr(app_module, "_handle_new_message", route)
    monkeypatch.setattr(app_module, "_reconcile_pdo_chat_bundle", reconcile)

    with pytest.raises(RuntimeError, match="routing failed"):
        asyncio.run(
            app_module._project_and_handle_new_message(
                {"chat_session_id": "00000000-0000-0000-0000-000000000001"}
            )
        )

    reconcile.assert_called_once_with("00000000-0000-0000-0000-000000000001")
