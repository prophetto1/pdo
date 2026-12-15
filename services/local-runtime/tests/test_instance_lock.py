from __future__ import annotations

import multiprocessing
from pathlib import Path

import pytest

from pdo_local_runtime.instance_lock import AlreadyRunningError, ProcessInstanceLock


def _child_lock_attempt(path: str, results) -> None:
    lock = ProcessInstanceLock(path)
    try:
        lock.acquire()
    except AlreadyRunningError as error:
        results.put(error.code)
    else:
        results.put("acquired")
    finally:
        lock.release()


def _spawn_lock_attempt(path: Path) -> str:
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    process = context.Process(
        target=_child_lock_attempt,
        args=(str(path), results),
    )
    process.start()
    process.join(timeout=15)
    assert not process.is_alive()
    assert process.exitcode == 0
    try:
        return results.get(timeout=5)
    finally:
        results.close()
        results.join_thread()


def test_second_lock_owner_fails_without_rewriting_or_unlinking(tmp_path: Path) -> None:
    path = tmp_path / "daemon.lock"
    first = ProcessInstanceLock(path)
    second = ProcessInstanceLock(path)

    first.acquire()
    assert first.handle is not None
    first.handle.seek(0)
    contents = first.handle.read()
    try:
        with pytest.raises(AlreadyRunningError) as error:
            second.acquire()
        assert error.value.code == "already_running"
        assert path.exists()
        first.handle.seek(0)
        assert first.handle.read() == contents
    finally:
        first.release()

    second.acquire()
    second.release()
    assert path.exists()


def test_lock_context_keeps_handle_open_for_owner_lifetime(tmp_path: Path) -> None:
    lock = ProcessInstanceLock(tmp_path / "daemon.lock")
    with lock:
        assert lock.acquired is True
        assert lock.handle is not None and not lock.handle.closed
    assert lock.acquired is False
    assert lock.handle is None


def test_separate_process_is_excluded_and_can_acquire_after_owner_release(
    tmp_path: Path,
) -> None:
    path = tmp_path / "daemon.lock"
    owner = ProcessInstanceLock(path)
    owner.acquire()
    assert owner.handle is not None
    owner.handle.seek(0)
    metadata = owner.handle.read()
    try:
        assert _spawn_lock_attempt(path) == "already_running"
        owner.handle.seek(0)
        assert owner.handle.read() == metadata
    finally:
        owner.release()

    assert _spawn_lock_attempt(path) == "acquired"
    assert path.exists()
    assert path.read_bytes() != metadata
