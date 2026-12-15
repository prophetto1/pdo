"""A conversation can observe one live tab published by its local PDO runtime."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
from subprocess import Popen
from threading import Lock
from time import monotonic
from typing import Callable, Protocol

from app.session_scope import SessionScope


class TabUnavailable(Exception):
    pass


class ControlConflict(Exception):
    pass


class LocalTabDriver(Protocol):
    def thread_frame(self) -> str: ...
    def thread_click(self, x: float, y: float) -> None: ...


def conversation_key(scope: SessionScope) -> tuple[str, str, str, str]:
    if not scope.chat_hash:
        raise ValueError("A resolved conversation is required")
    return scope.organization_id, scope.project_id, scope.chat_session_id, scope.chat_hash


@dataclass(frozen=True)
class Lease:
    user_id: str
    token: str
    until: float


@dataclass
class TargetBinding:
    conversation: tuple[str, str, str, str]
    still_running: Callable[[], bool]
    published: bool


class ThreadBrowserTab:
    lease_seconds = 30

    def __init__(self, driver: LocalTabDriver, title: str, runtime_name: str, clock: Callable[[], float]):
        self.id = token_urlsafe(18)
        self.title = title
        self.runtime_name = runtime_name
        self._driver = driver
        self._clock = clock
        self._lock = Lock()
        self._attached = True
        self._lease: Lease | None = None

    def _current(self) -> Lease | None:
        if not self._attached:
            raise TabUnavailable
        if self._lease and self._lease.until <= self._clock():
            self._lease = None
        return self._lease

    def _description(self, user_id: str) -> dict:
        lease = self._current()
        controller = "runtime" if lease is None else "you" if lease.user_id == user_id else "operator"
        return {"id": self.id, "title": self.title, "runtime": self.runtime_name, "controller": controller}

    def description(self, user_id: str) -> dict:
        with self._lock:
            return self._description(user_id)

    def frame(self, user_id: str) -> dict:
        with self._lock:
            tab = self._description(user_id)
            return {**tab, "png": self._driver.thread_frame()}

    def control(self, user_id: str, token: str, action: str) -> dict:
        with self._lock:
            lease = self._current()
            owns = bool(lease and lease.user_id == user_id and compare_digest(lease.token, token))
            if action == "claim" and (not lease or owns):
                self._lease = Lease(user_id, token, self._clock() + self.lease_seconds)
            elif action == "renew" and owns:
                self._lease = Lease(user_id, token, self._clock() + self.lease_seconds)
            elif action == "release" and owns:
                self._lease = None
            else:
                raise ControlConflict
            return self._description(user_id)

    def operator_click(self, user_id: str, token: str, x: float, y: float) -> None:
        with self._lock:
            lease = self._current()
            if not lease or lease.user_id != user_id or not compare_digest(lease.token, token):
                raise ControlConflict
            self._driver.thread_click(x, y)

    def runtime_click(self, x: float, y: float) -> None:
        """The publishing driver uses this handle for its own input until it unpublishes."""
        with self._lock:
            if self._current():
                raise ControlConflict
            self._driver.thread_click(x, y)

    def detach(self) -> None:
        with self._lock:
            self._attached = False
            self._lease = None


class ThreadBrowserRegistry:
    def __init__(self, clock: Callable[[], float] = monotonic):
        self._clock = clock
        self._lock = Lock()
        self._tabs: dict[tuple[str, str, str, str], ThreadBrowserTab] = {}
        self._targets: dict[str, TargetBinding] = {}
        self._closed = False

    @contextmanager
    def bind_target(self, scope: SessionScope, target: str, still_running: Callable[[], bool]):
        origin = conversation_key(scope)
        with self._lock:
            if self._closed or not still_running():
                raise TabUnavailable
            self._targets = {k: v for k, v in self._targets.items() if v.still_running()}
            previous = self._targets.get(target)
            if previous and (previous.published or previous.conversation != origin):
                raise ControlConflict("The runtime page is bound to its original conversation")
            binding = TargetBinding(origin, still_running, True)
            self._targets[target] = binding
        try:
            yield
        finally:
            with self._lock:
                binding.published = False
                if not still_running() and self._targets.get(target) is binding:
                    del self._targets[target]

    @contextmanager
    def publish(self, scope: SessionScope, driver: LocalTabDriver, title: str, runtime_name: str):
        key = conversation_key(scope)
        tab = ThreadBrowserTab(driver, title, runtime_name, self._clock)
        with self._lock:
            if self._closed:
                raise TabUnavailable
            if key in self._tabs:
                raise ControlConflict("This conversation already has a published tab")
            self._tabs[key] = tab
        try:
            yield tab
        finally:
            with self._lock:
                tab.detach()
                self._tabs.pop(key, None)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for tab in self._tabs.values():
                tab.detach()
            self._tabs.clear()
            self._targets.clear()

    def lookup(self, scope: SessionScope, tab_id: str | None = None) -> ThreadBrowserTab | None:
        with self._lock:
            tab = self._tabs.get(conversation_key(scope))
            if tab_id and (not tab or tab.id != tab_id):
                raise TabUnavailable
            return tab


@contextmanager
def publish_local_browser_tab(registry: ThreadBrowserRegistry, scope: SessionScope, *,
                              runtime_name: str, title: str, process: Popen, profile: Path, target_id: str):
    """Publish from a dedicated profile created by the runtime for its own browser process."""
    from app.director.tools.browser_supervisor import CDPSupervisor

    if process.poll() is not None or not re.fullmatch(r"[0-9a-fA-F]{32}", target_id):
        raise ValueError("A running browser and its exact page are required")
    if not isinstance(process.args, (list, tuple)) or f"--user-data-dir={profile}" not in process.args:
        raise ValueError("The profile must belong to the publishing runtime process")
    port, websocket_path = (profile / "DevToolsActivePort").read_text(encoding="ascii").splitlines()
    if (not port.isascii() or not port.isdigit() or not 0 < int(port) < 65536
            or not re.fullmatch(r"/devtools/browser/[0-9a-fA-F-]{36}", websocket_path)):
        raise ValueError("Invalid local browser profile")
    endpoint = f"ws://127.0.0.1:{port}{websocket_path}"
    with registry.bind_target(scope, websocket_path + "/" + target_id, lambda: process.poll() is None):
        supervisor = CDPSupervisor(token_urlsafe(18), endpoint, target_id=target_id)
        try:
            supervisor.start()
            with registry.publish(scope, supervisor, title, runtime_name) as tab:
                yield tab
        finally:
            supervisor.stop()
