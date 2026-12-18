"""Runtime observability instruments for the PDO backend runtime.

Per the 2026-05-17 Phase 2 remediation amendment, this module wires the
nine instruments locked by the 2026-05-16 parent plan:

Trace spans:
- runtime.events.ingest       (runtime event ingestion)
- runtime.events.persist      (server/events/jsonl_stream.py)
- runtime.session.bind        (server/runtime/session_registry.py)

Metrics:
- pdo.runtime.events.ingest.count        (Counter, labeled by event.type)
- pdo.runtime.events.rejected.count      (Counter, labeled by reason)
- pdo.runtime.events.ingest.duration_ms  (Histogram, ms)
- pdo.runtime.events.dropped.count       (Counter, host queue drops)

Structured logs:
- runtime.session.opened                    (logger pdo.runtime.session, level INFO)
- runtime.session.closed                    (logger pdo.runtime.session, level INFO)

Exporter: tests and compatibility paths can still use local JSON-lines files
under the PDO data_dir (data/otel_traces.jsonl, data/otel_metrics.jsonl).
Local dev now uses OTLP to the repo-owned OpenTelemetry Collector and Jaeger
loop when launched through the root dev script.

Test isolation: tracer/meter providers install once per process, but the
export file paths are re-pointable via set_export_paths() so test classes
that swap data_dir between TemporaryDirectory instances all get fresh
output files. This mirrors the PDO test configure re-plumbing pattern.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from fastapi import FastAPI
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.metrics import Counter, Histogram, Meter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricExportResult,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace import ProxyTracerProvider, Status, StatusCode
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.endpoint_contract import (
    EndpointDefinition,
    endpoint_definitions_for_app,
    identify_endpoint as identify_endpoint_definition,
)
from app.settings import Settings


FORBIDDEN_ATTR_KEYS: frozenset[str] = frozenset(
    {
        "command_text",
        "command",
        "cwd",
        "env",
        "environment",
        "secret",
        "secrets",
        "token",
        "password",
        "api_key",
        "username",
        "os_user",
        "user_name",
        "raw_bytes",
        "stdout",
        "stderr",
        "stdin",
        "user_prompt",
        "auth_code",
        "auth_file",
        "auth_home",
        "authorization",
        "headers",
        "header",
        "credential",
        "credentials",
        "ciphertext",
        "nonce",
        "prompt",
        "instructions",
        "instruction",
        "memory",
        "transcript",
        "response_body",
        "response_content",
        "tool_arguments",
        "tool_results",
        "provider_body",
        "microphone",
        "audio",
        "offer_token",
        "sdp",
        "ice",
        "media_constraints",
        "path",
        "paths",
        "module",
        "modules",
        "exception",
        "ndjson",
        "email",
    }
)
_FORBIDDEN_ATTR_KEY_TOKENS: frozenset[str] = frozenset(
    {
        "audio",
        "ciphertext",
        "credential",
        "credentials",
        "cwd",
        "email",
        "env",
        "environment",
        "exception",
        "ice",
        "instruction",
        "instructions",
        "memory",
        "microphone",
        "module",
        "modules",
        "ndjson",
        "nonce",
        "password",
        "path",
        "paths",
        "prompt",
        "sdp",
        "secret",
        "secrets",
        "stderr",
        "stdin",
        "stdout",
        "token",
        "transcript",
        "username",
    }
)
_FORBIDDEN_ATTR_KEY_FRAGMENTS: frozenset[str] = frozenset(
    {
        "apikey",
        "audio",
        "ciphertext",
        "credential",
        "exception",
        "instruction",
        "microphone",
        "ndjson",
        "nonce",
        "password",
        "prompt",
        "secret",
        "stderr",
        "stdout",
        "token",
        "transcript",
        "username",
    }
)

_CATALOG_APP: FastAPI | None = None


class EndpointTelemetryMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        endpoint = identify_endpoint(request.method, request.url.path)
        if endpoint is None:
            return await call_next(request)

        tracer = trace.get_tracer("pdo.api")
        with tracer.start_as_current_span(endpoint.span_name) as span:
            _set_endpoint_span_attributes(span, endpoint)
            try:
                response = await call_next(request)
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                raise

            span.set_attribute("http.response.status_code", response.status_code)
            span.set_attribute("pdo.endpoint.result", _result_for_status(response.status_code))
            if response.status_code >= 500:
                span.set_status(Status(StatusCode.ERROR))
            return response


class ForbiddenAttributeError(ValueError):
    """Raised when an attribute key is on the locked forbidden list."""


def _normalized_attribute_key(key: object) -> str:
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key)).casefold()
    return "_".join(re.findall(r"[a-z0-9]+", value))


def _attribute_key_is_forbidden(key: object) -> bool:
    normalized = _normalized_attribute_key(key)
    compact = "".join(re.findall(r"[a-z0-9]+", str(key).casefold()))
    return (
        normalized in FORBIDDEN_ATTR_KEYS
        or bool(frozenset(normalized.split("_")) & _FORBIDDEN_ATTR_KEY_TOKENS)
        or any(fragment in compact for fragment in _FORBIDDEN_ATTR_KEY_FRAGMENTS)
    )


def _validate_nested_attribute_keys(value: Any) -> None:
    if isinstance(value, Mapping):
        for nested_key, nested_value in value.items():
            if _attribute_key_is_forbidden(nested_key):
                raise ForbiddenAttributeError(
                    f"observability attribute key {nested_key!r} is on the locked forbidden list"
                )
            _validate_nested_attribute_keys(nested_value)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for nested_value in value:
            _validate_nested_attribute_keys(nested_value)


def validate_attrs(attrs: Mapping[str, Any]) -> dict[str, Any]:
    """Return attrs after recursively rejecting content-bearing keys.

    Matching is case-insensitive and separator/camel-case independent. Nested
    mappings and sequences are inspected even though provider/voice telemetry
    applies stricter scalar allowlists before sending values to OpenTelemetry.
    """
    out: dict[str, Any] = {}
    for k, v in attrs.items():
        if _attribute_key_is_forbidden(k):
            raise ForbiddenAttributeError(
                f"observability attribute key {k!r} is on the locked forbidden list"
            )
        _validate_nested_attribute_keys(v)
        out[k] = v
    return out


def configure_observability(app: FastAPI, settings: Settings) -> None:
    global _CATALOG_APP
    _CATALOG_APP = app
    if getattr(app.state, "pdo_observability_configured", False):
        return

    app.add_middleware(EndpointTelemetryMiddleware)
    FastAPIInstrumentor.instrument_app(app, tracer_provider=trace.get_tracer_provider())
    app.state.pdo_observability_configured = True


def observed_endpoint_catalog() -> list[dict[str, str]]:
    if _CATALOG_APP is None:
        return []
    return [
        endpoint.to_observability_dict() for endpoint in endpoint_definitions_for_app(_CATALOG_APP)
    ]


def identify_endpoint(method: str, path: str) -> EndpointDefinition | None:
    if _CATALOG_APP is None:
        return None
    return identify_endpoint_definition(
        endpoint_definitions_for_app(_CATALOG_APP),
        method,
        path,
    )


def _set_endpoint_span_attributes(span: trace.Span, endpoint: EndpointDefinition) -> None:
    span.set_attribute("pdo.endpoint.area", endpoint.area)
    span.set_attribute("pdo.endpoint.auth", endpoint.auth)
    span.set_attribute("pdo.endpoint.operation", endpoint.operation)
    span.set_attribute("pdo.endpoint.path_template", endpoint.path)
    span.set_attribute("pdo.endpoint.proxy", endpoint.proxy)
    span.set_attribute("pdo.endpoint.surface", endpoint.surface)
    span.set_attribute("pdo.endpoint.scope", endpoint.scope)
    span.set_attribute("pdo.endpoint.canonical_status", endpoint.canonical_status)
    span.set_attribute("pdo.endpoint.data_owner", endpoint.data_owner)
    span.set_attribute("http.request.method", endpoint.method)
    span.set_attribute("http.route", endpoint.path)


def _result_for_status(status_code: int) -> str:
    if status_code >= 500:
        return "error"
    if status_code >= 400:
        return "client_error"
    return "ok"


# Path holders. Updated by set_export_paths(); read each export() so tests
# can repoint between classes after the providers are already installed.
_paths_lock = threading.Lock()
_traces_path: Path = Path("./data/otel_traces.jsonl")
_metrics_path: Path = Path("./data/otel_metrics.jsonl")

_JSONL_MAX_BYTES = 32 * 1024 * 1024
_JSONL_BACKUP_COUNT = 1
_JSONL_TAIL_BLOCK_BYTES = 64 * 1024
_JSONL_TAIL_MAX_SCAN_BYTES = 8 * 1024 * 1024


def set_export_paths(data_dir: Path) -> None:
    """Point the JSON-lines exporters at data_dir/otel_{traces,metrics}.jsonl."""
    global _traces_path, _metrics_path
    data_dir = Path(data_dir)
    with _paths_lock:
        _traces_path = data_dir / "otel_traces.jsonl"
        _metrics_path = data_dir / "otel_metrics.jsonl"
        traces_path = _traces_path
        metrics_path = _metrics_path
    _enforce_jsonl_retention(
        traces_path,
        max_bytes=_JSONL_MAX_BYTES,
        backup_count=_JSONL_BACKUP_COUNT,
    )
    _enforce_jsonl_retention(
        metrics_path,
        max_bytes=_JSONL_MAX_BYTES,
        backup_count=_JSONL_BACKUP_COUNT,
    )


def _get_traces_path() -> Path:
    with _paths_lock:
        return _traces_path


def _get_metrics_path() -> Path:
    with _paths_lock:
        return _metrics_path


def _jsonl_backup_path(path: Path, index: int) -> Path:
    return path.with_name(f"{path.name}.{index}")


def _bounded_jsonl_payload(records: list[dict[str, Any]], *, max_bytes: int) -> bytes:
    encoded_lines = [
        (json.dumps(record, ensure_ascii=False, sort_keys=True, default=str) + "\n").encode("utf-8")
        for record in records
    ]
    selected_newest_first: list[bytes] = []
    selected_bytes = 0
    for line in reversed(encoded_lines):
        if len(line) > max_bytes:
            continue
        if selected_bytes + len(line) > max_bytes:
            break
        selected_newest_first.append(line)
        selected_bytes += len(line)
    return b"".join(reversed(selected_newest_first))


def _rotate_jsonl(path: Path, *, backup_count: int) -> None:
    if not path.exists():
        return
    if backup_count == 0:
        path.unlink()
        return

    oldest = _jsonl_backup_path(path, backup_count)
    oldest.unlink(missing_ok=True)
    for index in range(backup_count - 1, 0, -1):
        source = _jsonl_backup_path(path, index)
        if source.exists():
            source.replace(_jsonl_backup_path(path, index + 1))
    path.replace(_jsonl_backup_path(path, 1))


def _enforce_jsonl_retention(path: Path, *, max_bytes: int, backup_count: int) -> None:
    """Discard legacy JSONL files that already violate the configured bound."""
    candidates = [
        path,
        *(_jsonl_backup_path(path, index) for index in range(1, backup_count + 1)),
    ]
    for candidate in candidates:
        try:
            if candidate.stat().st_size > max_bytes:
                candidate.unlink()
        except FileNotFoundError:
            pass


def _append_jsonl_bounded(
    path: Path,
    records: list[dict[str, Any]],
    *,
    max_bytes: int = _JSONL_MAX_BYTES,
    backup_count: int = _JSONL_BACKUP_COUNT,
) -> None:
    """Append complete JSONL records while enforcing bounded local retention."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if backup_count < 0:
        raise ValueError("backup_count must not be negative")

    payload = _bounded_jsonl_payload(records, max_bytes=max_bytes)
    if not payload:
        return

    path.parent.mkdir(parents=True, exist_ok=True)
    _enforce_jsonl_retention(path, max_bytes=max_bytes, backup_count=backup_count)

    try:
        current_size = path.stat().st_size
    except FileNotFoundError:
        current_size = 0

    if current_size > max_bytes:
        # An old unbounded file must not survive as an equally unbounded backup.
        path.unlink(missing_ok=True)
        current_size = 0
    elif current_size + len(payload) > max_bytes:
        _rotate_jsonl(path, backup_count=backup_count)

    with path.open("ab") as stream:
        stream.write(payload)


def _write_jsonl_snapshot(
    path: Path,
    records: list[dict[str, Any]],
    *,
    max_bytes: int = _JSONL_MAX_BYTES,
) -> None:
    """Atomically replace a JSONL metric snapshot instead of accumulating duplicates."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")

    payload = _bounded_jsonl_payload(records, max_bytes=max_bytes)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(payload)
            temporary_path = Path(temporary.name)
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _open_jsonl_append(path: Path) -> BinaryIO:
    """Open ``path`` for appending while keeping it renameable and deletable.

    Standard Windows file handles omit FILE_SHARE_DELETE, so a held trace file
    could not be rotated or cleared by another process. The handle stays valid
    if the path is removed; callers reconcile it with the path on next export.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        return path.open("ab")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        str(path),
        0x0004,  # FILE_APPEND_DATA
        0x1 | 0x2 | 0x4,  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
        None,
        4,  # OPEN_ALWAYS
        0x80,  # FILE_ATTRIBUTE_NORMAL
        None,
    )
    if handle in (wintypes.HANDLE(-1).value, None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_APPEND | os.O_BINARY)
    except OSError:
        kernel32.CloseHandle(handle)
        raise
    return os.fdopen(fd, "ab", buffering=0)


def _exporter_name(settings: Settings) -> str:
    return settings.otel_traces_exporter.strip().lower() or "jsonl"


def active_observability_stack(settings: Settings) -> list[str]:
    exporter = _exporter_name(settings)
    stack = ["opentelemetry"]
    if exporter == "jsonl":
        stack.append("jsonl-file")
    elif exporter == "console":
        stack.append("console")
    elif exporter == "otlp":
        stack.extend(["otel-collector", "jaeger"])
    else:
        stack.append("unsupported-exporter")

    if settings.logfire_enabled and settings.logfire_token.strip():
        stack.append("logfire")
    return stack


def observability_sinks(settings: Settings) -> dict[str, str]:
    exporter = _exporter_name(settings)
    trace_sink = str(_get_traces_path())
    if exporter == "otlp":
        trace_sink = settings.otel_exporter_otlp_endpoint.strip() or "otlp-default"
    elif exporter == "console":
        trace_sink = "console"
    return {
        "traces_sink": trace_sink,
        "metrics_sink": str(_get_metrics_path()),
    }


def observability_status(settings: Settings) -> dict[str, Any]:
    exporter = _exporter_name(settings)
    supported = {"console", "jsonl", "otlp"}
    logfire_enabled = bool(settings.logfire_enabled)
    sinks = observability_sinks(settings)
    return {
        "status": "active" if exporter in supported else "error",
        "service_name": settings.otel_service_name,
        "otel_service_name": settings.otel_service_name,
        "otel_traces_exporter": exporter,
        "otel_exporter_otlp_endpoint": settings.otel_exporter_otlp_endpoint.strip(),
        "otel_jaeger_ui_url": settings.otel_jaeger_ui_url.strip(),
        "observability_stack": active_observability_stack(settings),
        "logfire_enabled": logfire_enabled,
        "logfire_configured": logfire_enabled and bool(settings.logfire_token.strip()),
        **sinks,
    }


def _read_jsonl_tail(path: Path, *, limit: int) -> tuple[list[dict[str, Any]], list[str]]:
    if limit <= 0:
        return [], []
    if not path.exists():
        return [], []

    rows_newest_first: list[dict[str, Any]] = []
    errors: list[str] = []
    fragment = b""
    bytes_scanned = 0
    line_from_end = 0

    def consume(raw_line: bytes) -> None:
        nonlocal line_from_end
        stripped = raw_line.strip()
        if not stripped or len(rows_newest_first) >= limit:
            return
        line_from_end += 1
        try:
            decoded = stripped.decode("utf-8")
            value = json.loads(decoded)
        except (UnicodeDecodeError, json.JSONDecodeError):
            if len(errors) < limit:
                errors.append(f"invalid_json_line:tail-{line_from_end}")
            return
        if isinstance(value, dict):
            rows_newest_first.append(value)

    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            position = stream.tell()
            while (
                position > 0
                and len(rows_newest_first) < limit
                and bytes_scanned < _JSONL_TAIL_MAX_SCAN_BYTES
            ):
                read_size = min(
                    _JSONL_TAIL_BLOCK_BYTES,
                    position,
                    _JSONL_TAIL_MAX_SCAN_BYTES - bytes_scanned,
                )
                if read_size <= 0:
                    break
                position -= read_size
                stream.seek(position)
                chunk = stream.read(read_size)
                bytes_scanned += len(chunk)
                parts = (chunk + fragment).split(b"\n")
                fragment = parts[0]
                for raw_line in reversed(parts[1:]):
                    consume(raw_line)
                    if len(rows_newest_first) >= limit:
                        break

            if position == 0 and fragment and len(rows_newest_first) < limit:
                consume(fragment)
            elif position > 0 and len(rows_newest_first) < limit:
                errors.append(f"tail_scan_limit_reached:{_JSONL_TAIL_MAX_SCAN_BYTES}")
    except FileNotFoundError:
        return [], []

    return list(reversed(rows_newest_first)), list(reversed(errors))


def _sanitize_observability_value(value: Any) -> tuple[Any, int]:
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        redacted = 0
        for key, nested in value.items():
            if _attribute_key_is_forbidden(key):
                redacted += 1
                continue
            clean_value, nested_redacted = _sanitize_observability_value(nested)
            clean[str(key)] = clean_value
            redacted += nested_redacted
        return clean, redacted
    if isinstance(value, (list, tuple)):
        clean_items: list[Any] = []
        redacted = 0
        for nested in value:
            clean_value, nested_redacted = _sanitize_observability_value(nested)
            clean_items.append(clean_value)
            redacted += nested_redacted
        return clean_items, redacted
    return value, 0


def _sanitize_attrs(attrs: Any) -> tuple[dict[str, Any], int]:
    if not isinstance(attrs, Mapping):
        return {}, 0
    clean, redacted = _sanitize_observability_value(attrs)
    return clean, redacted


def read_recent_spans(settings: Settings, *, limit: int = 100) -> dict[str, Any]:
    exporter = _exporter_name(settings)
    safe_limit = max(1, min(int(limit), 500))
    sinks = observability_sinks(settings)
    note = None
    items: list[dict[str, Any]] = []
    errors: list[str] = []
    redacted_count = 0

    if exporter == "jsonl":
        records, errors = _read_jsonl_tail(_get_traces_path(), limit=safe_limit)
        for record in records:
            attrs, redacted = _sanitize_attrs(record.get("attributes"))
            redacted_count += redacted
            items.append(
                {
                    "name": record.get("name"),
                    "trace_id": record.get("trace_id"),
                    "span_id": record.get("span_id"),
                    "start_ns": record.get("start_ns"),
                    "end_ns": record.get("end_ns"),
                    "duration_ms": record.get("duration_ms"),
                    "status": record.get("status"),
                    "attributes": attrs,
                }
            )
    elif exporter == "otlp":
        note = "traces export to OTLP; use Jaeger when reachable"
    elif exporter == "console":
        note = "traces export to console; no jsonl trace file is configured"
    else:
        errors.append(f"unsupported_trace_exporter:{exporter}")

    return {
        "exporter": exporter,
        "sink": sinks["traces_sink"],
        "items": items,
        "note": note,
        "errors": errors,
        "redacted_attribute_count": redacted_count,
    }


def read_runtime_metrics(settings: Settings, *, limit: int = 100) -> dict[str, Any]:
    exporter = _exporter_name(settings)
    safe_limit = max(1, min(int(limit), 500))
    records, errors = _read_jsonl_tail(_get_metrics_path(), limit=safe_limit)
    items: list[dict[str, Any]] = []
    redacted_count = 0
    for record in records:
        attrs, redacted = _sanitize_attrs(record.get("attributes"))
        redacted_count += redacted
        clean = {key: value for key, value in record.items() if key != "attributes"}
        clean["attributes"] = attrs
        items.append(clean)
    return {
        "exporter": exporter,
        "sink": str(_get_metrics_path()),
        "items": items,
        "note": None,
        "errors": errors,
        "redacted_attribute_count": redacted_count,
    }


def _probe_json_url(url: str, *, timeout_seconds: float) -> tuple[bool, str | None]:
    try:
        with urlopen(url, timeout=timeout_seconds) as response:
            status = getattr(response, "status", None) or response.getcode()
            content_type = response.headers.get("content-type", "")
            if 200 <= int(status) < 300 and "json" in content_type.lower():
                return True, None
            return False, f"unexpected_response:{status}"
    except HTTPError as exc:
        return False, f"http_error:{exc.code}"
    except (TimeoutError, URLError, OSError) as exc:
        return False, exc.__class__.__name__


def probe_observability_health(
    settings: Settings,
    *,
    timeout_seconds: float = 1.5,
) -> dict[str, Any]:
    exporter = _exporter_name(settings)
    sinks = observability_sinks(settings)
    notes: list[str] = []
    errors: list[str] = []
    jaeger_reachable: bool | None = None
    collector_reachable: bool | None = None

    if exporter == "otlp":
        notes.append("collector_probe_not_supported_without_health_endpoint")
        jaeger_url = settings.otel_jaeger_ui_url.strip().rstrip("/")
        if jaeger_url:
            ok, error = _probe_json_url(
                f"{jaeger_url}/api/services", timeout_seconds=timeout_seconds
            )
            jaeger_reachable = ok
            if error:
                errors.append(f"jaeger:{error}")
        else:
            notes.append("jaeger_url_not_configured")
    else:
        notes.append("reachability_probe_only_applies_to_otlp_exporter")

    return {
        "exporter": exporter,
        "traces_sink": sinks["traces_sink"],
        "metrics_sink": sinks["metrics_sink"],
        "collector_reachable": collector_reachable,
        "jaeger_reachable": jaeger_reachable,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "notes": notes,
        "errors": errors,
    }


# Instrument singletons. Populated by init_observability(). Access via
# getter functions (events_ingest_counter() etc.) so call sites pick up
# the current instrument after init_observability runs - module-level
# `from .. import X` would otherwise freeze the None binding.
_TRACER: trace.Tracer | None = None
_METER: Meter | None = None
_EVENTS_INGEST_COUNT: Counter | None = None
_EVENTS_REJECTED_COUNT: Counter | None = None
_EVENTS_DROPPED_COUNT: Counter | None = None
_EVENTS_INGEST_DURATION_MS: Histogram | None = None
_PROVIDER_RUNTIME_INVOCATIONS: Counter | None = None
_PROVIDER_RUNTIME_TTFT_MS: Histogram | None = None
_PROVIDER_RUNTIME_TOTAL_MS: Histogram | None = None
_PROVIDER_RUNTIME_CANCEL_ACK_MS: Histogram | None = None
_PROVIDER_RUNTIME_PROTOCOL_ERRORS: Counter | None = None
_PROVIDER_RESOLUTION_TOTAL: Counter | None = None
_PROVIDER_SERVICE_ROLE_RESOLUTION_TOTAL: Counter | None = None
_PROVIDER_VERIFICATIONS: Counter | None = None
_PROVIDER_CREDENTIAL_OPERATIONS: Counter | None = None
_PROVIDER_RESOLUTION_DURATION_MS: Histogram | None = None
_PROVIDER_CATALOG_COMPOSE_MS: Histogram | None = None

runtime_session_logger = logging.getLogger("pdo.runtime.session")
provider_runtime_logger = logging.getLogger("pdo.provider.runtime")


def events_ingest_counter() -> Counter | None:
    return _EVENTS_INGEST_COUNT


def events_rejected_counter() -> Counter | None:
    return _EVENTS_REJECTED_COUNT


def events_dropped_counter() -> Counter | None:
    return _EVENTS_DROPPED_COUNT


def events_ingest_duration_ms() -> Histogram | None:
    return _EVENTS_INGEST_DURATION_MS


def provider_runtime_invocations_counter() -> Counter | None:
    return _PROVIDER_RUNTIME_INVOCATIONS


def provider_runtime_ttft_ms() -> Histogram | None:
    return _PROVIDER_RUNTIME_TTFT_MS


def provider_runtime_total_ms() -> Histogram | None:
    return _PROVIDER_RUNTIME_TOTAL_MS


def provider_runtime_cancel_ack_ms() -> Histogram | None:
    return _PROVIDER_RUNTIME_CANCEL_ACK_MS


def provider_runtime_protocol_errors_counter() -> Counter | None:
    return _PROVIDER_RUNTIME_PROTOCOL_ERRORS


def provider_resolution_counter() -> Counter | None:
    return _PROVIDER_RESOLUTION_TOTAL


def provider_service_role_resolution_counter() -> Counter | None:
    return _PROVIDER_SERVICE_ROLE_RESOLUTION_TOTAL


def provider_verifications_counter() -> Counter | None:
    return _PROVIDER_VERIFICATIONS


def provider_credential_operations_counter() -> Counter | None:
    return _PROVIDER_CREDENTIAL_OPERATIONS


def provider_resolution_duration_ms() -> Histogram | None:
    return _PROVIDER_RESOLUTION_DURATION_MS


def provider_catalog_compose_ms() -> Histogram | None:
    return _PROVIDER_CATALOG_COMPOSE_MS


class _JsonlSpanExporter(SpanExporter):
    """Append completed spans as JSON-lines to the current traces path.

    The trace file handle stays open between exports. On Windows, closing a
    multi-megabyte file can block for hundreds of milliseconds while on-access
    scanners inspect it, and the synchronous span processor runs export() on
    the request path. Reusing the handle keeps export cost independent of file
    size; rotation hands the previous file's close() to a helper thread, and
    every export is flushed so tail readers see completed spans immediately.
    """

    def __init__(self) -> None:
        self._write_lock = threading.Lock()
        self._stream: BinaryIO | None = None
        self._path: Path | None = None

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        self._path = None
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    @staticmethod
    def _close_stream_later(stream: BinaryIO) -> None:
        def close() -> None:
            try:
                stream.close()
            except OSError:
                pass

        threading.Thread(target=close, name="pdo-jsonl-close", daemon=True).start()

    def _current_size(self, path: Path) -> int:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            self._close_stream()
            return 0
        if self._stream is None:
            return size
        if self._path != path:
            self._close_stream()
            return size
        try:
            open_size = os.fstat(self._stream.fileno()).st_size
        except OSError:
            self._close_stream()
        else:
            if open_size != size:
                # The path was deleted, truncated, or replaced externally;
                # reopen it from what is actually on disk.
                self._close_stream()
        return size

    def _rotate(self, path: Path) -> None:
        previous = self._stream
        self._stream = None
        self._path = None
        try:
            _rotate_jsonl(path, backup_count=_JSONL_BACKUP_COUNT)
        finally:
            if previous is not None:
                self._close_stream_later(previous)

    def _append_records(self, path: Path, records: list[dict[str, Any]]) -> None:
        payload = _bounded_jsonl_payload(records, max_bytes=_JSONL_MAX_BYTES)
        if not payload:
            return
        path = Path(path)
        current_size = self._current_size(path)
        if current_size > _JSONL_MAX_BYTES:
            # An old unbounded file must not survive as an equally unbounded backup.
            self._close_stream()
            _enforce_jsonl_retention(
                path,
                max_bytes=_JSONL_MAX_BYTES,
                backup_count=_JSONL_BACKUP_COUNT,
            )
        elif current_size + len(payload) > _JSONL_MAX_BYTES:
            self._rotate(path)
        if self._stream is None:
            self._stream = _open_jsonl_append(path)
            self._path = path
        try:
            self._stream.write(payload)
            self._stream.flush()
        except OSError:
            self._close_stream()
            raise

    def export(self, spans) -> SpanExportResult:
        records: list[dict[str, Any]] = []
        for span in spans:
            ctx = span.get_span_context()
            start = span.start_time or 0
            end = span.end_time or 0
            duration_ms = (end - start) / 1_000_000 if start and end else None
            attrs = dict(span.attributes) if span.attributes else {}
            records.append(
                {
                    "name": span.name,
                    "trace_id": f"{ctx.trace_id:032x}",
                    "span_id": f"{ctx.span_id:016x}",
                    "start_ns": start,
                    "end_ns": end,
                    "duration_ms": duration_ms,
                    "status": span.status.status_code.name,
                    "attributes": attrs,
                }
            )
        path = _get_traces_path()
        with self._write_lock:
            self._append_records(path, records)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:  # pragma: no cover - lifecycle
        with self._write_lock:
            self._close_stream()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        with self._write_lock:
            if self._stream is not None:
                try:
                    self._stream.flush()
                except OSError:
                    self._close_stream()
        return True


class _JsonlMetricExporter(MetricExporter):
    """Append metric points as JSON-lines to the current metrics path."""

    def __init__(self) -> None:
        super().__init__()
        self._write_lock = threading.Lock()

    def export(self, metrics_data, timeout_millis: float = 10_000, **kwargs) -> MetricExportResult:
        records: list[dict[str, Any]] = []
        for resource_metrics in metrics_data.resource_metrics:
            for scope_metrics in resource_metrics.scope_metrics:
                for metric in scope_metrics.metrics:
                    data = metric.data
                    for point in data.data_points:
                        attrs = dict(point.attributes) if point.attributes else {}
                        rec: dict[str, Any] = {
                            "name": metric.name,
                            "unit": metric.unit,
                            "time_unix_nano": getattr(point, "time_unix_nano", None),
                            "attributes": attrs,
                        }
                        if hasattr(point, "value"):
                            rec["value"] = point.value
                        if hasattr(point, "sum"):
                            rec["sum"] = point.sum
                        if hasattr(point, "count"):
                            rec["count"] = point.count
                        if hasattr(point, "bucket_counts"):
                            rec["bucket_counts"] = list(point.bucket_counts)
                            rec["explicit_bounds"] = list(point.explicit_bounds)
                        records.append(rec)
        path = _get_metrics_path()
        with self._write_lock:
            _write_jsonl_snapshot(path, records)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs) -> None:  # pragma: no cover
        pass


_INITIALIZED = False
_INIT_LOCK = threading.Lock()
_SPAN_PROCESSOR: SpanProcessor | None = None
_METER_PROVIDER: MeterProvider | None = None
_TRACER_PROVIDER: TracerProvider | None = None


def init_observability(data_dir: Path, settings: Settings | None = None) -> None:
    """Install global tracer + meter providers wired to the JSON-lines exporters.

    Idempotent. First call installs the providers; later calls only update
    the export paths via set_export_paths() so tests reusing the same
    process across TemporaryDirectory boundaries still see fresh files.
    """
    global _INITIALIZED, _TRACER, _METER, _SPAN_PROCESSOR, _METER_PROVIDER, _TRACER_PROVIDER
    global \
        _EVENTS_INGEST_COUNT, \
        _EVENTS_REJECTED_COUNT, \
        _EVENTS_DROPPED_COUNT, \
        _EVENTS_INGEST_DURATION_MS
    global _PROVIDER_RUNTIME_INVOCATIONS, _PROVIDER_RUNTIME_TTFT_MS, _PROVIDER_RUNTIME_TOTAL_MS
    global _PROVIDER_RUNTIME_CANCEL_ACK_MS, _PROVIDER_RUNTIME_PROTOCOL_ERRORS
    global _PROVIDER_RESOLUTION_TOTAL, _PROVIDER_SERVICE_ROLE_RESOLUTION_TOTAL
    global _PROVIDER_VERIFICATIONS, _PROVIDER_CREDENTIAL_OPERATIONS
    global _PROVIDER_RESOLUTION_DURATION_MS, _PROVIDER_CATALOG_COMPOSE_MS

    set_export_paths(data_dir)

    with _INIT_LOCK:
        if _INITIALIZED:
            return

        settings = settings or Settings()
        tracer_provider = TracerProvider(
            resource=Resource.create(
                {
                    "service.name": settings.otel_service_name,
                    "service.namespace": "pdo",
                }
            )
        )
        span_processor = _build_span_processor(settings)
        tracer_provider.add_span_processor(span_processor)
        if isinstance(trace.get_tracer_provider(), ProxyTracerProvider):
            trace.set_tracer_provider(tracer_provider)
        _TRACER_PROVIDER = tracer_provider
        _SPAN_PROCESSOR = span_processor
        _TRACER = trace.get_tracer("pdo.runtime")

        reader = PeriodicExportingMetricReader(
            _JsonlMetricExporter(),
            export_interval_millis=5_000,
        )
        meter_provider = MeterProvider(metric_readers=[reader])
        metrics.set_meter_provider(meter_provider)
        _METER_PROVIDER = meter_provider
        _METER = metrics.get_meter("pdo.runtime")

        _EVENTS_INGEST_COUNT = _METER.create_counter(
            "pdo.runtime.events.ingest.count",
            description="Runtime events accepted by the runtime event ingestion seam",
        )
        _EVENTS_REJECTED_COUNT = _METER.create_counter(
            "pdo.runtime.events.rejected.count",
            description="Runtime events rejected by the runtime event ingestion seam",
        )
        _EVENTS_DROPPED_COUNT = _METER.create_counter(
            "pdo.runtime.events.dropped.count",
            description="Host bounded-queue drops surfaced via runtime.events.dropped",
        )
        _EVENTS_INGEST_DURATION_MS = _METER.create_histogram(
            "pdo.runtime.events.ingest.duration_ms",
            unit="ms",
            description="End-to-end latency of runtime event ingestion",
        )
        _PROVIDER_RUNTIME_INVOCATIONS = _METER.create_counter(
            "pdo.provider.runtime.invocations",
            description="Terminal PDO provider runtime invocations",
        )
        _PROVIDER_RUNTIME_TTFT_MS = _METER.create_histogram(
            "pdo.provider.runtime.ttft_ms",
            unit="ms",
            description="PDO provider runtime first text latency",
        )
        _PROVIDER_RUNTIME_TOTAL_MS = _METER.create_histogram(
            "pdo.provider.runtime.total_ms",
            unit="ms",
            description="PDO provider runtime total invocation latency",
        )
        _PROVIDER_RUNTIME_CANCEL_ACK_MS = _METER.create_histogram(
            "pdo.provider.runtime.cancel_ack_ms",
            unit="ms",
            description="PDO provider runtime cancellation acknowledgement latency",
        )
        _PROVIDER_RUNTIME_PROTOCOL_ERRORS = _METER.create_counter(
            "pdo.provider.runtime.protocol_errors",
            description="PDO provider runtime protocol errors",
        )
        _PROVIDER_RESOLUTION_TOTAL = _METER.create_counter(
            "pdo.provider.resolution.total",
            description="Terminal PDO provider connection resolutions",
        )
        _PROVIDER_SERVICE_ROLE_RESOLUTION_TOTAL = _METER.create_counter(
            "pdo.provider.service_role.resolution.total",
            description="Terminal PDO provider Service Role resolutions",
        )
        _PROVIDER_VERIFICATIONS = _METER.create_counter(
            "pdo.provider.verifications",
            description="Terminal PDO provider verification operations",
        )
        _PROVIDER_CREDENTIAL_OPERATIONS = _METER.create_counter(
            "pdo.provider.credential.operations",
            description="Terminal PDO provider credential broker operations",
        )
        _PROVIDER_RESOLUTION_DURATION_MS = _METER.create_histogram(
            "pdo.provider.resolution.duration_ms",
            unit="ms",
            description="PDO provider connection resolution latency",
        )
        _PROVIDER_CATALOG_COMPOSE_MS = _METER.create_histogram(
            "pdo.provider.catalog.compose_ms",
            unit="ms",
            description="PDO provider catalog composition latency",
        )

        _INITIALIZED = True


def _build_span_processor(settings: Settings) -> SpanProcessor:
    exporter = _build_span_exporter(settings)
    exporter_name = settings.otel_traces_exporter.strip().lower()
    # The managed localhost launcher opts in so file I/O stays off the request path.
    # Preserve immediate file readback for existing JSONL compatibility callers.
    if exporter_name == "console" or (
        exporter_name == "jsonl" and not settings.otel_jsonl_batch_enabled
    ):
        return SimpleSpanProcessor(exporter)
    return BatchSpanProcessor(exporter)


def _build_span_exporter(settings: Settings) -> SpanExporter:
    exporter = settings.otel_traces_exporter.strip().lower()
    if exporter == "jsonl":
        return _JsonlSpanExporter()
    if exporter == "console":
        return ConsoleSpanExporter()
    if exporter == "otlp":
        endpoint = settings.otel_exporter_otlp_endpoint.strip()
        if endpoint:
            return OTLPSpanExporter(endpoint=endpoint)
        return OTLPSpanExporter()
    raise RuntimeError(f"unsupported OTEL_TRACES_EXPORTER: {settings.otel_traces_exporter}")


def get_tracer() -> trace.Tracer:
    """Return the pdo.runtime Tracer. Falls back to a no-op if uninitialized."""
    if _TRACER is None:
        return trace.get_tracer("pdo.runtime")
    return _TRACER


def get_meter() -> Meter:
    """Return the pdo.runtime Meter. Falls back to a no-op if uninitialized."""
    if _METER is None:
        return metrics.get_meter("pdo.runtime")
    return _METER


def force_flush(timeout_millis: int = 1_000) -> None:
    """Synchronously flush spans and metrics. Used by tests to assert on files."""
    if _SPAN_PROCESSOR is not None:
        _SPAN_PROCESSOR.force_flush(timeout_millis=timeout_millis)
    if _METER_PROVIDER is not None:
        _METER_PROVIDER.force_flush(timeout_millis=timeout_millis)
