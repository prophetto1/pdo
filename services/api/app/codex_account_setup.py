"""Attended native Codex setup for the co-located local runtime.

Device-link parsing and the verify-after-exit lifecycle adapt OpenAgents
BrowserLogin (packages/agent-connector/src/browser-login.js).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass
from tempfile import gettempdir
from typing import Literal
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from app.runtime.provider_process import minimal_provider_environment

logger = logging.getLogger(__name__)

AccountState = Literal["authenticated", "sign_in_required", "install_required", "unavailable"]
AttemptState = Literal["starting", "waiting", "completed", "failed", "cancelled"]
SignInMethod = Literal["browser", "device_code"]
AccountScope = tuple[str, str, str]
_ACTIVE_STATES = ("starting", "waiting")
_DEVICE_URL = "https://auth.openai.com/codex/device"
_DEVICE_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,6}\b")
_DEVICE_LINK = re.compile(re.escape(_DEVICE_URL) + r"(?=$|[\s\x07\x1b<>])")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_MAX_OUTPUT_BYTES = 8192
_SIGN_IN_TIMEOUT_SECONDS = 600
_STATUS_TIMEOUT_SECONDS = 5
_HIDE_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class CodexSignInView(BaseModel):
    id: str
    state: AttemptState
    verification_url: str | None = None
    user_code: str | None = None


class CodexAccountView(BaseModel):
    state: AccountState
    sign_in: CodexSignInView | None = None


class CodexSignInRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: SignInMethod = "browser"


class CodexSignInBusy(Exception):
    """A sign-in is already in progress for the native CLI profile."""


@dataclass
class _Attempt:
    scope: AccountScope
    id: str
    method: SignInMethod
    state: AttemptState = "starting"
    verification_url: str | None = None
    user_code: str | None = None

    def view(self) -> CodexSignInView:
        return CodexSignInView(
            id=self.id, state=self.state,
            verification_url=self.verification_url if self.state == "waiting" else None,
            user_code=self.user_code if self.state == "waiting" else None,
        )


def _local_cli() -> str | None:
    # Resolve against the host PATH, as native agent launch does. The caller
    # cannot nominate a provider executable or a working directory.
    return shutil.which("codex")


def _cli_environment() -> dict[str, str]:
    return minimal_provider_environment()


def _device_code_from_output(output: bytes) -> str | None:
    text = _ANSI.sub("", output.decode("utf-8", errors="replace"))
    if not _DEVICE_LINK.search(text):
        return None
    match = _DEVICE_CODE.search(text)
    return match[0] if match else None


def _browser_verification_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 4096:
        return None
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.netloc != "auth.openai.com" or url.path != "/oauth/authorize":
            return None
        redirects = parse_qs(url.query).get("redirect_uri", [])
        if len(redirects) != 1:
            return None
        callback = urlsplit(redirects[0])
        if (callback.scheme == "http" and callback.hostname in {"localhost", "127.0.0.1", "::1"}
                and callback.port and callback.path == "/auth/callback" and not callback.username):
            return value
    except ValueError:
        return None
    return None


async def _read_browser_message(process: asyncio.subprocess.Process) -> dict:
    assert process.stdout is not None
    message = json.loads(await process.stdout.readline())
    if not isinstance(message, dict):
        raise ValueError("Unexpected Codex sign-in response")
    return message


async def _start_browser_sign_in(process: asyncio.subprocess.Process, attempt: _Attempt) -> bool:
    assert process.stdin is not None

    async def send(message: dict) -> None:
        process.stdin.write((json.dumps(message) + "\n").encode())
        await process.stdin.drain()

    await send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "pdo", "version": "1"}}})
    while (reply := await _read_browser_message(process)).get("id") != 1:
        pass
    if "error" in reply:
        return False
    await send({"method": "initialized", "params": {}})
    await send({"id": 2, "method": "account/login/start", "params": {"type": "chatgpt"}})
    while (reply := await _read_browser_message(process)).get("id") != 2:
        pass
    result = reply.get("result")
    if not isinstance(result, dict) or result.get("type") != "chatgpt":
        return False
    login_id = result.get("loginId")
    url = _browser_verification_url(result.get("authUrl"))
    if not login_id or not url:
        return False
    attempt.verification_url = url
    attempt.state = "waiting"
    while True:
        message = await _read_browser_message(process)
        params = message.get("params")
        if (message.get("method") == "account/login/completed" and isinstance(params, dict)
                and params.get("loginId") == login_id):
            return params.get("success") is True


def probe_codex_account() -> AccountState:
    executable = _local_cli()
    if executable is None:
        return "install_required"
    try:
        result = subprocess.run(
            [executable, "login", "status"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=_STATUS_TIMEOUT_SECONDS, cwd=gettempdir(),
            env=_cli_environment(), creationflags=_HIDE_WINDOW, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    output = result.stdout[:_MAX_OUTPUT_BYTES].lower()
    if result.returncode == 0 and b"logged in using chatgpt" in output:
        return "authenticated"
    if b"not logged in" in output or result.returncode == 0:
        return "sign_in_required"
    return "unavailable"


class CodexAccountSetup:
    """One attended login at a time for the current Windows CLI profile."""

    def __init__(self) -> None:
        self._attempt: _Attempt | None = None
        self._task: asyncio.Task[None] | None = None

    def _own_attempt(self, scope: AccountScope) -> _Attempt | None:
        attempt = self._attempt
        return attempt if attempt is not None and attempt.scope == scope else None

    def _active(self) -> bool:
        return self._task is not None and not self._task.done()

    async def status(self, scope: AccountScope) -> CodexAccountView:
        attempt = self._own_attempt(scope)
        if attempt is not None and attempt.state in _ACTIVE_STATES:
            return CodexAccountView(state="sign_in_required", sign_in=attempt.view())
        account = await asyncio.to_thread(probe_codex_account)
        attempt = self._own_attempt(scope)
        return CodexAccountView(state=account, sign_in=attempt.view() if attempt else None)

    async def start(self, scope: AccountScope, method: SignInMethod = "browser") -> CodexAccountView:
        view = await self.status(scope)
        if self._active():
            attempt = self._own_attempt(scope)
            if attempt is None or attempt.state not in _ACTIVE_STATES:
                raise CodexSignInBusy
            return CodexAccountView(state="sign_in_required", sign_in=attempt.view())
        if view.state != "sign_in_required":
            return view
        attempt = _Attempt(scope=scope, id=uuid4().hex, method=method)
        self._attempt = attempt
        self._task = asyncio.create_task(self._sign_in(attempt))
        return CodexAccountView(state="sign_in_required", sign_in=attempt.view())

    async def cancel(self, scope: AccountScope, attempt_id: str) -> CodexAccountView | None:
        attempt = self._own_attempt(scope)
        if attempt is None or attempt.id != attempt_id:
            return None
        await self.shutdown()
        return await self.status(scope)

    async def shutdown(self) -> None:
        attempt, task = self._attempt, self._task
        if task is not None and not task.done():
            if attempt is not None and attempt.state in _ACTIVE_STATES:
                attempt.state = "cancelled"
                attempt.user_code = None
                attempt.verification_url = None
                task.cancel()
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))

    async def _sign_in(self, attempt: _Attempt) -> None:
        process = None
        try:
            async with asyncio.timeout(_SIGN_IN_TIMEOUT_SECONDS):
                executable = _local_cli()
                if executable is None:
                    attempt.state = "failed"
                    return
                browser = attempt.method == "browser"
                args = ("app-server", "--listen", "stdio://", "--strict-config") if browser else ("login", "--device-auth")
                process = await asyncio.create_subprocess_exec(
                    executable, *args, stdin=subprocess.PIPE if browser else subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL if browser else subprocess.STDOUT,
                    cwd=gettempdir(), env=_cli_environment(), creationflags=_HIDE_WINDOW,
                )
                completed = (await _start_browser_sign_in(process, attempt) if browser
                             else await self._wait_for_device_login(process, attempt))
                if completed and await asyncio.to_thread(probe_codex_account) == "authenticated":
                    attempt.state = "completed"
                else:
                    attempt.state = "failed"
        except (OSError, TimeoutError, ValueError):
            attempt.state = "failed"
        finally:
            attempt.user_code = None
            attempt.verification_url = None
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
            logger.info("agent_setup.codex_sign_in.terminal", extra={"outcome": attempt.state})

    @staticmethod
    async def _wait_for_device_login(process: asyncio.subprocess.Process, attempt: _Attempt) -> bool:
        assert process.stdout is not None
        output = b""
        while chunk := await process.stdout.read(1024):
            output = (output + chunk)[-_MAX_OUTPUT_BYTES:]
            if code := _device_code_from_output(output):
                attempt.state = "waiting"
                attempt.verification_url = _DEVICE_URL
                attempt.user_code = code
        return await process.wait() == 0
