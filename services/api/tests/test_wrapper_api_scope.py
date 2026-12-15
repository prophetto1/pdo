"""Wrapper HTTP board-scope propagation (ADR-001 Phase 1 Task 9)."""

from __future__ import annotations

import json

import pytest

from app.wrappers.cli import (
    WrapperBoardScopeError,
    _register_instance,
    append_wrapper_board_scope,
    require_wrapper_board_scope_from_env,
    wrapper_board_scope_query,
)
from app.wrappers.room_socket import _agent_room_socket_uri, _runtime_frame


def test_governed_wrapper_registration_propagates_exact_runtime_metadata(monkeypatch):
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        @staticmethod
        def read():
            return b'{"name":"agent-general-01","token":"test-token"}'

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data)
        captured["authorization"] = request.get_header("Authorization")
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("app.wrappers.cli.os.getpid", lambda: 1234)
    monkeypatch.setattr(
        "app.runtime.process_binding.resolve_local_process_binding",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("governed registration must skip optional host process scanning")
        ),
    )
    monkeypatch.setenv("PDO_ORGANIZATION_PUBLIC_ID", "organization-one")
    monkeypatch.setenv("PDO_PROJECT_PUBLIC_ID", "project-one")
    monkeypatch.setenv("PDO_SESSION_HASH", "room-one")
    monkeypatch.setenv("PDO_ACTOR_ID", "agent-general-01")
    monkeypatch.setenv("PDO_HARNESS_PROFILE_ID", "codex")
    monkeypatch.setenv("PDO_RUNTIME_SESSION_ID", "rt_exact")
    monkeypatch.setenv("PDO_RUNTIME_CONNECTION_TOKEN", "runtime-connection-token")
    monkeypatch.setenv("PDO_REPOSITORY_PUBLIC_ID", "prep_exact")
    monkeypatch.setenv("PDO_AGENT_SINGLETON", "1")

    result = _register_instance(8840, "codex")

    assert result["name"] == "agent-general-01"
    assert captured["url"] == "http://127.0.0.1:8840/api/register"
    assert captured["timeout"] == 15
    assert captured["authorization"] == "Bearer runtime-connection-token"
    assert captured["body"] == {
        "base": "codex",
        "label": None,
        "process_id": 1234,
        "vscode_pid": None,
        "kind": "cli",
        "singleton": True,
        "organization_public_id": "organization-one",
        "project_public_id": "project-one",
        "session_hash": "room-one",
        "actor_id": "agent-general-01",
        "harness_profile_id": "codex",
        "runtime_session_id": "rt_exact",
        "repository_public_id": "prep_exact",
    }


def test_require_wrapper_board_scope_reads_pdo_env(monkeypatch):
    monkeypatch.setenv("PDO_ORGANIZATION_PUBLIC_ID", "org_board")
    monkeypatch.setenv("PDO_PROJECT_PUBLIC_ID", "project_board")
    monkeypatch.setenv("PDO_SESSION_HASH", "sess_board")

    organization_public_id, project_public_id, session_hash = (
        require_wrapper_board_scope_from_env()
    )

    assert organization_public_id == "org_board"
    assert project_public_id == "project_board"
    assert session_hash == "sess_board"


def test_require_wrapper_board_scope_fails_when_missing(monkeypatch):
    monkeypatch.delenv("PDO_ORGANIZATION_PUBLIC_ID", raising=False)
    monkeypatch.delenv("PDO_PROJECT_PUBLIC_ID", raising=False)
    monkeypatch.delenv("PDO_SESSION_HASH", raising=False)

    with pytest.raises(WrapperBoardScopeError, match="PDO_ORGANIZATION_PUBLIC_ID"):
        require_wrapper_board_scope_from_env()


def test_wrapper_board_scope_query_appends_scope_params(monkeypatch):
    monkeypatch.setenv("PDO_ORGANIZATION_PUBLIC_ID", "org_test")
    monkeypatch.setenv("PDO_PROJECT_PUBLIC_ID", "project_test")
    monkeypatch.setenv("PDO_SESSION_HASH", "sess_test")

    query = wrapper_board_scope_query(
        extra={"limit": "20", "channel": "general", "since_id": "3"}
    )

    assert "organization_public_id=org_test" in query
    assert "project_public_id=project_test" in query
    assert "session_hash=sess_test" in query
    assert "limit=20" in query
    assert "channel=general" in query
    assert "since_id=3" in query


def test_append_wrapper_board_scope_merges_existing_params(monkeypatch):
    monkeypatch.setenv("PDO_ORGANIZATION_PUBLIC_ID", "org_merge")
    monkeypatch.setenv("PDO_PROJECT_PUBLIC_ID", "project_merge")
    monkeypatch.setenv("PDO_SESSION_HASH", "sess_merge")

    params = append_wrapper_board_scope({"channel": "jobs"})

    assert params == {
        "channel": "jobs",
        "organization_public_id": "org_merge",
        "project_public_id": "project_merge",
        "session_hash": "sess_merge",
    }


def test_agent_room_socket_uses_governed_server_origin(monkeypatch):
    monkeypatch.setenv("PDO_SERVER_URL", "http://localhost:18842")

    assert _agent_room_socket_uri(8840, "rt_exact") == (
        "ws://localhost:18842/ws/agents?runtime_session_id=rt_exact"
    )


@pytest.mark.parametrize(
    "server_url",
    [
        "https://127.0.0.1:18842",
        "http://example.com:18842",
        "http://127.0.0.1:18842/api",
        "http://user:secret@127.0.0.1:18842",
    ],
)
def test_agent_room_socket_rejects_credential_redirection(monkeypatch, server_url):
    monkeypatch.setenv("PDO_SERVER_URL", server_url)

    with pytest.raises(RuntimeError, match="loopback HTTP"):
        _agent_room_socket_uri(8840, "rt_exact")


def test_runtime_frames_always_have_unique_event_ids():
    ping = _runtime_frame("runtime.ping", runtime_session_id="rt_one")
    ack = _runtime_frame("room.ack", delivery_id="delivery-one")

    assert ping["protocol"] == ack["protocol"]
    assert ping["event_id"]
    assert ack["event_id"]
    assert ping["event_id"] != ack["event_id"]


class _StopSocket(BaseException):
    pass


def test_agent_room_socket_replies_before_ack(monkeypatch):
    from app.wrappers import room_socket

    monkeypatch.setenv("PDO_RUNTIME_SESSION_ID", "rt_exact")
    monkeypatch.setenv("PDO_RUNTIME_CONNECTION_TOKEN", "connection-token")
    sent: list[dict] = []

    class Socket:
        receives = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def recv(self, *, timeout):
            assert timeout == 10
            if self.receives:
                raise _StopSocket
            self.receives += 1
            return json.dumps(
                {
                    "type": "room.message",
                    "delivery_id": "delivery-one",
                    "channel": "general",
                    "message": {"text": "hello"},
                }
            )

        def send(self, raw):
            sent.append(json.loads(raw))

    monkeypatch.setattr(room_socket, "connect", lambda *_args, **_kwargs: Socket())

    with pytest.raises(_StopSocket):
        room_socket.run_agent_room_socket(
            8840,
            lambda _message: {"text": "provider reply", "channel": "general"},
        )

    assert [frame["type"] for frame in sent] == ["room.reply", "room.ack"]
    assert sent[1]["delivery_id"] == "delivery-one"


def test_agent_room_socket_does_not_ack_failed_callback(monkeypatch):
    from app.wrappers import room_socket

    monkeypatch.setenv("PDO_RUNTIME_SESSION_ID", "rt_exact")
    monkeypatch.setenv("PDO_RUNTIME_CONNECTION_TOKEN", "connection-token")
    sent: list[dict] = []

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def recv(self, *, timeout):
            assert timeout == 10
            return json.dumps(
                {
                    "type": "room.message",
                    "delivery_id": "delivery-one",
                    "message": {"text": "hello"},
                }
            )

        def send(self, raw):
            sent.append(json.loads(raw))

    def fail(_message):
        raise RuntimeError("provider failed")

    monkeypatch.setattr(room_socket, "connect", lambda *_args, **_kwargs: Socket())
    monkeypatch.setattr(
        room_socket.time,
        "sleep",
        lambda _seconds: (_ for _ in ()).throw(_StopSocket()),
    )

    with pytest.raises(_StopSocket):
        room_socket.run_agent_room_socket(8840, fail)

    assert sent == []
