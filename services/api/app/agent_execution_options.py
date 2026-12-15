"""Nonexecuting projections over PDO's canonical provider and harness owners.

This factors the former definition-route candidate loop. Resolver plans (and
their opaque credential authorization) are never retained in public options.
Native v1 remains owned by native_runtime_readiness; this module composes v2.
"""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
import shutil
import time
from typing import Any, Callable, Iterator, Literal

from app.agent_capabilities import ResolvedAgentRuntime, resolve_agent_runtime
from app.agent_harnesses import (
    VISIBLE_AGENT_HARNESS_IDS, agent_harness_definition,
    agent_harness_runtime, agent_harness_supports_endpoint, canonical_agent_harness_id,
)
from app.native_runtime_readiness import native_codex_option
from app.provider_resolution import LlmResolutionRequest, ProviderResolutionError, ResolverContext
from app.schemas.provider_connections import LlmTarget


Purpose = Literal["create", "rebind"]
PURPOSES = {"create": "agent.create", "rebind": "agent.reconcile"}
V2_RAW_TUPLE_LIMIT = 10_000


class ExecutionOptionsDiagnostics:
    """Request-local counters only; never retain bindings, plans or per-row data."""

    def __init__(self, clock: Callable[[], int] | None = None):
        self.clock = clock or time.perf_counter_ns
        self.started_ns = self.clock()
        self.enumeration_ns = 0
        self.before_ns = self.resolver_ns = self.after_ns = self.native_ns = 0
        self.selected_ns = 0  # An overlay, not an additional partition.
        self.evaluations = self.native_evaluations = self.selected_evaluations = 0
        self.resolver_calls = self.raised_evaluations = self.rejected_options = 0
        self.snapshot_attempts = 0

    def summary(self) -> dict[str, int | float | bool]:
        request_ns = max(0, self.clock() - self.started_ns)
        evaluation_ns = self.before_ns + self.resolver_ns + self.after_ns + self.native_ns
        durations = {
            "request_ms": request_ns,
            "enumeration_ms": self.enumeration_ns,
            "evaluation_ms": evaluation_ns,
            "before_resolver_ms": self.before_ns,
            "resolver_call_ms": self.resolver_ns,
            "after_resolver_ms": self.after_ns,
            "native_ms": self.native_ns,
            "selected_ms": self.selected_ns,
            "enumeration_other_ms": max(0, self.enumeration_ns - evaluation_ns),
            "route_other_ms": max(0, request_ns - self.enumeration_ns),
        }
        counts = {name: getattr(self, name) for name in (
            "evaluations", "native_evaluations", "selected_evaluations", "resolver_calls",
            "raised_evaluations", "rejected_options", "snapshot_attempts",
        )}
        # Bound both field count and numeric width, including pathological stalls.
        maximum_ns, maximum_count = 86_400_000_000_000, 2_147_483_647
        return {
            **{key: round(min(maximum_ns, max(0, value)) / 1_000_000, 3)
               for key, value in durations.items()},
            **{key: min(maximum_count, max(0, value)) for key, value in counts.items()},
            "clamped": any(value > maximum_ns for value in durations.values())
            or any(value > maximum_count for value in counts.values()),
        }


@dataclass
class _EvaluationMeasurement:
    clock: Callable[[], int]
    started: int
    resolver_started: int | None = None
    resolver_finished: int | None = None
    native: bool = False


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def revision(value: Any) -> str:
    return "sha256:" + sha256(canonical_json(value)).hexdigest()


class ExecutionOptionsError(Exception):
    def __init__(self, code: str, status_code: int = 422, *, retryable: bool = False):
        super().__init__(code)
        self.code, self.status_code, self.retryable = code, status_code, retryable


def provider_resolution_status(code: str) -> int:
    if code == "provider.connection_not_found":
        return 404
    if code in {"provider.target_policy_stale", "provider.service_role_assignment_stale",
                "provider.service_role_definition_stale"}:
        return 409
    if code in {"provider.catalog_disabled", "provider.target_not_packaged",
                "provider.subscription_runtime_unavailable", "provider.runtime_profile_missing"}:
        return 503
    return 422


@dataclass(frozen=True)
class Binding:
    provider: str
    connection_id: str
    model: str
    variant_id: str | None
    harness_id: str

    def canonical(self) -> Binding:
        return replace(self, harness_id=canonical_agent_harness_id(self.harness_id))


NATIVE_BINDING = Binding("openai", "openai-subscription", "native-default", None, "codex-native")


@dataclass(frozen=True)
class OptionOwners:
    catalog: Any = None
    connection_store: Any = None
    resolver: Any = None
    executable_lookup: Callable[[str], str | None] | None = None
    enabled: bool = True

    def installed(self, executable: str) -> bool:
        return (self.executable_lookup or shutil.which)(executable) is not None

    def require_provider(self) -> None:
        if not self.enabled:
            raise ExecutionOptionsError("provider.catalog_disabled", 503)
        if self.catalog is None or self.connection_store is None or self.resolver is None:
            raise ExecutionOptionsError("provider.resolver_unavailable", 503, retryable=True)


@dataclass(frozen=True)
class EvaluatedOption:
    public: dict[str, Any]
    runtime: ResolvedAgentRuntime | None
    failure: ExecutionOptionsError | None = None
    legacy_label: str = ""


def resolve_provider_runtime(
    plan: Any, harness_id: str, owners: OptionOwners, *, executable_present: bool | None = None,
) -> ResolvedAgentRuntime:
    """The definition route's existing post-resolver harness gate, shared by GET/writes."""
    harness_id = canonical_agent_harness_id(harness_id)
    try:
        harness = agent_harness_definition(harness_id)
    except ValueError as error:
        raise ExecutionOptionsError("harness.unknown") from error
    if plan.auth_kind not in harness.connection_kinds:
        raise ExecutionOptionsError("harness.connection_kind_incompatible")
    if not agent_harness_supports_endpoint(harness_id, plan.endpoint_profile_id):
        raise ExecutionOptionsError("harness.endpoint_incompatible")
    if harness.executable is not None and not (
        owners.installed(harness.executable) if executable_present is None else executable_present
    ):
        raise ExecutionOptionsError("harness.cli_not_found", 503)
    cli_base, launch_profile_id, transport = agent_harness_runtime(harness_id)
    return ResolvedAgentRuntime(
        provider_id=plan.target.provider_id, connection_id=plan.connection_public_id,
        connection_kind=plan.auth_kind, model_id=plan.target.model_id,
        variant_id=plan.target.variant_id, harness_id=harness_id,
        cli_base=cli_base, launch_profile_id=launch_profile_id, transport=transport,
    )


def _option_id(context: Any, binding: Binding) -> str:
    if binding == NATIVE_BINDING:
        return "native.openai.codex-default"
    return "provider." + sha256(canonical_json({
        "organization_public_id": context.organization_public_id, **asdict(binding),
    })).hexdigest()


def evaluate_execution_binding(
    context: Any, binding: Binding, purpose: Purpose, owners: OptionOwners,
    *, model_descriptor: Any = None, diagnostics: ExecutionOptionsDiagnostics | None = None,
    selected: bool = False,
) -> EvaluatedOption:
    if diagnostics is None:
        return _evaluate_execution_binding(context, binding, purpose, owners,
                                           model_descriptor=model_descriptor)
    measurement = _EvaluationMeasurement(diagnostics.clock, diagnostics.clock())
    diagnostics.evaluations += 1
    diagnostics.selected_evaluations += int(selected)
    try:
        value = _evaluate_execution_binding(context, binding, purpose, owners,
                                           model_descriptor=model_descriptor,
                                           measurement=measurement)
        diagnostics.rejected_options += int(value.failure is not None)
        return value
    except BaseException:
        diagnostics.raised_evaluations += 1
        raise
    finally:
        finished = diagnostics.clock()
        elapsed = max(0, finished - measurement.started)
        if selected:
            diagnostics.selected_ns += elapsed
        if measurement.native:
            diagnostics.native_evaluations += 1
            diagnostics.native_ns += elapsed
        elif measurement.resolver_started is None:
            diagnostics.before_ns += elapsed
        else:
            diagnostics.resolver_calls += 1
            resolved = measurement.resolver_finished
            assert resolved is not None  # Set by the resolver boundary's finally.
            diagnostics.before_ns += max(0, measurement.resolver_started - measurement.started)
            diagnostics.resolver_ns += max(0, resolved - measurement.resolver_started)
            diagnostics.after_ns += max(0, finished - resolved)


def _evaluate_execution_binding(
    context: Any, binding: Binding, purpose: Purpose, owners: OptionOwners,
    *, model_descriptor: Any = None, measurement: _EvaluationMeasurement | None = None,
) -> EvaluatedOption:
    """Fresh canonical eligibility plus an explicit credential-free projection."""
    if purpose not in PURPOSES:
        raise ExecutionOptionsError("execution_options.invalid_purpose")
    original_harness = binding.harness_id
    binding = binding.canonical()
    if binding.harness_id == "codex-native":
        if measurement is not None:
            measurement.native = True
        if binding.variant_id is not None:
            raise ExecutionOptionsError("execution_options.native_variant_invalid")
        try:
            runtime = resolve_agent_runtime(
                provider_id=binding.provider, connection_id=binding.connection_id,
                model_id=binding.model, harness_id=binding.harness_id,
            )
        except ValueError as error:
            raise ExecutionOptionsError("execution_options.native_binding_invalid") from error
        public = native_codex_option(executable_present=owners.installed(runtime.cli_base))
        public["kind"] = "native"
        public["execution_revision"] = revision({"purpose": PURPOSES[purpose], "option": public})
        failure = None if public["selectable"] else ExecutionOptionsError("harness.cli_not_found", 503)
        return EvaluatedOption(public, runtime if failure is None else None, failure)

    try:
        harness = agent_harness_definition(binding.harness_id)
    except ValueError as error:
        raise ExecutionOptionsError("harness.unknown") from error
    installed = None if harness.executable is None else owners.installed(harness.executable)
    evidence = {
        key: None for key in (
            "connection_version", "catalog_composition_revision", "descriptor_revision",
            "target_fingerprint", "adapter_id", "adapter_hash", "runtime_revision",
            "readiness_verification_public_id",
        )
    }
    evidence.update(purpose=PURPOSES[purpose], harness_id=binding.harness_id)
    connection_kind = None
    label = f"{binding.provider} / {binding.model}"
    if binding.variant_id:
        label += f" / {binding.variant_id}"
    legacy_label = label + f" / {binding.connection_id}"
    cataloged = False
    runtime = None
    failure = None
    provider_verified = False
    try:
        owners.require_provider()
        connection = owners.connection_store.get(context.organization_id, binding.connection_id)
        if connection is None or connection.organization_id != context.organization_id:
            raise ExecutionOptionsError("provider.connection_not_found", 404)
        connection_kind = connection.connection_kind
        evidence["connection_version"] = connection.version
        evidence["catalog_composition_revision"] = owners.catalog.composition_revision()
        target = LlmTarget(capability="llm", provider_id=binding.provider,
                           model_id=binding.model, variant_id=binding.variant_id)
        try:
            descriptor = owners.catalog.get_target(target)
            cataloged = True
            evidence["descriptor_revision"] = descriptor.component_revision
            evidence["target_fingerprint"] = descriptor.target_fingerprint
        except LookupError:
            pass  # The canonical resolver supplies the owning rejection.
        provider = owners.catalog.provider(binding.provider)
        provider_label = provider.display_name if provider is not None else binding.provider
        model = model_descriptor or next((row for row in owners.catalog.llm_models
                                         if row.provider_id == binding.provider
                                         and row.model_id == binding.model), None)
        model_label = model.display_name if model is not None else binding.model
        variant_label = f" / {binding.variant_id}" if binding.variant_id else ""
        legacy_label = f"{provider_label} / {model_label}{variant_label} / {connection.label}"
        if measurement is not None:
            measurement.resolver_started = measurement.clock()
        try:
            plan = owners.resolver.resolve_llm(
                ResolverContext(organization_id=context.organization_id, user_id=context.user_id,
                                project_id=context.project_id, purpose=PURPOSES[purpose],
                                harness_id=binding.harness_id),
                LlmResolutionRequest(target=target, connection_public_id=binding.connection_id),
            )
        finally:
            # Includes argument construction and the canonical resolver's entire
            # return/exception unwind, including synchronous span processing.
            if measurement is not None:
                measurement.resolver_finished = measurement.clock()
        # Deliberately no asdict/model_dump/copy of a resolver plan. Its opaque
        # credential_authorization never enters this object or a cache.
        for key in ("connection_version", "catalog_composition_revision", "descriptor_revision",
                    "target_fingerprint", "adapter_id", "adapter_hash", "runtime_revision",
                    "readiness_verification_public_id"):
            evidence[key] = getattr(plan, key)
        connection_kind = plan.auth_kind
        provider_verified = True
        runtime = resolve_provider_runtime(plan, binding.harness_id, owners, executable_present=installed)
    except ProviderResolutionError as error:
        failure = ExecutionOptionsError(error.code, provider_resolution_status(error.code),
                                        retryable=error.retryable)
    except ExecutionOptionsError as error:
        failure = error
    public = {
        "kind": "provider", "option_id": _option_id(context, binding),
        "binding": {**asdict(binding), "connection_kind": connection_kind},
        "label": f"{legacy_label} / {harness.label}", "selectable": failure is None,
        "readiness": {
            "installed": installed,
            "authentication": "verified" if provider_verified else "unknown",
            "runnable": "verified" if failure is None else "unavailable",
            "tools": "unsupported" if not harness.capabilities.get("tools", False) else "unverified",
            "reason_codes": [] if failure is None else [failure.code],
        },
        "model_discovery": {
            "source": "catalog", "status": "cataloged" if cataloged else "unavailable",
            "reason_code": None if cataloged else (failure.code if failure else "provider.target_not_cataloged"),
            "observed_at": None, "revision": evidence["descriptor_revision"],
        },
        "evidence": evidence,
    }
    public["execution_revision"] = revision({
        "option_id": public["option_id"], "purpose": PURPOSES[purpose],
        "selectable": public["selectable"], "reason_codes": sorted(public["readiness"]["reason_codes"]),
        "connection_kind": connection_kind, **evidence,
        "harness": {"connection_kinds": harness.connection_kinds,
                    "endpoint_profile_ids": harness.endpoint_profile_ids,
                    "executable_present": installed},
    })
    if original_harness != binding.harness_id:
        public["legacy_harness_id"] = original_harness
    return EvaluatedOption(public, runtime, failure, legacy_label)


def validate_execution_selection(
    evaluated: EvaluatedOption, option_id: str | None, expected_revision: str | None,
    *, conflict_on_readiness_change: bool = False,
) -> ResolvedAgentRuntime:
    if (option_id is None) != (expected_revision is None):
        raise ExecutionOptionsError("execution_options.invalid_selection")
    if option_id is not None and option_id != evaluated.public["option_id"]:
        raise ExecutionOptionsError("execution_options.invalid_selection")
    failure = evaluated.failure
    if failure is not None and (
        not conflict_on_readiness_change or failure.status_code in {401, 403, 404}
    ):
        raise failure
    if expected_revision is not None and expected_revision != evaluated.public["execution_revision"]:
        raise ExecutionOptionsError("execution_options.selection_stale", 409, retryable=True)
    if failure is not None:
        raise failure
    assert evaluated.runtime is not None
    return evaluated.runtime


def _option_connections(context: Any, owners: OptionOwners, connection_id: str | None):
    if connection_id is None:
        return owners.connection_store.list(context.organization_id)
    connection = owners.connection_store.get(context.organization_id, connection_id)
    return (connection,) if connection is not None else ()


def iter_provider_execution_options(
    context: Any, purpose: Purpose, owners: OptionOwners, *, provider: str | None = None,
    harness_id: str | None = None, legacy_connected_only: bool = False,
    raw_limit: int | None = None, diagnostics: ExecutionOptionsDiagnostics | None = None,
    connection_id: str | None = None,
    option_allowed: Callable[[Binding, Any], bool] | None = None,
) -> Iterator[EvaluatedOption]:
    """Single factored canonical tuple loop, with caller-owned compatibility budgets."""
    owners.require_provider()
    harnesses = (harness_id,) if harness_id else VISIBLE_AGENT_HARNESS_IDS
    if harnesses == ("codex-native",):
        return
    raw_count = 0
    for connection in sorted(_option_connections(context, owners, connection_id),
                             key=lambda item: item.public_id):
        if connection.organization_id != context.organization_id or "llm" not in connection.capabilities:
            continue
        if provider is not None and provider != connection.provider_id:
            continue
        if legacy_connected_only and (not connection.enabled or connection.status != "connected"):
            continue
        for model in owners.catalog.llm_models:
            if model.provider_id != connection.provider_id:
                continue
            for variant_id in tuple(item.variant_id for item in model.variants) or (None,):
                for harness in harnesses:
                    binding = Binding(model.provider_id, connection.public_id, model.model_id, variant_id, harness)
                    if option_allowed is not None and not option_allowed(binding, connection):
                        continue
                    raw_count += 1
                    if raw_limit is not None and raw_count > raw_limit:
                        raise ExecutionOptionsError("execution_options.set_too_large")
                    yield evaluate_execution_binding(
                        context, binding, purpose, owners, model_descriptor=model, diagnostics=diagnostics,
                    )


def _snapshot_stamp(
    context: Any, owners: OptionOwners, *, connection_id: str | None, native_only: bool,
) -> str:
    if not owners.enabled or native_only:
        return revision({"enabled": False})
    owners.require_provider()
    # Read only non-secret version/eligibility fields. The resolver remains the
    # policy/readiness authority; no connection or plan object is serialized.
    return revision({
        "catalog": owners.catalog.composition_revision(),
        "connections": sorted([
            (item.public_id, item.version, item.enabled, item.status, item.provider_id,
             item.connection_kind, sorted(item.capabilities), item.endpoint_profile_id,
             item.runtime_profile_id)
            for item in _option_connections(context, owners, connection_id)
            if item.organization_id == context.organization_id
        ]),
    })


def enumerate_execution_options(
    context: Any, purpose: Purpose, owners: OptionOwners, *,
    provider: str | None = None, harness_id: str | None = None,
    selected_binding: Binding | None = None, agent_public_id: str | None = None,
    limit: int = 100, cursor: str | None = None,
    diagnostics: ExecutionOptionsDiagnostics | None = None,
    setup_preset_id: str | None = None, connection_id: str | None = None,
    option_allowed: Callable[[Binding, Any], bool] | None = None,
) -> dict[str, Any]:
    started = diagnostics.clock() if diagnostics is not None else None
    try:
        return _enumerate_execution_options(
            context, purpose, owners, provider=provider, harness_id=harness_id,
            selected_binding=selected_binding, agent_public_id=agent_public_id,
            limit=limit, cursor=cursor, diagnostics=diagnostics,
            setup_preset_id=setup_preset_id, connection_id=connection_id, option_allowed=option_allowed,
        )
    finally:
        if diagnostics is not None and started is not None:
            diagnostics.enumeration_ns += max(0, diagnostics.clock() - started)


def _enumerate_execution_options(
    context: Any, purpose: Purpose, owners: OptionOwners, *,
    provider: str | None = None, harness_id: str | None = None,
    selected_binding: Binding | None = None, agent_public_id: str | None = None,
    limit: int = 100, cursor: str | None = None,
    diagnostics: ExecutionOptionsDiagnostics | None = None,
    setup_preset_id: str | None = None, connection_id: str | None = None,
    option_allowed: Callable[[Binding, Any], bool] | None = None,
) -> dict[str, Any]:
    if purpose not in PURPOSES or not 1 <= limit <= 200:
        raise ExecutionOptionsError("execution_options.invalid_request")
    if harness_id is not None:
        harness_id = canonical_agent_harness_id(harness_id)
        if harness_id not in (*VISIBLE_AGENT_HARNESS_IDS, "codex-native"):
            raise ExecutionOptionsError("harness.unknown")
    values: list[dict[str, Any]] = []
    selected = None
    for attempt in range(2):
        if diagnostics is not None:
            diagnostics.snapshot_attempts += 1
        before = _snapshot_stamp(context, owners, connection_id=connection_id, native_only=harness_id == "codex-native")
        values = []
        if (
            provider in (None, "openai") and harness_id in (None, "codex-native")
            and connection_id in (None, NATIVE_BINDING.connection_id)
            and (option_allowed is None or option_allowed(NATIVE_BINDING, None))
        ):
            values.append(evaluate_execution_binding(
                context, NATIVE_BINDING, purpose, owners, diagnostics=diagnostics,
            ).public)
        if owners.enabled and harness_id != "codex-native":
            values.extend(item.public for item in iter_provider_execution_options(
                context, purpose, owners, provider=provider, harness_id=harness_id,
                raw_limit=V2_RAW_TUPLE_LIMIT, diagnostics=diagnostics,
                connection_id=connection_id, option_allowed=option_allowed,
            ))
        selected = (evaluate_execution_binding(context, selected_binding, purpose, owners,
                                              diagnostics=diagnostics, selected=True).public
                    if selected_binding is not None else None)
        if before == _snapshot_stamp(context, owners, connection_id=connection_id, native_only=harness_id == "codex-native"):
            break
        if attempt:
            raise ExecutionOptionsError("execution_options.snapshot_changed", 409, retryable=True)
    values.sort(key=lambda option: option["option_id"])
    scope = {"organization_public_id": context.organization_public_id,
             "project_public_id": context.project_public_id, "purpose": purpose,
             "agent_public_id": agent_public_id, "provider": provider, "harness_id": harness_id,
             "selected_binding": asdict(selected_binding.canonical()) if selected_binding else None}
    if setup_preset_id is not None:
        scope.update(setup_preset_id=setup_preset_id, connection_id=connection_id)
    catalog_revision = revision({
        "scope": scope, "options": [(item["option_id"], item["execution_revision"]) for item in values],
        "selected": (selected["option_id"], selected["execution_revision"]) if selected else None,
    })
    offset = 0
    if cursor is not None:
        try:
            if len(cursor) > 4096:
                raise ValueError("cursor too long")
            decoded = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
            if not isinstance(decoded, dict) or set(decoded) != {"scope", "revision", "offset"}:
                raise ValueError("invalid cursor")
            if decoded["scope"] != scope:
                raise ValueError("cursor scope mismatch")
            if decoded["revision"] != catalog_revision:
                raise ExecutionOptionsError("execution_options.snapshot_changed", 409, retryable=True)
            offset = decoded["offset"]
            if type(offset) is not int or offset < 0 or offset >= len(values):
                raise ValueError("cursor offset out of range")
        except (ValueError, TypeError, UnicodeError) as error:
            raise ExecutionOptionsError("execution_options.invalid_cursor") from error
    end = min(len(values), offset + limit)
    next_cursor = None
    if end < len(values):
        next_cursor = base64.urlsafe_b64encode(canonical_json({
            "scope": scope, "revision": catalog_revision, "offset": end,
        })).decode("ascii")
    return {"execution_options_version": 2, "purpose": purpose, "catalog_revision": catalog_revision,
            "execution_options": values[offset:end], "selected_option": selected,
            "page": {"limit": limit, "complete": next_cursor is None, "next_cursor": next_cursor}}
