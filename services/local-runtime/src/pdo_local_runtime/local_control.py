"""Bounded user-local control transport for live binding composition."""

from __future__ import annotations

import asyncio
import getpass
import hashlib
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from multiprocessing import connection
from pathlib import Path
from typing import Any

from pdo_local_runtime.config import RuntimePaths
from pdo_local_runtime.instance_lock import AlreadyRunningError, ProcessInstanceLock

MAX_CONTROL_MESSAGE_BYTES = 512
CONTROL_REQUEST_TIMEOUT_SECONDS = 5.0
_CONTROL_SOCKET_NAME = "daemon-control.sock"
_ALLOWED_ACTIONS = frozenset({"binding-added", "prepare-binding-removal"})
_BINDING_ID = re.compile(r"^lrb_[A-Za-z0-9_-]{1,72}$")


class LocalControlError(RuntimeError):
    """Safe operator-facing local-control failure."""

    def __init__(self, code: str = "local_control_unavailable") -> None:
        self.code = str(code)
        super().__init__(
            "the running PDO local runtime could not safely apply the binding change; "
            "retry after checking local runtime status"
        )


@dataclass(frozen=True, slots=True)
class LocalControlEndpoint:
    transport: str
    address: str
    family: str


@dataclass(frozen=True, slots=True)
class ControlRequest:
    action: str
    binding_public_id: str


def _safe_binding_id(value: str) -> str:
    binding_id = str(value or "")
    if _BINDING_ID.fullmatch(binding_id) is None:
        raise ValueError("local control binding ID is invalid")
    return binding_id


def local_control_endpoint(paths: RuntimePaths) -> LocalControlEndpoint:
    """Return a non-TCP endpoint isolated to the current user and runtime home."""

    if sys.platform == "win32":
        user_scope = getpass.getuser().casefold()
        home_scope = str(paths.home.resolve(strict=False)).casefold()
        digest = hashlib.sha256(f"{user_scope}\0{home_scope}".encode()).hexdigest()[:32]
        return LocalControlEndpoint(
            transport="windows-named-pipe",
            address=rf"\\.\pipe\pdo-local-runtime-{digest}",
            family="AF_PIPE",
        )
    socket_path = paths.home / _CONTROL_SOCKET_NAME
    return LocalControlEndpoint(
        transport="unix-domain",
        address=str(socket_path),
        family="AF_UNIX",
    )


def encode_control_request(*, action: str, binding_public_id: str) -> bytes:
    normalized_action = str(action or "")
    if normalized_action not in _ALLOWED_ACTIONS:
        raise ValueError("local control action is invalid")
    document = {
        "action": normalized_action,
        "binding_public_id": _safe_binding_id(binding_public_id),
    }
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_CONTROL_MESSAGE_BYTES:
        raise ValueError("local control request is too large")
    return encoded


def _strict_json_object(encoded: bytes) -> dict[str, Any]:
    if not isinstance(encoded, bytes) or not encoded or len(encoded) > MAX_CONTROL_MESSAGE_BYTES:
        raise ValueError("local control message is invalid")

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        document: dict[str, Any] = {}
        for key, value in pairs:
            if key in document:
                raise ValueError("local control message is invalid")
            document[key] = value
        return document

    try:
        decoded = json.loads(encoded.decode("utf-8"), object_pairs_hook=reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("local control message is invalid") from error
    if type(decoded) is not dict:
        raise ValueError("local control message is invalid")
    return decoded


def decode_control_request(encoded: bytes) -> ControlRequest:
    document = _strict_json_object(encoded)
    if set(document) != {"action", "binding_public_id"}:
        raise ValueError("local control request fields are invalid")
    action = document["action"]
    binding_public_id = document["binding_public_id"]
    if type(action) is not str or action not in _ALLOWED_ACTIONS:
        raise ValueError("local control action is invalid")
    if type(binding_public_id) is not str:
        raise ValueError("local control binding ID is invalid")
    return ControlRequest(action=action, binding_public_id=_safe_binding_id(binding_public_id))


def _encode_response(*, ready: bool) -> bytes:
    return json.dumps({"ready": bool(ready)}, separators=(",", ":")).encode("utf-8")


def _decode_response(encoded: bytes) -> bool:
    document = _strict_json_object(encoded)
    if set(document) != {"ready"} or type(document["ready"]) is not bool:
        raise ValueError("local control response is invalid")
    return bool(document["ready"])


def _verified_unix_socket(paths: RuntimePaths, endpoint: LocalControlEndpoint) -> Path:
    expected = paths.home / _CONTROL_SOCKET_NAME
    candidate = Path(endpoint.address)
    if candidate != expected or candidate.parent != paths.home:
        raise LocalControlError("local_control_endpoint_invalid")
    return candidate


def _create_listener(
    paths: RuntimePaths,
    endpoint: LocalControlEndpoint,
) -> connection.Listener:
    if endpoint.family == "AF_UNIX":
        socket_path = _verified_unix_socket(paths, endpoint)
        paths.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(paths.home, 0o700)
        if socket_path.is_symlink():
            raise LocalControlError("local_control_endpoint_invalid")
        if socket_path.exists():
            if not socket_path.is_socket():
                raise LocalControlError("local_control_endpoint_invalid")
            socket_path.unlink()
    try:
        listener = connection.Listener(
            endpoint.address,
            family=endpoint.family,
            backlog=1,
        )
    except (OSError, ValueError) as error:
        raise LocalControlError("local_control_listener_failed") from error
    if endpoint.family == "AF_UNIX":
        os.chmod(_verified_unix_socket(paths, endpoint), 0o600)
    return listener


def _exchange(endpoint: LocalControlEndpoint, request: bytes) -> bytes:
    pipe = connection.Client(endpoint.address, family=endpoint.family)
    try:
        pipe.send_bytes(request)
        response = pipe.recv_bytes(MAX_CONTROL_MESSAGE_BYTES)
        return bytes(response)
    finally:
        pipe.close()


def _poke(endpoint: LocalControlEndpoint) -> None:
    pipe = connection.Client(endpoint.address, family=endpoint.family)
    pipe.close()


def _daemon_is_active(paths: RuntimePaths) -> bool:
    probe = ProcessInstanceLock(paths.lock_path)
    try:
        probe.acquire()
    except AlreadyRunningError:
        return True
    else:
        probe.release()
        return False


async def _send_request(
    paths: RuntimePaths,
    *,
    action: str,
    binding_public_id: str,
) -> bool | None:
    endpoint = local_control_endpoint(paths)
    request = encode_control_request(
        action=action,
        binding_public_id=binding_public_id,
    )
    try:
        encoded_response = await asyncio.wait_for(
            asyncio.to_thread(_exchange, endpoint, request),
            timeout=CONTROL_REQUEST_TIMEOUT_SECONDS,
        )
    except (TimeoutError, EOFError, OSError, ValueError):
        if _daemon_is_active(paths):
            raise LocalControlError() from None
        return None
    try:
        ready = _decode_response(encoded_response)
    except ValueError:
        raise LocalControlError("local_control_response_invalid") from None
    if not ready:
        raise LocalControlError("local_control_change_rejected")
    return True


async def notify_binding_added(paths: RuntimePaths, binding_public_id: str) -> bool:
    """Wake a running daemon after durable enrollment; absence is restart-safe."""

    return (
        await _send_request(
            paths,
            action="binding-added",
            binding_public_id=binding_public_id,
        )
        is True
    )


async def prepare_binding_removal(paths: RuntimePaths, binding_public_id: str) -> bool:
    """Stop the exact live task before the operator deletes its local authorities."""

    response = await _send_request(
        paths,
        action="prepare-binding-removal",
        binding_public_id=binding_public_id,
    )
    return response in {None, True}


class LocalControlServer:
    """Daemon-owned byte-only local listener."""

    def __init__(
        self,
        *,
        paths: RuntimePaths,
        handler: Callable[[ControlRequest], Awaitable[bool]],
    ) -> None:
        self._paths = paths
        self._handler = handler
        self.endpoint = local_control_endpoint(paths)
        self._listener: connection.Listener | None = None
        self._serve_task: asyncio.Task[None] | None = None
        self._closing = False
        self.failed = False

    @property
    def serve_task(self) -> asyncio.Task[None] | None:
        return self._serve_task

    async def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = await asyncio.to_thread(
            _create_listener,
            self._paths,
            self.endpoint,
        )
        self._serve_task = asyncio.create_task(
            self._serve(),
            name="pdo-local-runtime:local-control",
        )

    async def _serve_connection(self, pipe: Any) -> None:
        ready = False
        try:
            encoded = await asyncio.to_thread(
                pipe.recv_bytes,
                MAX_CONTROL_MESSAGE_BYTES,
            )
            request = decode_control_request(bytes(encoded))
            ready = bool(await self._handler(request))
        except (EOFError, OSError, ValueError):
            ready = False
        try:
            await asyncio.to_thread(pipe.send_bytes, _encode_response(ready=ready))
        except (EOFError, OSError):
            pass
        finally:
            pipe.close()

    async def _serve(self) -> None:
        listener = self._listener
        if listener is None:
            return
        while not self._closing:
            try:
                pipe = await asyncio.to_thread(listener.accept)
            except (EOFError, OSError):
                if not self._closing:
                    self.failed = True
                return
            if self._closing:
                pipe.close()
                return
            await self._serve_connection(pipe)

    async def close(self) -> None:
        self._closing = True
        listener = self._listener
        serve_task = self._serve_task
        if listener is not None and serve_task is not None and not serve_task.done():
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(_poke, self.endpoint),
                    timeout=1.0,
                )
            except (TimeoutError, EOFError, OSError, ValueError):
                listener.close()
            try:
                await asyncio.wait_for(asyncio.shield(serve_task), timeout=1.0)
            except TimeoutError:
                listener.close()
                serve_task.cancel()
                await asyncio.gather(serve_task, return_exceptions=True)
        if listener is not None:
            listener.close()
        if self.endpoint.family == "AF_UNIX":
            socket_path = _verified_unix_socket(self._paths, self.endpoint)
            if not socket_path.is_symlink() and socket_path.is_socket():
                socket_path.unlink()
        self._listener = None
        self._serve_task = None
