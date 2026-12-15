"""Event-driven provider connection action persistence and owned execution."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import math
import secrets
import threading
from typing import Literal, Protocol

from app.provider_catalog import (
    CatalogAdapterSelectionError,
    CatalogTargetDescriptor,
    CatalogTargetNotFoundError,
    ProviderCatalogService,
    select_catalog_adapter,
)
from app.provider_connections import (
    ProviderConnection,
    ProviderConnectionService,
    ProviderConnectionStore,
    ProviderConnectionUnavailableError,
    ProviderConnectionVersionError,
)
from app.provider_resolution import policy_revision
from app.provider_target_policies import ProviderTargetPolicyStore
from app.provider_verification import (
    ProviderVerificationService,
    ReadinessContext,
    TrustedVerificationResult,
    VerificationValidationError,
)
from app.schemas.provider_connections import (
    CatalogTarget,
    ProviderConnectionActionCancel,
    ProviderConnectionActionCreate,
    target_fingerprint,
)
from app.schemas.provider_catalog import RuntimeAdapterDescriptor
from app.voice_verification import VoiceVerificationProducer


ACTIVE_STATUSES = frozenset({"accepted", "running", "awaiting_user"})
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
EVENT_TO_STATUS = {
    "accepted": "accepted",
    "started": "running",
    "awaiting_user": "awaiting_user",
    "progress": None,
    "cancel_requested": None,
    "succeeded": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}
_FORBIDDEN_PAYLOAD_FRAGMENTS = (
    "token",
    "secret",
    "credential",
    "password",
    "authorization",
    "oauth",
    "device_code",
    "url",
    "prompt",
    "completion",
)
_ALLOWED_PAYLOAD_KEYS = frozenset(
    {
        "phase",
        "percent",
        "reason_code",
        "result_code",
        "instruction_code",
        "elapsed_ms",
        "attempt",
    }
)


class ProviderActionNotFoundError(LookupError):
    pass


class ActiveProviderActionError(RuntimeError):
    pass


class ActionVersionError(RuntimeError):
    def __init__(self, current_version: int | None):
        super().__init__("provider action version is stale")
        self.current_version = current_version


class ActionPayloadError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ProviderConnectionAction:
    public_id: str
    organization_id: str
    connection_public_id: str
    accepted_connection_version: int
    version: int
    action: Literal["login", "logout", "verify"]
    capability: str | None
    target: CatalogTarget | None
    target_fingerprint: str | None
    verification_kind: str | None
    status: str
    runtime_revision: str
    policy_revision: str
    failure_code: str | None
    cancel_requested: bool
    actor_user_id: str
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ProviderConnectionActionEvent:
    action_public_id: str
    sequence: int
    action_version: int
    event_type: str
    payload: Mapping[str, str | int | float | bool]
    created_at: datetime


class ProviderActionStore(Protocol):
    def create(self, action: ProviderConnectionAction) -> ProviderConnectionAction: ...

    def get(self, organization_id: str, public_id: str) -> ProviderConnectionAction | None: ...

    def transition(
        self,
        organization_id: str,
        action: ProviderConnectionAction,
        event: ProviderConnectionActionEvent,
        *,
        expected_version: int,
    ) -> ProviderConnectionActionEvent: ...

    def events_after(
        self,
        organization_id: str,
        action_public_id: str,
        after_sequence: int,
    ) -> tuple[ProviderConnectionActionEvent, ...]: ...

    def active(self) -> tuple[ProviderConnectionAction, ...]: ...


class InMemoryProviderActionStore:
    """Deterministic fixture store; SQLAlchemy is production authority."""

    def __init__(self) -> None:
        self._actions: dict[str, ProviderConnectionAction] = {}
        self._events: dict[str, list[ProviderConnectionActionEvent]] = {}
        self._lock = threading.RLock()

    def create(self, action: ProviderConnectionAction) -> ProviderConnectionAction:
        with self._lock:
            if any(
                existing.connection_public_id == action.connection_public_id
                and existing.status in ACTIVE_STATUSES
                for existing in self._actions.values()
            ):
                raise ActiveProviderActionError("connection already has an active action")
            self._actions[action.public_id] = action
            self._events[action.public_id] = []
            return action

    def get(self, organization_id: str, public_id: str) -> ProviderConnectionAction | None:
        with self._lock:
            action = self._actions.get(public_id)
            if action is None or action.organization_id != organization_id:
                return None
            return action

    def transition(
        self,
        organization_id: str,
        action: ProviderConnectionAction,
        event: ProviderConnectionActionEvent,
        *,
        expected_version: int,
    ) -> ProviderConnectionActionEvent:
        with self._lock:
            current = self._actions.get(event.action_public_id)
            if current is None or current.organization_id != organization_id:
                raise ProviderActionNotFoundError("provider action is unavailable")
            events = self._events[event.action_public_id]
            if current.version != expected_version:
                raise ActionVersionError(current.version)
            if event.sequence != len(events) + 1:
                raise ActionVersionError(current.version)
            self._actions[action.public_id] = action
            events.append(event)
            return event

    def events_after(
        self,
        organization_id: str,
        action_public_id: str,
        after_sequence: int,
    ) -> tuple[ProviderConnectionActionEvent, ...]:
        with self._lock:
            action = self._actions.get(action_public_id)
            if action is None or action.organization_id != organization_id:
                raise ProviderActionNotFoundError("provider action is unavailable")
            return tuple(
                event for event in self._events[action_public_id] if event.sequence > after_sequence
            )

    def active(self) -> tuple[ProviderConnectionAction, ...]:
        with self._lock:
            return tuple(
                action for action in self._actions.values() if action.status in ACTIVE_STATUSES
            )


ActionEmitter = Callable[[str, Mapping[str, object]], Awaitable[ProviderConnectionActionEvent]]
ActionRunner = Callable[
    [ProviderConnectionAction, ActionEmitter, asyncio.Event],
    Awaitable[None],
]


@dataclass(frozen=True, slots=True)
class TargetProbeRequest:
    connection: ProviderConnection
    descriptor: CatalogTargetDescriptor
    adapter: RuntimeAdapterDescriptor
    verification_kind: Literal["runtime", "voice"]


@dataclass(frozen=True, slots=True)
class TargetProbeResult:
    passed: bool
    metrics: Mapping[str, int | float | bool]
    safe_error_code: str | None


TargetProbe = Callable[
    [TargetProbeRequest, asyncio.Event],
    Awaitable[TargetProbeResult],
]


class ProviderTargetVerificationActionRunner:
    """Join one exact action to current connection, policy, probe, and evidence.

    This runner is the only transition from a configured connection to trusted
    readiness.  It never receives credential values; the injected finite probe
    owns final-boundary credential access.  Login/logout remain delegated to
    the provider-owned subscription runner.
    """

    VERIFIER_VERSION = "pdo-provider-target-verifier-v1"

    def __init__(
        self,
        *,
        connections: ProviderConnectionStore,
        connection_service: ProviderConnectionService,
        catalog: ProviderCatalogService,
        policies: ProviderTargetPolicyStore,
        verifications: ProviderVerificationService,
        voice_verification: VoiceVerificationProducer,
        probe: TargetProbe,
        subscription_runner: ActionRunner | None = None,
    ) -> None:
        self._connections = connections
        self._connection_service = connection_service
        self._catalog = catalog
        self._policies = policies
        self._verifications = verifications
        self._voice_verification = voice_verification
        self._probe = probe
        self._subscription_runner = subscription_runner

    async def __call__(
        self,
        action: ProviderConnectionAction,
        emit: ActionEmitter,
        cancelled: asyncio.Event,
    ) -> None:
        from app.provider_observability import (
            add_provider_counter,
            emit_provider_record,
            provider_span,
            set_provider_span_result,
        )

        connection = self._connections.get(
            action.organization_id,
            action.connection_public_id,
        )
        target = action.target
        provider_id = (
            target.provider_id
            if target is not None
            else (connection.provider_id if connection is not None else None)
        )
        capability = action.capability
        trace_attrs: dict[str, object] = {"provider.phase": action.action}
        metric_base: dict[str, object] = {}
        if provider_id:
            trace_attrs["provider.provider_id"] = provider_id
            metric_base["provider.provider_id"] = provider_id
        if capability:
            trace_attrs["provider.capability"] = capability
            metric_base["provider.capability"] = capability
        if connection is not None:
            trace_attrs["provider.connection_kind"] = connection.connection_kind
            trace_attrs["provider.connection_revision_present"] = True
            trace_attrs["provider.transport"] = connection.connection_kind
            metric_base["provider.transport"] = connection.connection_kind
        if target is not None:
            for source, destination in (
                ("service_id", "provider.service_id"),
                ("model_id", "provider.model_id"),
                ("variant_id", "provider.variant_id"),
                ("voice_id", "provider.voice_id"),
            ):
                value = getattr(target, source, None)
                if value:
                    trace_attrs[destination] = str(value)
            service_id = getattr(target, "service_id", None)
            if service_id:
                metric_base["provider.service_id"] = str(service_id)

        span_name = (
            "provider.verification.run"
            if action.action == "verify"
            else "provider.subscription.action"
        )
        terminal_recorded = False
        with provider_span(span_name, trace_attrs) as span:

            def record_terminal(result: str, reason_code: str | None = None) -> None:
                nonlocal terminal_recorded
                if terminal_recorded:
                    return
                terminal_recorded = True
                set_provider_span_result(span, result=result, reason_code=reason_code)
                metric_attrs = {**metric_base, "provider.result": result}
                if reason_code is not None:
                    metric_attrs["provider.reason_code"] = reason_code
                if action.action == "verify":
                    add_provider_counter(
                        "pdo.provider.verifications",
                        attrs=metric_attrs,
                    )
                else:
                    record_attrs = {
                        **trace_attrs,
                        "provider.result": result,
                    }
                    if reason_code is not None:
                        record_attrs["provider.reason_code"] = reason_code
                    emit_provider_record(
                        "provider.subscription.action_terminal",
                        record_attrs,
                    )

            async def observed_emit(
                event_type: str,
                payload: Mapping[str, object],
            ) -> ProviderConnectionActionEvent:
                event = await emit(event_type, payload)
                if event.event_type in TERMINAL_STATUSES:
                    reason = event.payload.get("reason_code")
                    record_terminal(
                        event.event_type,
                        str(reason) if reason is not None else None,
                    )
                return event

            try:
                await self._run_unobserved(action, observed_emit, cancelled)
            except asyncio.CancelledError:
                record_terminal("cancelled", "provider.action_cancelled")
                raise
            except BaseException:
                record_terminal("failed", "provider.action_failed")
                raise
            if not terminal_recorded:
                record_terminal("failed", "provider.action_terminal_missing")

    async def _run_unobserved(
        self,
        action: ProviderConnectionAction,
        emit: ActionEmitter,
        cancelled: asyncio.Event,
    ) -> None:
        if action.action != "verify":
            if self._subscription_runner is None:
                await emit("failed", {"reason_code": "provider.action_unsupported"})
                return

            async def emit_subscription_result(
                event_type: str,
                payload: Mapping[str, object],
            ) -> ProviderConnectionActionEvent:
                if event_type == "succeeded":
                    current = self._connections.get(
                        action.organization_id,
                        action.connection_public_id,
                    )
                    if current is None:
                        return await emit(
                            "failed",
                            {"reason_code": "provider.subscription_connection_stale"},
                        )
                    try:
                        if action.action == "login":
                            self._connection_service.record_connectivity_check(
                                organization_id=action.organization_id,
                                actor_user_id=action.actor_user_id,
                                actor_role="owner",
                                public_id=current.public_id,
                                expected_version=current.version,
                                passed=True,
                                safe_error_code=None,
                            )
                        elif action.action == "logout":
                            self._connection_service.record_disconnected(
                                organization_id=action.organization_id,
                                actor_user_id=action.actor_user_id,
                                actor_role="owner",
                                public_id=current.public_id,
                                expected_version=current.version,
                            )
                    except (
                        ProviderConnectionUnavailableError,
                        ProviderConnectionVersionError,
                        ValueError,
                    ):
                        return await emit(
                            "failed",
                            {"reason_code": "provider.subscription_connection_stale"},
                        )
                return await emit(event_type, payload)

            await self._subscription_runner(action, emit_subscription_result, cancelled)
            return
        await self._verify(action, emit, cancelled)

    async def _verify(
        self,
        action: ProviderConnectionAction,
        emit: ActionEmitter,
        cancelled: asyncio.Event,
    ) -> None:
        if (
            action.target is None
            or action.capability is None
            or action.verification_kind not in {"runtime", "voice"}
            or action.target.capability != action.capability
        ):
            await emit("failed", {"reason_code": "provider.verification_request_invalid"})
            return
        connection = self._connections.get(
            action.organization_id,
            action.connection_public_id,
        )
        if (
            connection is None
            or connection.organization_id != action.organization_id
            or connection.version != action.accepted_connection_version
        ):
            await emit("failed", {"reason_code": "provider.connection_stale"})
            return
        if not connection.enabled:
            await emit("failed", {"reason_code": "provider.connection_disabled"})
            return
        if connection.provider_id != action.target.provider_id:
            await emit("failed", {"reason_code": "provider.connection_target_mismatch"})
            return
        if action.capability not in connection.capabilities:
            await emit("failed", {"reason_code": "provider.connection_capability_mismatch"})
            return
        if connection.connection_kind in {"api", "gateway"} and not connection.secret_present:
            await emit("failed", {"reason_code": "provider.credential_unavailable"})
            return

        try:
            descriptor = self._catalog.get_target(action.target)
        except CatalogTargetNotFoundError:
            await emit("failed", {"reason_code": "provider.target_not_cataloged"})
            return
        if not descriptor.adapters or not descriptor.packaged:
            await emit("failed", {"reason_code": "provider.target_not_packaged"})
            return
        try:
            adapter = select_catalog_adapter(
                descriptor,
                connection_kind=connection.connection_kind,
                auth_method_id=connection.auth_method_id,
                endpoint_profile_id=connection.endpoint_profile_id,
                runtime_profile_id=connection.runtime_profile_id,
            )
        except CatalogAdapterSelectionError as error:
            await emit("failed", {"reason_code": error.code})
            return
        policy = self._policies.get(action.organization_id, descriptor.target_fingerprint)
        if (
            policy is None
            or not policy.enabled
            or policy.composition_revision != self._catalog.composition_revision()
            or policy.component_revision != descriptor.component_revision
            or action.policy_revision != policy_revision(policy)
        ):
            await emit("failed", {"reason_code": "provider.target_policy_stale"})
            return
        if action.runtime_revision != adapter.runtime_revision:
            await emit("failed", {"reason_code": "provider.runtime_revision_stale"})
            return

        pre_context = self._readiness_context(connection, descriptor, policy, adapter)
        if action.verification_kind == "voice":
            current = self._verifications.current(pre_context)
            if not current.runtime_verified:
                await emit("failed", {"reason_code": "provider.runtime_verification_required"})
                return
        if cancelled.is_set():
            await emit("cancelled", {"reason_code": "provider.action_cancelled"})
            return
        await emit("started", {"phase": f"verify_{action.verification_kind}"})
        try:
            result = await self._probe(
                TargetProbeRequest(
                    connection=connection,
                    descriptor=descriptor,
                    adapter=adapter,
                    verification_kind=action.verification_kind,
                ),
                cancelled,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            result = TargetProbeResult(
                passed=False,
                metrics={},
                safe_error_code="provider.verification_probe_failed",
            )
        if cancelled.is_set():
            await emit("cancelled", {"reason_code": "provider.action_cancelled"})
            return
        if result.passed != (result.safe_error_code is None):
            result = TargetProbeResult(
                passed=False,
                metrics={},
                safe_error_code="provider.verification_result_invalid",
            )
        if not result.passed and result.safe_error_code == "voice.runtime_cleanup_failed":
            await emit("failed", {"reason_code": "voice.runtime_cleanup_failed"})
            return

        try:
            # A successful finite probe is the owned transition from a
            # configured connection to ``connected``.  A failed first probe
            # may leave a bounded onboarding error.  Once the connection is
            # connected, however, an exact-target or attended-media failure is
            # target evidence, not proof that every capability on the shared
            # connection is offline.  Preserve the connection revision so a
            # failed voice check cannot erase otherwise-current runtime
            # evidence.
            checked = connection
            if result.passed or connection.status != "connected":
                checked = self._connection_service.record_connectivity_check(
                    organization_id=action.organization_id,
                    actor_user_id=action.actor_user_id,
                    actor_role="owner",
                    public_id=connection.public_id,
                    expected_version=connection.version,
                    passed=result.passed,
                    safe_error_code=result.safe_error_code,
                )
        except (ProviderConnectionUnavailableError, ProviderConnectionVersionError, ValueError):
            await emit("failed", {"reason_code": "provider.connection_stale"})
            return

        context = self._readiness_context(checked, descriptor, policy, adapter)
        try:
            if action.verification_kind == "voice":
                readiness = await self._voice_verification.verify(
                    context=context,
                    actor_user_id=action.actor_user_id,
                    probe=lambda: self._voice_result(result),
                )
                verified = readiness.voice_verified
            else:
                readiness = self._verifications.record(
                    TrustedVerificationResult.create(
                        context=context,
                        verification_kind="runtime",
                        passed=result.passed,
                        prerequisites=self._prerequisites(context),
                        metrics=result.metrics,
                        safe_error_code=result.safe_error_code,
                        verifier_version=self.VERIFIER_VERSION,
                        actor_user_id=action.actor_user_id,
                    )
                )
                verified = readiness.runtime_verified
        except (VerificationValidationError, ValueError):
            await emit("failed", {"reason_code": "provider.verification_evidence_invalid"})
            return
        if not result.passed or not verified:
            await emit(
                "failed",
                {"reason_code": result.safe_error_code or "provider.verification_failed"},
            )
            return
        await emit("succeeded", {"result_code": f"provider.{action.verification_kind}_verified"})

    def _readiness_context(
        self,
        connection: ProviderConnection,
        descriptor: CatalogTargetDescriptor,
        policy,
        adapter: RuntimeAdapterDescriptor,
    ) -> ReadinessContext:
        return ReadinessContext(
            organization_id=connection.organization_id,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            capability=descriptor.target.capability,
            target=descriptor.target,
            cataloged=True,
            packaged=descriptor.packaged,
            connected=connection.enabled and connection.status == "connected",
            target_enabled=(
                policy.enabled
                and policy.composition_revision == self._catalog.composition_revision()
                and policy.component_revision == descriptor.component_revision
            ),
            catalog_composition_revision=self._catalog.composition_revision(),
            descriptor_revision=descriptor.component_revision,
            adapter_id=adapter.adapter_id,
            adapter_hash=adapter.runtime_artifact_sha256,
            runtime_revision=adapter.runtime_revision,
            policy_revision=policy_revision(policy),
        )

    @staticmethod
    def _prerequisites(context: ReadinessContext) -> dict[str, bool]:
        return {
            "cataloged": context.cataloged,
            "packaged": context.packaged,
            "connected": context.connected,
            "target_enabled": context.target_enabled,
        }

    @staticmethod
    async def _voice_result(result: TargetProbeResult):
        from app.voice_verification import VoiceProbeResult

        return VoiceProbeResult(
            passed=result.passed,
            metrics=result.metrics,
            safe_error_code=result.safe_error_code,
        )


class ProviderConnectionActionService:
    def __init__(self, store: ProviderActionStore, *, runner: ActionRunner | None = None) -> None:
        self._store = store
        self._runner = runner
        self._signals: dict[str, asyncio.Condition] = {}
        self._cancellations: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def start(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        connection_public_id: str,
        request: ProviderConnectionActionCreate,
        runtime_revision: str,
        policy_revision: str,
    ) -> ProviderConnectionAction:
        now = _now()
        action = ProviderConnectionAction(
            public_id=f"pa_{secrets.token_hex(16)}",
            organization_id=organization_id,
            connection_public_id=connection_public_id,
            accepted_connection_version=request.expected_version,
            version=1,
            action=request.action,
            capability=request.capability,
            target=request.target,
            target_fingerprint=(target_fingerprint(request.target) if request.target else None),
            verification_kind=request.verification_kind,
            status="accepted",
            runtime_revision=runtime_revision,
            policy_revision=policy_revision,
            failure_code=None,
            cancel_requested=False,
            actor_user_id=actor_user_id,
            created_at=now,
            updated_at=now,
        )
        self._store.create(action)
        self._signals[action.public_id] = asyncio.Condition()
        self._cancellations[action.public_id] = asyncio.Event()
        await self._persist_event(action, "accepted", {"phase": "accepted"})
        action = self._required_action(organization_id, action.public_id)
        if self._runner is not None:
            task = asyncio.create_task(
                self._run_owned(action), name=f"provider-action:{action.public_id}"
            )
            self._tasks[action.public_id] = task
        return action

    async def append_event(
        self,
        *,
        organization_id: str,
        action_public_id: str,
        event_type: str,
        payload: Mapping[str, object],
    ) -> ProviderConnectionActionEvent:
        action = self._required_action(organization_id, action_public_id)
        return await self._persist_event(action, event_type, payload)

    async def cancel(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        action_public_id: str,
        request: ProviderConnectionActionCancel,
    ) -> ProviderConnectionAction:
        del actor_user_id
        action = self._required_action(organization_id, action_public_id)
        if action.version != request.expected_version:
            raise ActionVersionError(action.version)
        if action.status in TERMINAL_STATUSES:
            return action
        if not action.cancel_requested:
            await self._persist_event(
                action,
                "cancel_requested",
                {"reason_code": request.reason_code},
            )
            action = self._required_action(organization_id, action_public_id)
        cancellation = self._cancellations.setdefault(action_public_id, asyncio.Event())
        cancellation.set()
        return action

    async def events(
        self,
        organization_id: str,
        action_public_id: str,
        after_sequence: int,
    ) -> AsyncIterator[ProviderConnectionActionEvent]:
        if after_sequence < 0:
            raise ValueError("event cursor cannot be negative")
        condition = self._signals.setdefault(action_public_id, asyncio.Condition())
        cursor = after_sequence
        while True:
            async with condition:
                available = self._store.events_after(organization_id, action_public_id, cursor)
                if not available:
                    action = self._required_action(organization_id, action_public_id)
                    if action.status in TERMINAL_STATUSES:
                        return
                    await condition.wait()
                    continue
            for event in available:
                cursor = event.sequence
                yield event
            action = self._required_action(organization_id, action_public_id)
            if action.status in TERMINAL_STATUSES:
                return

    async def recover_interrupted(self) -> int:
        recovered = 0
        for action in self._store.active():
            self._signals.setdefault(action.public_id, asyncio.Condition())
            await self._persist_event(
                action,
                "failed",
                {"reason_code": "provider.action_process_restarted"},
            )
            recovered += 1
        return recovered

    async def wait_for_owned_action(self, action_public_id: str) -> None:
        task = self._tasks.get(action_public_id)
        if task is not None:
            await task

    async def _run_owned(self, action: ProviderConnectionAction) -> None:
        assert self._runner is not None

        async def emit(event_type: str, payload: Mapping[str, object]):
            return await self.append_event(
                organization_id=action.organization_id,
                action_public_id=action.public_id,
                event_type=event_type,
                payload=payload,
            )

        try:
            await self._runner(
                action,
                emit,
                self._cancellations[action.public_id],
            )
            current = self._required_action(action.organization_id, action.public_id)
            if current.status not in TERMINAL_STATUSES:
                await emit("failed", {"reason_code": "provider.action_incomplete"})
        except asyncio.CancelledError:
            current = self._required_action(action.organization_id, action.public_id)
            if current.status not in TERMINAL_STATUSES:
                await emit("cancelled", {"reason_code": "provider.action_cancelled"})
            raise
        except BaseException:
            current = self._required_action(action.organization_id, action.public_id)
            if current.status not in TERMINAL_STATUSES:
                await emit("failed", {"reason_code": "provider.action_failed"})

    async def _persist_event(
        self,
        action: ProviderConnectionAction,
        event_type: str,
        payload: Mapping[str, object],
    ) -> ProviderConnectionActionEvent:
        if event_type not in EVENT_TO_STATUS:
            raise ActionPayloadError("provider action event type is invalid")
        clean_payload = _validate_payload(payload)
        condition = self._signals.setdefault(action.public_id, asyncio.Condition())
        async with condition:
            current = self._required_action(action.organization_id, action.public_id)
            existing = self._store.events_after(action.organization_id, action.public_id, 0)
            next_version = current.version + 1
            now = _now()
            next_status = EVENT_TO_STATUS[event_type]
            updated = replace(
                current,
                version=next_version,
                status=next_status or current.status,
                cancel_requested=(current.cancel_requested or event_type == "cancel_requested"),
                failure_code=(
                    str(clean_payload.get("reason_code"))
                    if event_type == "failed"
                    else current.failure_code
                ),
                updated_at=now,
                started_at=(
                    now
                    if event_type == "started" and current.started_at is None
                    else current.started_at
                ),
                finished_at=(now if event_type in TERMINAL_STATUSES else current.finished_at),
            )
            event = ProviderConnectionActionEvent(
                action_public_id=current.public_id,
                sequence=len(existing) + 1,
                action_version=next_version,
                event_type=event_type,
                payload=clean_payload,
                created_at=now,
            )
            self._store.transition(
                action.organization_id,
                updated,
                event,
                expected_version=current.version,
            )
            condition.notify_all()
            return event

    def _required_action(self, organization_id: str, public_id: str) -> ProviderConnectionAction:
        action = self._store.get(organization_id, public_id)
        if action is None:
            raise ProviderActionNotFoundError("provider action is unavailable")
        return action


def _validate_payload(
    payload: Mapping[str, object],
) -> Mapping[str, str | int | float | bool]:
    if not isinstance(payload, Mapping) or len(payload) > 8:
        raise ActionPayloadError("provider action event payload is invalid")
    clean: dict[str, str | int | float | bool] = {}
    for key, value in payload.items():
        lowered = str(key).lower()
        if key not in _ALLOWED_PAYLOAD_KEYS or any(
            fragment in lowered for fragment in _FORBIDDEN_PAYLOAD_FRAGMENTS
        ):
            raise ActionPayloadError("provider action event field is not allowed")
        if isinstance(value, bool):
            clean[key] = value
        elif isinstance(value, str):
            if not value or len(value) > 512 or "://" in value:
                raise ActionPayloadError("provider action event string is invalid")
            clean[key] = value
        elif isinstance(value, (int, float)):
            numeric = float(value)
            if not math.isfinite(numeric) or numeric < 0 or numeric > 1_000_000:
                raise ActionPayloadError("provider action event number is invalid")
            if key == "percent" and numeric > 100:
                raise ActionPayloadError("provider action percent is invalid")
            clean[key] = value
        else:
            raise ActionPayloadError("provider action event value is invalid")
    return clean
