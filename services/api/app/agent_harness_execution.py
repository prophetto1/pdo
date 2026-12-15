"""Real, isolated execution adapters for PDO's five agent harness modes."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
from typing import Protocol, TypeVar
import uuid

from app.agent_harnesses import (
    DIRECT_HARNESS_ID,
    LEGACY_DIRECT_HARNESS_ID,
    agent_harness_definition,
)
from app.provider_execution import (
    MAX_DELTA_CHARS,
    ProviderEvent,
    ProviderExecutionError,
    ProviderExecutionService,
    ProviderFinishEvent,
    ProviderReadyEvent,
    ProviderSafeErrorEvent,
    ProviderTextDeltaEvent,
    ProviderTurnRequest,
    ProviderUsageEvent,
)
from app.provider_resolution import ResolvedLlmExecutionPlan


_MAX_PROCESS_OUTPUT_BYTES = 2_500_000
_PROCESS_TIMEOUT_SECONDS = 240
_ANSI_ESCAPE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
_Result = TypeVar("_Result")


class ApiKeyExecutionService(ProviderExecutionService, Protocol):
    async def with_api_key(
        self,
        plan: ResolvedLlmExecutionPlan,
        consumer: Callable[[str], Awaitable[_Result]],
    ) -> _Result: ...


@dataclass(frozen=True, slots=True)
class HarnessProcessResult:
    returncode: int
    stdout: str
    stderr: str
    cancelled: bool


@dataclass(frozen=True, slots=True)
class HarnessCommand:
    argv: tuple[str, ...]
    environment: dict[str, str]
    parser: str


class HarnessProcessSupervisor:
    """Run one bounded process tree and support invocation-scoped cancellation."""

    def __init__(self, *, timeout_seconds: int = _PROCESS_TIMEOUT_SECONDS) -> None:
        self._timeout_seconds = timeout_seconds
        self._active: dict[str, asyncio.subprocess.Process] = {}
        self._cancelled: set[str] = set()
        self._lock = asyncio.Lock()

    async def run(
        self,
        invocation_public_id: str,
        command: HarnessCommand,
        *,
        cwd: Path,
        secret: str,
    ) -> HarnessProcessResult:
        creationflags = 0
        process_options: dict[str, object] = {}
        if os.name == "nt":
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            process_options["creationflags"] = creationflags
        else:
            process_options["start_new_session"] = True
        process = await asyncio.create_subprocess_exec(
            *command.argv,
            cwd=str(cwd),
            env=command.environment,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **process_options,
        )
        async with self._lock:
            if invocation_public_id in self._active:
                await self._terminate(process)
                raise ProviderExecutionError("provider.invocation_already_active")
            self._active[invocation_public_id] = process
            self._cancelled.discard(invocation_public_id)

        stdout_task = asyncio.create_task(self._read_bounded(process.stdout))
        stderr_task = asyncio.create_task(self._read_bounded(process.stderr))
        wait_task = asyncio.create_task(process.wait())
        try:
            try:
                stdout_bytes, stderr_bytes, returncode = await asyncio.wait_for(
                    asyncio.gather(stdout_task, stderr_task, wait_task),
                    timeout=self._timeout_seconds,
                )
            except TimeoutError as error:
                await self._terminate(process)
                raise ProviderExecutionError("harness.process_timeout") from error
            except ProviderExecutionError:
                await self._terminate(process)
                raise
            cancelled = invocation_public_id in self._cancelled
            stdout = self._scrub(stdout_bytes.decode("utf-8", errors="replace"), secret)
            stderr = self._scrub(stderr_bytes.decode("utf-8", errors="replace"), secret)
            return HarnessProcessResult(returncode, stdout, stderr, cancelled)
        finally:
            for task in (stdout_task, stderr_task, wait_task):
                if not task.done():
                    task.cancel()
            async with self._lock:
                self._active.pop(invocation_public_id, None)
                self._cancelled.discard(invocation_public_id)

    async def cancel(self, invocation_public_id: str) -> None:
        async with self._lock:
            process = self._active.get(invocation_public_id)
            if process is None:
                return
            self._cancelled.add(invocation_public_id)
        await self._terminate(process)

    @staticmethod
    async def _read_bounded(
        stream: asyncio.StreamReader | None,
    ) -> bytes:
        if stream is None:
            return b""
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = await stream.read(65_536)
            if not chunk:
                return b"".join(chunks)
            size += len(chunk)
            if size > _MAX_PROCESS_OUTPUT_BYTES:
                raise ProviderExecutionError("harness.process_output_too_large")
            chunks.append(chunk)

    @staticmethod
    async def _terminate(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        if os.name == "nt":
            await asyncio.to_thread(
                subprocess.run,
                [
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                ],
                check=False,
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=15,
            )
        else:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
        try:
            await asyncio.wait_for(process.wait(), timeout=10)
        except TimeoutError:
            process.kill()
            await process.wait()

    @staticmethod
    def _scrub(value: str, secret: str) -> str:
        scrubbed = value.replace(secret, "[REDACTED]") if secret else value
        scrubbed = re.sub(
            r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?)[^\s\"']+",
            r"\1[REDACTED]",
            scrubbed,
        )
        return scrubbed


_ENDPOINTS: Mapping[str, tuple[str, str]] = {
    "openai.official": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "anthropic.official": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
    "google.gemini-api": (
        "https://generativelanguage.googleapis.com/v1beta",
        "GEMINI_API_KEY",
    ),
    "xai.official": ("https://api.x.ai/v1", "XAI_API_KEY"),
    "deepseek.official": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    "groq.official": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "togetherai.official": ("https://api.together.xyz/v1", "TOGETHERAI_API_KEY"),
    "openrouter.official": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}


class AgentHarnessExecutionService(ProviderExecutionService):
    """Dispatch resolved model turns through the selected real harness."""

    def __init__(
        self,
        *,
        direct_execution: ProviderExecutionService,
        credential_execution: ApiKeyExecutionService | None,
        supervisor: HarnessProcessSupervisor | None = None,
    ) -> None:
        self._direct = direct_execution
        self._credentials = credential_execution
        self._supervisor = supervisor or HarnessProcessSupervisor()

    async def stream(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        if plan.harness_id in {DIRECT_HARNESS_ID, LEGACY_DIRECT_HARNESS_ID}:
            async for event in self._direct.stream(plan, turn):
                yield event
            return

        sequence = 0
        yield ProviderReadyEvent(turn.invocation_public_id, sequence)
        sequence += 1
        try:
            endpoint = self._endpoint(plan)

            async def execute(api_key: str) -> HarnessProcessResult:
                with tempfile.TemporaryDirectory(prefix="pdo-harness-") as temp_value:
                    temp_root = Path(temp_value).resolve()
                    command = self._command(
                        plan,
                        turn,
                        temp_root=temp_root,
                        endpoint=endpoint,
                        api_key=api_key,
                    )
                    return await self._supervisor.run(
                        turn.invocation_public_id,
                        command,
                        cwd=temp_root,
                        secret=api_key,
                    )

            if self._credentials is None:
                raise ProviderExecutionError("provider.runtime_unavailable")
            result = await self._credentials.with_api_key(plan, execute)
            if result.cancelled:
                yield ProviderFinishEvent(
                    turn.invocation_public_id,
                    sequence,
                    "cancelled",
                )
                return
            if result.returncode != 0:
                yield ProviderSafeErrorEvent(
                    turn.invocation_public_id,
                    sequence,
                    "harness.process_failed",
                    False,
                )
                return
            text, usage = self._parse_output(plan.harness_id, result.stdout)
            if not text:
                yield ProviderSafeErrorEvent(
                    turn.invocation_public_id,
                    sequence,
                    "harness.output_invalid",
                    False,
                )
                return
            for chunk in self._chunks(text):
                yield ProviderTextDeltaEvent(
                    turn.invocation_public_id,
                    sequence,
                    chunk,
                )
                sequence += 1
            if usage is not None:
                yield ProviderUsageEvent(
                    turn.invocation_public_id,
                    sequence,
                    usage[0],
                    usage[1],
                )
                sequence += 1
            yield ProviderFinishEvent(
                turn.invocation_public_id,
                sequence,
                "completed",
            )
        except ProviderExecutionError as error:
            yield ProviderSafeErrorEvent(
                turn.invocation_public_id,
                sequence,
                error.code,
                error.code in {"harness.process_timeout"},
            )

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        await self._supervisor.cancel(invocation_public_id)
        await self._direct.cancel(invocation_public_id, reason)

    @staticmethod
    def _endpoint(plan: ResolvedLlmExecutionPlan) -> tuple[str, str]:
        if plan.auth_kind != "api" or plan.endpoint_profile_id is None:
            raise ProviderExecutionError("harness.connection_kind_unsupported")
        endpoint = _ENDPOINTS.get(plan.endpoint_profile_id)
        if endpoint is None:
            raise ProviderExecutionError("harness.endpoint_unsupported")
        return endpoint

    def _command(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
        *,
        temp_root: Path,
        endpoint: tuple[str, str],
        api_key: str,
    ) -> HarnessCommand:
        harness = agent_harness_definition(plan.harness_id)
        if harness.executable is None:
            raise ProviderExecutionError("harness.executable_not_found")
        executable = shutil.which(harness.executable)
        if executable is None:
            raise ProviderExecutionError("harness.executable_not_found")
        base_url, native_key_name = endpoint
        environment = self._isolated_environment(temp_root)
        environment["PDO_HARNESS_API_KEY"] = api_key
        environment[native_key_name] = api_key
        prompt = self._prompt(turn)
        model_id = plan.target.model_id

        if plan.harness_id == "codex":
            argv = (
                executable,
                "exec",
                "--ephemeral",
                "--ignore-user-config",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--color",
                "never",
                "--json",
                "--model",
                model_id,
                "--config",
                'model_provider="pdo"',
                "--config",
                'model_providers.pdo.name="PDO"',
                "--config",
                f"model_providers.pdo.base_url={json.dumps(base_url)}",
                "--config",
                'model_providers.pdo.env_key="PDO_HARNESS_API_KEY"',
                "-C",
                str(temp_root),
                prompt,
            )
            return HarnessCommand(argv, environment, "codex")

        if plan.harness_id == "grok-build":
            grok_home = temp_root / "grok-home"
            grok_home.mkdir()
            (grok_home / "config.toml").write_text(
                "\n".join(
                    (
                        "[models]",
                        'default = "pdo-target"',
                        "",
                        "[model.pdo-target]",
                        f"model = {json.dumps(model_id)}",
                        f"base_url = {json.dumps(base_url)}",
                        'env_key = "PDO_HARNESS_API_KEY"',
                        "",
                    )
                ),
                encoding="utf-8",
            )
            environment["GROK_HOME"] = str(grok_home)
            argv = (
                executable,
                "--single",
                prompt,
                "--model",
                "pdo-target",
                "--output-format",
                "json",
                "--no-subagents",
                "--disable-web-search",
                "--tools",
                "",
                "--permission-mode",
                "plan",
                "--cwd",
                str(temp_root),
                "--system-prompt-override",
                "Answer the user. Do not use tools, files, subagents, or the web.",
            )
            return HarnessCommand(argv, environment, "grok")

        if plan.harness_id == "openclaw":
            state_root = temp_root / "openclaw-state"
            state_root.mkdir()
            config_path = temp_root / "openclaw.json"
            model_ref = f"{plan.target.provider_id}/{model_id}"
            config_path.write_text(
                json.dumps(
                    {
                        "agents": {
                            "defaults": {
                                "model": {"primary": model_ref},
                                "models": {model_ref: {}},
                                "skipBootstrap": True,
                            }
                        },
                        "tools": {"profile": "minimal"},
                    }
                ),
                encoding="utf-8",
            )
            environment["OPENCLAW_STATE_DIR"] = str(state_root)
            environment["OPENCLAW_CONFIG_PATH"] = str(config_path)
            session_id = str(
                uuid.uuid5(uuid.NAMESPACE_URL, f"pdo:{turn.invocation_public_id}")
            )
            argv = (
                executable,
                "agent",
                "--local",
                "--json",
                "--session-id",
                session_id,
                "--model",
                model_ref,
                "--message",
                prompt,
                "--timeout",
                str(_PROCESS_TIMEOUT_SECONDS - 10),
            )
            return HarnessCommand(argv, environment, "openclaw")

        if plan.harness_id == "deepseek-harness":
            patch_path = temp_root / "pdo-harness.patch.json"
            patch_path.write_text(
                json.dumps(
                    {
                        "agent-default-model": {
                            "provider": "pdo",
                            "model": model_id,
                        },
                        "llm-pi-ai": {
                            "providers": {
                                "pdo": {
                                    "apiKeyEnv": "PDO_HARNESS_API_KEY",
                                    "api": "openai-completions",
                                    "baseURL": base_url,
                                    "models": [{"id": model_id}],
                                }
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            argv = (
                executable,
                "--profile",
                "headless",
                "--patch",
                str(patch_path),
                prompt,
            )
            return HarnessCommand(argv, environment, "dsh")

        raise ProviderExecutionError("harness.unknown")

    @staticmethod
    def _isolated_environment(temp_root: Path) -> dict[str, str]:
        allowed = (
            "PATH",
            "PATHEXT",
            "SystemRoot",
            "WINDIR",
            "ComSpec",
            "TEMP",
            "TMP",
            "LANG",
        )
        environment = {
            key: value
            for key in allowed
            if (value := os.environ.get(key))
        }
        environment["NO_COLOR"] = "1"
        environment["CI"] = "1"
        environment["PDO_HARNESS_HOME"] = str(temp_root)
        return environment

    @staticmethod
    def _prompt(turn: ProviderTurnRequest) -> str:
        sections = [
            f"[{message.role.upper()}]\n{message.content}"
            for message in turn.messages
        ]
        return (
            "Continue this conversation and return only the assistant response.\n\n"
            + "\n\n".join(sections)
        )

    @classmethod
    def _parse_output(
        cls,
        harness_id: str,
        stdout: str,
    ) -> tuple[str, tuple[int, int] | None]:
        clean = _ANSI_ESCAPE.sub("", stdout).strip()
        if harness_id == "codex":
            messages: list[str] = []
            usage: tuple[int, int] | None = None
            for line in clean.splitlines():
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if value.get("type") == "item.completed":
                    item = value.get("item")
                    if isinstance(item, dict) and item.get("type") == "agent_message":
                        text = item.get("text")
                        if isinstance(text, str) and text.strip():
                            messages.append(text.strip())
                if value.get("type") == "turn.completed":
                    raw_usage = value.get("usage")
                    if isinstance(raw_usage, dict):
                        input_tokens = raw_usage.get("input_tokens")
                        output_tokens = raw_usage.get("output_tokens")
                        if isinstance(input_tokens, int) and isinstance(output_tokens, int):
                            usage = (input_tokens, output_tokens)
            return "\n".join(messages).strip(), usage
        if harness_id == "grok-build":
            try:
                value = json.loads(clean)
            except json.JSONDecodeError:
                return clean, None
            text = cls._first_text(value, ("result", "response", "output", "text", "content"))
            return text, None
        if harness_id == "openclaw":
            try:
                value = json.loads(clean)
            except json.JSONDecodeError:
                return "", None
            result = value.get("result") if isinstance(value, dict) else None
            payloads = result.get("payloads") if isinstance(result, dict) else None
            if isinstance(payloads, list):
                messages = [
                    item["text"].strip()
                    for item in payloads
                    if isinstance(item, dict)
                    and isinstance(item.get("text"), str)
                    and item["text"].strip()
                ]
                return "\n".join(messages), None
            return cls._first_text(value, ("text", "content", "response")), None
        return clean, None

    @staticmethod
    def _first_text(value: object, keys: tuple[str, ...]) -> str:
        if isinstance(value, dict):
            for key in keys:
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    return candidate.strip()
                nested = AgentHarnessExecutionService._first_text(candidate, keys)
                if nested:
                    return nested
            for candidate in value.values():
                nested = AgentHarnessExecutionService._first_text(candidate, keys)
                if nested:
                    return nested
        elif isinstance(value, list):
            for candidate in value:
                nested = AgentHarnessExecutionService._first_text(candidate, keys)
                if nested:
                    return nested
        return ""

    @staticmethod
    def _chunks(value: str) -> tuple[str, ...]:
        return tuple(
            value[index : index + MAX_DELTA_CHARS]
            for index in range(0, len(value), MAX_DELTA_CHARS)
        )


__all__ = [
    "AgentHarnessExecutionService",
    "HarnessCommand",
    "HarnessProcessResult",
    "HarnessProcessSupervisor",
]
