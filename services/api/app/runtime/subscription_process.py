"""Server-owned official subscription runtime process adapters.

PDO never reads, copies, parses, or persists an official runtime's auth home.
It launches only a configured absolute executable, sends conversation content
over stdin, projects a strict subset of official events, and owns cancellation
and process-tree cleanup.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import platform
import re
import signal
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.provider_actions import ProviderConnectionAction
from app.provider_connections import ProviderConnection
from app.provider_execution import (
    MAX_DELTA_CHARS,
    MAX_STREAM_TEXT_CHARS,
    ProviderEvent,
    ProviderExecutionError,
    ProviderFinishEvent,
    ProviderMessage,
    ProviderProtocolViolationEvent,
    ProviderReadyEvent,
    ProviderReasoningDeltaEvent,
    ProviderSafeErrorEvent,
    ProviderTextDeltaEvent,
    ProviderTurnRequest,
    ProviderUsageEvent,
)
from app.provider_resolution import CredentialBrokerAuthorizationToken, ResolvedLlmExecutionPlan
from app.schemas.provider_catalog import LlmAdapterDescriptor
from app.runtime.provider_process import minimal_provider_environment
from app.runtime.provider_protocol import (
    MAX_PROVIDER_OUTPUT_LINE_BYTES,
    MAX_PROVIDER_STDERR_BYTES,
    contains_secret_output,
)
from app.subscription_runtimes import (
    SubscriptionRuntimeLaunch,
    SubscriptionRuntimeProfile,
    SubscriptionRuntimeRegistry,
)
from app.schemas.provider_connections import LlmTarget


DEFAULT_SUBSCRIPTION_TIMEOUT_SECONDS = 120.0
DEFAULT_SUBSCRIPTION_CANCEL_GRACE_SECONDS = 2.0
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_SAFE_ACTIONS = frozenset({"login", "logout", "verify"})
_SAFE_CANCEL_REASONS = frozenset(
    {"operator", "disconnect", "timeout", "shutdown", "unsupported_harness_capability"}
)
_CODEX_ALLOWED_NOTIFICATIONS = frozenset(
    {
        "initialized",
        "thread/started",
        "thread/status/changed",
        "turn/started",
        "item/started",
        "item/completed",
        "item/agentMessage/delta",
        "item/reasoning/summaryTextDelta",
        "item/reasoning/summaryPartAdded",
        "thread/tokenUsage/updated",
        "turn/completed",
        "configWarning",
        "warning",
    }
)
_CODEX_NON_EXECUTING_ITEMS = frozenset(
    {"userMessage", "agentMessage", "reasoning", "plan", "contextCompaction", "compacted"}
)


class SubscriptionRuntimeError(ProviderExecutionError):
    pass


@dataclass(frozen=True, slots=True)
class SubscriptionRuntimeScope:
    organization_id: str
    project_id: str
    agent_public_id: str
    session_public_id: str

    def __post_init__(self) -> None:
        values = (
            self.organization_id,
            self.project_id,
            self.agent_public_id,
            self.session_public_id,
        )
        if any(_SAFE_ID.fullmatch(value) is None for value in values):
            raise ValueError("subscription runtime scope is invalid")


@dataclass(frozen=True, slots=True)
class SubscriptionRuntimePreflight:
    runtime_profile_id: str
    runtime_revision: str
    executable_version: str
    executable_sha256: str


@dataclass(frozen=True, slots=True)
class SubscriptionRuntimeProbeResult:
    passed: bool
    metrics: Mapping[str, int | float | bool]
    safe_error_code: str | None


@dataclass(slots=True)
class _ActiveProcess:
    invocation_public_id: str
    process: asyncio.subprocess.Process
    runtime_profile_id: str
    stdin_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    terminal: asyncio.Event = field(default_factory=asyncio.Event)
    thread_id: str | None = None
    turn_id: str | None = None
    next_request_id: int = 50
    stderr_task: asyncio.Task[bytes] | None = None


ActionEmitter = Callable[[str, Mapping[str, object]], Awaitable[object]]


class SubscriptionRuntimeSupervisor:
    """Own official runtime processes and safe in-memory session affinity."""

    def __init__(
        self,
        registry: SubscriptionRuntimeRegistry,
        *,
        timeout_seconds: float = DEFAULT_SUBSCRIPTION_TIMEOUT_SECONDS,
        cancel_grace_seconds: float = DEFAULT_SUBSCRIPTION_CANCEL_GRACE_SECONDS,
        test_entrypoints: Mapping[str, str | Path] | None = None,
    ) -> None:
        if timeout_seconds <= 0 or cancel_grace_seconds <= 0:
            raise ValueError("subscription runtime deadlines must be positive")
        self._registry = registry
        self._timeout_seconds = timeout_seconds
        self._cancel_grace_seconds = cancel_grace_seconds
        self._test_entrypoints = {
            key: Path(value).resolve(strict=True) for key, value in (test_entrypoints or {}).items()
        }
        self._active: dict[str, _ActiveProcess] = {}
        self._sessions: dict[tuple[str, ...], str] = {}
        self._preflight: dict[tuple[str, str, str], SubscriptionRuntimePreflight] = {}
        self._lock = asyncio.Lock()

    def bind(self, scope: SubscriptionRuntimeScope) -> BoundSubscriptionExecutionService:
        return BoundSubscriptionExecutionService(self, scope)

    def profile(self, runtime_profile_id: str) -> SubscriptionRuntimeProfile | None:
        return self._registry.get(runtime_profile_id)

    async def preflight(self, runtime_profile_id: str) -> SubscriptionRuntimePreflight:
        launch = self._registry.launch(runtime_profile_id)
        executable_sha256 = self._runtime_fingerprint(launch)
        cache_key = (runtime_profile_id, str(launch.executable), executable_sha256)
        cached = self._preflight.get(cache_key)
        if cached is not None:
            return cached
        output = await self._run_capture(launch, ("--version",), cancellation=None)
        if self._runtime_fingerprint(launch) != executable_sha256:
            raise SubscriptionRuntimeError("provider.subscription_runtime_changed_during_preflight")
        version = self._extract_version(output)
        expected = launch.profile.pinned_version
        if expected is None or version != expected:
            raise SubscriptionRuntimeError("provider.subscription_runtime_version_mismatch")
        result = SubscriptionRuntimePreflight(
            runtime_profile_id=runtime_profile_id,
            runtime_revision=launch.profile.runtime_revision,
            executable_version=version,
            executable_sha256=executable_sha256,
        )
        self._preflight = {
            key: value for key, value in self._preflight.items() if key[:2] != cache_key[:2]
        }
        self._preflight[cache_key] = result
        return result

    async def run_action(
        self,
        *,
        runtime_profile_id: str,
        action: Literal["login", "logout", "verify"] | str,
        emit: ActionEmitter,
        cancelled: asyncio.Event,
    ) -> None:
        if action not in _SAFE_ACTIONS:
            await emit("failed", {"reason_code": "provider.subscription_action_invalid"})
            return
        try:
            launch = self._registry.launch(runtime_profile_id)
            await emit("started", {"phase": action})
            await self.preflight(runtime_profile_id)
            if action == "login":
                await emit(
                    "awaiting_user",
                    {
                        "phase": "attended_login",
                        "instruction_code": "provider.subscription.attend_official_runtime",
                    },
                )
            arguments = self._action_arguments(launch, action)
            await self._run_capture(launch, arguments, cancellation=cancelled)
            if cancelled.is_set():
                await emit("cancelled", {"reason_code": "operator.cancelled"})
            else:
                await emit(
                    "succeeded",
                    {"result_code": f"provider.subscription_{action}_completed"},
                )
        except asyncio.CancelledError:
            await emit("cancelled", {"reason_code": "operator.cancelled"})
            return
        except SubscriptionRuntimeError as error:
            await emit("failed", {"reason_code": error.code})

    async def verify_target(
        self,
        *,
        connection: ProviderConnection,
        descriptor: Any,
        adapter: LlmAdapterDescriptor,
        catalog_composition_revision: str,
        cancellation: asyncio.Event,
    ) -> SubscriptionRuntimeProbeResult:
        """Run one exact, attended subscription target through the owned stream."""

        target = descriptor.target
        if not isinstance(target, LlmTarget) or not isinstance(adapter, LlmAdapterDescriptor):
            return SubscriptionRuntimeProbeResult(
                False,
                {},
                "provider.verification_target_invalid",
            )
        if (
            connection.provider_id != target.provider_id
            or connection.connection_kind != "subscription_runtime"
            or connection.status != "connected"
            or not connection.enabled
            or not connection.runtime_profile_id
        ):
            return SubscriptionRuntimeProbeResult(
                False,
                {},
                "provider.subscription_connection_unavailable",
            )
        profile = self.profile(connection.runtime_profile_id)
        if (
            profile is None
            or profile.provider_id != connection.provider_id
            or profile.auth_method_id != connection.auth_method_id
            or profile.adapter_id != adapter.adapter_id
            or profile.runtime_revision != adapter.runtime_revision
            or profile.protocol != adapter.protocol_version
            or profile.model_id != target.model_id
            or profile.runtime_profile_id not in adapter.runtime_profile_ids
        ):
            return SubscriptionRuntimeProbeResult(
                False,
                {},
                "provider.subscription_profile_mismatch",
            )
        if cancellation.is_set():
            return SubscriptionRuntimeProbeResult(False, {}, "provider.action_cancelled")

        invocation_id = f"provider-verification-{uuid.uuid4().hex}"
        scope = SubscriptionRuntimeScope(
            organization_id=connection.organization_id,
            project_id="provider-verification",
            agent_public_id="provider-verification",
            session_public_id=invocation_id,
        )
        plan = ResolvedLlmExecutionPlan(
            organization_id=connection.organization_id,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            target=target,
            target_fingerprint=descriptor.target_fingerprint,
            catalog_composition_revision=catalog_composition_revision,
            descriptor_revision=descriptor.component_revision,
            adapter_id=adapter.adapter_id,
            adapter_hash=adapter.runtime_artifact_sha256,
            runtime_revision=adapter.runtime_revision,
            runtime_profile_id=connection.runtime_profile_id,
            endpoint_profile_id=None,
            auth_kind="subscription_runtime",
            readiness_verification_public_id="provider-verification-pending",
            purpose="agent.invoke",
            harness_id="provider-chat",
            credential_authorization=CredentialBrokerAuthorizationToken(invocation_id),
        )
        turn = ProviderTurnRequest(
            invocation_public_id=invocation_id,
            messages=(ProviderMessage(role="user", content="Reply with the single word OK."),),
            max_output_tokens=8,
        )
        started = time.perf_counter()
        first_output_ms: float | None = None
        chunk_count = 0
        completed = False
        safe_error_code: str | None = None
        session_key = self._session_key(scope, plan)

        async def cancel_when_requested() -> None:
            await cancellation.wait()
            await self.cancel(invocation_id, "operator")

        cancel_task = asyncio.create_task(
            cancel_when_requested(),
            name=f"subscription-verification-cancel:{invocation_id}",
        )
        try:
            async for event in self.stream(scope, plan, turn):
                if isinstance(event, ProviderTextDeltaEvent | ProviderReasoningDeltaEvent):
                    chunk_count += 1
                    if first_output_ms is None:
                        first_output_ms = (time.perf_counter() - started) * 1000
                elif isinstance(event, ProviderSafeErrorEvent | ProviderProtocolViolationEvent):
                    safe_error_code = event.code
                elif isinstance(event, ProviderFinishEvent):
                    if event.reason in {"completed", "length"}:
                        completed = True
                    elif event.reason == "cancelled":
                        safe_error_code = "provider.action_cancelled"
        except SubscriptionRuntimeError as error:
            safe_error_code = error.code
        except Exception:
            safe_error_code = "provider.subscription_runtime_failed"
        finally:
            cancel_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cancel_task
            self._sessions.pop(session_key, None)

        elapsed_ms = (time.perf_counter() - started) * 1000
        if cancellation.is_set():
            return SubscriptionRuntimeProbeResult(False, {}, "provider.action_cancelled")
        passed = completed and chunk_count > 0 and safe_error_code is None
        if not passed and safe_error_code is None:
            safe_error_code = "provider.verification_empty_stream"
        metrics: dict[str, int | float | bool] = {
            "end_to_end_latency_ms": round(elapsed_ms, 3),
            "stream_chunk_count": chunk_count,
        }
        if first_output_ms is not None:
            metrics["first_token_latency_ms"] = round(first_output_ms, 3)
        return SubscriptionRuntimeProbeResult(passed, metrics, safe_error_code)

    async def stream(
        self,
        scope: SubscriptionRuntimeScope,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        from app.provider_observability import (
            add_provider_counter,
            emit_provider_record,
            provider_span,
            record_provider_histogram,
            set_provider_span_result,
        )

        started = time.perf_counter()
        first_output_recorded = False
        result = "failed"
        reason_code: str | None = "provider.runtime_incomplete"
        metric_base = {
            "provider.capability": "llm",
            "provider.provider_id": plan.target.provider_id,
            "provider.transport": "subscription_runtime",
        }
        span_attrs = {
            **metric_base,
            "provider.model_id": plan.target.model_id,
            "provider.adapter_id": plan.adapter_id,
            "provider.connection_kind": plan.auth_kind,
            "provider.purpose": plan.purpose,
            "provider.harness_id": plan.harness_id,
            "provider.connection_revision_present": True,
            "provider.adapter_hash_present": bool(plan.adapter_hash),
            "provider.runtime_revision_present": bool(plan.runtime_revision),
        }
        stream: AsyncIterator[ProviderEvent] | None = None
        with provider_span("provider.runtime.invoke", span_attrs) as span:
            try:
                launch = self._validate_plan(plan)
                await self.preflight(launch.profile.runtime_profile_id)
                session_key = self._session_key(scope, plan)
                provider_session_id = self._sessions.get(session_key)
                if launch.profile.protocol == "codex.app-server.v2":
                    stream = self._stream_codex(
                        launch,
                        session_key,
                        provider_session_id,
                        plan,
                        turn,
                    )
                elif launch.profile.protocol == "claude.stream-json.v1":
                    stream = self._stream_claude(
                        launch,
                        session_key,
                        provider_session_id,
                        plan,
                        turn,
                    )
                else:
                    raise SubscriptionRuntimeError(
                        "provider.subscription_runtime_protocol_unavailable"
                    )
                async for event in stream:
                    if (
                        isinstance(
                            event,
                            ProviderTextDeltaEvent | ProviderReasoningDeltaEvent,
                        )
                        and not first_output_recorded
                    ):
                        first_output_recorded = True
                        record_provider_histogram(
                            "pdo.provider.runtime.ttft_ms",
                            (time.perf_counter() - started) * 1000,
                            {**metric_base, "provider.result": "ok"},
                        )
                    if isinstance(event, ProviderFinishEvent):
                        result = event.reason
                        reason_code = None
                    elif isinstance(event, ProviderSafeErrorEvent):
                        result = "failed"
                        reason_code = event.code
                    elif isinstance(event, ProviderProtocolViolationEvent):
                        result = "protocol_error"
                        reason_code = event.code
                        add_provider_counter(
                            "pdo.provider.runtime.protocol_errors",
                            attrs={
                                **metric_base,
                                "provider.result": "protocol_error",
                                "provider.reason_code": event.code,
                            },
                        )
                    yield event
            except asyncio.CancelledError:
                result = "cancelled"
                reason_code = "provider.action_cancelled"
                raise
            except GeneratorExit:
                result = "cancelled"
                reason_code = "provider.runtime_stream_closed"
                raise
            except SubscriptionRuntimeError as error:
                result = "failed"
                reason_code = error.code
                raise
            except BaseException:
                result = "failed"
                reason_code = "provider.subscription_runtime_failed"
                raise
            finally:
                if stream is not None:
                    await stream.aclose()
                duration_ms = (time.perf_counter() - started) * 1000
                terminal_metric_attrs = {**metric_base, "provider.result": result}
                if reason_code is not None:
                    terminal_metric_attrs["provider.reason_code"] = reason_code
                add_provider_counter(
                    "pdo.provider.runtime.invocations",
                    attrs=terminal_metric_attrs,
                )
                record_provider_histogram(
                    "pdo.provider.runtime.total_ms",
                    duration_ms,
                    terminal_metric_attrs,
                )
                set_provider_span_result(span, result=result, reason_code=reason_code)
                terminal_record_attrs = {
                    **span_attrs,
                    "provider.result": result,
                    "provider.duration_ms": round(duration_ms, 3),
                }
                if reason_code is not None:
                    terminal_record_attrs["provider.reason_code"] = reason_code
                emit_provider_record(
                    "provider.runtime.terminal",
                    terminal_record_attrs,
                )

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        if reason not in _SAFE_CANCEL_REASONS:
            raise ValueError("subscription cancellation reason is invalid")
        async with self._lock:
            handle = self._active.get(invocation_public_id)
        if handle is None or handle.process.returncode is not None:
            return
        from app.provider_observability import record_provider_histogram

        started = time.perf_counter()
        result = "acknowledged"
        if handle.runtime_profile_id == "openai.codex-v1" and handle.thread_id and handle.turn_id:
            request_id = handle.next_request_id
            handle.next_request_id += 1
            with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
                await self._write_json(
                    handle,
                    {
                        "id": request_id,
                        "method": "turn/interrupt",
                        "params": {"threadId": handle.thread_id, "turnId": handle.turn_id},
                    },
                )
        try:
            await asyncio.wait_for(handle.terminal.wait(), self._cancel_grace_seconds)
        except TimeoutError:
            result = "terminated"
            await self._terminate(handle.process)
        record_provider_histogram(
            "pdo.provider.runtime.cancel_ack_ms",
            (time.perf_counter() - started) * 1000,
            {
                "provider.transport": "subscription_runtime",
                "provider.result": result,
            },
        )

    async def shutdown(self) -> None:
        async with self._lock:
            handles = tuple(self._active.values())
        await asyncio.gather(
            *(self.cancel(handle.invocation_public_id, "shutdown") for handle in handles),
            return_exceptions=True,
        )
        await asyncio.gather(
            *(self._terminate(handle.process) for handle in handles),
            return_exceptions=True,
        )

    async def active_invocation_ids(self) -> tuple[str, ...]:
        async with self._lock:
            return tuple(sorted(self._active))

    def _validate_plan(self, plan: ResolvedLlmExecutionPlan) -> SubscriptionRuntimeLaunch:
        if plan.auth_kind != "subscription_runtime" or not plan.runtime_profile_id:
            raise SubscriptionRuntimeError("provider.subscription_runtime_plan_invalid")
        launch = self._registry.launch(plan.runtime_profile_id)
        profile = launch.profile
        if (
            profile.provider_id != plan.target.provider_id
            or profile.auth_method_id != plan.adapter_id
            or profile.adapter_id != plan.adapter_id
            or profile.runtime_revision != plan.runtime_revision
        ):
            raise SubscriptionRuntimeError("provider.subscription_runtime_plan_stale")
        return launch

    def _runtime_fingerprint(self, launch: SubscriptionRuntimeLaunch) -> str:
        digest = hashlib.sha256()
        paths = [launch.executable]
        entrypoint = self._test_entrypoints.get(launch.profile.runtime_profile_id)
        if entrypoint is not None:
            paths.append(entrypoint)
        for path in paths:
            encoded_name = path.name.encode("utf-8", errors="strict")
            digest.update(len(encoded_name).to_bytes(4, "big"))
            digest.update(encoded_name)
            with path.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _session_key(
        scope: SubscriptionRuntimeScope,
        plan: ResolvedLlmExecutionPlan,
    ) -> tuple[str, ...]:
        return (
            scope.organization_id,
            scope.project_id,
            scope.agent_public_id,
            scope.session_public_id,
            plan.connection_public_id,
            plan.runtime_profile_id or "",
            plan.target.model_id,
            plan.target.variant_id or "",
        )

    async def _stream_codex(
        self,
        launch: SubscriptionRuntimeLaunch,
        session_key: tuple[str, ...],
        provider_session_id: str | None,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        with tempfile.TemporaryDirectory(prefix="pdo-subscription-codex-") as workdir:
            handle = await self._spawn(
                launch,
                ("app-server", "--listen", "stdio://", "--strict-config"),
                turn.invocation_public_id,
                cwd=Path(workdir),
            )
            sequence = 0
            total_text = 0
            try:
                await self._rpc(
                    handle,
                    1,
                    "initialize",
                    {
                        "clientInfo": {"name": "pdo", "title": "PDO", "version": "1"},
                        "capabilities": {"experimentalApi": False},
                    },
                )
                await self._write_json(handle, {"method": "initialized", "params": {}})
                if provider_session_id:
                    thread = await self._rpc(
                        handle,
                        2,
                        "thread/resume",
                        {"threadId": provider_session_id},
                    )
                else:
                    thread = await self._rpc(
                        handle,
                        2,
                        "thread/start",
                        {
                            "model": plan.target.model_id,
                            "cwd": workdir,
                            "approvalPolicy": "never",
                            "sandbox": "readOnly",
                            "ephemeral": False,
                            "baseInstructions": self._system_message(turn),
                            "developerInstructions": (
                                "Respond conversationally. Do not execute tools, commands, file "
                                "changes, MCP calls, plugins, or network tools."
                            ),
                        },
                    )
                thread_id = self._nested_id(thread, "thread")
                handle.thread_id = thread_id
                self._sessions[session_key] = thread_id
                turn_result = await self._rpc(
                    handle,
                    3,
                    "turn/start",
                    {
                        "threadId": thread_id,
                        "input": [
                            {"type": "text", "text": self._turn_prompt(turn, provider_session_id)}
                        ],
                        "model": plan.target.model_id,
                        "approvalPolicy": "never",
                        "sandboxPolicy": {"type": "readOnly"},
                    },
                )
                handle.turn_id = self._nested_id(turn_result, "turn")
                yield ProviderReadyEvent(turn.invocation_public_id, sequence)
                sequence += 1
                async with asyncio.timeout(self._timeout_seconds):
                    while True:
                        value = await self._read_json(handle.process)
                        if "id" in value and "method" in value:
                            raise SubscriptionRuntimeError("provider.protocol.invalid_order")
                        if "id" in value:
                            continue
                        method = value.get("method")
                        params = value.get("params")
                        if (
                            not isinstance(method, str)
                            or method not in _CODEX_ALLOWED_NOTIFICATIONS
                        ):
                            raise SubscriptionRuntimeError("provider.protocol.invalid_event")
                        if not isinstance(params, dict):
                            params = {}
                        if method in {"item/started", "item/completed"}:
                            item = params.get("item")
                            item_type = item.get("type") if isinstance(item, dict) else None
                            if item_type not in _CODEX_NON_EXECUTING_ITEMS:
                                raise SubscriptionRuntimeError(
                                    "provider.protocol.unsupported_harness_capability"
                                )
                        elif method == "item/agentMessage/delta":
                            text = self._required_delta(params.get("delta"))
                            total_text += len(text)
                            self._validate_total_text(total_text)
                            yield ProviderTextDeltaEvent(turn.invocation_public_id, sequence, text)
                            sequence += 1
                        elif method == "item/reasoning/summaryTextDelta":
                            text = self._required_delta(params.get("delta"))
                            total_text += len(text)
                            self._validate_total_text(total_text)
                            yield ProviderReasoningDeltaEvent(
                                turn.invocation_public_id, sequence, text
                            )
                            sequence += 1
                        elif method == "thread/tokenUsage/updated":
                            usage = self._codex_usage(params)
                            if usage is not None:
                                yield ProviderUsageEvent(
                                    turn.invocation_public_id,
                                    sequence,
                                    usage[0],
                                    usage[1],
                                )
                                sequence += 1
                        elif method == "turn/completed":
                            completed = params.get("turn")
                            status = (
                                completed.get("status") if isinstance(completed, dict) else None
                            )
                            if status == "completed":
                                yield ProviderFinishEvent(
                                    turn.invocation_public_id, sequence, "completed"
                                )
                            elif status == "interrupted":
                                yield ProviderFinishEvent(
                                    turn.invocation_public_id, sequence, "cancelled"
                                )
                            else:
                                yield ProviderSafeErrorEvent(
                                    turn.invocation_public_id,
                                    sequence,
                                    "provider.subscription_runtime_failed",
                                    False,
                                )
                            return
            except TimeoutError:
                yield ProviderProtocolViolationEvent(
                    turn.invocation_public_id, sequence, "provider.protocol.invalid_order"
                )
            except SubscriptionRuntimeError as error:
                code = (
                    "provider.protocol.unsupported_harness_capability"
                    if error.code == "provider.protocol.unsupported_harness_capability"
                    else "provider.protocol.invalid_event"
                )
                yield ProviderProtocolViolationEvent(turn.invocation_public_id, sequence, code)
            finally:
                handle.terminal.set()
                await self._finish(handle)

    async def _stream_claude(
        self,
        launch: SubscriptionRuntimeLaunch,
        session_key: tuple[str, ...],
        provider_session_id: str | None,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        session_id = provider_session_id or str(uuid.uuid4())
        arguments = [
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--model",
            plan.target.model_id,
            "--permission-mode",
            "plan",
            "--tools",
            "",
        ]
        arguments.extend(
            ("--resume", session_id) if provider_session_id else ("--session-id", session_id)
        )
        with tempfile.TemporaryDirectory(prefix="pdo-subscription-claude-") as workdir:
            handle = await self._spawn(
                launch,
                tuple(arguments),
                turn.invocation_public_id,
                cwd=Path(workdir),
            )
            sequence = 0
            total_text = 0
            partial_text_seen = False
            try:
                await self._write_bytes(
                    handle,
                    self._turn_prompt(turn, provider_session_id).encode("utf-8"),
                    close=True,
                )
                self._sessions[session_key] = session_id
                yield ProviderReadyEvent(turn.invocation_public_id, sequence)
                sequence += 1
                async with asyncio.timeout(self._timeout_seconds):
                    while True:
                        value = await self._read_json(handle.process, allow_eof=True)
                        if value is None:
                            raise SubscriptionRuntimeError("provider.protocol.invalid_order")
                        event_type = value.get("type")
                        if event_type == "stream_event":
                            event = value.get("event")
                            if not isinstance(event, dict):
                                raise SubscriptionRuntimeError("provider.protocol.invalid_event")
                            if event.get("type") == "content_block_delta":
                                delta = event.get("delta")
                                if not isinstance(delta, dict):
                                    raise SubscriptionRuntimeError(
                                        "provider.protocol.invalid_event"
                                    )
                                if delta.get("type") == "text_delta":
                                    text = self._required_delta(delta.get("text"))
                                    partial_text_seen = True
                                    total_text += len(text)
                                    self._validate_total_text(total_text)
                                    yield ProviderTextDeltaEvent(
                                        turn.invocation_public_id, sequence, text
                                    )
                                    sequence += 1
                                elif delta.get("type") == "thinking_delta":
                                    text = self._required_delta(delta.get("thinking"))
                                    total_text += len(text)
                                    self._validate_total_text(total_text)
                                    yield ProviderReasoningDeltaEvent(
                                        turn.invocation_public_id, sequence, text
                                    )
                                    sequence += 1
                        elif event_type == "assistant":
                            self._reject_claude_tools(value)
                        elif event_type == "result":
                            if value.get("is_error") is True:
                                yield ProviderSafeErrorEvent(
                                    turn.invocation_public_id,
                                    sequence,
                                    "provider.subscription_runtime_failed",
                                    False,
                                )
                                return
                            if not partial_text_seen:
                                result_text = value.get("result")
                                if isinstance(result_text, str) and result_text:
                                    text = self._required_delta(result_text)
                                    total_text += len(text)
                                    self._validate_total_text(total_text)
                                    yield ProviderTextDeltaEvent(
                                        turn.invocation_public_id, sequence, text
                                    )
                                    sequence += 1
                            usage = self._claude_usage(value.get("usage"))
                            if usage is not None:
                                yield ProviderUsageEvent(
                                    turn.invocation_public_id,
                                    sequence,
                                    usage[0],
                                    usage[1],
                                )
                                sequence += 1
                            yield ProviderFinishEvent(
                                turn.invocation_public_id, sequence, "completed"
                            )
                            return
                        elif event_type not in {"system", "user"}:
                            raise SubscriptionRuntimeError("provider.protocol.invalid_event")
            except TimeoutError:
                yield ProviderProtocolViolationEvent(
                    turn.invocation_public_id, sequence, "provider.protocol.invalid_order"
                )
            except SubscriptionRuntimeError as error:
                code = (
                    "provider.protocol.unsupported_harness_capability"
                    if error.code == "provider.protocol.unsupported_harness_capability"
                    else "provider.protocol.invalid_event"
                )
                yield ProviderProtocolViolationEvent(turn.invocation_public_id, sequence, code)
            finally:
                handle.terminal.set()
                await self._finish(handle)

    async def _rpc(
        self,
        handle: _ActiveProcess,
        request_id: int,
        method: str,
        params: Mapping[str, object],
    ) -> Mapping[str, Any]:
        await self._write_json(
            handle,
            {"id": request_id, "method": method, "params": dict(params)},
        )
        async with asyncio.timeout(self._timeout_seconds):
            while True:
                value = await self._read_json(handle.process)
                if value.get("id") != request_id:
                    if "id" in value and "method" in value:
                        raise SubscriptionRuntimeError("provider.protocol.invalid_order")
                    method_name = value.get("method")
                    if method_name not in _CODEX_ALLOWED_NOTIFICATIONS:
                        raise SubscriptionRuntimeError("provider.protocol.invalid_event")
                    continue
                if "error" in value:
                    raise SubscriptionRuntimeError("provider.subscription_runtime_request_failed")
                result = value.get("result")
                if not isinstance(result, dict):
                    raise SubscriptionRuntimeError("provider.protocol.invalid_event")
                return result

    async def _spawn(
        self,
        launch: SubscriptionRuntimeLaunch,
        arguments: tuple[str, ...],
        invocation_public_id: str,
        *,
        cwd: Path,
    ) -> _ActiveProcess:
        if _SAFE_ID.fullmatch(invocation_public_id) is None:
            raise ValueError("subscription invocation identity is invalid")
        async with self._lock:
            if invocation_public_id in self._active:
                raise SubscriptionRuntimeError("provider.invocation_already_active")
        process = await self._create_process(launch, arguments, cwd=cwd)
        assert process.stderr is not None
        handle = _ActiveProcess(
            invocation_public_id=invocation_public_id,
            process=process,
            runtime_profile_id=launch.profile.runtime_profile_id,
        )
        handle.stderr_task = asyncio.create_task(self._read_bounded(process.stderr))
        async with self._lock:
            if invocation_public_id in self._active:
                await self._terminate(process)
                raise SubscriptionRuntimeError("provider.invocation_already_active")
            self._active[invocation_public_id] = handle
        return handle

    async def _create_process(
        self,
        launch: SubscriptionRuntimeLaunch,
        arguments: tuple[str, ...],
        *,
        cwd: Path,
    ) -> asyncio.subprocess.Process:
        prefix = [str(launch.executable)]
        entrypoint = self._test_entrypoints.get(launch.profile.runtime_profile_id)
        if entrypoint is not None:
            prefix.append(str(entrypoint))
        kwargs: dict[str, Any] = {}
        if platform.system() == "Windows":
            import subprocess

            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            )
        else:
            kwargs["start_new_session"] = True
        try:
            return await asyncio.create_subprocess_exec(
                *prefix,
                *arguments,
                cwd=str(cwd),
                env=minimal_provider_environment(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_PROVIDER_OUTPUT_LINE_BYTES + 2,
                **kwargs,
            )
        except OSError as error:
            raise SubscriptionRuntimeError("provider.subscription_runtime_start_failed") from error

    async def _run_capture(
        self,
        launch: SubscriptionRuntimeLaunch,
        arguments: tuple[str, ...],
        *,
        cancellation: asyncio.Event | None,
    ) -> str:
        with tempfile.TemporaryDirectory(prefix="pdo-subscription-action-") as workdir:
            process = await self._create_process(launch, arguments, cwd=Path(workdir))
            communicate = asyncio.create_task(process.communicate())
            cancellation_wait = (
                asyncio.create_task(cancellation.wait()) if cancellation is not None else None
            )
            try:
                wait_set = {communicate}
                if cancellation_wait is not None:
                    wait_set.add(cancellation_wait)
                done, _pending = await asyncio.wait(
                    wait_set,
                    timeout=self._timeout_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if communicate not in done:
                    await self._terminate(process)
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await communicate
                    if cancellation is not None and cancellation.is_set():
                        raise asyncio.CancelledError
                    raise SubscriptionRuntimeError("provider.subscription_runtime_timeout")
                stdout, stderr = communicate.result()
            finally:
                if cancellation_wait is not None:
                    cancellation_wait.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await cancellation_wait
            if len(stdout) > MAX_PROVIDER_STDERR_BYTES or len(stderr) > MAX_PROVIDER_STDERR_BYTES:
                raise SubscriptionRuntimeError("provider.subscription_runtime_output_oversized")
            decoded = (stdout + b"\n" + stderr).decode("utf-8", errors="replace")
            if contains_secret_output(decoded):
                raise SubscriptionRuntimeError("provider.subscription_runtime_secret_output")
            if process.returncode != 0:
                raise SubscriptionRuntimeError("provider.subscription_runtime_command_failed")
            return decoded.strip()

    @staticmethod
    def _action_arguments(
        launch: SubscriptionRuntimeLaunch,
        action: str,
    ) -> tuple[str, ...]:
        if launch.profile.runtime_profile_id == "openai.codex-v1":
            return {
                "login": ("login",),
                "logout": ("logout",),
                "verify": ("login", "status"),
            }[action]
        if launch.profile.runtime_profile_id == "anthropic.claude-code-v1":
            return {
                "login": ("auth", "login"),
                "logout": ("auth", "logout"),
                "verify": ("auth", "status"),
            }[action]
        raise SubscriptionRuntimeError("provider.subscription_runtime_protocol_unavailable")

    @staticmethod
    def _extract_version(output: str) -> str:
        match = re.search(r"(?<!\d)(\d+\.\d+\.\d+)(?!\d)", output)
        if match is None:
            raise SubscriptionRuntimeError("provider.subscription_runtime_version_invalid")
        return match.group(1)

    @staticmethod
    def _system_message(turn: ProviderTurnRequest) -> str:
        systems = [message.content for message in turn.messages if message.role == "system"]
        return "\n\n".join(systems) or "You are the configured PDO agent."

    @staticmethod
    def _turn_prompt(turn: ProviderTurnRequest, existing_session: str | None) -> str:
        if existing_session:
            for message in reversed(turn.messages):
                if message.role == "user":
                    return message.content
            raise SubscriptionRuntimeError("provider.subscription_runtime_prompt_invalid")
        blocks = [
            f"<{message.role}>\n{message.content}\n</{message.role}>"
            for message in turn.messages
            if message.role != "system"
        ]
        if not blocks:
            raise SubscriptionRuntimeError("provider.subscription_runtime_prompt_invalid")
        return "\n\n".join(blocks)

    @staticmethod
    def _nested_id(value: Mapping[str, Any], field_name: str) -> str:
        nested = value.get(field_name)
        identity = nested.get("id") if isinstance(nested, dict) else None
        if not isinstance(identity, str) or _SAFE_ID.fullmatch(identity) is None:
            raise SubscriptionRuntimeError("provider.protocol.invalid_event")
        return identity

    @staticmethod
    def _required_delta(value: object) -> str:
        if not isinstance(value, str) or not value or len(value) > MAX_DELTA_CHARS:
            raise SubscriptionRuntimeError("provider.protocol.invalid_event")
        if contains_secret_output(value):
            raise SubscriptionRuntimeError("provider.protocol.invalid_event")
        return value

    @staticmethod
    def _validate_total_text(total: int) -> None:
        if total > MAX_STREAM_TEXT_CHARS:
            raise SubscriptionRuntimeError("provider.protocol.oversized_stream")

    @staticmethod
    def _codex_usage(params: Mapping[str, Any]) -> tuple[int, int] | None:
        usage = params.get("tokenUsage") or params.get("usage")
        if not isinstance(usage, dict):
            return None
        total = usage.get("total") if isinstance(usage.get("total"), dict) else usage
        input_tokens = total.get("inputTokens")
        output_tokens = total.get("outputTokens")
        if type(input_tokens) is int and type(output_tokens) is int:
            if 0 <= input_tokens <= 100_000_000 and 0 <= output_tokens <= 100_000_000:
                return input_tokens, output_tokens
        return None

    @staticmethod
    def _claude_usage(value: object) -> tuple[int, int] | None:
        if not isinstance(value, dict):
            return None
        input_tokens = value.get("input_tokens")
        output_tokens = value.get("output_tokens")
        if type(input_tokens) is int and type(output_tokens) is int:
            if 0 <= input_tokens <= 100_000_000 and 0 <= output_tokens <= 100_000_000:
                return input_tokens, output_tokens
        return None

    @staticmethod
    def _reject_claude_tools(value: Mapping[str, Any]) -> None:
        message = value.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(
            isinstance(item, dict) and item.get("type") == "tool_use" for item in content
        ):
            raise SubscriptionRuntimeError("provider.protocol.unsupported_harness_capability")

    async def _write_json(self, handle: _ActiveProcess, value: Mapping[str, object]) -> None:
        payload = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(payload) > MAX_PROVIDER_OUTPUT_LINE_BYTES:
            raise SubscriptionRuntimeError("provider.protocol.oversized_frame")
        await self._write_bytes(handle, payload + b"\n")

    @staticmethod
    async def _write_bytes(
        handle: _ActiveProcess,
        payload: bytes,
        *,
        close: bool = False,
    ) -> None:
        async with handle.stdin_lock:
            stdin = handle.process.stdin
            if stdin is None or stdin.is_closing():
                raise SubscriptionRuntimeError("provider.subscription_runtime_stdin_unavailable")
            stdin.write(payload)
            await stdin.drain()
            if close:
                stdin.close()
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    await stdin.wait_closed()

    @staticmethod
    async def _read_json(
        process: asyncio.subprocess.Process,
        *,
        allow_eof: bool = False,
    ) -> dict[str, Any] | None:
        assert process.stdout is not None
        raw = await process.stdout.readline()
        if not raw:
            if allow_eof:
                return None
            raise SubscriptionRuntimeError("provider.protocol.terminal_required")
        if len(raw) > MAX_PROVIDER_OUTPUT_LINE_BYTES + 2:
            raise SubscriptionRuntimeError("provider.protocol.oversized_stream")
        try:
            text = raw.decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError as error:
            raise SubscriptionRuntimeError("provider.protocol.invalid_event") from error
        if contains_secret_output(text):
            raise SubscriptionRuntimeError("provider.protocol.invalid_event")
        try:
            value = json.loads(text)
        except json.JSONDecodeError as error:
            raise SubscriptionRuntimeError("provider.protocol.invalid_event") from error
        if not isinstance(value, dict):
            raise SubscriptionRuntimeError("provider.protocol.invalid_event")
        return value

    @staticmethod
    async def _read_bounded(stream: asyncio.StreamReader) -> bytes:
        value = bytearray()
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return bytes(value)
            remaining = MAX_PROVIDER_STDERR_BYTES - len(value)
            if remaining > 0:
                value.extend(chunk[:remaining])

    async def _finish(self, handle: _ActiveProcess) -> None:
        await self._terminate(handle.process)
        stderr = b""
        if handle.stderr_task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                stderr = await handle.stderr_task
        if contains_secret_output(stderr.decode("utf-8", errors="replace")):
            stderr = b"<redacted>"
        del stderr
        async with self._lock:
            if self._active.get(handle.invocation_public_id) is handle:
                self._active.pop(handle.invocation_public_id, None)

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        process_group_id: int | None = None
        with contextlib.suppress(ProcessLookupError, OSError):
            if platform.system() == "Windows":
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await killer.wait()
            else:
                process_group_id = os.getpgid(process.pid)
                os.killpg(process_group_id, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), self._cancel_grace_seconds)
        if process_group_id is not None:
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(process_group_id, signal.SIGKILL)
        elif process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        if process.returncode is None:
            await process.wait()


class BoundSubscriptionExecutionService:
    def __init__(
        self,
        supervisor: SubscriptionRuntimeSupervisor,
        scope: SubscriptionRuntimeScope,
    ) -> None:
        self._supervisor = supervisor
        self._scope = scope

    def stream(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        return self._supervisor.stream(self._scope, plan, turn)

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        await self._supervisor.cancel(invocation_public_id, reason)


class RoutedProviderExecutionService:
    """Route immutable plans; a bound scope is mandatory for subscriptions."""

    def __init__(self, *, api_service: Any, subscription: SubscriptionRuntimeSupervisor):
        self._api = api_service
        self._subscription = subscription

    def bind(self, scope: SubscriptionRuntimeScope) -> _BoundRoutedProviderExecutionService:
        return _BoundRoutedProviderExecutionService(
            api_service=self._api,
            subscription_service=self._subscription.bind(scope),
        )

    async def shutdown(self) -> None:
        if self._api is not None:
            await self._api.shutdown()
        await self._subscription.shutdown()


class _BoundRoutedProviderExecutionService:
    def __init__(self, *, api_service: Any, subscription_service: Any):
        self._api = api_service
        self._subscription = subscription_service
        self._owners: dict[str, Any] = {}

    def stream(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        if plan.auth_kind == "subscription_runtime":
            service = self._subscription
        elif plan.auth_kind == "api" and self._api is not None:
            service = self._api
        else:
            raise SubscriptionRuntimeError("provider.execution_runtime_unavailable")
        self._owners[turn.invocation_public_id] = service
        return self._owned_stream(turn.invocation_public_id, service.stream(plan, turn))

    async def _owned_stream(
        self,
        invocation_public_id: str,
        stream: AsyncIterator[ProviderEvent],
    ) -> AsyncIterator[ProviderEvent]:
        try:
            async for event in stream:
                yield event
        finally:
            self._owners.pop(invocation_public_id, None)

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        owner = self._owners.get(invocation_public_id)
        if owner is not None:
            await owner.cancel(invocation_public_id, reason)


class SubscriptionProviderActionRunner:
    """Bind persisted actions to their exact organization-owned connection."""

    def __init__(self, *, connections: Any, supervisor: SubscriptionRuntimeSupervisor):
        self._connections = connections
        self._supervisor = supervisor

    async def __call__(
        self,
        action: ProviderConnectionAction,
        emit: ActionEmitter,
        cancelled: asyncio.Event,
    ) -> None:
        connection = self._connections.get(action.organization_id, action.connection_public_id)
        if (
            connection is None
            or connection.organization_id != action.organization_id
            or connection.version != action.accepted_connection_version
            or connection.connection_kind != "subscription_runtime"
            or not connection.runtime_profile_id
        ):
            await emit("failed", {"reason_code": "provider.subscription_connection_stale"})
            return
        profile = self._supervisor.profile(connection.runtime_profile_id)
        if (
            profile is None
            or profile.provider_id != connection.provider_id
            or profile.auth_method_id != connection.auth_method_id
        ):
            await emit("failed", {"reason_code": "provider.subscription_profile_mismatch"})
            return
        await self._supervisor.run_action(
            runtime_profile_id=connection.runtime_profile_id,
            action=action.action,
            emit=emit,
            cancelled=cancelled,
        )
