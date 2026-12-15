"""Production provider execution service over the supervised Node runtime."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import secrets
import shutil
import subprocess
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar, cast

from app.provider_connections import ProviderConnection, ProviderConnectionStore
from app.provider_credentials import (
    CredentialBinding,
    CredentialConsumerError,
    CredentialCrypto,
    CredentialRecord,
    ProviderCredentialBroker,
)
from app.provider_execution import (
    ProviderEvent,
    ProviderExecutionError,
    ProviderExecutionService,
    ProviderFinishEvent,
    ProviderMessage,
    ProviderProtocolViolationEvent,
    ProviderReasoningDeltaEvent,
    ProviderSafeErrorEvent,
    ProviderTextDeltaEvent,
    ProviderTurnRequest,
)
from app.provider_resolution import (
    CredentialBrokerAuthorizationToken,
    ResolvedLlmExecutionPlan,
)
from app.schemas.provider_catalog import (
    LlmAdapterDescriptor,
    ReasoningBudgetVariant,
    ReasoningEffortVariant,
    ReasoningToggleVariant,
)
from app.schemas.provider_connections import LlmTarget
from app.runtime.provider_process import ProviderProcessRequest, ProviderProcessSupervisor


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
PROVIDER_RUNTIME_BUNDLE = (
    REPOSITORY_ROOT / "packages" / "provider-runtime" / "dist" / "pdo-provider-runtime.mjs"
)
PROVIDER_RUNTIME_MANIFEST = (
    REPOSITORY_ROOT / "packages" / "provider-runtime" / "dist" / "llm-adapter-manifest.v1.json"
)
PROVIDER_RUNTIME_SOURCE_MANIFEST = (
    REPOSITORY_ROOT / "packages" / "provider-runtime" / "SOURCE_MANIFEST.json"
)
PROVIDER_LLM_CATALOG = (
    REPOSITORY_ROOT / "packages" / "provider-catalog" / "generated" / "llm-catalog.v1.json"
)
PROVIDER_CATALOG_SCHEMA = (
    REPOSITORY_ROOT
    / "packages"
    / "provider-catalog"
    / "generated"
    / "contracts"
    / "provider-catalog.v1.schema.json"
)
PROVIDER_CATALOG_GENERATION_MANIFEST = (
    REPOSITORY_ROOT / "packages" / "provider-catalog" / "generated" / "manifest.json"
)

_CredentialResult = TypeVar("_CredentialResult")

EXPECTED_PROVIDER_SOURCE_MANIFEST_SHA256 = (
    "9a3d7cf895db9ed05b3981570983fc943c9c19f1a10465de89eeb3d4291081a1"
)
EXPECTED_PROVIDER_RUNTIME_MANIFEST_SHA256 = (
    "c1c5218eadd0bc69eed7d48ef7ebf923e4d2e59988d384b8b5e763f9eca663ad"
)
EXPECTED_PROVIDER_RUNTIME_SHA256 = (
    "7a0dcc5a6c7beb01194686ba6eacce88d908426e01923b6d886fe734a0dfa07c"
)
EXPECTED_PROVIDER_CATALOG_SHA256 = (
    "c0549caec76fd5da8eb3eb8359e07ceba17df9a9a7bf7ce635700263218c3741"
)
EXPECTED_PROVIDER_SCHEMA_SHA256 = "38de564f69368496783496a10d772c638879448686466cbda9b6cb8e154e0fad"


class ProviderRuntimeConfigurationError(RuntimeError):
    pass


def _normalized_text_sha256(path: Path) -> str:
    normalized = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ProviderRuntimePreflight:
    available: bool
    reason_code: str | None
    node_executable: Path | None
    runtime_bundle: Path
    runtime_sha256: str | None


@dataclass(frozen=True, slots=True)
class ProviderRuntimeProbeResult:
    passed: bool
    metrics: Mapping[str, int | float | bool]
    safe_error_code: str | None


@dataclass(frozen=True, slots=True)
class _ProducerFailure:
    code: str


_END = object()


def provider_runtime_preflight(
    node_executable: str | Path | None = None,
    runtime_bundle: str | Path = PROVIDER_RUNTIME_BUNDLE,
    runtime_manifest: str | Path = PROVIDER_RUNTIME_MANIFEST,
    source_manifest: str | Path = PROVIDER_RUNTIME_SOURCE_MANIFEST,
    llm_catalog: str | Path = PROVIDER_LLM_CATALOG,
    catalog_schema: str | Path = PROVIDER_CATALOG_SCHEMA,
    catalog_generation_manifest: str | Path = PROVIDER_CATALOG_GENERATION_MANIFEST,
) -> ProviderRuntimePreflight:
    bundle = Path(runtime_bundle).resolve()
    manifest_path = Path(runtime_manifest).resolve()
    source_manifest_path = Path(source_manifest).resolve()
    catalog_path = Path(llm_catalog).resolve()
    schema_path = Path(catalog_schema).resolve()
    generation_manifest_path = Path(catalog_generation_manifest).resolve()
    raw_node = str(node_executable or shutil.which("node") or "").strip()
    if not raw_node:
        return ProviderRuntimePreflight(False, "provider.node_unavailable", None, bundle, None)
    node = Path(raw_node).resolve()
    if not node.is_file():
        return ProviderRuntimePreflight(False, "provider.node_unavailable", node, bundle, None)
    if not bundle.is_file() or not manifest_path.is_file():
        return ProviderRuntimePreflight(
            False, "provider.runtime_artifact_missing", node, bundle, None
        )
    if not source_manifest_path.is_file():
        return ProviderRuntimePreflight(
            False,
            "provider.runtime_source_manifest_missing",
            node,
            bundle,
            None,
        )
    if (
        not catalog_path.is_file()
        or not schema_path.is_file()
        or not generation_manifest_path.is_file()
    ):
        return ProviderRuntimePreflight(
            False, "provider.catalog_artifact_missing", node, bundle, None
        )
    try:
        version = subprocess.run(
            [str(node), "--version"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ProviderRuntimePreflight(False, "provider.node_unavailable", node, bundle, None)
    if version.returncode != 0 or not version.stdout.strip().startswith("v22."):
        return ProviderRuntimePreflight(
            False, "provider.node_version_unsupported", node, bundle, None
        )
    runtime_hash = hashlib.sha256(bundle.read_bytes()).hexdigest()
    source_manifest_hash = _normalized_text_sha256(source_manifest_path)
    runtime_manifest_hash = _normalized_text_sha256(manifest_path)
    catalog_hash = _normalized_text_sha256(catalog_path)
    schema_hash = _normalized_text_sha256(schema_path)
    if source_manifest_hash != EXPECTED_PROVIDER_SOURCE_MANIFEST_SHA256:
        return ProviderRuntimePreflight(
            False,
            "provider.runtime_source_manifest_hash_mismatch",
            node,
            bundle,
            runtime_hash,
        )
    if runtime_manifest_hash != EXPECTED_PROVIDER_RUNTIME_MANIFEST_SHA256:
        return ProviderRuntimePreflight(
            False,
            "provider.runtime_manifest_hash_mismatch",
            node,
            bundle,
            runtime_hash,
        )
    if runtime_hash != EXPECTED_PROVIDER_RUNTIME_SHA256:
        return ProviderRuntimePreflight(
            False,
            "provider.runtime_hash_mismatch",
            node,
            bundle,
            runtime_hash,
        )
    if catalog_hash != EXPECTED_PROVIDER_CATALOG_SHA256:
        return ProviderRuntimePreflight(
            False,
            "provider.catalog_hash_mismatch",
            node,
            bundle,
            runtime_hash,
        )
    if schema_hash != EXPECTED_PROVIDER_SCHEMA_SHA256:
        return ProviderRuntimePreflight(
            False,
            "provider.catalog_schema_hash_mismatch",
            node,
            bundle,
            runtime_hash,
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        adapters = manifest["adapters"]
        declared = {str(adapter["runtime_artifact_sha256"]) for adapter in adapters}
        source = json.loads(source_manifest_path.read_text(encoding="utf-8"))
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        generation = json.loads(generation_manifest_path.read_text(encoding="utf-8"))
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return ProviderRuntimePreflight(
            False, "provider.runtime_manifest_invalid", node, bundle, None
        )
    if not adapters or declared != {runtime_hash}:
        return ProviderRuntimePreflight(
            False, "provider.runtime_hash_mismatch", node, bundle, runtime_hash
        )
    if (
        manifest.get("schema_hash") != schema_hash
        or catalog.get("schema_hash") != schema_hash
        or generation.get("descriptor_schema_hash") != schema_hash
        or generation.get("catalog_sha256") != catalog_hash
    ):
        return ProviderRuntimePreflight(
            False,
            "provider.catalog_manifest_mismatch",
            node,
            bundle,
            runtime_hash,
        )
    if (
        source.get("schema_version") != 1
        or source.get("donor_commit") != "38e10eb1408feb700021b8e8766fb0ab41bf84e2"
        or source.get("license") != "MIT"
        or not isinstance(source.get("rows"), list)
        or len(source["rows"]) != 45
    ):
        return ProviderRuntimePreflight(
            False,
            "provider.runtime_source_manifest_invalid",
            node,
            bundle,
            runtime_hash,
        )
    return ProviderRuntimePreflight(True, None, node, bundle, runtime_hash)


class NodeProviderExecutionService(ProviderExecutionService):
    """Use current encrypted connection state for one exact resolved plan.

    The broker callback remains alive until the child stream terminates.  A
    bounded queue carries only normalized events to the caller, so the
    credential view never leaves the final-use callback.
    """

    def __init__(
        self,
        *,
        crypto: CredentialCrypto,
        connections: ProviderConnectionStore,
        catalog: Any,
        supervisor: ProviderProcessSupervisor,
    ) -> None:
        self._crypto = crypto
        self._connections = connections
        self._catalog = catalog
        self._supervisor = supervisor

    async def with_api_key(
        self,
        plan: ResolvedLlmExecutionPlan,
        consumer: Callable[[str], Awaitable[_CredentialResult]],
    ) -> _CredentialResult:
        """Run one final-use callback without exporting persisted credentials."""

        if not isinstance(
            plan.credential_authorization,
            CredentialBrokerAuthorizationToken,
        ):
            raise ProviderExecutionError("provider.credential_authorization_missing")
        current_record = self._credential_record(plan)
        broker = ProviderCredentialBroker(
            self._crypto,
            lambda public_id: self._load_current_record(plan, public_id),
        )

        async def consume(view) -> _CredentialResult:
            return await consumer(view.require("api_key"))

        try:
            return await broker.with_secret_async(current_record.binding, consume)
        except CredentialConsumerError as error:
            raise ProviderExecutionError("provider.credential_unavailable") from error

    async def stream(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        if not isinstance(
            plan.credential_authorization,
            CredentialBrokerAuthorizationToken,
        ):
            raise ProviderExecutionError("provider.credential_authorization_missing")
        queue: asyncio.Queue[ProviderEvent | _ProducerFailure | object] = asyncio.Queue(maxsize=32)

        async def produce() -> None:
            try:
                current_record = self._credential_record(plan)
                broker = ProviderCredentialBroker(
                    self._crypto,
                    lambda public_id: self._load_current_record(plan, public_id),
                )

                async def consume(view) -> None:
                    request = self._process_request(
                        plan,
                        turn,
                        api_key=view.require("api_key"),
                    )
                    async for event in self._supervisor.stream(request):
                        await queue.put(event)

                await broker.with_secret_async(current_record.binding, consume)
            except asyncio.CancelledError:
                raise
            except CredentialConsumerError:
                await queue.put(_ProducerFailure("provider.credential_unavailable"))
            except ProviderExecutionError as error:
                await queue.put(_ProducerFailure(error.code))
            except BaseException:
                await queue.put(_ProducerFailure("provider.runtime_failed"))
            await queue.put(_END)

        producer = asyncio.create_task(
            produce(),
            name=f"provider-invocation-{turn.invocation_public_id[-12:]}",
        )
        completed = False
        try:
            while True:
                item = await queue.get()
                if item is _END:
                    completed = True
                    break
                if isinstance(item, _ProducerFailure):
                    raise ProviderExecutionError(item.code)
                yield cast(ProviderEvent, item)
        finally:
            if not completed:
                await self._supervisor.cancel(turn.invocation_public_id, "disconnect")
                producer.cancel()
            try:
                await producer
            except asyncio.CancelledError:
                pass

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        mapped = (
            reason
            if reason
            in {
                "disconnect",
                "timeout",
                "shutdown",
                "unsupported_harness_capability",
            }
            else "operator"
        )
        await self._supervisor.cancel(invocation_public_id, mapped)

    async def verify_target(
        self,
        *,
        connection: ProviderConnection,
        descriptor: Any,
        adapter: LlmAdapterDescriptor,
        cancellation: asyncio.Event,
    ) -> ProviderRuntimeProbeResult:
        """Run one operator-requested exact LLM probe before readiness exists.

        The ordinary stream path correctly requires a connected, verified
        resolution plan.  Verification cannot use that path without creating a
        circular precondition, so this method builds a private provisional plan
        from a catalog-validated descriptor and the exact current connection.
        It still uses the same credential broker, Node supervisor, protocol
        validator, endpoint registry, and process cleanup as ordinary execution.
        No response text is retained or returned.
        """

        target = descriptor.target
        if not isinstance(target, LlmTarget) or not isinstance(adapter, LlmAdapterDescriptor):
            return ProviderRuntimeProbeResult(False, {}, "provider.verification_target_invalid")
        if connection.provider_id != target.provider_id:
            return ProviderRuntimeProbeResult(False, {}, "provider.connection_target_mismatch")
        if connection.connection_kind != "api" or not connection.endpoint_profile_id:
            return ProviderRuntimeProbeResult(False, {}, "provider.connection_kind_unsupported")
        if cancellation.is_set():
            return ProviderRuntimeProbeResult(False, {}, "provider.action_cancelled")

        invocation_id = f"provider-verification-{secrets.token_hex(12)}"
        plan = ResolvedLlmExecutionPlan(
            organization_id=connection.organization_id,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            target=target,
            target_fingerprint=descriptor.target_fingerprint,
            catalog_composition_revision=self._catalog.composition_revision(),
            descriptor_revision=descriptor.component_revision,
            adapter_id=adapter.adapter_id,
            adapter_hash=adapter.runtime_artifact_sha256,
            runtime_revision=adapter.runtime_revision,
            runtime_profile_id=None,
            endpoint_profile_id=connection.endpoint_profile_id,
            auth_kind=connection.connection_kind,
            readiness_verification_public_id="provider-verification-pending",
            purpose="agent.invoke",
            harness_id="provider-chat",
            credential_authorization=CredentialBrokerAuthorizationToken(invocation_id),
        )
        turn = ProviderTurnRequest(
            invocation_public_id=invocation_id,
            messages=(
                ProviderMessage(
                    role="user",
                    content="Reply with the single word OK.",
                ),
            ),
            # Reasoning targets may consume output tokens before returning text.
            max_output_tokens=512,
        )
        started = time.perf_counter()
        first_output_ms: float | None = None
        chunk_count = 0
        terminal_completed = False
        safe_error_code: str | None = None

        try:
            record = self._probe_credential_record(connection, target)
            broker = ProviderCredentialBroker(
                self._crypto,
                lambda public_id: self._load_probe_record(connection, target, public_id),
            )

            async def consume(view) -> None:
                nonlocal chunk_count, first_output_ms, safe_error_code, terminal_completed
                request = self._process_request(plan, turn, api_key=view.require("api_key"))

                async def cancel_when_requested() -> None:
                    await cancellation.wait()
                    await self._supervisor.cancel(invocation_id, "operator")

                cancel_task = asyncio.create_task(
                    cancel_when_requested(),
                    name=f"provider-verification-cancel:{invocation_id}",
                )
                try:
                    async for event in self._supervisor.stream(request):
                        if isinstance(event, ProviderTextDeltaEvent | ProviderReasoningDeltaEvent):
                            chunk_count += 1
                            if first_output_ms is None:
                                first_output_ms = (time.perf_counter() - started) * 1000
                        elif isinstance(event, ProviderSafeErrorEvent):
                            safe_error_code = event.code
                        elif isinstance(event, ProviderProtocolViolationEvent):
                            safe_error_code = event.code
                        elif isinstance(event, ProviderFinishEvent):
                            if event.reason in {"completed", "length"}:
                                terminal_completed = True
                            elif event.reason == "cancelled":
                                safe_error_code = "provider.action_cancelled"
                except ProviderExecutionError as error:
                    safe_error_code = error.code
                except Exception:
                    safe_error_code = "provider.runtime_failed"
                finally:
                    cancel_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await cancel_task

            await broker.with_secret_async(record.binding, consume)
        except CredentialConsumerError:
            safe_error_code = "provider.credential_unavailable"
        except Exception:
            safe_error_code = "provider.runtime_failed"

        elapsed_ms = (time.perf_counter() - started) * 1000
        if cancellation.is_set():
            return ProviderRuntimeProbeResult(False, {}, "provider.action_cancelled")
        passed = terminal_completed and chunk_count > 0 and safe_error_code is None
        if not passed and safe_error_code is None:
            safe_error_code = "provider.verification_empty_stream"
        metrics: dict[str, int | float | bool] = {
            "end_to_end_latency_ms": round(elapsed_ms, 3),
            "stream_chunk_count": chunk_count,
        }
        if first_output_ms is not None:
            metrics["first_token_latency_ms"] = round(first_output_ms, 3)
        return ProviderRuntimeProbeResult(passed, metrics, safe_error_code)

    async def verify_voice_target(
        self,
        *,
        connection: ProviderConnection,
        descriptor: Any,
        adapter: LlmAdapterDescriptor,
        cancellation: asyncio.Event,
    ) -> ProviderRuntimeProbeResult:
        """Run two bounded in-memory turns plus one cancellation acknowledgement."""

        target = descriptor.target
        if not isinstance(target, LlmTarget) or not isinstance(adapter, LlmAdapterDescriptor):
            return ProviderRuntimeProbeResult(False, {}, "provider.verification_target_invalid")
        if connection.provider_id != target.provider_id:
            return ProviderRuntimeProbeResult(False, {}, "provider.connection_target_mismatch")
        if connection.connection_kind != "api" or not connection.endpoint_profile_id:
            return ProviderRuntimeProbeResult(False, {}, "provider.connection_kind_unsupported")
        if cancellation.is_set():
            return ProviderRuntimeProbeResult(False, {}, "provider.action_cancelled")

        run_nonce = secrets.token_hex(12)
        plan = ResolvedLlmExecutionPlan(
            organization_id=connection.organization_id,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            target=target,
            target_fingerprint=descriptor.target_fingerprint,
            catalog_composition_revision=self._catalog.composition_revision(),
            descriptor_revision=descriptor.component_revision,
            adapter_id=adapter.adapter_id,
            adapter_hash=adapter.runtime_artifact_sha256,
            runtime_revision=adapter.runtime_revision,
            runtime_profile_id=None,
            endpoint_profile_id=connection.endpoint_profile_id,
            auth_kind=connection.connection_kind,
            readiness_verification_public_id="provider-attended-verification-pending",
            purpose="voice.execute",
            harness_id="provider-chat",
            credential_authorization=CredentialBrokerAuthorizationToken(run_nonce),
        )
        started = time.perf_counter()
        first_output_values: list[float] = []
        chunk_count = 0
        affinity_turns = 0
        cancellation_latency_ms: float | None = None
        cancellation_acknowledged = False
        safe_error_code: str | None = None

        try:
            record = self._probe_credential_record(connection, target)
            broker = ProviderCredentialBroker(
                self._crypto,
                lambda public_id: self._load_probe_record(connection, target, public_id),
            )

            async def consume(view) -> None:
                nonlocal affinity_turns
                nonlocal cancellation_acknowledged
                nonlocal cancellation_latency_ms
                nonlocal chunk_count
                nonlocal safe_error_code

                api_key = view.require("api_key")
                history: list[ProviderMessage] = [
                    ProviderMessage(role="user", content="Reply with the single word OK."),
                ]
                try:
                    for turn_index in range(2):
                        if cancellation.is_set():
                            safe_error_code = "provider.action_cancelled"
                            return
                        invocation_id = f"provider-attended-{run_nonce}-{turn_index + 1}"
                        turn = ProviderTurnRequest(
                            invocation_public_id=invocation_id,
                            messages=tuple(history),
                            max_output_tokens=8,
                        )
                        request = self._process_request(plan, turn, api_key=api_key)
                        turn_started = time.perf_counter()
                        first_output_ms: float | None = None
                        terminal_completed = False
                        captured: list[str] = []

                        async def cancel_when_requested() -> None:
                            await cancellation.wait()
                            await self._supervisor.cancel(invocation_id, "operator")

                        operator_cancel = asyncio.create_task(
                            cancel_when_requested(),
                            name=f"provider-attended-operator-cancel:{invocation_id}",
                        )
                        try:
                            async for event in self._supervisor.stream(request):
                                if isinstance(
                                    event,
                                    ProviderTextDeltaEvent | ProviderReasoningDeltaEvent,
                                ):
                                    chunk_count += 1
                                    if first_output_ms is None:
                                        first_output_ms = (
                                            time.perf_counter() - turn_started
                                        ) * 1000
                                    if isinstance(event, ProviderTextDeltaEvent):
                                        remaining = 256 - sum(len(item) for item in captured)
                                        if remaining > 0:
                                            captured.append(event.text[:remaining])
                                elif isinstance(event, ProviderSafeErrorEvent):
                                    safe_error_code = event.code
                                elif isinstance(event, ProviderProtocolViolationEvent):
                                    safe_error_code = event.code
                                elif isinstance(event, ProviderFinishEvent):
                                    terminal_completed = event.reason in {"completed", "length"}
                                    if event.reason == "cancelled":
                                        safe_error_code = "provider.action_cancelled"
                        finally:
                            operator_cancel.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await operator_cancel
                        if cancellation.is_set():
                            safe_error_code = "provider.action_cancelled"
                            return
                        if (
                            not terminal_completed
                            or first_output_ms is None
                            or not captured
                            or safe_error_code is not None
                        ):
                            safe_error_code = safe_error_code or "provider.verification_empty_stream"
                            return
                        first_output_values.append(first_output_ms)
                        affinity_turns += 1
                        if turn_index == 0:
                            response = "".join(captured)
                            history.extend(
                                (
                                    ProviderMessage(role="assistant", content=response),
                                    ProviderMessage(
                                        role="user",
                                        content="Reply with the single word OK again.",
                                    ),
                                )
                            )
                            response = ""
                        captured.clear()

                    invocation_id = f"provider-attended-{run_nonce}-cancel"
                    cancel_turn = ProviderTurnRequest(
                        invocation_public_id=invocation_id,
                        messages=(
                            ProviderMessage(
                                role="user",
                                content="Count from one to one hundred, one number per line.",
                            ),
                        ),
                        max_output_tokens=64,
                    )
                    request = self._process_request(plan, cancel_turn, api_key=api_key)
                    cancel_started: float | None = None
                    cancel_task: asyncio.Task[None] | None = None
                    try:
                        async for event in self._supervisor.stream(request):
                            if event.type == "ready" and cancel_task is None:
                                cancel_started = time.perf_counter()
                                cancel_task = asyncio.create_task(
                                    self._supervisor.cancel(invocation_id, "operator"),
                                    name=f"provider-attended-cancel:{invocation_id}",
                                )
                            elif isinstance(event, ProviderFinishEvent):
                                cancellation_acknowledged = event.reason == "cancelled"
                    finally:
                        if cancel_task is not None:
                            await cancel_task
                            assert cancel_started is not None
                            cancellation_latency_ms = (
                                time.perf_counter() - cancel_started
                            ) * 1000
                    if cancel_task is None or not cancellation_acknowledged:
                        safe_error_code = "provider.cancellation_not_acknowledged"
                finally:
                    api_key = ""

            await broker.with_secret_async(record.binding, consume)
        except CredentialConsumerError:
            safe_error_code = "provider.credential_unavailable"
        except asyncio.CancelledError:
            raise
        except Exception:
            safe_error_code = "provider.runtime_failed"

        if cancellation.is_set():
            return ProviderRuntimeProbeResult(False, {}, "provider.action_cancelled")
        cleanup_ok = not any(
            invocation_id.startswith(f"provider-attended-{run_nonce}")
            for invocation_id in await self._supervisor.active_invocation_ids()
        )
        first_output_ms = max(first_output_values, default=0.0)
        elapsed_ms = (time.perf_counter() - started) * 1000
        passed = bool(
            safe_error_code is None
            and affinity_turns == 2
            and first_output_ms > 0
            and first_output_ms <= 3_000
            and cancellation_acknowledged
            and cancellation_latency_ms is not None
            and cancellation_latency_ms <= 1_000
            and cleanup_ok
        )
        if not passed and safe_error_code is None:
            safe_error_code = "provider.attended_threshold_failed"
        return ProviderRuntimeProbeResult(
            passed,
            {
                "first_token_latency_ms": round(first_output_ms, 3),
                "end_to_end_latency_ms": round(elapsed_ms, 3),
                "cancellation_latency_ms": round(cancellation_latency_ms or 0.0, 3),
                "stream_chunk_count": chunk_count,
                "session_affinity_ok": affinity_turns == 2,
                "session_affinity_turns": affinity_turns,
                "cleanup_ok": cleanup_ok,
            },
            safe_error_code,
        )

    async def shutdown(self) -> None:
        await self._supervisor.shutdown()

    def _load_current_record(
        self,
        plan: ResolvedLlmExecutionPlan,
        public_id: str,
    ) -> CredentialRecord:
        if public_id != plan.connection_public_id:
            raise LookupError("provider connection is unavailable")
        return self._credential_record(plan)

    def _load_probe_record(
        self,
        expected: ProviderConnection,
        target: LlmTarget,
        public_id: str,
    ) -> CredentialRecord:
        if public_id != expected.public_id:
            raise LookupError("provider connection is unavailable")
        current = self._connections.get(expected.organization_id, expected.public_id)
        if current is None or current.version != expected.version:
            raise LookupError("provider connection is unavailable")
        return self._probe_credential_record(current, target)

    def _probe_credential_record(
        self,
        connection: ProviderConnection,
        target: LlmTarget,
    ) -> CredentialRecord:
        if (
            connection.provider_id != target.provider_id
            or target.capability not in connection.capabilities
            or connection.connection_kind != "api"
            or connection.status not in {"disconnected", "connected", "error"}
            or not connection.enabled
            or not connection.secret_present
        ):
            raise ProviderExecutionError("provider.connection_stale")
        facts = self._catalog.connection_facts(connection.provider_id)
        auth = facts.auth_methods.get(connection.auth_method_id) if facts is not None else None
        schema = auth.credential_schema if auth is not None else None
        stored = self._connections.load_secret_envelope(
            connection.organization_id,
            connection.public_id,
        )
        if schema is None or stored is None:
            raise ProviderExecutionError("provider.credential_unavailable")
        binding = CredentialBinding(
            connection_public_id=connection.public_id,
            organization_id=connection.organization_id,
            provider_id=connection.provider_id,
            auth_method_id=connection.auth_method_id,
            credential_schema_id=schema.schema_id,
            credential_schema_version=schema.version,
            connection_version=connection.version,
            capability=target.capability,
            adapter_id="credential-envelope",
        )
        return CredentialRecord(binding=binding, schema=schema, envelope=stored.envelope)

    def _credential_record(self, plan: ResolvedLlmExecutionPlan) -> CredentialRecord:
        connection = self._connections.get(
            plan.organization_id,
            plan.connection_public_id,
        )
        self._validate_current_connection(plan, connection)
        assert connection is not None
        facts = self._catalog.connection_facts(connection.provider_id)
        auth = facts.auth_methods.get(connection.auth_method_id) if facts is not None else None
        schema = auth.credential_schema if auth is not None else None
        stored = self._connections.load_secret_envelope(
            plan.organization_id,
            plan.connection_public_id,
        )
        if schema is None or stored is None:
            raise ProviderExecutionError("provider.credential_unavailable")
        binding = CredentialBinding(
            connection_public_id=connection.public_id,
            organization_id=connection.organization_id,
            provider_id=connection.provider_id,
            auth_method_id=connection.auth_method_id,
            credential_schema_id=schema.schema_id,
            credential_schema_version=schema.version,
            connection_version=connection.version,
            capability=sorted(connection.capabilities)[0],
            adapter_id="credential-envelope",
        )
        return CredentialRecord(binding=binding, schema=schema, envelope=stored.envelope)

    @staticmethod
    def _validate_current_connection(
        plan: ResolvedLlmExecutionPlan,
        connection: ProviderConnection | None,
    ) -> None:
        if (
            connection is None
            or connection.organization_id != plan.organization_id
            or connection.public_id != plan.connection_public_id
            or connection.version != plan.connection_version
            or connection.provider_id != plan.target.provider_id
            or connection.endpoint_profile_id != plan.endpoint_profile_id
            or connection.connection_kind != "api"
            or connection.status != "connected"
            or not connection.enabled
            or not connection.secret_present
        ):
            raise ProviderExecutionError("provider.connection_stale")

    def _process_request(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
        *,
        api_key: str,
    ) -> ProviderProcessRequest:
        if plan.endpoint_profile_id is None:
            raise ProviderExecutionError("provider.endpoint_profile_missing")
        return ProviderProcessRequest(
            invocation_public_id=turn.invocation_public_id,
            adapter_id=plan.adapter_id,
            provider_id=plan.target.provider_id,
            model_id=plan.target.model_id,
            endpoint_profile_id=plan.endpoint_profile_id,
            api_key=api_key,
            messages=tuple(
                {"role": message.role, "content": message.content} for message in turn.messages
            ),
            max_output_tokens=turn.max_output_tokens,
            variant=self._variant(plan),
            adapter_hash=plan.adapter_hash,
            connection_kind=plan.auth_kind,
            connection_version=plan.connection_version,
            runtime_revision=plan.runtime_revision,
        )

    def _variant(self, plan: ResolvedLlmExecutionPlan) -> Mapping[str, object] | None:
        if plan.target.variant_id is None:
            return None
        model = self._catalog.get_llm_model(
            plan.target.provider_id,
            plan.target.model_id,
        )
        variant = next(
            (item for item in model.variants if item.variant_id == plan.target.variant_id),
            None,
        )
        if isinstance(variant, ReasoningEffortVariant):
            if variant.effort == "default":
                return None
            return {"kind": "reasoning_effort", "effort": variant.effort}
        if isinstance(variant, ReasoningToggleVariant):
            return {"kind": "reasoning_toggle", "enabled": variant.enabled}
        if isinstance(variant, ReasoningBudgetVariant):
            minimum = variant.minimum_tokens
            maximum = variant.maximum_tokens
            if minimum is not None and minimum > 0:
                budget = minimum
            elif maximum is not None and maximum > 0:
                budget = min(maximum, 4096)
            else:
                raise ProviderExecutionError("provider.variant_invalid")
            return {"kind": "reasoning_budget", "budget_tokens": budget}
        raise ProviderExecutionError("provider.variant_invalid")


def create_node_provider_execution_service(
    *,
    crypto: CredentialCrypto,
    connections: ProviderConnectionStore,
    catalog: Any,
    node_executable: str | Path | None = None,
    runtime_bundle: str | Path = PROVIDER_RUNTIME_BUNDLE,
    runtime_manifest: str | Path = PROVIDER_RUNTIME_MANIFEST,
    timeout_seconds: float = 120.0,
    extra_env: Mapping[str, str] | None = None,
) -> NodeProviderExecutionService:
    preflight = provider_runtime_preflight(
        node_executable=node_executable,
        runtime_bundle=runtime_bundle,
        runtime_manifest=runtime_manifest,
    )
    if not preflight.available or preflight.node_executable is None:
        raise ProviderRuntimeConfigurationError(
            preflight.reason_code or "provider.runtime_unavailable"
        )
    supervisor = ProviderProcessSupervisor(
        node_executable=preflight.node_executable,
        runtime_bundle=preflight.runtime_bundle,
        timeout_seconds=timeout_seconds,
        extra_env=extra_env,
    )
    return NodeProviderExecutionService(
        crypto=crypto,
        connections=connections,
        catalog=catalog,
        supervisor=supervisor,
    )
