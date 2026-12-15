from __future__ import annotations

import asyncio
from pathlib import Path

from watchfiles import Change

from app.image_watch import ImageWatchService, ImageWatcherUnavailable


def test_image_watch_is_shared_path_free_and_stops_after_last_subscriber(tmp_path: Path) -> None:
    release_change = asyncio.Event()
    watch_options = {}

    async def fake_watch(*_paths, **kwargs):
        watch_options.update(kwargs)
        await release_change.wait()
        yield {(Change.modified, str(tmp_path / "images" / "private-name.png"))}
        await asyncio.Event().wait()

    async def scenario() -> None:
        folder = tmp_path / "images"
        folder.mkdir()
        first_frames: asyncio.Queue[dict] = asyncio.Queue()
        second_frames: asyncio.Queue[dict] = asyncio.Queue()
        service = ImageWatchService(watch_factory=fake_watch)

        first = await service.subscribe(
            scope_key="org:project:host:image",
            location_key="location-a",
            root=folder,
            expected_generation=0,
            emit=first_frames.put,
        )
        second = await service.subscribe(
            scope_key="org:project:host:image",
            location_key="location-a",
            root=folder,
            expected_generation=0,
            emit=second_frames.put,
        )
        release_change.set()

        assert first.ready_frame["type"] == "image_watch_ready"
        ready_generation = first.ready_frame["data"]["generation"]
        assert ready_generation == 0
        assert watch_options["recursive"] is False
        assert watch_options["force_polling"] is False
        assert service.active_location_count == 1
        for queue in (first_frames, second_frames):
            frame = await asyncio.wait_for(queue.get(), timeout=1)
            assert frame == {
                "type": "image_inventory_changed",
                "data": {"generation": 1},
            }
            assert ready_generation <= frame["data"]["generation"]
            assert "private-name" not in str(frame)
            assert str(folder) not in str(frame)

        await first.close()
        assert service.active_location_count == 1
        await second.close()
        assert service.active_location_count == 0

    asyncio.run(scenario())


def test_location_change_broadcast_is_exact_project_scope(tmp_path: Path) -> None:
    async def idle_watch(*_paths, **_kwargs):
        await asyncio.Event().wait()
        yield set()

    async def scenario() -> None:
        folder_a = tmp_path / "a"
        folder_b = tmp_path / "b"
        folder_a.mkdir()
        folder_b.mkdir()
        frames_a: asyncio.Queue[dict] = asyncio.Queue()
        frames_b: asyncio.Queue[dict] = asyncio.Queue()
        service = ImageWatchService(watch_factory=idle_watch)
        sub_a = await service.subscribe(
            scope_key="org:project-a:host:image",
            location_key="location-a",
            root=folder_a,
            expected_generation=0,
            emit=frames_a.put,
        )
        sub_b = await service.subscribe(
            scope_key="org:project-b:host:image",
            location_key="location-b",
            root=folder_b,
            expected_generation=0,
            emit=frames_b.put,
        )

        await service.notify_location_changed("org:project-a:host:image")

        assert await asyncio.wait_for(frames_a.get(), timeout=1) == {
            "type": "image_location_changed",
            "data": {"generation": 1},
        }
        assert frames_b.empty()
        assert service.active_location_count == 1
        assert service.polling_fallback_active is False
        await sub_a.close()
        await sub_b.close()

    asyncio.run(scenario())


def test_native_watch_failure_is_reported_without_fallback(tmp_path: Path) -> None:
    calls = 0

    async def failing_watch(*_paths, **_kwargs):
        nonlocal calls
        calls += 1
        raise OSError("native watcher unavailable")
        yield set()

    async def scenario() -> None:
        folder = tmp_path / "images"
        folder.mkdir()
        frames: asyncio.Queue[dict] = asyncio.Queue()
        service = ImageWatchService(watch_factory=failing_watch)
        try:
            await service.subscribe(
                scope_key="org:project:host:image",
                location_key="location-a",
                root=folder,
                expected_generation=0,
                emit=frames.put,
            )
        except ImageWatcherUnavailable:
            pass
        else:
            raise AssertionError("an immediate native watcher failure must not return ready")

        assert frames.empty()
        assert calls == 1
        assert service.polling_fallback_active is False
        try:
            await service.subscribe(
                scope_key="org:project:host:image",
                location_key="location-a",
                root=folder,
                expected_generation=0,
                emit=frames.put,
            )
        except ImageWatcherUnavailable:
            pass
        else:
            raise AssertionError("manual retry must still report native watcher failure")
        assert frames.empty()
        assert calls == 2

    asyncio.run(scenario())


def test_unavailable_location_scope_still_receives_reset_event() -> None:
    async def scenario() -> None:
        frames: asyncio.Queue[dict] = asyncio.Queue()
        service = ImageWatchService()
        subscription = await service.subscribe_scope(
            scope_key="org:project:host:image",
            expected_generation=0,
            emit=frames.put,
        )

        await service.notify_location_changed("org:project:host:image")

        assert await asyncio.wait_for(frames.get(), timeout=1) == {
            "type": "image_location_changed",
            "data": {"generation": 1},
        }
        assert service.polling_fallback_active is False
        await subscription.close()

    asyncio.run(scenario())


def test_location_change_revokes_old_watch_and_rejects_resolve_subscribe_race(tmp_path: Path) -> None:
    async def idle_watch(*_paths, **_kwargs):
        await asyncio.Event().wait()
        yield set()

    async def scenario() -> None:
        folder = tmp_path / "images"
        folder.mkdir()
        frames: asyncio.Queue[dict] = asyncio.Queue()
        service = ImageWatchService(watch_factory=idle_watch)
        subscription = await service.subscribe(
            scope_key="org:project:host:image",
            location_key="physical-location",
            root=folder,
            expected_generation=0,
            emit=frames.put,
        )

        await service.notify_location_changed("org:project:host:image")

        assert service.active_location_count == 0
        assert await asyncio.wait_for(frames.get(), timeout=1) == {
            "type": "image_location_changed",
            "data": {"generation": 1},
        }
        try:
            await service.subscribe(
                scope_key="org:project:host:image",
                location_key="old-physical-location",
                root=folder,
                expected_generation=0,
                emit=frames.put,
            )
        except ValueError as exc:
            assert "changed before subscription" in str(exc)
        else:
            raise AssertionError("stale location subscription must fail closed")
        await subscription.close()

    asyncio.run(scenario())


def test_exact_physical_folder_uses_one_watcher_across_authorized_scopes(tmp_path: Path) -> None:
    async def idle_watch(*_paths, **_kwargs):
        await asyncio.Event().wait()
        yield set()

    async def scenario() -> None:
        folder = tmp_path / "shared"
        folder.mkdir()
        service = ImageWatchService(watch_factory=idle_watch)
        first = await service.subscribe(
            scope_key="org:project-a:host:image",
            location_key="same-physical-location",
            root=folder,
            expected_generation=0,
            emit=asyncio.Queue().put,
        )
        second = await service.subscribe(
            scope_key="org:project-b:host:image",
            location_key="same-physical-location",
            root=folder,
            expected_generation=0,
            emit=asyncio.Queue().put,
        )

        assert service.active_location_count == 1
        await first.close()
        assert service.active_location_count == 1
        await second.close()
        assert service.active_location_count == 0

    asyncio.run(scenario())
