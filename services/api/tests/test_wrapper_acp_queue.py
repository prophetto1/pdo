from __future__ import annotations

import sys
from pathlib import Path
import json
import pytest

from app.wrappers import cli


def test_authenticated_socket_uses_envelope_delivery_id(monkeypatch):
    from app.wrappers import room_socket
    monkeypatch.setenv("PDO_RUNTIME_SESSION_ID", "runtime-one")
    monkeypatch.setenv("PDO_RUNTIME_CONNECTION_TOKEN", "synthetic-connection")
    seen = []
    class Socket:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def recv(self, **_kwargs):
            if seen:
                raise KeyboardInterrupt()
            return json.dumps({"type": "room.message", "delivery_id": "server-owned",
                               "message": {"text": "original", "queue_id": "payload-claimed"}})
        def send(self, _data):
            pass
    monkeypatch.setattr(room_socket, "connect", lambda *_args, **_kwargs: Socket())
    with pytest.raises(KeyboardInterrupt):
        room_socket.run_agent_room_socket(8840, lambda message: seen.append(message))
    assert seen[0]["queue_id"] == "server-owned"


def test_non_acp_direct_prompt_keeps_provider_owned_room_delivery():
    assert cli._compose_trigger_prompt(
        [
            {
                "channel": "platform-ops",
                "text": "user: @grok report status",
            }
        ],
    ) == (
        "You were mentioned in PDO #platform-ops. "
        "Human message: user: @grok report status. Reply in the chat."
    )


def test_direct_room_listener_returns_acp_result_to_trigger_channel(monkeypatch, tmp_path: Path):
    queue_file = tmp_path / "principal_queue.jsonl"
    prompts: list[str] = []
    replies: list[dict | None] = []

    monkeypatch.setenv("PDO_RUNTIME_SESSION_ID", "runtime-one")
    monkeypatch.setenv("PDO_RUNTIME_CONNECTION_TOKEN", "connection-one")
    def fake_room_socket(_port, on_message):
        replies.append(
            on_message(
                {"channel": "platform-ops", "text": "user: @principal report status"}
            )
        )

    monkeypatch.setattr(
        "app.wrappers.room_socket.run_agent_room_socket",
        fake_room_socket,
    )

    monkeypatch.setattr(cli, "_fetch_role", lambda *args: "")
    monkeypatch.setattr(cli, "_fetch_active_rules", lambda *args: None)

    def run_turn(prompt: str, *, delivery=None) -> str:
        prompts.append(prompt)
        return "ACP room reply"

    cli._room_event_listener(
        lambda: ("principal", queue_file),
        run_turn,
        server_port=8840,
        agent_name="principal",
        get_token_fn=lambda: "agent-bearer",
        capture_response=True,
    )

    assert prompts == [
        "You were mentioned in PDO #platform-ops. "
        "Return only your final response to the human message below, with no "
        "progress commentary. Do not open or control a browser, call chat or "
        "messaging tools, or send the response yourself; PDO "
        "will post your final ACP text into the room. Human message: "
        "user: @principal report status"
    ]
    assert replies == [{
        "text": "ACP room reply",
        "channel": "platform-ops",
        "job_id": None,
    }]


def test_direct_room_listener_returns_acp_result_to_exact_job(monkeypatch, tmp_path: Path):
    queue_file = tmp_path / "principal_queue.jsonl"
    prompts: list[str] = []
    replies: list[dict | None] = []

    monkeypatch.setenv("PDO_RUNTIME_SESSION_ID", "runtime-two")
    monkeypatch.setenv("PDO_RUNTIME_CONNECTION_TOKEN", "connection-two")
    def fake_room_socket(_port, on_message):
        replies.append(
            on_message(
                {
                    "channel": "platform-ops",
                    "job_id": 42,
                    "text": "user: @principal report job status",
                }
            )
        )

    monkeypatch.setattr(
        "app.wrappers.room_socket.run_agent_room_socket",
        fake_room_socket,
    )

    monkeypatch.setattr(cli, "_fetch_role", lambda *args: "")
    monkeypatch.setattr(cli, "_fetch_active_rules", lambda *args: None)

    cli._room_event_listener(
        lambda: ("principal", queue_file),
        lambda prompt, **kwargs: prompts.append(prompt) or "ACP job reply",
        server_port=8840,
        agent_name="principal",
        get_token_fn=lambda: "agent-bearer",
        capture_response=True,
    )

    assert prompts == [
        "You were mentioned in PDO job #42. Return only your final response "
        "to the human message below, with no progress commentary. Do not open or "
        "control a browser, call chat or messaging tools, or send the response "
        "yourself; PDO will post your final ACP text into the job. "
        "Human message: user: @principal report job status"
    ]
    assert replies == [{
        "text": "ACP job reply",
        "channel": "platform-ops",
        "job_id": 42,
    }]


@pytest.mark.parametrize(
    ("provider_leaf", "accepted"),
    [
        ("codex.exe", True),
        ("CODEX.EXE", True),
        ("codex.cmd", True),
        ("codex.bat", False),
        ("not-codex.exe", False),
        ("grok.exe", False),
    ],
)
def test_governed_codex_entrypoint_requires_approved_executable(
    monkeypatch, tmp_path: Path, capsys, provider_leaf: str, accepted: bool,
):
    from app import config as config_module

    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()
    provider = tmp_path / "bin" / provider_leaf
    provider.parent.mkdir()
    provider.write_text("test fixture; never executed", encoding="utf-8")
    node = provider.parent / "node.exe"
    node.write_text("test fixture; never executed", encoding="utf-8")
    platform_root = tmp_path / "platform-operations"
    service_root = platform_root / "services" / "api"
    service_root.mkdir(parents=True)
    acpx_entrypoint = platform_root / "node_modules" / "acpx" / "dist" / "cli.js"
    acpx_entrypoint.parent.mkdir(parents=True)
    acpx_entrypoint.write_text("// test fixture; never executed", encoding="utf-8")
    config = {
        "server": {"port": 8840, "data_dir": str(tmp_path / "data")},
        "agents": {"codex": {"command": "codex", "cwd": "."}},
    }
    monkeypatch.setattr(config_module, "apply_cli_overrides", lambda: None)
    monkeypatch.setattr(config_module, "load_config", lambda _root: config)
    monkeypatch.setattr(cli, "ROOT", service_root)
    for key, value in {
        "PDO_TRANSPORT_OVERRIDE": "acp",
        "PDO_NODE_EXECUTABLE": str(node),
        "PDO_ACPX_ENTRYPOINT": str(acpx_entrypoint),
        "PDO_ACTOR_ID": "agent-general-01",
        "PDO_HARNESS_PROFILE_ID": "codex",
        "PDO_RUNTIME_SESSION_ID": "runtime-test",
        "PDO_RUNTIME_CONNECTION_TOKEN": "synthetic-connection",
        "PDO_REPOSITORY_PUBLIC_ID": "repository-test",
        "PDO_PROJECT_PUBLIC_ID": "project-test",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        sys, "argv",
        ["wrapper", "codex", "--project-dir", str(repository),
         "--provider-executable", str(provider), "-p", "agent-general"],
    )

    class RegistrationReached(BaseException):
        """Stop before any server, process, or model call."""

    def registration_boundary(server_port, agent, label):
        assert (server_port, agent, label) == (8840, "codex", None)
        raise RegistrationReached()

    monkeypatch.setattr(cli, "_register_instance", registration_boundary)
    if accepted:
        with pytest.raises(RegistrationReached):
            cli.main()
    else:
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1
        assert "host paths do not match the provider contract" in capsys.readouterr().err


def test_governed_acp_wrapper_bypasses_terminal_and_mcp_proxy(monkeypatch, tmp_path: Path):
    from app import config as config_module
    from app.mcp import proxy as proxy_module
    from app.wrappers import acpx_backend

    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()
    provider = (tmp_path / "bin" / "codex.cmd").resolve()
    provider.parent.mkdir()
    provider.write_text("@echo off\n", encoding="utf-8")
    node = (tmp_path / "bin" / "node.exe").resolve()
    node.write_text("node", encoding="utf-8")
    platform_root = (tmp_path / "platform-operations").resolve()
    service_root = platform_root / "services" / "api"
    service_root.mkdir(parents=True)
    acpx_entrypoint = platform_root / "node_modules" / "acpx" / "dist" / "cli.js"
    acpx_entrypoint.parent.mkdir(parents=True)
    acpx_entrypoint.write_text("// acpx", encoding="utf-8")
    data_dir = (tmp_path / "data").resolve()
    provider_args = [
        "-p",
        "agent-general",
        "--enable",
        "hooks",
        "-C",
        str(repository),
        "-c",
        'developer_instructions="You are durable actor agent-general-01."',
        "-c",
        "mcp_servers.agent-private-memory.command='C:/Users/test/.local/bin/memory.exe'",
        "-c",
        "mcp_servers.agent-private-memory.args=['server']",
        "-c",
        "mcp_servers.agent-private-memory.env_vars=['MCP_MEMORY_STORAGE_BACKEND']",
        "-c",
        "mcp_servers.agent-private-memory.startup_timeout_sec=120",
        "-c",
        "mcp_servers.agent-private-memory.tool_timeout_sec=180",
        "-c",
        "mcp_servers.agent-private-memory.required=true",
        "-a",
        "untrusted",
    ]
    config = {
        "server": {"port": 8840, "data_dir": str(data_dir)},
        "mcp": {"http_port": 8841, "sse_port": 8842},
        "agents": {"codex": {"command": "codex", "cwd": "."}},
    }

    monkeypatch.setattr(config_module, "apply_cli_overrides", lambda: None)
    monkeypatch.setattr(config_module, "load_config", lambda _root: config)
    monkeypatch.setattr(cli, "ROOT", service_root)
    monkeypatch.setattr(
        cli,
        "_register_instance",
        lambda *args, **kwargs: {
            "name": "principal",
            "token": "agent-bearer",
            "slot": 1,
        },
    )
    monkeypatch.setenv("PDO_TRANSPORT_OVERRIDE", "acp")
    monkeypatch.setenv("PDO_NODE_EXECUTABLE", str(node))
    monkeypatch.setenv("PDO_ACPX_ENTRYPOINT", str(acpx_entrypoint))
    monkeypatch.setenv("PDO_ORGANIZATION_PUBLIC_ID", "org-public")
    monkeypatch.setenv("PDO_PROJECT_PUBLIC_ID", "project-public")
    monkeypatch.setenv("PDO_SESSION_HASH", "room-hash")
    monkeypatch.setenv("PDO_ACTOR_ID", "agent-general-01")
    monkeypatch.setenv("PDO_HARNESS_PROFILE_ID", "harness-codex")
    monkeypatch.setenv("PDO_RUNTIME_SESSION_ID", "runtime-01")
    monkeypatch.setenv("PDO_RUNTIME_CONNECTION_TOKEN", "connection-01")
    monkeypatch.setenv("PDO_REPOSITORY_PUBLIC_ID", "repo-public")

    class _ForbiddenProxy:
        def __init__(self, **kwargs):
            raise AssertionError("ACP transport must not construct the legacy MCP proxy")

    monkeypatch.setattr(proxy_module, "McpIdentityProxy", _ForbiddenProxy)

    threads = []

    class _Thread:
        def __init__(self, *, target, args=(), kwargs=None, daemon=None, **_ignored):
            self.target = target
            self.args = args
            self.kwargs = kwargs or {}
            threads.append(self)

        def start(self):
            return None

        def is_alive(self):
            return True

    monkeypatch.setattr(cli.threading, "Thread", _Thread)
    launched: dict = {}

    def fake_run_agent(**kwargs):
        launched.update(kwargs)
        kwargs["start_watcher"](lambda prompt: "ACP room reply")

    monkeypatch.setattr(acpx_backend, "run_agent", fake_run_agent)
    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"{}"

        def getcode(self):
            return 200

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: _Response())
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "wrapper",
            "codex",
            "--no-restart",
            "--label",
            "Principal",
            "--project-dir",
            str(repository),
            "--provider-executable",
            str(provider),
            *provider_args,
        ],
    )

    cli.main()

    assert launched["command"] == str(provider)
    assert launched["extra_args"] == provider_args
    assert launched["cwd"] == str(repository)
    assert launched["session_name"] == acpx_backend.derive_acpx_session_name(
        organization_public_id="org-public",
        project_public_id="project-public",
        session_hash="room-hash",
        repository_public_id="repo-public",
        actor_id="agent-general-01",
    )
    assert launched["session_name"].startswith("pdo-agent-general-01-")
    assert launched["node_executable"] == str(node)
    assert launched["acpx_entrypoint"] == str(acpx_entrypoint)
    listener = next(thread for thread in threads if thread.target is cli._room_event_listener)
    assert "prefer_mcp" not in listener.kwargs
    assert "allow_raw_input" not in listener.kwargs
    assert listener.kwargs["capture_response"] is True
