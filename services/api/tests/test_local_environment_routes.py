from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.auth.local_runtime import require_local_runtime_session
from app.local_response_capture import ResponseCaptureService
from app.routes.local_environment import router as local_environment_router


def _service(tmp_path: Path) -> tuple[ResponseCaptureService, Path, Path]:
    codex_home = tmp_path / "codex-home"
    destination = tmp_path / "captures"
    service = ResponseCaptureService(
        pdo_home=tmp_path / "pdo-home",
        codex_home=codex_home,
        now=lambda: datetime(2026, 8, 19, 12, 0, 0, tzinfo=timezone.utc),
    )
    return service, codex_home, destination


def _app(service: ResponseCaptureService, *, authenticated: bool) -> FastAPI:
    app = FastAPI()
    app.state.local_response_capture_service = service
    app.include_router(local_environment_router)
    if authenticated:
        app.dependency_overrides[require_local_runtime_session] = lambda: {
            "user_id": "operator"
        }
    return app


def _csrf_headers(client: TestClient) -> dict[str, str]:
    client.cookies.set("pdo_session", "test-session")
    client.cookies.set("pdo_csrf", "test-csrf")
    return {"X-CSRF-Token": "test-csrf"}


def _write_qualifying_session(codex_home: Path) -> None:
    transcript = codex_home / "sessions" / "2026" / "08" / "19" / "route-test.jsonl"
    transcript.parent.mkdir(parents=True)
    records = [
        {
            "timestamp": "2026-08-19T10:00:00Z",
            "type": "session_meta",
            "payload": {"id": "session-route"},
        },
        {
            "timestamp": "2026-08-19T10:01:00Z",
            "type": "turn_context",
            "payload": {"turn_id": "turn-route", "model": "gpt-test"},
        },
        {
            "timestamp": "2026-08-19T10:02:00Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "id": "msg-route",
                "role": "assistant",
                "phase": "final_answer",
                "content": [{"type": "output_text", "text": "one\ntwo\nthree"}],
            },
        },
    ]
    transcript.write_text(
        "".join(json.dumps(record) + "\n" for record in records),
        encoding="utf-8",
        newline="",
    )


def test_response_capture_status_requires_platform_operator(tmp_path: Path) -> None:
    service, _codex_home, _destination = _service(tmp_path)
    with TestClient(_app(service, authenticated=False)) as client:
        response = client.get(
            "/api/local-runtime/local-environment/response-capture"
        )

    assert response.status_code == 401
    assert response.json() == {"detail": "missing session token"}


def test_platform_operator_reads_default_response_capture_status(tmp_path: Path) -> None:
    service, _codex_home, _destination = _service(tmp_path)
    with TestClient(_app(service, authenticated=True)) as client:
        response = client.get(
            "/api/local-runtime/local-environment/response-capture"
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["enabled"] is False
    assert payload["minimum_final_lines"] == 200
    assert payload["config_exists"] is False
    assert payload["paths"]["pdo_home"].endswith("pdo-home")


def test_platform_operator_saves_response_capture_settings(tmp_path: Path) -> None:
    service, _codex_home, destination = _service(tmp_path)
    app = _app(service, authenticated=True)
    with TestClient(app) as client:
        headers = _csrf_headers(client)
        response = client.put(
            "/api/local-runtime/local-environment/response-capture",
            headers=headers,
            json={
                "enabled": True,
                "minimum_final_lines": 250,
                "destination": str(destination),
            },
        )
        reloaded = client.get(
            "/api/local-runtime/local-environment/response-capture"
        )

    assert response.status_code == 200, response.text
    assert response.json()["enabled"] is True
    assert response.json()["minimum_final_lines"] == 250
    assert response.json()["destination"] == str(destination.resolve())
    assert reloaded.json() == response.json()


def test_platform_operator_runs_capture_without_returning_response_text(
    tmp_path: Path,
) -> None:
    service, codex_home, destination = _service(tmp_path)
    _write_qualifying_session(codex_home)
    service.save_settings(
        enabled=True,
        minimum_final_lines=3,
        destination=str(destination),
    )
    with TestClient(_app(service, authenticated=True)) as client:
        headers = _csrf_headers(client)
        response = client.post(
            "/api/local-runtime/local-environment/response-capture/run",
            headers=headers,
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["captured"] == 1
    assert payload["items"][0]["status"] == "captured"
    assert "text" not in payload["items"][0]
    assert "one\ntwo\nthree" not in response.text


def test_response_capture_routes_reject_non_loopback_clients(tmp_path: Path) -> None:
    service, _codex_home, _destination = _service(tmp_path)
    app = _app(service, authenticated=True)
    with TestClient(app, client=("203.0.113.9", 4444)) as client:
        response = client.get(
            "/api/local-runtime/local-environment/response-capture"
        )

    assert response.status_code == 403
    assert response.json() == {
        "detail": {
            "code": "loopback_runtime_required",
            "message": "Local environment control requires the loopback runtime.",
        }
    }


def test_response_capture_update_forbids_extra_fields(tmp_path: Path) -> None:
    service, _codex_home, destination = _service(tmp_path)
    with TestClient(_app(service, authenticated=True)) as client:
        response = client.put(
            "/api/local-runtime/local-environment/response-capture",
            json={
                "enabled": True,
                "minimum_final_lines": 200,
                "destination": str(destination),
                "source": "E:/not-browser-controlled",
            },
        )

    assert response.status_code == 422


def test_response_capture_mutations_require_csrf_for_cookie_session(
    tmp_path: Path,
) -> None:
    service, _codex_home, destination = _service(tmp_path)
    with TestClient(_app(service, authenticated=True)) as client:
        client.cookies.set("pdo_session", "test-session")
        client.cookies.set("pdo_csrf", "test-csrf")
        update_response = client.put(
            "/api/local-runtime/local-environment/response-capture",
            json={
                "enabled": True,
                "minimum_final_lines": 200,
                "destination": str(destination),
            },
        )
        run_response = client.post(
            "/api/local-runtime/local-environment/response-capture/run"
        )

    for response in (update_response, run_response):
        assert response.status_code == 403
        assert response.json() == {"detail": "csrf verification failed"}


def test_response_capture_update_maps_domain_errors(tmp_path: Path) -> None:
    service, _codex_home, _destination = _service(tmp_path)
    with TestClient(_app(service, authenticated=True)) as client:
        headers = _csrf_headers(client)
        response = client.put(
            "/api/local-runtime/local-environment/response-capture",
            headers=headers,
            json={
                "enabled": True,
                "minimum_final_lines": 200,
                "destination": "relative/captures",
            },
        )

    assert response.status_code == 400
    assert response.json() == {
        "detail": {
            "code": "destination_must_be_absolute",
            "message": "The response-capture destination must be an absolute path.",
        }
    }


def test_main_app_registers_exact_local_environment_contracts() -> None:
    from app import main as api_main
    from app.endpoint_contract_registry import contract_for

    expected = {
        ("GET", "/api/local-runtime/local-environment/response-capture"),
        ("PUT", "/api/local-runtime/local-environment/response-capture"),
        ("POST", "/api/local-runtime/local-environment/response-capture/run"),
    }
    live = {
        (method, route.path)
        for route in api_main.app.routes
        if isinstance(route, APIRoute)
        for method in route.methods or set()
    }

    assert expected <= live
    for method, path in expected:
        contract = contract_for(method, path)
        assert contract is not None
        assert contract.auth == "platform-operator"
        assert contract.proxy == "api"
        assert contract.surface == "platform"
        assert contract.scope == "global"
        assert contract.canonical_status == "canonical"
