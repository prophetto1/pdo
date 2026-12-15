"""Residual unscoped store callsite tests (ADR-001 Phase 1 Task 7b)."""

from __future__ import annotations

import importlib
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import conftest
from tests.postgres_support import require_test_database_url


@pytest.fixture(scope="module", autouse=True)
def residual_telemetry_dir(tmp_path_factory):
    from app.observability import runtime

    # Process-wide exporters can finish after an individual app directory is removed.
    directory = tmp_path_factory.mktemp("residual-telemetry")
    set_export_paths = runtime.set_export_paths
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runtime, "set_export_paths", lambda _data_dir: set_export_paths(directory))
        yield directory


def _configured_app(postgres_db):
    from app import main as app_module
    from app.stores.identity_db import SqlAlchemyIdentityStore

    app_module = importlib.reload(app_module)
    tmp = tempfile.TemporaryDirectory()
    database_url = require_test_database_url()
    app_module.configure(
        {
            "server": {
                "port": 8840,
                "data_dir": tmp.name,
                "remote_agent_token": "remote-test-token",
            },
            "database": {"mode": "postgres", "url": database_url},
            "agents": {
                "codex": {
                    "command": "codex",
                    "cwd": "..",
                    "color": "#10a37f",
                    "label": "Codex",
                }
            },
            "routing": {"default": "none", "max_agent_hops": 4},
            "images": {"upload_dir": f"{tmp.name}/uploads", "max_size_mb": 10},
            "mcp": {"http_port": 8841, "sse_port": 8842},
        },
        session_token="residual-callsites-test",
    )
    app_module.app.state.identity_store = SqlAlchemyIdentityStore(postgres_db)
    conftest.mint_test_session(app_module)
    return app_module, tmp


def test_late_exports_leave_residual_app_directory_removed(postgres_db, residual_telemetry_dir):
    from opentelemetry.sdk.metrics.export import MetricsData
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.trace import SpanContext

    from app.observability import runtime

    _, tmp = _configured_app(postgres_db)
    root = Path(tmp.name)
    tmp.cleanup()
    assert not root.exists()

    span = ReadableSpan(name=f"closed-{root.name}", context=SpanContext(1, 2, is_remote=False))
    runtime._JsonlSpanExporter().export([span])
    runtime._JsonlMetricExporter().export(MetricsData(resource_metrics=[]))

    assert not root.exists()
    assert span.name in (residual_telemetry_dir / "otel_traces.jsonl").read_text(encoding="utf-8")
    assert runtime._get_metrics_path() == residual_telemetry_dir / "otel_metrics.jsonl"
    assert runtime._get_metrics_path().is_file()


def test_timeline_add_skips_without_active_session(postgres_db):
    app_module, tmp = _configured_app(postgres_db)
    try:
        result = app_module._timeline_add(
            None,
            sender="system",
            text="should not persist",
            skip_reason="test_skip",
        )
        assert result is None
    finally:
        tmp.cleanup()


def test_register_agent_without_governed_runtime_is_rejected(postgres_db):
    app_module, tmp = _configured_app(postgres_db)
    try:
        with TestClient(app_module.app, client=("127.0.0.1", 50000)) as client:
            response = client.post(
                "/api/register",
                json={"base": "codex"},
                headers={"X-PDO-Remote-Token": "remote-test-token"},
            )
            assert response.status_code == 403
            assert response.json() == {
                "error": "agent registration requires an exact governed runtime launch"
            }
    finally:
        tmp.cleanup()


def test_register_agent_cannot_self_select_project_board(postgres_db):
    app_module, tmp = _configured_app(postgres_db)
    try:
        with TestClient(app_module.app, client=("127.0.0.1", 50000)) as client:
            response = client.post(
                "/api/register",
                json={"base": "codex", **conftest.board_scope_params()},
                headers={"X-PDO-Remote-Token": "remote-test-token"},
            )
            assert response.status_code == 403
            assert response.json() == {
                "error": "agent registration requires an exact governed runtime launch"
            }
            assert not app_module.registry.is_registered("codex")
    finally:
        tmp.cleanup()


def test_shared_remote_token_cannot_reclaim_governed_actor_base(postgres_db):
    app_module, tmp = _configured_app(postgres_db)
    try:
        app_module.registry.seed(
            {"agent-principal-01": {"label": "Principal", "color": "#b45309"}},
            governed=True,
        )
        with TestClient(app_module.app, client=("127.0.0.1", 50000)) as client:
            response = client.post(
                "/api/register",
                json={"base": "agent-principal-01", "singleton": True},
                headers={"X-PDO-Remote-Token": "remote-test-token"},
            )
            assert response.status_code == 403
            assert response.json() == {
                "error": "agent registration requires an exact governed runtime launch"
            }
            assert not app_module.registry.is_registered("agent-principal-01")
    finally:
        tmp.cleanup()


def test_on_session_change_skips_without_active_session(postgres_db):
    app_module, tmp = _configured_app(postgres_db)
    try:
        app_module._on_session_change(
            "complete",
            {
                "id": 1,
                "template_name": "Test",
                "channel": "general",
                "output_message_id": None,
            },
        )
    finally:
        tmp.cleanup()
