from __future__ import annotations

from app.security import websocket_origin_rejection_reason


def _config() -> dict:
    return {
        "server": {"port": 8840},
        "frontend": {"dev_host": "127.0.0.1", "dev_port": 8800},
        "security": {"allowed_origins": ["https://preview.pdo.example"]},
    }


def test_websocket_origin_policy_allows_configured_origins() -> None:
    assert websocket_origin_rejection_reason("http://127.0.0.1:8800", _config()) is None
    assert (
        websocket_origin_rejection_reason(
            "https://preview.pdo.example",
            _config(),
        )
        is None
    )


def test_websocket_origin_policy_rejects_disallowed_origin() -> None:
    assert (
        websocket_origin_rejection_reason(
            "https://evil.example",
            _config(),
            client_host="127.0.0.1",
        )
        == "forbidden: websocket origin not allowed"
    )


def test_websocket_origin_policy_allows_only_local_originless_clients() -> None:
    assert websocket_origin_rejection_reason(None, _config(), client_host="testclient") is None
    assert (
        websocket_origin_rejection_reason(None, _config(), client_host="203.0.113.20")
        == "forbidden: websocket origin header is required"
    )
