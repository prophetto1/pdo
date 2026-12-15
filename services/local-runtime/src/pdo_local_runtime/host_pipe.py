"""Scoped, user-local named-pipe session transport for the host MCP proxy."""

from __future__ import annotations

import asyncio
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
from collections.abc import Awaitable, Callable
from multiprocessing import connection
from pathlib import Path
from typing import Any

from pdo_local_runtime.config import RuntimePaths

MAX_SESSION_MESSAGE_BYTES = 1_048_576
SESSION_DIR_NAME = "sessions"


class HostPipeError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__("local MCP session transport failed")


def _digest(paths: RuntimePaths) -> str:
    user_scope = getpass.getuser().casefold()
    home_scope = str(paths.home.resolve(strict=False)).casefold()
    return hashlib.sha256(f"{user_scope}\0{home_scope}".encode()).hexdigest()[:32]


def _sessions_dir(paths: RuntimePaths) -> Path:
    directory = paths.home / SESSION_DIR_NAME
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    return directory


def _create_listener(paths: RuntimePaths, session_id: str) -> tuple[connection.Listener, str, str]:
    # session_id is host-generated hex (no path traversal).
    if len(session_id) != 32 or any(character not in "0123456789abcdef" for character in session_id):
        raise HostPipeError("session_id_invalid")
    if sys.platform == "win32":
        address = rf"\\.\pipe\pdo-local-runtime-session-{_digest(paths)}-{session_id}"
        family = "AF_PIPE"
        listener = connection.Listener(address, family=family, backlog=4)
        return listener, address, family
    socket_path = _sessions_dir(paths) / f"{session_id}.sock"
    if socket_path.exists():
        socket_path.unlink()
    listener = connection.Listener(str(socket_path), family="AF_UNIX", backlog=4)
    try:
        os.chmod(socket_path, 0o600)
    except OSError:
        pass
    return listener, str(socket_path), "AF_UNIX"


class HostPipeServer:
    """One per-launch MCP session pipe; token never leaves the descriptor file/pipe."""

    def __init__(
        self,
        *,
        paths: RuntimePaths,
        binding_public_id: str,
        agent_public_id: str,
        attempt_id: str,
        fence: int,
        handler: Callable[[dict[str, Any]], Awaitable[Any]],
    ) -> None:
        self.paths = paths
        self.binding_public_id = binding_public_id
        self.agent_public_id = agent_public_id
        self.attempt_id = attempt_id
        self.fence = int(fence)
        self._handler = handler
        self.session_id = secrets.token_hex(16)
        self.session_token = secrets.token_urlsafe(32)
        self.descriptor_path = _sessions_dir(paths) / f"{self.session_id}.session.json"
        self._listener: connection.Listener | None = None
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self.address = ""
        self.family = ""

    def write_descriptor(self) -> Path:
        document = {
            "version": 1,
            "binding_public_id": self.binding_public_id,
            "agent_public_id": self.agent_public_id,
            "attempt_id": self.attempt_id,
            "fence": self.fence,
            "session_token": self.session_token,
            "address": self.address,
            "family": self.family,
        }
        encoded = json.dumps(document, sort_keys=True, separators=(",", ":"))
        tmp = self.descriptor_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(encoded)
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        os.replace(tmp, self.descriptor_path)
        return self.descriptor_path

    async def start(self) -> Path:
        listener, address, family = await asyncio.to_thread(_create_listener, self.paths, self.session_id)
        self._listener = listener
        self.address, self.family = address, family
        descriptor = self.write_descriptor()
        self._task = asyncio.create_task(self._serve(), name=f"pdo-local-runtime:mcp-pipe:{self.session_id}")
        return descriptor

    @staticmethod
    def _decode(raw: bytes) -> dict[str, Any]:
        if not isinstance(raw, bytes) or not raw or len(raw) > MAX_SESSION_MESSAGE_BYTES:
            raise HostPipeError("message_invalid")
        value = json.loads(raw.decode("utf-8"))
        if type(value) is not dict:
            raise HostPipeError("message_invalid")
        return value

    async def _serve_connection(self, pipe: Any) -> None:
        try:
            request = self._decode(await asyncio.to_thread(pipe.recv_bytes))
            token = request.get("session_token")
            if not isinstance(token, str) or not hmac.compare_digest(token, self.session_token):
                response = {"ok": False, "error": "session_denied"}
            elif request.get("binding_public_id") != self.binding_public_id or request.get("attempt_id") != self.attempt_id:
                response = {"ok": False, "error": "session_scope_denied"}
            else:
                before = set(request)
                if not before <= {"session_token", "binding_public_id", "attempt_id", "name", "arguments"}:
                    response = {"ok": False, "error": "request_invalid"}
                else:
                    try:
                        result = await self._handler({"name": request.get("name"), "arguments": request.get("arguments") or {}})
                        response = {"ok": True, "result": result}
                    except Exception as error:  # noqa: BLE001 - boundary returns safe code only
                        response = {"ok": False, "error": getattr(error, "code", "tool_failed")}
            encoded = json.dumps(response, separators=(",", ":")).encode("utf-8")[:MAX_SESSION_MESSAGE_BYTES]
            await asyncio.to_thread(pipe.send_bytes, encoded)
        except Exception:  # noqa: BLE001, S110 - malformed pipe clients get closed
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
                return
            if self._closing:
                pipe.close()
                return
            await self._serve_connection(pipe)

    async def close(self) -> None:
        self._closing = True
        listener = self._listener
        task = self._task
        if listener is not None and task is not None and not task.done():
            def _poke() -> None:
                try:
                    client = connection.Client(self.address, family=self.family)
                    client.close()
                except OSError:
                    pass
            try:
                await asyncio.wait_for(asyncio.to_thread(_poke), timeout=1.0)
            except (TimeoutError, OSError, ValueError):
                pass
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
            except TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        elif task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if listener is not None:
            listener.close()
        for path in (self.descriptor_path, self.descriptor_path.with_suffix(".tmp")):
            try:
                path.unlink()
            except OSError:
                pass
        if self.family == "AF_UNIX":
            try:
                Path(self.address).unlink()
            except OSError:
                pass
        self._listener = None
        self._task = None


def call_host_pipe(descriptor_path: str | Path, name: str, arguments: dict[str, Any]) -> Any:
    try:
        document = json.loads(Path(descriptor_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HostPipeError("session_unavailable") from None
    if not isinstance(document, dict):
        raise HostPipeError("session_unavailable")
    token = document.get("session_token")
    binding_id = document.get("binding_public_id")
    attempt_id = document.get("attempt_id")
    address = document.get("address")
    family = document.get("family")
    if not all(isinstance(value, str) and value for value in (token, binding_id, attempt_id, address, family)):
        raise HostPipeError("session_unavailable")
    request = json.dumps(
        {
            "session_token": token,
            "binding_public_id": binding_id,
            "attempt_id": attempt_id,
            "name": str(name),
            "arguments": dict(arguments),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    if len(request) > MAX_SESSION_MESSAGE_BYTES:
        raise HostPipeError("message_too_large")
    try:
        pipe = connection.Client(address, family=family)
    except (OSError, ValueError):
        raise HostPipeError("session_unavailable") from None
    try:
        pipe.send_bytes(request)
        raw = pipe.recv_bytes(MAX_SESSION_MESSAGE_BYTES)
    except (EOFError, OSError):
        raise HostPipeError("session_unavailable") from None
    finally:
        pipe.close()
    try:
        response = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise HostPipeError("response_invalid") from None
    if not isinstance(response, dict):
        raise HostPipeError("response_invalid")
    if response.get("ok") is not True:
        raise HostPipeError(str(response.get("error") or "tool_failed"))
    return response.get("result")
