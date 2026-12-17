"""Foundation acceptance gate: two signups must not leak organization-scoped data.

Recent conversations, messages, and pins are organization-session scoped via
Postgres (ADR-001 Phase 1). Tests seed messages through scoped WebSocket and
assert isolation via scoped HTTP reads.
"""

from __future__ import annotations

import importlib
import queue
import tempfile
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth.session_transport import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME
from tests.postgres_support import require_test_database_url


SIGNUP = {"password": "hunter2hunter2"}


def _session_headers(signup_body: dict) -> dict[str, str]:
    cookie = f"{SESSION_COOKIE_NAME}={signup_body['token']}"
    csrf = signup_body.get("csrf_token")
    if csrf:
        cookie = f"{cookie}; {CSRF_COOKIE_NAME}={csrf}"
    headers = {"Cookie": cookie}
    if csrf:
        headers[CSRF_HEADER_NAME] = csrf
    return headers


def _scope_params(signup_body: dict) -> dict[str, str]:
    return {
        "organization_public_id": signup_body["organization"]["public_id"],
        "project_public_id": signup_body["project"]["project_id"],
        "session_hash": signup_body["chat_session"]["session_hash"],
        "chat_hash": signup_body["chat_session"]["chat_hash"],
    }


def _ws_room_url(signup_body: dict) -> str:
    scope = _scope_params(signup_body)
    return (
        f"/ws?organization_public_id={scope['organization_public_id']}"
        f"&project_public_id={scope['project_public_id']}"
        f"&session_hash={scope['session_hash']}"
        f"&chat_hash={scope['chat_hash']}"
    )


def _session_cookies(signup_body: dict) -> dict[str, str]:
    return {SESSION_COOKIE_NAME: signup_body["token"]}


def _drain_ws_history(websocket) -> None:
    while True:
        payload = websocket.receive_json()
        if payload.get("type") == "history_batch" and payload.get("done") is True:
            return


def _drain_ws_initial_payload(websocket) -> None:
    _drain_ws_history(websocket)
    status = websocket.receive_json()
    assert status.get("type") == "status"


def _assert_no_websocket_frame(websocket, *, timeout_s: float = 0.5) -> None:
    received: queue.Queue[object] = queue.Queue()

    def _receive() -> None:
        try:
            received.put(websocket.receive_json())
        except BaseException as exc:  # noqa: BLE001 - test helper captures disconnects too.
            received.put(exc)

    threading.Thread(target=_receive, daemon=True).start()
    try:
        frame = received.get(timeout=timeout_s)
    except queue.Empty:
        return
    if isinstance(frame, WebSocketDisconnect):
        return
    raise AssertionError(f"unexpected WebSocket frame: {frame!r}")


def _signup(client: TestClient, *, email: str, display_name: str) -> tuple[dict, str]:
    response = client.post(
        "/auth/signup",
        json={**SIGNUP, "email": email, "display_name": display_name},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    token = response.cookies.get(SESSION_COOKIE_NAME)
    csrf_token = response.cookies.get(CSRF_COOKIE_NAME)
    identity = client.app.state.identity_store
    organization = identity.get_organization_by_public_id(body["organization"]["public_id"])
    project = identity.create_project(
        organization_id=organization["id"],
        created_by_user_id=body["user"]["id"],
        name=f"{display_name}'s project",
    )
    room = identity.create_chat_session(
        organization_id=organization["id"],
        project_id=project["id"],
        created_by_user_id=body["user"]["id"],
        title=f"{display_name}'s room",
        mode="scratch",
    )
    selected = client.patch(
        "/api/user/active-context",
        json={
            "organization_public_id": organization["public_id"],
            "project_public_id": project["project_public_id"],
            "session_hash": room["session_hash"],
        },
        headers={CSRF_HEADER_NAME: csrf_token},
    )
    assert selected.status_code == 200, selected.text
    account = {**selected.json(), "token": token, "csrf_token": csrf_token}
    chat_catalog = client.get(
        (
            f"/api/o/{organization['public_id']}"
            f"/projects/{project['project_public_id']}"
            f"/sessions/{room['session_hash']}/chats"
        ),
        headers=_session_headers(account),
    )
    assert chat_catalog.status_code == 200, chat_catalog.text
    main_chat = next(item for item in chat_catalog.json()["items"] if item["is_main"])
    account["chat_session"]["chat_hash"] = main_chat["chat_hash"]
    return account, token


@pytest.fixture()
def postgres_app_client(postgres_db):
    from app import main as app_module
    from app.stores.identity_db import SqlAlchemyIdentityStore

    app_module = importlib.reload(app_module)
    tmp = tempfile.TemporaryDirectory()
    data_dir = Path(tmp.name)
    database_url = require_test_database_url()
    cfg = {
        "server": {
            "port": 8840,
            "data_dir": str(data_dir),
            "remote_agent_token": "remote-test-token",
        },
        "frontend": {"dev_host": "127.0.0.1", "dev_port": 8800},
        "database": {"mode": "postgres", "url": database_url},
        "agents": {},
        "routing": {"default": "none", "max_agent_hops": 4},
        "images": {"upload_dir": str(data_dir / "uploads"), "max_size_mb": 10},
        "mcp": {"http_port": 8841, "sse_port": 8842},
    }
    app_module.configure(cfg, session_token="isolation-test-token")
    app_module.app.state.identity_store = SqlAlchemyIdentityStore(postgres_db)
    try:
        # The live WebSocket assertions depend on the application startup
        # hook capturing its event loop for store-to-room delivery.
        with TestClient(app_module.app) as client:
            yield client, app_module
    finally:
        tmp.cleanup()


def test_recent_conversations_are_isolated_between_signups(postgres_app_client):
    client, _app = postgres_app_client
    user_a, _token_a = _signup(client, email="alice@example.com", display_name="Alice")
    user_b, _token_b = _signup(client, email="bob@example.com", display_name="Bob")

    client.cookies.clear()
    created = client.post(
        "/api/conversations",
        json={"project_id": user_a["project"]["project_id"], "initial_message": "alice-only thread"},
        headers=_session_headers(user_a),
    )
    assert created.status_code == 200, created.text
    conversation_id = created.json()["conversation_id"]

    client.cookies.clear()
    recent_a = client.get(
        "/api/conversations/recent", headers=_session_headers(user_a)
    ).json()
    client.cookies.clear()
    recent_b = client.get(
        "/api/conversations/recent", headers=_session_headers(user_b)
    ).json()

    assert conversation_id in [item["id"] for item in recent_a["items"]]
    assert conversation_id not in [item["id"] for item in recent_b["items"]]


def test_recent_conversations_require_authentication(postgres_app_client):
    client, _app = postgres_app_client
    assert client.get("/api/conversations/recent").status_code == 401


def test_messages_are_isolated_between_signups(postgres_app_client):
    client, _app = postgres_app_client
    user_a, _token_a = _signup(client, email="carol@example.com", display_name="Carol")
    user_b, _token_b = _signup(client, email="dave@example.com", display_name="Dave")

    client.cookies.clear()
    with client.websocket_connect(
        _ws_room_url(user_a),
        cookies=_session_cookies(user_a),
    ) as websocket:
        _drain_ws_history(websocket)
        websocket.send_json(
            {
                "type": "message",
                "sender": "user",
                "text": "carol-private",
                "channel": "general",
            }
        )

    client.cookies.clear()
    messages_b = client.get(
        "/api/messages",
        params={**_scope_params(user_b), "limit": 50},
        headers=_session_headers(user_b),
    ).json()
    assert not any("carol-private" in str(item.get("text", "")) for item in messages_b)


def test_live_websocket_messages_are_isolated_between_signups(postgres_app_client):
    client, _app = postgres_app_client
    user_a, _token_a = _signup(client, email="ivy@example.com", display_name="Ivy")
    user_b, _token_b = _signup(client, email="jules@example.com", display_name="Jules")

    client.cookies.clear()
    with client.websocket_connect(
        _ws_room_url(user_a),
        cookies=_session_cookies(user_a),
    ) as websocket_a:
        _drain_ws_initial_payload(websocket_a)
        with client.websocket_connect(
            _ws_room_url(user_b),
            cookies=_session_cookies(user_b),
        ) as websocket_b:
            _drain_ws_initial_payload(websocket_b)

            websocket_a.send_json(
                {
                    "type": "message",
                    "sender": "user",
                    "text": "ivy-live-private",
                    "channel": "general",
                }
            )

            delivered_to_a = websocket_a.receive_json()
            assert delivered_to_a.get("type") == "message"
            assert delivered_to_a.get("data", {}).get("text") == "ivy-live-private"
            _assert_no_websocket_frame(websocket_b)


def test_pins_are_isolated_between_signups(postgres_app_client):
    client, _app = postgres_app_client
    user_a, _token_a = _signup(client, email="erin@example.com", display_name="Erin")
    user_b, _token_b = _signup(client, email="frank@example.com", display_name="Frank")

    client.cookies.clear()
    with client.websocket_connect(
        _ws_room_url(user_a),
        cookies=_session_cookies(user_a),
    ) as websocket:
        _drain_ws_initial_payload(websocket)
        websocket.send_json(
            {
                "type": "message",
                "sender": "user",
                "text": "pin-me",
                "channel": "general",
            }
        )
        delivered = websocket.receive_json()
        assert delivered["type"] == "message"
        assert delivered["data"]["text"] == "pin-me"

    client.cookies.clear()
    messages_a = client.get(
        "/api/messages",
        params={**_scope_params(user_a), "limit": 50},
        headers=_session_headers(user_a),
    ).json()
    msg = next(item for item in messages_a if item.get("text") == "pin-me")

    client.cookies.clear()
    pinned = client.post(
        "/api/pins",
        params=_scope_params(user_a),
        json={"message_id": msg["id"], "status": "todo"},
        headers=_session_headers(user_a),
    )
    assert pinned.status_code == 200, pinned.text

    client.cookies.clear()
    pins_b = client.get(
        "/api/pins",
        params=_scope_params(user_b),
        headers=_session_headers(user_b),
    ).json()
    assert pins_b == []
