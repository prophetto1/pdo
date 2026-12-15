"""Event-only filesystem delivery for exact Image dock locations."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from watchfiles import Change, awatch


ImageFrame = dict[str, Any]
ImageFrameEmitter = Callable[[ImageFrame], Awaitable[None]]
WatchFactory = Callable[..., AsyncIterator[set[tuple[Change, str]]]]


class ImageWatcherUnavailable(RuntimeError):
    """The native watcher could not start for an otherwise valid directory."""


@dataclass
class _WatchSubscriber:
    scope_key: str
    emit: ImageFrameEmitter


@dataclass
class _LocationWatch:
    location_key: str
    root: Path
    subscribers: dict[str, _WatchSubscriber] = field(default_factory=dict)
    started: asyncio.Event = field(default_factory=asyncio.Event)
    startup_error: Exception | None = None
    stopping: bool = False
    task: asyncio.Task[None] | None = None


class ImageWatchSubscription:
    def __init__(
        self,
        service: "ImageWatchService",
        *,
        location_key: str,
        token: str,
        generation: int,
    ) -> None:
        self._service = service
        self._location_key = location_key
        self._token = token
        self._closed = False
        self.ready_frame: ImageFrame = {
            "type": "image_watch_ready",
            "data": {"generation": generation},
        }

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._service._unsubscribe(self._location_key, self._token)


class ImageScopeSubscription:
    def __init__(self, service: "ImageWatchService", *, scope_key: str, token: str) -> None:
        self._service = service
        self._scope_key = scope_key
        self._token = token
        self._closed = False

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._service._unsubscribe_scope(self._scope_key, self._token)


class ImageWatchService:
    """Share native watchers without adding a scan or polling fallback."""

    def __init__(self, *, watch_factory: WatchFactory = awatch) -> None:
        self._watch_factory = watch_factory
        self._locations: dict[str, _LocationWatch] = {}
        self._scope_generations: dict[str, int] = {}
        self._scope_subscribers: dict[str, dict[str, ImageFrameEmitter]] = {}
        self._lock = asyncio.Lock()

    @property
    def active_location_count(self) -> int:
        return len(self._locations)

    @property
    def polling_fallback_active(self) -> bool:
        return False

    async def subscribe_scope(
        self,
        *,
        scope_key: str,
        expected_generation: int,
        emit: ImageFrameEmitter,
    ) -> ImageScopeSubscription:
        if not scope_key:
            raise ValueError("image watch scope is unavailable")
        token = str(uuid4())
        async with self._lock:
            if self._scope_generations.get(scope_key, 0) != expected_generation:
                raise ValueError("image watch scope changed before subscription")
            self._scope_subscribers.setdefault(scope_key, {})[token] = emit
        return ImageScopeSubscription(self, scope_key=scope_key, token=token)

    async def current_generation(self, scope_key: str) -> int:
        async with self._lock:
            return self._scope_generations.get(scope_key, 0)

    async def subscribe(
        self,
        *,
        scope_key: str,
        location_key: str,
        root: str | Path,
        expected_generation: int,
        emit: ImageFrameEmitter,
    ) -> ImageWatchSubscription:
        directory = Path(root).resolve()
        if not scope_key or not location_key or not directory.is_dir():
            raise ValueError("image watch scope is unavailable")
        token = str(uuid4())
        async with self._lock:
            generation = self._scope_generations.get(scope_key, 0)
            if generation != expected_generation:
                raise ValueError("image watch scope changed before subscription")
            location = self._locations.get(location_key)
            if location is None:
                location = _LocationWatch(
                    location_key=location_key,
                    root=directory,
                )
                location.subscribers[token] = _WatchSubscriber(scope_key=scope_key, emit=emit)
                self._locations[location_key] = location
                location.task = asyncio.create_task(
                    self._watch_location(location),
                    name=f"image-watch:{location_key[:12]}",
                )
            else:
                if location.root != directory:
                    raise ValueError("image watch location identity changed")
                location.subscribers[token] = _WatchSubscriber(scope_key=scope_key, emit=emit)
        await location.started.wait()
        async with self._lock:
            current_generation = self._scope_generations.get(scope_key, 0)
            current = self._locations.get(location_key)
            if current_generation != expected_generation:
                raise ValueError("image watch scope changed before ready")
            if location.startup_error is not None:
                raise ImageWatcherUnavailable(
                    "native image watcher unavailable"
                ) from location.startup_error
            if (
                current is not location
                or token not in location.subscribers
                or location.stopping
                or location.task is None
                or location.task.done()
            ):
                raise ImageWatcherUnavailable("native image watcher unavailable")
        return ImageWatchSubscription(
            self,
            location_key=location_key,
            token=token,
            generation=generation,
        )

    async def notify_location_changed(self, scope_key: str) -> None:
        tasks: list[asyncio.Task[None]] = []
        async with self._lock:
            generation = self._scope_generations.get(scope_key, 0) + 1
            self._scope_generations[scope_key] = generation
            emitters: list[ImageFrameEmitter] = []
            for location_key, location in list(self._locations.items()):
                revoked_tokens = [
                    token
                    for token, subscriber in location.subscribers.items()
                    if subscriber.scope_key == scope_key
                ]
                for token in revoked_tokens:
                    emitters.append(location.subscribers.pop(token).emit)
                if revoked_tokens and not location.subscribers:
                    location.stopping = True
                    self._locations.pop(location_key, None)
                    if location.task is not None:
                        tasks.append(location.task)
            emitters.extend(self._scope_subscribers.get(scope_key, {}).values())
        for task in tasks:
            if task is asyncio.current_task():
                continue
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        frame: ImageFrame = {
            "type": "image_location_changed",
            "data": {"generation": generation},
        }
        await self._emit_all(emitters, frame)

    async def _watch_location(self, location: _LocationWatch) -> None:
        iterator: AsyncIterator[set[tuple[Change, str]]] | None = None
        try:
            iterator = self._watch_factory(
                str(location.root),
                recursive=False,
                debounce=120,
                step=40,
                force_polling=False,
            )

            async def next_changes() -> set[tuple[Change, str]]:
                try:
                    return await iterator.__anext__()
                except StopAsyncIteration as exc:
                    raise RuntimeError("native image watcher stopped") from exc

            first_change = asyncio.create_task(next_changes())
            await asyncio.sleep(0)
            if first_change.done():
                changes = first_change.result()
            else:
                # The native iterator reached its first blocking wait without
                # throwing, so subscribers may now receive a truthful ready.
                location.started.set()
                changes = await first_change
            location.started.set()

            while True:
                if location.stopping:
                    return
                if not changes:
                    changes = await next_changes()
                    continue
                async with self._lock:
                    current = self._locations.get(location.location_key)
                    if current is not location:
                        return
                    emitters_by_scope: dict[str, list[ImageFrameEmitter]] = {}
                    for subscriber in location.subscribers.values():
                        emitters_by_scope.setdefault(subscriber.scope_key, []).append(subscriber.emit)
                    deliveries: list[tuple[list[ImageFrameEmitter], ImageFrame]] = []
                    for scope_key, emitters in emitters_by_scope.items():
                        generation = self._scope_generations.get(scope_key, 0) + 1
                        self._scope_generations[scope_key] = generation
                        deliveries.append((emitters, {
                            "type": "image_inventory_changed",
                            "data": {"generation": generation},
                        }))
                await asyncio.gather(
                    *(self._emit_all(emitters, frame) for emitters, frame in deliveries),
                    return_exceptions=True,
                )
                changes = await next_changes()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            was_ready = location.started.is_set()
            async with self._lock:
                current = self._locations.get(location.location_key)
                emitters = (
                    [subscriber.emit for subscriber in current.subscribers.values()]
                    if current is location and was_ready
                    else []
                )
                if current is location:
                    location.stopping = True
                    self._locations.pop(location.location_key, None)
                if not was_ready:
                    location.startup_error = exc
            await self._emit_all(
                emitters,
                {
                    "type": "image_watch_unavailable",
                    "data": {"reason": "native_watcher_failed"},
                },
            )
        finally:
            location.started.set()
            if iterator is not None:
                close_iterator = getattr(iterator, "aclose", None)
                if close_iterator is not None:
                    with suppress(Exception):
                        await close_iterator()

    async def _unsubscribe(self, location_key: str, token: str) -> None:
        task: asyncio.Task[None] | None = None
        async with self._lock:
            location = self._locations.get(location_key)
            if location is None:
                return
            location.subscribers.pop(token, None)
            if location.subscribers:
                return
            location.stopping = True
            self._locations.pop(location_key, None)
            task = location.task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _unsubscribe_scope(self, scope_key: str, token: str) -> None:
        async with self._lock:
            subscribers = self._scope_subscribers.get(scope_key)
            if subscribers is None:
                return
            subscribers.pop(token, None)
            if not subscribers:
                self._scope_subscribers.pop(scope_key, None)

    @staticmethod
    async def _emit_all(emitters: list[ImageFrameEmitter], frame: ImageFrame) -> None:
        if not emitters:
            return

        async def emit_bounded(emitter: ImageFrameEmitter) -> None:
            with suppress(Exception):
                await asyncio.wait_for(emitter(frame), timeout=2)

        await asyncio.gather(
            *(emit_bounded(emitter) for emitter in emitters),
            return_exceptions=True,
        )
