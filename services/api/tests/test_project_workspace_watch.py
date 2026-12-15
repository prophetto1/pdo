from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from watchfiles import Change

from app.repository_watch import RepositoryWatchService


def test_native_repository_watch_emits_bounded_path_free_room_frame(tmp_path: Path) -> None:
    async def scenario() -> None:
        repository = tmp_path / "repository"
        repository.mkdir()
        target = repository / "tracked.txt"
        target.write_text("before\n", encoding="utf-8")
        frames: asyncio.Queue[dict] = asyncio.Queue()
        service = RepositoryWatchService()

        subscription = await service.subscribe(
            chat_session_id="chat-a",
            repository_root=repository,
            emit=frames.put,
        )
        assert subscription.ready_frame["type"] == "repository_watch_ready"
        assert subscription.ready_frame["generation"] == 0
        epoch = subscription.ready_frame["epoch"]
        assert len(epoch) == 32
        int(epoch, 16)

        target.write_text("after\n", encoding="utf-8")
        frame = await asyncio.wait_for(frames.get(), timeout=5)
        assert frame["type"] == "repository_changed"
        assert frame["epoch"] == epoch
        assert frame["generation"] == 1
        assert frame["areas"] == ["changes", "files"]
        assert "path" not in frame
        assert str(repository) not in str(frame)
        assert "after" not in str(frame)

        await subscription.close()
        assert service.active_room_count == 0

    asyncio.run(scenario())


def test_watch_is_exact_room_shared_and_stops_after_last_subscriber(tmp_path: Path) -> None:
    async def scenario() -> None:
        repository_a = tmp_path / "repository-a"
        repository_b = tmp_path / "repository-b"
        repository_a.mkdir()
        repository_b.mkdir()
        frames_a_first: asyncio.Queue[dict] = asyncio.Queue()
        frames_a_second: asyncio.Queue[dict] = asyncio.Queue()
        frames_b: asyncio.Queue[dict] = asyncio.Queue()
        service = RepositoryWatchService()

        first_a = await service.subscribe(
            chat_session_id="chat-a",
            repository_root=repository_a,
            emit=frames_a_first.put,
        )
        second_a = await service.subscribe(
            chat_session_id="chat-a",
            repository_root=repository_a,
            emit=frames_a_second.put,
        )
        only_b = await service.subscribe(
            chat_session_id="chat-b",
            repository_root=repository_b,
            emit=frames_b.put,
        )
        assert service.active_room_count == 2
        assert first_a.ready_frame["epoch"] == second_a.ready_frame["epoch"]
        assert first_a.ready_frame["epoch"] != only_b.ready_frame["epoch"]

        (repository_a / "a.txt").write_text("A\n", encoding="utf-8")
        first_frame = await asyncio.wait_for(frames_a_first.get(), timeout=5)
        second_frame = await asyncio.wait_for(frames_a_second.get(), timeout=5)
        assert first_frame == second_frame
        assert first_frame["type"] == "repository_changed"
        assert frames_b.empty()

        await first_a.close()
        assert service.active_room_count == 2
        await second_a.close()
        assert service.active_room_count == 1
        await only_b.close()
        assert service.active_room_count == 0

    asyncio.run(scenario())


def test_same_room_can_overlap_old_and_new_attachment_roots(tmp_path: Path) -> None:
    async def scenario() -> None:
        repository_a = tmp_path / "repository-a"
        repository_b = tmp_path / "repository-b"
        repository_a.mkdir()
        repository_b.mkdir()
        frames_a: asyncio.Queue[dict] = asyncio.Queue()
        frames_b: asyncio.Queue[dict] = asyncio.Queue()
        service = RepositoryWatchService()

        old_attachment = await service.subscribe(
            chat_session_id="chat-a",
            repository_root=repository_a,
            emit=frames_a.put,
        )
        new_attachment = await service.subscribe(
            chat_session_id="chat-a",
            repository_root=repository_b,
            emit=frames_b.put,
        )
        assert service.active_room_count == 2
        assert old_attachment.ready_frame["epoch"] != new_attachment.ready_frame["epoch"]

        (repository_b / "new.txt").write_text("new attachment\n", encoding="utf-8")
        frame_b = await asyncio.wait_for(frames_b.get(), timeout=5)
        assert frame_b["areas"] == ["changes", "files"]
        assert frames_a.empty()

        await old_attachment.close()
        await new_attachment.close()
        assert service.active_room_count == 0

    asyncio.run(scenario())


def test_git_index_event_invalidates_changes_without_leaking_metadata_path(
    tmp_path: Path,
) -> None:
    async def fake_watch(*_paths, **_kwargs):
        yield {(Change.modified, str(tmp_path / "repository" / ".git" / "index"))}

    async def scenario() -> None:
        repository = tmp_path / "repository"
        (repository / ".git").mkdir(parents=True)
        frames: asyncio.Queue[dict] = asyncio.Queue()
        service = RepositoryWatchService(watch_factory=fake_watch)
        subscription = await service.subscribe(
            chat_session_id="chat-a",
            repository_root=repository,
            emit=frames.put,
        )

        frame = await asyncio.wait_for(frames.get(), timeout=1)
        assert frame == {
            "type": "repository_changed",
            "epoch": subscription.ready_frame["epoch"],
            "generation": 1,
            "areas": ["changes"],
        }
        await subscription.close()

    asyncio.run(scenario())


def test_native_watch_failure_emits_unavailable_without_polling_fallback(
    tmp_path: Path,
) -> None:
    calls = 0

    async def failing_watch(*_paths, **_kwargs):
        nonlocal calls
        calls += 1
        raise OSError("native watcher unavailable")
        yield set()

    async def scenario() -> None:
        repository = tmp_path / "repository"
        repository.mkdir()
        frames: asyncio.Queue[dict] = asyncio.Queue()
        service = RepositoryWatchService(watch_factory=failing_watch)
        subscription = await service.subscribe(
            chat_session_id="chat-a",
            repository_root=repository,
            emit=frames.put,
        )

        assert subscription.ready_frame == {
            "type": "repository_watch_unavailable",
            "epoch": subscription.ready_frame["epoch"],
            "reason": "native_watcher_failed",
        }
        assert frames.empty()
        assert calls == 1
        assert service.polling_fallback_active is False
        await subscription.close()

    asyncio.run(scenario())


def test_recreated_native_watch_uses_a_new_epoch(tmp_path: Path) -> None:
    async def idle_watch(*_paths, **_kwargs):
        while True:
            await asyncio.sleep(60)
            yield set()

    async def scenario() -> None:
        repository = tmp_path / "repository"
        repository.mkdir()
        frames: asyncio.Queue[dict] = asyncio.Queue()
        service = RepositoryWatchService(watch_factory=idle_watch)

        first = await service.subscribe(
            chat_session_id="chat-a",
            repository_root=repository,
            emit=frames.put,
        )
        first_epoch = first.ready_frame["epoch"]
        await first.close()

        second = await service.subscribe(
            chat_session_id="chat-a",
            repository_root=repository,
            emit=frames.put,
        )
        assert second.ready_frame["epoch"] != first_epoch
        assert second.ready_frame["generation"] == 0
        await second.close()

    asyncio.run(scenario())


def test_browser_watch_scope_requires_loopback_and_exact_attachment(tmp_path: Path) -> None:
    from app import main as app_main

    repository = tmp_path / "repository"
    repository.mkdir()
    scope = SimpleNamespace(
        organization_id="organization-id",
        project_id="project-id",
        chat_session_id="chat-id",
    )

    class RepositoryStore:
        mismatch = False

        def resolve_attached_repository(self, **kwargs):
            return {
                "organization_id": kwargs["organization_id"],
                "project_id": "other-project" if self.mismatch else kwargs["project_id"],
                "chat_session_id": kwargs["chat_session_id"],
                "repository_id": "repository-internal",
                "repository_public_id": "repository-public",
                "project_repository_binding_id": "binding-internal",
                "repository_attachment_id": "attachment-internal",
                "repository_attachment_public_id": "attachment-public",
                "repository_root": str(repository),
                "is_git": False,
            }

    repository_store = RepositoryStore()
    websocket = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        app=SimpleNamespace(state=SimpleNamespace(repository_catalog_store=repository_store)),
    )
    session = {"user_id": "owner-id"}

    root, authority, reason = app_main._repository_watch_root(
        websocket,
        scope,
        session,
    )
    assert root == repository.resolve()
    assert authority == {
        "repository_public_id": "repository-public",
        "repository_attachment_public_id": "attachment-public",
    }
    assert reason is None

    websocket.client.host = "203.0.113.10"
    root, authority, reason = app_main._repository_watch_root(
        websocket,
        scope,
        session,
    )
    assert root is None and authority is None and reason == "loopback_required"

    websocket.client.host = "127.0.0.1"
    repository_store.mismatch = True
    root, authority, reason = app_main._repository_watch_root(
        websocket,
        scope,
        session,
    )
    assert root is None and authority is None and reason == "room_or_attachment_not_found"


def test_repository_watch_wire_frame_binds_exact_public_authority() -> None:
    from app import main as app_main

    scope = SimpleNamespace(
        organization_public_id="organization-public",
        project_public_id="project-public",
        session_hash="session-hash",
        chat_hash="chat-hash",
    )
    frame = app_main._scoped_repository_watch_frame(
        scope,
        {
            "repository_public_id": "repository-public",
            "repository_attachment_public_id": "attachment-public",
        },
        {
            "type": "repository_changed",
            "epoch": "a" * 32,
            "generation": 7,
            "areas": ["changes", "files"],
        },
    )

    assert frame == {
        "type": "repository_changed",
        "data": {
            "organization_public_id": "organization-public",
            "project_public_id": "project-public",
            "session_hash": "session-hash",
            "chat_hash": "chat-hash",
            "repository_public_id": "repository-public",
            "repository_attachment_public_id": "attachment-public",
            "epoch": "a" * 32,
            "generation": 7,
            "areas": ["changes", "files"],
        },
    }
