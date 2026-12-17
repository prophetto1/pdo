"""Phase 0 auth unification (plan v2) — Task 2: websockets validate auth sessions.

Both /ws (room) and /ws/terminals reject the legacy launcher token with
close code 4003 and accept a minted PDO session token.
"""

from __future__ import annotations

import importlib
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402
from tests.postgres_support import postgres_database_config  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from app.security import WEBSOCKET_ORIGIN_CLOSE_CODE  # noqa: E402

LAUNCHER_TOKEN = "ws-launcher-token"


def _configured():
    from app import main as app_module

    app_module = importlib.reload(app_module)
    tmp = tempfile.TemporaryDirectory()
    cfg = {
        "server": {"port": 8840, "data_dir": tmp.name},
        "agents": {},
        "routing": {"default": "none", "max_agent_hops": 4},
        "images": {"upload_dir": str(Path(tmp.name) / "uploads"), "max_size_mb": 10},
        "mcp": {"http_port": 8841, "sse_port": 8842},
        **postgres_database_config(),
    }
    app_module.configure(cfg, session_token=LAUNCHER_TOKEN)
    pdo_session = conftest.mint_test_session(app_module)
    return app_module, TestClient(app_module.app), pdo_session, tmp


def _expect_close(
    client: TestClient,
    url: str,
    code: int,
    *,
    cookies: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> None:
    connect_kwargs: dict[str, object] = {}
    if cookies is not None:
        connect_kwargs["cookies"] = cookies
    if headers is not None:
        connect_kwargs["headers"] = headers
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(url, **connect_kwargs) as ws:
            ws.receive_json()
    assert excinfo.value.code == code


def _expect_4003(client: TestClient, url: str) -> None:
    _expect_close(client, url, 4003)


def test_room_ws_rejects_launcher_token():
    _app, client, _pdo_session, _tmp = _configured()
    _expect_4003(client, f"/ws?token={LAUNCHER_TOKEN}")


def test_room_ws_accepts_pdo_session():
    _app, client, pdo_session, _tmp = _configured()
    with client.websocket_connect(
        conftest.ws_room_url(),
        cookies=conftest.ws_session_cookies(pdo_session),
    ) as ws:
        frame = ws.receive_json()
    self_key = frame["data"]["group_chat"]["self_key"]
    assert re.fullmatch(r"human-[0-9a-f]{32}", self_key)
    assert frame == {
        "type": "scope_ready",
        "data": {
            "organization_public_id": conftest.TEST_BOARD_SCOPE["organization_public_id"],
            "project_public_id": conftest.TEST_BOARD_SCOPE["project_public_id"],
            "session_hash": conftest.TEST_BOARD_SCOPE["session_hash"],
            "chat_hash": conftest.TEST_BOARD_SCOPE["chat_hash"],
            "group_chat": {"self_key": self_key, "can_post": True},
            "message_submission": {
                "schema_version": "pdo.message-submission-capability.v1",
                "submit_supported": False,
                "status_supported": False,
                "submission_schema": "pdo.message-submission.v1",
                "receipt_schema": "pdo.message-receipt.v1",
                "scope_kind": "main",
                "child_supported": False,
                "attachments_supported": False,
                "msg_types": ["chat", "plan"],
                "delivery_mode": "unavailable",
                "reason": "schema_unavailable",
            },
            "file_inspection": {
                "schema_version": "pdo.file-tool-capability.v1",
                "request_supported": False,
                "lookup_supported": False,
                "snapshot_supported": False,
                "cancel_supported": False,
                "event_schema": "pdo.tool-result-event.v1",
                "scope_kind": "main",
                "child_supported": False,
                "tool_name": "workspace_read_file",
                "reason": "tool.disabled",
                "max_snapshot_limit": 50,
            },
        },
    }


def test_room_ws_rejects_disallowed_origin():
    _app, client, pdo_session, _tmp = _configured()
    _expect_close(
        client,
        conftest.ws_room_url(),
        WEBSOCKET_ORIGIN_CLOSE_CODE,
        cookies=conftest.ws_session_cookies(pdo_session),
        headers={"Origin": "https://evil.example"},
    )


def test_room_ws_accepts_allowed_origin():
    _app, client, pdo_session, _tmp = _configured()
    with client.websocket_connect(
        conftest.ws_room_url(),
        cookies=conftest.ws_session_cookies(pdo_session),
        headers={"Origin": "http://127.0.0.1:8800"},
    ) as ws:
        frame = ws.receive_json()
    assert isinstance(frame, dict) and frame.get("type")


def test_terminal_ws_rejects_launcher_token():
    _app, client, _pdo_session, _tmp = _configured()
    _expect_4003(client, f"/ws/terminals?token={LAUNCHER_TOKEN}")


@pytest.mark.skipif(sys.platform != "win32", reason="terminal PTY support is Windows-only")
def test_terminal_ws_accepts_pdo_session():
    _app, client, pdo_session, _tmp = _configured()
    with client.websocket_connect(
        "/ws/terminals",
        cookies=conftest.ws_session_cookies(pdo_session),
    ) as ws:
        ready = ws.receive_json()
    assert ready.get("type") == "ready"


def test_terminal_ws_rejects_disallowed_origin():
    _app, client, pdo_session, _tmp = _configured()
    _expect_close(
        client,
        "/ws/terminals",
        WEBSOCKET_ORIGIN_CLOSE_CODE,
        cookies=conftest.ws_session_cookies(pdo_session),
        headers={"Origin": "https://evil.example"},
    )
