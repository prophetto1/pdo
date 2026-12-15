"""Exact-room native repository watches for the browser Workbench."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from watchfiles import Change, awatch


RepositoryFrame = dict[str, Any]
RepositoryFrameEmitter = Callable[[RepositoryFrame], Awaitable[None]]
WatchFactory = Callable[..., AsyncIterator[set[tuple[Change, str]]]]
WatchKey = tuple[str, Path]


@dataclass
class _RoomWatch:
    chat_session_id: str
    repository_root: Path
    epoch: str = field(default_factory=lambda: uuid4().hex)
    generation: int = 0
    emitters: dict[str, RepositoryFrameEmitter] = field(default_factory=dict)
    started: asyncio.Event = field(default_factory=asyncio.Event)
    stopping: bool = False
    startup_error: str | None = None
    task: asyncio.Task[None] | None = None


class RepositoryWatchSubscription:
    def __init__(
        self,
        service: "RepositoryWatchService",
        *,
        watch_key: WatchKey,
        token: str,
        epoch: str,
        generation: int,
        startup_error: str | None = None,
    ) -> None:
        self._service = service
        self._watch_key = watch_key
        self._token = token
        self._closed = False
        self.ready_frame = (
            {
                "type": "repository_watch_unavailable",
                "epoch": epoch,
                "reason": startup_error,
            }
            if startup_error
            else {
                "type": "repository_watch_ready",
                "epoch": epoch,
                "generation": generation,
            }
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._service._unsubscribe(self._watch_key, self._token)


class RepositoryWatchService:
    """Share one native watcher per exact chat-session attachment.

    `watchfiles` is the only event source. Failure is surfaced to the room and
    deliberately does not start a timer, scanner, or polling fallback.
    """

    def __init__(self, *, watch_factory: WatchFactory = awatch) -> None:
        self._watch_factory = watch_factory
        self._rooms: dict[WatchKey, _RoomWatch] = {}
        self._lock = asyncio.Lock()

    @property
    def active_room_count(self) -> int:
        return len(self._rooms)

    @property
    def polling_fallback_active(self) -> bool:
        return False

    async def subscribe(
        self,
        *,
        chat_session_id: str,
        repository_root: str | Path,
        emit: RepositoryFrameEmitter,
    ) -> RepositoryWatchSubscription:
        sid = str(chat_session_id)
        root = Path(repository_root).resolve()
        if not sid or not root.is_dir():
            raise ValueError("repository watch scope is unavailable")

        token = str(uuid4())
        watch_key = (sid, root)
        async with self._lock:
            room = self._rooms.get(watch_key)
            if room is None:
                room = _RoomWatch(
                    chat_session_id=sid,
                    repository_root=root,
                )
                room.emitters[token] = emit
                self._rooms[watch_key] = room
                room.task = asyncio.create_task(
                    self._watch_room(room),
                    name=f"repository-watch:{sid}",
                )
            else:
                room.emitters[token] = emit

        await room.started.wait()
        return RepositoryWatchSubscription(
            self,
            watch_key=watch_key,
            token=token,
            epoch=room.epoch,
            generation=room.generation,
            startup_error=room.startup_error,
        )

    async def _unsubscribe(self, watch_key: WatchKey, token: str) -> None:
        task: asyncio.Task[None] | None = None
        async with self._lock:
            room = self._rooms.get(watch_key)
            if room is None:
                return
            room.emitters.pop(token, None)
            if room.emitters:
                return
            room.stopping = True
            self._rooms.pop(watch_key, None)
            task = room.task
            if task is not None and not task.done():
                task.cancel()
        if task is not None:
            with suppress(asyncio.CancelledError):
                await task

    async def _watch_room(self, room: _RoomWatch) -> None:
        iterator: AsyncIterator[set[tuple[Change, str]]] | None = None
        pending: asyncio.Task[set[tuple[Change, str]]] | None = None
        ready = False
        try:
            iterator = self._watch_factory(
                str(room.repository_root),
                debounce=120,
                step=40,
                recursive=True,
                watch_filter=lambda change, path: _include_repository_event(
                    room.repository_root,
                    change,
                    path,
                ),
            )
            pending = asyncio.create_task(anext(iterator))
            # Give the native iterator one event-loop turn to install its OS watch
            # before advertising readiness. This is a one-time startup yield, not
            # a recurring scanner or polling loop.
            await asyncio.sleep(0)
            initial_changes = pending.result() if pending.done() else None
            if initial_changes is not None:
                pending = None
            ready = True
            room.started.set()

            while True:
                changes = initial_changes if initial_changes is not None else await pending
                initial_changes = None
                areas = _areas_for_changes(room.repository_root, changes)
                if areas:
                    room.generation += 1
                    await self._emit_to_subscribers(
                        room,
                        {
                            "type": "repository_changed",
                            "epoch": room.epoch,
                            "generation": room.generation,
                            "areas": areas,
                        }
                    )
                pending = asyncio.create_task(anext(iterator))
        except asyncio.CancelledError:
            raise
        except (OSError, RuntimeError, StopAsyncIteration):
            if not room.stopping:
                room.startup_error = "native_watcher_failed"
                if ready:
                    await self._emit_to_subscribers(
                        room,
                        {
                            "type": "repository_watch_unavailable",
                            "epoch": room.epoch,
                            "reason": "native_watcher_failed",
                        }
                    )
        finally:
            room.started.set()
            if pending is not None and not pending.done():
                pending.cancel()
                with suppress(asyncio.CancelledError, StopAsyncIteration):
                    await pending
            close = getattr(iterator, "aclose", None)
            if close is not None:
                with suppress(Exception):
                    await close()
            if room.startup_error and not room.stopping:
                watch_key = (room.chat_session_id, room.repository_root)
                async with self._lock:
                    if self._rooms.get(watch_key) is room:
                        self._rooms.pop(watch_key, None)

    @staticmethod
    async def _emit_to_subscribers(
        room: _RoomWatch,
        frame: RepositoryFrame,
    ) -> None:
        results = await asyncio.gather(
            *(emit(frame) for emit in tuple(room.emitters.values())),
            return_exceptions=True,
        )
        # A failed socket is removed by its endpoint's subscription cleanup.
        del results


def _relative_parts(root: Path, raw_path: str) -> tuple[str, ...]:
    try:
        return Path(raw_path).resolve().relative_to(root).parts
    except (OSError, ValueError):
        return ()


def _include_repository_event(root: Path, _change: Change, raw_path: str) -> bool:
    parts = _relative_parts(root, raw_path)
    if not parts:
        return False
    lowered = tuple(part.lower() for part in parts)
    if ".git" not in lowered:
        return True
    git_index = lowered.index(".git")
    git_parts = lowered[git_index + 1 :]
    return bool(
        git_parts
        and (
            git_parts[0] in {"index", "head"}
            or git_parts[0] == "refs"
        )
    )


def _areas_for_changes(
    root: Path,
    changes: set[tuple[Change, str]],
) -> list[str]:
    files_changed = False
    git_metadata_changed = False
    for _change, raw_path in changes:
        parts = tuple(part.lower() for part in _relative_parts(root, raw_path))
        if not parts:
            continue
        if ".git" in parts:
            git_metadata_changed = True
        else:
            files_changed = True
    if files_changed:
        return ["changes", "files"]
    if git_metadata_changed:
        return ["changes"]
    return []
