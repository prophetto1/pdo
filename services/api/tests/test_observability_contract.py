from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter

from app import main as api_main
from app import observability
from app.endpoint_contract import endpoint_definitions_for_app, endpoint_policy_for_path
from app.observability import runtime as observability_runtime
from app.settings import Settings
from conftest import pdo_test_configure, mint_test_session, session_headers


IGNORED_FASTAPI_ROUTES = {
    ("GET", "/docs"),
    ("GET", "/docs/oauth2-redirect"),
    ("GET", "/openapi.json"),
    ("GET", "/redoc"),
}
SAFE_METHODS = {"DELETE", "GET", "PATCH", "POST", "PUT"}


def _configure_observability_client(
    tmp_path, *, client_host: str = "127.0.0.1"
) -> TestClient:
    pdo_test_configure(tmp_path)
    api_main.runtime_context.config = api_main.config
    mint_test_session(api_main)
    return TestClient(api_main.app, client=(client_host, 55123))


class RecordingOTLPSpanExporter(SpanExporter):
    endpoints: list[str | None] = []

    def __init__(self, endpoint: str | None = None, **_: object) -> None:
        self.endpoint = endpoint
        self.endpoints.append(endpoint)

    def export(self, spans: object):
        from opentelemetry.sdk.trace.export import SpanExportResult

        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def test_observed_endpoint_catalog_matches_fastapi_routes() -> None:
    actual_routes: set[tuple[str, str]] = set()
    for route in api_main.app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods or set():
            if method in SAFE_METHODS and (method, route.path) not in IGNORED_FASTAPI_ROUTES:
                actual_routes.add((method, route.path))

    catalog_routes = {
        (endpoint["method"], endpoint["path"])
        for endpoint in observability.observed_endpoint_catalog()
    }

    assert catalog_routes == actual_routes


def test_identify_endpoint_uses_route_templates_instead_of_raw_ids() -> None:
    endpoint = observability.identify_endpoint(
        "DELETE",
        "/api/jobs/job-123/messages/msg-456",
    )

    assert endpoint is not None
    assert endpoint.path == "/api/jobs/{job_id}/messages/{msg_id}"
    assert endpoint.span_name == "pdo.api.jobs.messages.delete"


def test_observability_endpoint_lists_span_names(postgres_db, tmp_path) -> None:
    client = _configure_observability_client(tmp_path)

    response = client.get("/observability/endpoints", headers=session_headers())

    assert response.status_code == 200
    endpoints = response.json()
    assert any(
        endpoint["span_name"] == "pdo.api.observability.endpoints.list" for endpoint in endpoints
    )
    assert all(endpoint["span_name"].startswith("pdo.api.") for endpoint in endpoints)


def test_provider_runtime_observability_contract_has_safe_bounded_instruments() -> None:
    api_source = (
        Path(observability_runtime.__file__).resolve().parents[1]
        / "runtime"
        / "provider_process.py"
    ).read_text(encoding="utf-8")
    subscription_source = (
        Path(observability_runtime.__file__).resolve().parents[1]
        / "runtime"
        / "subscription_process.py"
    ).read_text(encoding="utf-8")

    for source in (api_source, subscription_source):
        assert 'provider_span("provider.runtime.invoke"' in source
        assert '"provider.runtime.terminal"' in source
        assert '"pdo.provider.runtime.invocations"' in source
        assert '"pdo.provider.runtime.total_ms"' in source
    span_window = api_source[
        api_source.index("span_attrs =") : api_source.index("process_stream =")
    ]
    assert "request.api_key" not in span_window
    assert "request.messages" not in span_window
    subscription_start = subscription_source.index("span_attrs =")
    subscription_window = subscription_source[
        subscription_start : subscription_source.index("with provider_span", subscription_start)
    ]
    assert "turn.messages" not in subscription_window
    assert "turn.system" not in subscription_window


def test_endpoint_contract_classifies_auth_and_proxy_surfaces() -> None:
    endpoints = {
        (endpoint.method, endpoint.path): endpoint
        for endpoint in endpoint_definitions_for_app(api_main.app)
    }

    assert endpoints[("GET", "/observability/endpoints")].auth == "platform-operator"
    assert endpoints[("GET", "/observability/endpoints")].proxy == "observability"
    assert endpoints[("GET", "/observability/endpoints")].surface == "observability"
    assert endpoints[("GET", "/observability/status")].auth == "platform-operator"
    assert endpoints[("GET", "/observability/traces")].proxy == "observability"
    assert endpoints[("GET", "/observability/metrics")].proxy == "observability"
    assert endpoints[("GET", "/observability/health")].proxy == "observability"

    assert endpoints[("GET", "/api/runtime/ports")].auth == "public"
    assert endpoints[("GET", "/api/runtime/ports")].proxy == "api"

    assert endpoints[("PATCH", "/api/settings")].auth == "user-session"
    assert endpoints[("PATCH", "/api/settings")].surface == "settings"

    assert endpoints[("POST", "/api/register")].auth == "runtime-connection-bearer"
    assert ("GET", "/api/poll/{agent_name}") not in endpoints
    assert endpoints[("GET", "/api/terminal/{agent_name}")].auth == "platform-operator"

    assert endpoints[("GET", "/uploads/{filename}")].auth == "public"
    assert endpoints[("GET", "/uploads/{filename}")].proxy == "uploads"

    assert endpoints[("GET", "/api/roles")].auth == "user-session-or-local-agent-bearer"
    assert (
        endpoints[("POST", "/api/roles/{agent_name}")].auth == "user-session-or-local-agent-bearer"
    )
    assert endpoint_policy_for_path("GET", "/api/roles-extra").auth == "user-session"

    assert endpoints[("GET", "/api/git/repositories/search")].auth == "user-session"
    assert endpoints[("GET", "/api/git/repositories/search")].surface == "home-start"
    assert endpoints[("GET", "/api/git/branches/search")].surface == "home-start"
    assert endpoints[("GET", "/api/model-providers")].surface == "board"
    assert endpoints[("POST", "/api/model-providers")].surface == "board"
    assert endpoints[("POST", "/api/model-providers")].auth == "platform-operator"
    assert endpoints[("PATCH", "/api/model-providers/{provider_id}")].auth == "platform-operator"
    assert endpoints[("DELETE", "/api/model-providers/{provider_id}")].auth == "platform-operator"
    assert endpoints[("PUT", "/api/workspace/file")].auth == "platform-operator"
    project_workspace = endpoints[
        (
            "GET",
            "/api/o/{organization_public_id}/projects/{project_public_id}"
            "/conversations/{session_hash}/workspace/file",
        )
    ]
    assert project_workspace.auth == "platform-operator"
    assert project_workspace.scope == "organization_project_session"
    assert project_workspace.canonical_status == "canonical"


def test_observability_catalog_exposes_contract_metadata(postgres_db, tmp_path) -> None:
    client = _configure_observability_client(tmp_path)

    response = client.get("/observability/endpoints", headers=session_headers())

    assert response.status_code == 200
    endpoint = next(
        item
        for item in response.json()
        if item["method"] == "PATCH" and item["path"] == "/api/settings"
    )
    assert endpoint["auth"] == "user-session"
    assert endpoint["proxy"] == "api"
    assert endpoint["route_name"] == "patch_settings"
    assert endpoint["surface"] == "settings"


def test_observability_status_reports_trace_exporter(
    postgres_db,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", " http://127.0.0.1:8838/v1/traces ")
    monkeypatch.setenv("OTEL_JAEGER_UI_URL", " http://127.0.0.1:8886 ")
    monkeypatch.setenv("LOGFIRE_ENABLED", "true")
    monkeypatch.setenv("LOGFIRE_TOKEN", "test-logfire-token")
    client = _configure_observability_client(tmp_path)

    response = client.get("/observability/status", headers=session_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "active"
    assert body["service_name"] == "pdo-api"
    assert body["otel_service_name"] == "pdo-api"
    assert body["otel_traces_exporter"] == "otlp"
    assert body["otel_exporter_otlp_endpoint"] == "http://127.0.0.1:8838/v1/traces"
    assert body["otel_jaeger_ui_url"] == "http://127.0.0.1:8886"
    assert body["traces_sink"] == "http://127.0.0.1:8838/v1/traces"
    assert body["metrics_sink"].endswith("otel_metrics.jsonl")
    assert body["observability_stack"] == [
        "opentelemetry",
        "otel-collector",
        "jaeger",
        "logfire",
    ]
    assert body["logfire_enabled"] is True
    assert body["logfire_configured"] is True


def test_observability_status_defaults_to_jsonl_without_jaeger_fallback(
    postgres_db,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OTEL_TRACES_EXPORTER", raising=False)
    monkeypatch.delenv("OTEL_JAEGER_UI_URL", raising=False)
    client = _configure_observability_client(tmp_path)

    response = client.get("/observability/status", headers=session_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "active"
    assert body["otel_traces_exporter"] == "jsonl"
    assert body["otel_jaeger_ui_url"] == ""
    assert body["observability_stack"] == ["opentelemetry", "jsonl-file"]
    assert body["traces_sink"].endswith("otel_traces.jsonl")
    assert body["metrics_sink"].endswith("otel_metrics.jsonl")


def test_observability_readback_returns_stable_envelopes_and_redacts_forbidden_attrs(
    postgres_db,
    tmp_path,
) -> None:
    client = _configure_observability_client(tmp_path)
    observability_runtime.set_export_paths(tmp_path)
    traces_path = tmp_path / "otel_traces.jsonl"
    metrics_path = tmp_path / "otel_metrics.jsonl"
    traces_path.write_text(
        json.dumps(
            {
                "name": "pdo.api.test.read",
                "trace_id": "a" * 32,
                "span_id": "b" * 16,
                "start_ns": 1,
                "end_ns": 3,
                "duration_ms": 0.002,
                "status": "OK",
                "attributes": {
                    "pdo.endpoint.surface": "observability",
                    "token": "secret-value",
                    "safe_nested": {
                        "phase": "bounded",
                        "providerBody": "must-not-return",
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    metrics_path.write_text(
        json.dumps(
            {
                "name": "pdo.runtime.events.ingest.count",
                "unit": "1",
                "time_unix_nano": 2,
                "value": 1,
                "attributes": {
                    "event.type": "runtime",
                    "password": "secret-value",
                    "safe_nested": [
                        {"result": "ok"},
                        {"ApiKey": "must-not-return"},
                    ],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    traces = client.get("/observability/traces?limit=500", headers=session_headers())
    metrics = client.get("/observability/metrics", headers=session_headers())

    assert traces.status_code == 200
    traces_body = traces.json()
    assert traces_body["exporter"] == "jsonl"
    assert traces_body["note"] is None
    assert traces_body["errors"] == []
    assert traces_body["redacted_attribute_count"] == 2
    assert traces_body["items"][0]["attributes"] == {
        "pdo.endpoint.surface": "observability",
        "safe_nested": {"phase": "bounded"},
    }

    assert metrics.status_code == 200
    metrics_body = metrics.json()
    assert metrics_body["exporter"] == "jsonl"
    assert metrics_body["note"] is None
    assert metrics_body["redacted_attribute_count"] == 2
    assert metrics_body["items"][0]["attributes"] == {
        "event.type": "runtime",
        "safe_nested": [{"result": "ok"}, {}],
    }


def test_observability_otlp_traces_keep_stable_envelope(
    postgres_db, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:8838/v1/traces")
    client = _configure_observability_client(tmp_path)

    response = client.get("/observability/traces", headers=session_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["exporter"] == "otlp"
    assert body["sink"] == "http://127.0.0.1:8838/v1/traces"
    assert body["items"] == []
    assert body["note"] == "traces export to OTLP; use Jaeger when reachable"
    assert body["errors"] == []


def test_observability_health_probe_reports_unknown_collector_without_health_endpoint(
    postgres_db,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:8838/v1/traces")
    monkeypatch.setenv("OTEL_JAEGER_UI_URL", "http://127.0.0.1:8886")
    monkeypatch.setattr(
        observability_runtime,
        "_probe_json_url",
        lambda url, timeout_seconds: (True, None),
    )
    client = _configure_observability_client(tmp_path)

    response = client.get("/observability/health", headers=session_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["exporter"] == "otlp"
    assert body["collector_reachable"] is None
    assert body["jaeger_reachable"] is True
    assert body["notes"] == ["collector_probe_not_supported_without_health_endpoint"]
    assert body["errors"] == []


def test_observability_endpoints_require_auth_session(postgres_db, tmp_path) -> None:
    _configure_observability_client(tmp_path)
    client = TestClient(api_main.app)

    for path in (
        "/observability/endpoints",
        "/observability/status",
        "/observability/traces",
        "/observability/metrics",
        "/observability/health",
    ):
        assert client.get(path).status_code == 401


def test_observability_endpoints_reject_remote_sessions(postgres_db, tmp_path) -> None:
    client = _configure_observability_client(tmp_path, client_host="203.0.113.10")

    for path in (
        "/observability/endpoints",
        "/observability/status",
        "/observability/traces",
        "/observability/metrics",
        "/observability/health",
    ):
        response = client.get(path, headers=session_headers())
        assert response.status_code == 403
        assert response.json()["detail"] == "host actions require the signed-in local runtime on loopback"


def test_console_tracing_uses_synchronous_span_processor() -> None:
    processor = observability._build_span_processor(Settings(OTEL_TRACES_EXPORTER="console"))

    assert isinstance(processor, SimpleSpanProcessor)
    processor.shutdown()


def test_jsonl_tracing_uses_synchronous_span_processor() -> None:
    processor = observability._build_span_processor(Settings(OTEL_TRACES_EXPORTER="jsonl"))

    assert isinstance(processor, SimpleSpanProcessor)
    processor.shutdown()


def test_otlp_tracing_uses_batch_span_processor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observability_runtime, "OTLPSpanExporter", RecordingOTLPSpanExporter)

    processor = observability._build_span_processor(Settings(OTEL_TRACES_EXPORTER="otlp"))

    assert isinstance(processor, BatchSpanProcessor)
    processor.shutdown()


def test_otlp_exporter_trims_configured_trace_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    RecordingOTLPSpanExporter.endpoints = []
    monkeypatch.setattr(observability_runtime, "OTLPSpanExporter", RecordingOTLPSpanExporter)

    exporter = observability._build_span_exporter(
        Settings(
            OTEL_TRACES_EXPORTER="otlp",
            OTEL_EXPORTER_OTLP_ENDPOINT=" http://127.0.0.1:1738/v1/traces ",
        )
    )

    assert isinstance(exporter, RecordingOTLPSpanExporter)
    assert RecordingOTLPSpanExporter.endpoints == ["http://127.0.0.1:1738/v1/traces"]


def test_otlp_exporter_uses_default_endpoint_when_config_is_blank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    RecordingOTLPSpanExporter.endpoints = []
    monkeypatch.setattr(observability_runtime, "OTLPSpanExporter", RecordingOTLPSpanExporter)

    exporter = observability._build_span_exporter(
        Settings(
            OTEL_TRACES_EXPORTER="otlp",
            OTEL_EXPORTER_OTLP_ENDPOINT="   ",
        )
    )

    assert isinstance(exporter, RecordingOTLPSpanExporter)
    assert RecordingOTLPSpanExporter.endpoints == [None]


def test_unsupported_trace_exporter_fails_closed() -> None:
    with pytest.raises(RuntimeError, match="unsupported OTEL_TRACES_EXPORTER"):
        observability._build_span_exporter(Settings(OTEL_TRACES_EXPORTER="zipkin"))


def test_registry_metadata_reaches_endpoint_catalog() -> None:
    endpoints = {(e.method, e.path): e for e in endpoint_definitions_for_app(api_main.app)}

    settings = endpoints[("PATCH", "/api/settings")]
    assert settings.scope == "user"
    assert settings.canonical_status == "canonical"
    assert settings.data_owner == "user_appearance_settings"

    send = endpoints[("POST", "/api/send")]
    assert send.scope == "organization_project_session"
    assert send.canonical_status == "canonical"
    assert send.data_owner == "chat_messages; agent bearer + scope query"

    observed = endpoints[("GET", "/observability/endpoints")]
    assert observed.scope == "public"
    assert observed.canonical_status == "internal"

    status = endpoints[("GET", "/schemas/endpoint-contracts/status")]
    assert status.canonical_status == "internal"
    assert status.response_model == "coverage_status dict"

    account = endpoints[("GET", "/api/user/account")]
    assert account.scope == "user"
    assert account.canonical_status == "canonical"

    catalog_entry = next(
        item
        for item in observability_runtime.observed_endpoint_catalog()
        if item["method"] == "PATCH" and item["path"] == "/api/settings"
    )
    for key in ("scope", "canonical_status", "data_owner", "request_model", "response_model"):
        assert key in catalog_entry


class _RecordingSpan:
    def __init__(self) -> None:
        self.attributes: dict[str, object] = {}

    def set_attribute(self, key: str, value: object) -> None:
        self.attributes[key] = value


def test_endpoint_span_attributes_exclude_forbidden_identifiers() -> None:
    definition = next(
        e for e in endpoint_definitions_for_app(api_main.app) if e.path == "/api/send"
    )
    span = _RecordingSpan()
    observability_runtime._set_endpoint_span_attributes(span, definition)

    forbidden_fragments = ("user_id", "session_hash", "email", "token", "filename")
    for key in span.attributes:
        for fragment in forbidden_fragments:
            assert fragment not in key.lower(), f"forbidden attribute key: {key}"
    allowed_prefixes = ("pdo.endpoint.", "http.request.method", "http.route")
    for key in span.attributes:
        assert key.startswith(allowed_prefixes), f"unexpected span attribute: {key}"
