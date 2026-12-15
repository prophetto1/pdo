"""Live REST host loop: claim, per-attempt MCP pipe, harness child, receipts, completion."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from pdo_local_runtime.api_client import RestRuntimeApi, RuntimeApiError
from pdo_local_runtime.config import RestBindingConfig, RuntimePaths
from pdo_local_runtime.credentials import KeyringBindingCredentialStore
from pdo_local_runtime.harness import (
    AcpHarnessAdapter,
    HarnessRunResult,
    grounded_action_events,
)
from pdo_local_runtime.harness_codex import CodexAcpAdapter
from pdo_local_runtime.harness_hermes import HermesAcpAdapter
from pdo_local_runtime.host_pipe import HostPipeServer
from pdo_local_runtime.host_session import ActiveAttempt, RestHostSession
from pdo_local_runtime.host_tools import HostToolBackend
from pdo_local_runtime.logging_config import get_logger
from pdo_local_runtime.rest_state import RestRuntimeState

_LOGGER = get_logger("host_loop")

HarnessRunner = Callable[[Any, ActiveAttempt, dict[str, Any]], Awaitable[HarnessRunResult]]


def adapter_for_target(target: dict[str, Any]) -> AcpHarnessAdapter:
    kind = str(target.get("harness_kind") or "").strip().lower()
    if kind not in {"codex", "hermes"}:
        raise ValueError("unsupported harness_kind")
    command = target.get("harness_command")
    args = target.get("harness_args") or []
    if command:
        cls = CodexAcpAdapter if kind == "codex" else HermesAcpAdapter
        return cls(command=str(command), args=[str(value) for value in args])
    return CodexAcpAdapter.installed() if kind == "codex" else HermesAcpAdapter.installed()


class RestHostLoop:
    def __init__(
        self,
        *,
        binding: RestBindingConfig,
        target: dict[str, Any],
        state: RestRuntimeState,
        credential_store: KeyringBindingCredentialStore,
        paths: RuntimePaths,
        api: RestRuntimeApi | None = None,
        harness_runner: HarnessRunner | None = None,
        poll_interval: float = 0.5,
        lease_seconds: int = 120,
        adapter: AcpHarnessAdapter | None = None,
        heartbeat_interval: float | None = None,
        sse_enabled: bool = False,
        sse_source: Callable[[str, str, str | None], Any] | None = None,
        sse_reconnect_delay: float = 0.5,
    ) -> None:
        self.binding = binding
        self.target = dict(target)
        self.state = state
        self.credential_store = credential_store
        self.paths = paths
        self.poll_interval = float(poll_interval)
        self.lease_seconds = int(lease_seconds)
        self.api = api
        self._harness_runner = harness_runner
        self._adapter = adapter
        self.heartbeat_interval = float(heartbeat_interval) if heartbeat_interval is not None else max(1.0, min(self.lease_seconds / 3.0, 30.0))
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self.sse_enabled = bool(sse_enabled)
        self._sse_source = sse_source
        self.sse_reconnect_delay = float(sse_reconnect_delay)
        self.session: RestHostSession | None = None
        self.terminal_error: Exception | None = None

    async def stop(self) -> None:
        self._stop_event.set()

    def _harness_runner_for(self, adapter: AcpHarnessAdapter | None) -> HarnessRunner:
        if self._harness_runner is not None:
            return self._harness_runner

        async def run(descriptor: Any, attempt: ActiveAttempt, target: dict[str, Any]) -> HarnessRunResult:
            if adapter is None:
                raise RuntimeError("adapter_unavailable")
            prompt = str(attempt.context.get("prompt") or f"Stage {attempt.stage_key}: {attempt.run_stage_id}")
            cwd = self.paths.home
            if str((attempt.context or {}).get("dispatch_mode") or "") == "cloud_inbox":
                candidate = str(self.target.get("workspace_directory") or "").strip()
                if not candidate or not Path(candidate).is_dir():
                    raise RuntimeError("workspace_unapproved")
                cwd = Path(candidate)
            loop = asyncio.get_running_loop()
            future = loop.run_in_executor(
                None,
                lambda: adapter.run_stage(descriptor_path=descriptor, prompt=prompt, cwd=cwd),
            )
            try:
                return await asyncio.shield(future)
            except asyncio.CancelledError:
                # Controlled native ACP session cancellation first; only kill the
                # exact owned child if the worker does not unwind promptly.
                adapter.cancel_session()
                try:
                    await asyncio.wait_for(asyncio.shield(future), timeout=1.0)
                except TimeoutError:
                    adapter.cancel()
                    try:
                        await asyncio.wait_for(asyncio.shield(future), timeout=5.0)
                    except Exception:  # noqa: BLE001, S110 - worker unwinds after owned child kill
                        pass
                except Exception:  # noqa: BLE001, S110 - worker unwound after native cancel
                    pass
                raise

        return run

    async def _wait_or_stop(self, seconds: float, *, wake: asyncio.Event | None = None) -> None:
        waiters = [asyncio.create_task(self._stop_event.wait())]
        if wake is not None:
            waiters.append(asyncio.create_task(wake.wait()))
        try:
            await asyncio.wait(waiters, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)
            if wake is not None:
                wake.clear()

    async def sse_wakeup_loop(self, session: RestHostSession) -> None:
        """Authenticated SSE wake loop with persisted Last-Event-ID and token refresh."""
        if session.registration is None:
            return
        registration_id = str(session.registration["runtime_registration_public_id"])
        registration_api_id = str(session.registration["runtime_registration_id"])
        while not self._stop_event.is_set():
            cursor = self.state.get_sse_cursor(registration_id)
            token = session.access_token or ""
            try:
                if self._sse_source is not None:
                    source = self._sse_source(registration_api_id, token, cursor)
                else:
                    source = session.api.iter_events(
                        registration_id=registration_api_id, access_token=token,
                        last_event_id=cursor, timeout=10.0,
                    )
                iterator = iter(source)
                while not self._stop_event.is_set():
                    try:
                        event = await asyncio.to_thread(next, iterator, None)
                    except StopIteration:
                        break
                    if event is None:
                        break
                    event_id = event.get("id") if isinstance(event, dict) else None
                    if event_id:
                        self.state.set_sse_cursor(registration_id, str(event_id))
                    self._wake_event.set()
            except RuntimeApiError as error:
                if error.status == 401:
                    try:
                        await asyncio.to_thread(session.refresh_access_token)
                    except Exception:  # noqa: BLE001, S110 - retry with backoff
                        pass
            except Exception:  # noqa: BLE001, S110 - SSE is a wake hint; REST poll remains authoritative
                pass
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.sse_reconnect_delay)
            except TimeoutError:
                pass

    async def run_until_stopped(self) -> None:
        try:
            adapter = self._adapter if self._adapter is not None else (
                None if self._harness_runner is not None else adapter_for_target(self.target)
            )
            runner = self._harness_runner_for(adapter)
            session = RestHostSession(
                binding=self.binding,
                state=self.state,
                credential_store=self.credential_store,
                api=self.api,
            )
            self.session = session
            await asyncio.to_thread(
                session.ensure_registered,
                agent_public_id=str(self.target["agent_public_id"]),
                room_session_id=str(self.target["room_session_id"]),
                harness_profile_id=str(self.target["harness_profile_id"]),
                model_profile_id=self.target.get("model_profile_id"),
            )
            await asyncio.to_thread(self._recover_pending_completion, session)
            sse_task: asyncio.Task[None] | None = None
            if self.sse_enabled:
                sse_task = asyncio.create_task(self.sse_wakeup_loop(session), name="pdo-local-runtime:sse")
            try:
                await self._claim_loop(session, runner)
            finally:
                if sse_task is not None:
                    sse_task.cancel()
                    await asyncio.gather(sse_task, return_exceptions=True)
        except Exception as error:  # noqa: BLE001 - daemon reports safe failure
            self.terminal_error = error

    async def _claim_loop(self, session: RestHostSession, runner: HarnessRunner) -> None:
        while not self._stop_event.is_set():
            try:
                attempt = await asyncio.to_thread(session.claim_next, lease_seconds=self.lease_seconds)
            except RuntimeApiError as error:
                if error.code in {"scope_denied", "run_terminal", "not_found"}:
                    self.terminal_error = error
                    return
                await self._wait_or_stop(self.poll_interval)
                continue
            if attempt is None:
                await self._wait_or_stop(self.poll_interval, wake=self._wake_event if self.sse_enabled else None)
                continue
            await self._run_attempt(session, attempt, runner)

    def _staged_result_path(self, attempt_id: str) -> Any:
        directory = self.paths.home / "staged-results"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        safe_id = "".join(character for character in attempt_id if character.isalnum() or character in "-_")
        return directory / f"{safe_id}.txt"

    @staticmethod
    def _completion_key(*, attempt_id: str, fence: int, content_sha: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"pdo-complete:{attempt_id}:{fence}:{content_sha}"))

    def _finish_completion(self, session: RestHostSession, attempt: ActiveAttempt, key: str, response: dict[str, Any], staged: Any) -> None:
        cloud_status = response.get("status") if isinstance(response, dict) else None
        if not isinstance(cloud_status, str) or not cloud_status:
            raise RuntimeApiError(200, "invalid_response", "complete response missing cloud status")
        self.state.complete_operation(
            scope_kind="attempt", scope_key=attempt.attempt_id, operation="complete",
            idempotency_key=key, response=response,
        )
        # terminalize_attempt is sync; store cloud-reported outcome and clear claim key.
        session.state.mark_attempt_terminal(attempt.attempt_id, cloud_status)
        if session.registration is not None:
            scope_key = str(session.registration["runtime_registration_public_id"])
            session.state.clear_operations(scope_kind="registration", scope_key=scope_key, operation="claim")
        try:
            os.unlink(staged)
        except OSError:
            pass

    def _retire_stale_completion(self, attempt_id: str) -> None:
        for operation in self.state.list_operations(state="pending"):
            if operation.operation != "complete" or operation.attempt_id != attempt_id:
                continue
            self.state.mark_operation_interrupted(
                scope_kind=operation.scope_kind,
                scope_key=operation.scope_key,
                operation=operation.operation,
                idempotency_key=operation.idempotency_key,
            )
        staged = self._staged_result_path(attempt_id)
        try:
            os.unlink(staged)
        except OSError:
            pass

    def _recover_pending_completion(self, session: RestHostSession) -> bool:
        if session.registration is None or session.access_token is None:
            return False
        registration_public_id = str(session.registration["runtime_registration_public_id"])
        for operation in session.state.list_operations(state="pending"):
            if operation.operation != "complete" or operation.attempt_id is None or operation.fence is None:
                continue
            stored_attempt = session.state.get_attempt(operation.attempt_id)
            if stored_attempt is None or stored_attempt.runtime_registration_public_id != registration_public_id:
                continue
            staged = self._staged_result_path(operation.attempt_id)
            if not staged.exists():
                session.state.mark_operation_interrupted(
                    scope_kind=operation.scope_kind, scope_key=operation.scope_key,
                    operation=operation.operation, idempotency_key=operation.idempotency_key,
                )
                continue
            content = staged.read_text(encoding="utf-8")
            try:
                response = self._api_complete_with_refresh(
                    session, attempt_id=operation.attempt_id, fence=operation.fence,
                    access_token=session.access_token or "", idempotency_key=operation.idempotency_key,
                    content=content,
                )
            except RuntimeApiError as error:
                if error.code == "required_inputs_missing":
                    self._retire_stale_completion(operation.attempt_id)
                    return False
                raise
            attempt = ActiveAttempt(
                attempt_id=stored_attempt.attempt_id, attempt_number=stored_attempt.attempt_number,
                fence=stored_attempt.fence, run_id=stored_attempt.run_id,
                run_stage_id=stored_attempt.run_stage_id, stage_key=stored_attempt.stage_key,
                agent_public_id=stored_attempt.agent_public_id, context={},
                lease_expires_at=stored_attempt.lease_expires_at,
            )
            self._finish_completion(session, attempt, operation.idempotency_key, response, staged)
            return True
        return False

    def _terminal_mutation(self, session: RestHostSession, attempt: ActiveAttempt, *, operation: str, **body: Any) -> None:
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pdo-{operation}:{attempt.attempt_id}:{attempt.fence}"))
        request_hash = hashlib.sha256(json.dumps({"operation": operation, **body}, sort_keys=True).encode()).hexdigest()
        self.state.begin_operation(
            scope_kind="attempt", scope_key=attempt.attempt_id, operation=operation,
            idempotency_key=key, attempt_id=attempt.attempt_id, fence=attempt.fence,
            request_sha256=request_hash,
        )
        if operation == "fail":
            call = session.api.fail
        else:
            call = session.api.release
        try:
            response = call(
                attempt_id=attempt.attempt_id, fence=attempt.fence,
                access_token=session.access_token or "", idempotency_key=key, **body,
            )
        except RuntimeApiError as error:
            if error.status != 401:
                raise
            refreshed = session.refresh_access_token()
            response = call(
                attempt_id=attempt.attempt_id, fence=attempt.fence,
                access_token=refreshed, idempotency_key=key, **body,
            )
        cloud_status = response.get("status") if isinstance(response, dict) else None
        if not isinstance(cloud_status, str) or not cloud_status:
            raise RuntimeApiError(200, "invalid_response", f"{operation} response missing cloud status")
        self.state.complete_operation(
            scope_kind="attempt", scope_key=attempt.attempt_id, operation=operation,
            idempotency_key=key, response=response,
        )
        session.state.mark_attempt_terminal(attempt.attempt_id, cloud_status)
        if session.registration is not None:
            scope_key = str(session.registration["runtime_registration_public_id"])
            session.state.clear_operations(scope_kind="registration", scope_key=scope_key, operation="claim")

    @staticmethod
    def _api_complete_with_refresh(session: RestHostSession, **kwargs: Any) -> dict[str, Any]:
        try:
            return session.api.complete(**kwargs)
        except RuntimeApiError as error:
            if error.status != 401:
                raise
            refreshed = session.refresh_access_token()
            kwargs = {**kwargs, "access_token": refreshed}
            return session.api.complete(**kwargs)

    def _complete_with_durable_key(self, session: RestHostSession, attempt: ActiveAttempt, content: str) -> None:
        content_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        key = self._completion_key(attempt_id=attempt.attempt_id, fence=attempt.fence, content_sha=content_sha)
        staged = self._staged_result_path(attempt.attempt_id)
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        request_hash = hashlib.sha256(json.dumps({"fence": int(attempt.fence), "content_sha256": content_sha}, sort_keys=True).encode()).hexdigest()
        existing = session.state.get_operation(
            scope_kind="attempt", scope_key=attempt.attempt_id, operation="complete", idempotency_key=key,
        )
        if existing is None:
            session.state.begin_operation(
                scope_kind="attempt", scope_key=attempt.attempt_id, operation="complete",
                idempotency_key=key, attempt_id=attempt.attempt_id, fence=attempt.fence,
                request_sha256=request_hash, payload_ref=staged.name,
            )
        elif existing.state == "committed":
            response = json.loads(existing.response_json or "{}")
            self._finish_completion(session, attempt, key, response, staged)
            return
        response = self._api_complete_with_refresh(
            session, attempt_id=attempt.attempt_id, fence=attempt.fence,
            access_token=session.access_token or "", idempotency_key=key, content=content,
        )
        self._finish_completion(session, attempt, key, response, staged)

    async def _heartbeat_loop(self, session: RestHostSession, attempt: ActiveAttempt, lease_lost: asyncio.Event) -> None:
        while not self._stop_event.is_set():
            await self._wait_or_stop(self.heartbeat_interval)
            if self._stop_event.is_set():
                return
            try:
                await asyncio.to_thread(session.heartbeat, attempt)
            except RuntimeApiError as error:
                if error.code in {"stale_attempt", "run_terminal"}:
                    lease_lost.set()
                    return
            except Exception:  # noqa: BLE001 - heartbeat failures are retried until lease/stop
                await asyncio.sleep(0.05)

    async def _wait_for_continuation_wake(
        self,
        *,
        session: RestHostSession,
        attempt: ActiveAttempt,
        backend: HostToolBackend,
        remaining: float,
        lease_lost: asyncio.Event,
        known_message_ids: set[str],
    ) -> bool:
        """Bounded SSE wake + authorized inbox poll fallback with stop/lease wakeups.

        Only a new stable inbox message ID differentiates a fresh peer candidate
        from a stale SSE hint or repeated empty/re-read poll.
        """
        deadline = time.monotonic() + remaining
        while time.monotonic() < deadline:
            step = max(0.05, min(self.poll_interval, deadline - time.monotonic()))
            waiters = [
                asyncio.create_task(self._wake_event.wait()),
                asyncio.create_task(self._stop_event.wait()),
                asyncio.create_task(lease_lost.wait()),
            ]
            try:
                done, _pending = await asyncio.wait(waiters, timeout=step, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in waiters:
                    waiter.cancel()
                await asyncio.gather(*waiters, return_exceptions=True)
            if self._stop_event.is_set() or lease_lost.is_set():
                return False
            woke = self._wake_event.is_set()
            if woke:
                self._wake_event.clear()
            # On a wake hint or poll timeout perform one bounded authorized
            # reread; launch only if a genuinely new stable message ID appears.
            try:
                await asyncio.to_thread(backend.handle, "routine_peer_read", {})
            except Exception:  # noqa: BLE001 - transient poll failure retries within deadline
                continue
            current_ids = {str(item["message_id"]) for item in backend.fetched_messages()}
            if current_ids - known_message_ids:
                return True
            if woke:
                continue
        return False

    async def _run_attempt(
        self,
        session: RestHostSession,
        attempt: ActiveAttempt,
        runner: HarnessRunner,
    ) -> None:
        if session.registration is None or session.access_token is None:
            raise RuntimeError("session_not_ready")
        registration_public_id = str(session.registration["runtime_registration_public_id"])
        lease_lost = asyncio.Event()
        backend = HostToolBackend(
            api=session.api,
            state=self.state,
            access_token=session.access_token,
            runtime_registration_public_id=registration_public_id,
            runtime_registration_id=str(session.registration["runtime_registration_id"]),
            agent_public_id=attempt.agent_public_id,
            run_id=attempt.run_id,
            attempt_id=attempt.attempt_id,
            fence=attempt.fence,
            stage_key=attempt.stage_key,
            run_stage_id=attempt.run_stage_id,
            refresh_token=session.refresh_access_token,
            staging_dir=self.paths.home / "spool",
            is_cancelled=lease_lost.is_set,
        )

        async def pipe_handler(request: dict[str, Any]) -> Any:
            return await asyncio.to_thread(backend.handle, str(request["name"]), dict(request["arguments"]))

        pipe = HostPipeServer(
            paths=self.paths,
            binding_public_id=self.binding.binding_public_id,
            agent_public_id=attempt.agent_public_id,
            attempt_id=attempt.attempt_id,
            fence=attempt.fence,
            handler=pipe_handler,
        )
        descriptor = await pipe.start()
        try:
            await asyncio.to_thread(session.heartbeat, attempt)
            heartbeat_task = asyncio.create_task(self._heartbeat_loop(session, attempt, lease_lost))
            runner_task = asyncio.create_task(runner(descriptor, attempt, self.target))
            lease_wait = asyncio.create_task(lease_lost.wait())
            stop_wait = asyncio.create_task(self._stop_event.wait())
            await asyncio.wait({runner_task, lease_wait, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
            if lease_lost.is_set():
                runner_task.cancel()
                await asyncio.gather(runner_task, return_exceptions=True)
                await asyncio.gather(lease_wait, return_exceptions=True)
                stop_wait.cancel()
                await asyncio.gather(stop_wait, return_exceptions=True)
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
                self.state.clear_active_attempt_hint(registration_public_id)
                self.state.clear_operations(scope_kind="registration", scope_key=registration_public_id, operation="claim")
                return
            if self._stop_event.is_set() and not runner_task.done():
                runner_task.cancel()
                await asyncio.gather(runner_task, return_exceptions=True)
                lease_wait.cancel()
                await asyncio.gather(lease_wait, return_exceptions=True)
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
                await asyncio.to_thread(self._terminal_mutation, session, attempt, operation="release", reason="host_stopped")
                return
            lease_wait.cancel()
            stop_wait.cancel()
            await asyncio.gather(lease_wait, stop_wait, return_exceptions=True)
            try:
                result = runner_task.result()
            except Exception:  # noqa: BLE001 - native turn failure is reported through cloud fail
                await asyncio.to_thread(self._terminal_mutation, session, attempt, operation="fail", code="harness_failed", message="native harness turn failed")
                return

            async def process_turn(turn_result: HarnessRunResult) -> None:
                # Retain native session/turn even when tool completion omits content;
                # nonce in the final native turn result is an independent receipt basis.
                backend.bind_turn(session_id=turn_result.session_id, turn_id=turn_result.turn_id)
                for fetched in backend.fetched_messages():
                    for event in turn_result.tool_events:
                        nonce = fetched["proof"]["fetch_nonce"]
                        content = fetched["content"]
                        text = str(event.get("text") or "")
                        if nonce in text or (content and content in text):
                            backend.bind_tool_call(
                                session_id=turn_result.session_id,
                                turn_id=turn_result.turn_id,
                                tool_call_id=str(event["tool_call_id"]),
                                message_ids=[fetched["message_id"]],
                            )
                            break
                native = turn_result.native_evidence()
                backend.confirm_receipts(native, session_id=turn_result.session_id)
                for report in grounded_action_events(turn_result.tool_events, backend.fetched_messages()):
                    backend.report_verified_action(
                        report, session_id=turn_result.session_id, turn_id=turn_result.turn_id
                    )

            await process_turn(result)
            wait_deadline = time.monotonic() + 300
            immediate_continuations_done: set[str] = set()
            while True:
                try:
                    await asyncio.to_thread(self._complete_with_durable_key, session, attempt, result.final_text)
                    break
                except RuntimeApiError as error:
                    if error.code != "required_inputs_missing":
                        raise
                    self._retire_stale_completion(attempt.attempt_id)
                    fetched = backend.fetched_messages()
                    explicit_refs = "; ".join(
                        f"message_id={item['message_id']} fetch_nonce={item.get('proof', {}).get('fetch_nonce', '')} "
                        f"content={str(item.get('content') or '')[:2000]!r}"
                        for item in fetched
                    )
                    missing = error.details.get("missing") if isinstance(error.details, dict) else None
                    reasons = {
                        str(entry.get("reason") or "")
                        for entry in (missing or [])
                        if isinstance(entry, dict)
                    }
                    # Align local wait with the server's earliest currently unmet
                    # rule deadline (fallback to earliest missing rule timeout).
                    missing_timeouts = [
                        int(entry.get("timeout_seconds"))
                        for entry in (missing or [])
                        if isinstance(entry, dict)
                        and isinstance(entry.get("timeout_seconds"), int)
                        and int(entry.get("timeout_seconds")) > 0
                    ]
                    server_deadline = (
                        error.details.get("required_input_deadline_at")
                        if isinstance(error.details, dict)
                        else None
                    )
                    if isinstance(server_deadline, (int, float)) and not isinstance(server_deadline, bool):
                        remaining = max(0.0, float(server_deadline) - time.time())
                    else:
                        remaining = float(min(missing_timeouts) if missing_timeouts else 300)
                    wait_deadline = time.monotonic() + remaining
                    needs_action_only = bool(reasons) and reasons.issubset(
                        {"not_acted_on", "causal_action_unsuccessful"}
                    ) and bool(explicit_refs)
                    action_signature = "|".join(
                        sorted(reasons)
                        + sorted({str(item["message_id"]) for item in fetched})
                        + [
                            str(entry.get("marker") or entry.get("from_agent_public_id") or "")
                            for entry in (missing or [])
                            if isinstance(entry, dict)
                        ]
                    )
                    if remaining <= 0 or lease_lost.is_set() or self._stop_event.is_set():
                        return
                    should_run_immediately = (
                        needs_action_only and action_signature not in immediate_continuations_done
                    )
                    if should_run_immediately:
                        immediate_continuations_done.add(action_signature)
                    else:
                        known_ids = {str(item["message_id"]) for item in fetched}
                        if not await self._wait_for_continuation_wake(
                            session=session, attempt=attempt, backend=backend, remaining=remaining,
                            lease_lost=lease_lost, known_message_ids=known_ids,
                        ):
                            return
                        fetched = backend.fetched_messages()
                        explicit_refs = "; ".join(
                            f"message_id={item['message_id']} fetch_nonce={item.get('proof', {}).get('fetch_nonce', '')} "
                            f"content={str(item.get('content') or '')[:2000]!r}"
                            for item in fetched
                        )
                    if lease_lost.is_set() or self._stop_event.is_set():
                        return
                    continuation_prompt = (
                        f"{attempt.context.get('prompt') or ''}\n\n"
                        "Required peer input is still missing. Previously supplied/authorized peer input for this "
                        "same attempt is listed below as stable data (message_id + content + fetch_nonce); use it "
                        "directly if already received, with no need to re-fetch or confirm a second receipt. Check "
                        "your cloud inbox with routine_peer_read or pdo_inbox only for any newly arrived peer "
                        "message, act on the input, and produce a replacement result. Cite the message id or "
                        "marker in your result.\n"
                        f"Previously supplied authorized input: {explicit_refs or 'none fetched yet'}"
                    )
                    continuation = replace(
                        attempt,
                        context={**(attempt.context or {}), "prompt": continuation_prompt},
                    )
                    result = await runner(descriptor, continuation, self.target)
                    await process_turn(result)
        except RuntimeApiError as error:
            if error.code in {"stale_attempt", "run_terminal"}:
                self.state.clear_active_attempt_hint(registration_public_id)
                if session.registration is not None:
                    self.state.clear_operations(
                        scope_kind="registration",
                        scope_key=registration_public_id,
                        operation="claim",
                    )
                return
            raise
        finally:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
            await pipe.close()
