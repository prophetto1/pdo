from __future__ import annotations

import importlib
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest


def test_only_current_registration_can_install_the_file_server(tmp_path):
    import secrets
    from app.runtime.registry import RuntimeRegistry
    from app.wrappers.file_tool_mcp import NativeFileOffer, RegisteredFileServer, TOKEN_ENV, NATIVE_SERVER
    registry = RuntimeRegistry()
    registry.seed({"named-worker": {}}, governed=True)
    spec = dict(singleton=True, kind="cli", organization_id="org", project_id="project", chat_session_id="chat",
                actor_id="named-worker", runtime_session_id="rt_local", provider_base="codex", repository_public_id="repo")
    result = registry.register("named-worker", **spec)
    native = RegisteredFileServer(registry, lambda _: True)
    issued = native.grant(result)
    result["file_inspection"] = issued
    url = "http://127.0.0.1:16420"
    offer = NativeFileOffer.from_registration(result, url, url)
    assert offer is not None
    assert native.resolve(result["token"]) is None
    assert native.resolve(secrets.token_urlsafe(32)) is None
    assert native.resolve(offer.credential)["identity_id"] == result["identity_id"]
    assert registry.resolve_token(offer.credential) is None
    assert NativeFileOffer.from_registration(dict(result, file_inspection=dict(issued, url=url)), url, url) is None
    assert NativeFileOffer.from_registration(result, url, "http://127.0.0.1:16421") is None
    assert NativeFileOffer.from_registration(result, "https://example.invalid", "https://example.invalid") is None
    assert NativeFileOffer.from_registration(dict(result, file_inspection=None), url, url) is None
    profile = tmp_path / "agent-general.config.toml"
    profile.write_text('[mcp_servers.pdo-file-inspection]\ncommand="wrong-profile-input"\n', encoding="utf-8")
    args = dict(provider_executable=tmp_path / "codex", provider_args=("-p", "agent-general"),
                environment={"CODEX_HOME": str(tmp_path), TOKEN_ENV: "untrusted-environment"})
    builder = _backend().build_codex_acp_environment
    assert NATIVE_SERVER not in json.loads(builder(**args)["CODEX_CONFIG"]).get("mcp_servers", {})
    config = builder(**args, file_offer=offer)["CODEX_CONFIG"]
    assert issued["credential"] not in config and result["token"] not in config
    server = json.loads(config)["mcp_servers"][NATIVE_SERVER]
    assert server == {"url":url + "/runtime/file-inspection/mcp", "bearer_token_env_var":TOKEN_ENV,
                      "enabled_tools":["workspace_read_file"], "tool_timeout_sec":10}
    with pytest.raises(ValueError):
        builder(**dict(args, provider_args=("-c", "mcp_servers.pdo-file-inspection.url='wrong'")))
    refreshed = registry.register("named-worker", **spec)
    assert native.resolve(offer.credential) is None
    other = native.grant(refreshed)
    registry.deregister("named-worker", organization_id="org", runtime_session_id="rt_local")
    assert native.resolve(other["credential"]) is None
    last = registry.register("named-worker", **spec)
    credential = native.grant(last)["credential"]
    native.revoke_all()
    assert native.resolve(credential) is None


def test_registered_file_mcp_authentication_through_application_middleware(tmp_path, monkeypatch):
    import asyncio
    import secrets
    from types import SimpleNamespace

    import httpx
    from fastapi import FastAPI

    from app import main
    from app.auth.session_transport import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME
    from app.runtime.registry import RuntimeRegistry
    from app.wrappers.file_tool_mcp import NATIVE_MOUNT, NATIVE_PATH, NATIVE_SERVER, RegisteredFileServer

    mount = next(route for route in main.app.routes if getattr(route, "path", None) == NATIVE_MOUNT)
    api = FastAPI(routes=[mount])
    monkeypatch.setattr(main, "app", api)
    monkeypatch.setattr(main, "runtime_context", SimpleNamespace())
    monkeypatch.setattr(main, "_security_middleware_installed", False)
    monkeypatch.setattr(main, "session_token", "")
    monkeypatch.setattr(main, "config", {})
    main._install_security_middleware("", main.config)

    browser_session = secrets.token_urlsafe(32)
    api.state.identity_store = SimpleNamespace(
        validate_session=lambda token: object() if token == browser_session else None
    )
    registry = RuntimeRegistry(data_dir=str(tmp_path))
    registry.seed({"named-worker": {}}, governed=True)
    registration = dict(singleton=True, kind="cli", organization_id="org", project_id="project",
                        chat_session_id="chat", actor_id="named-worker", runtime_session_id="runtime",
                        repository_public_id="repo", provider_base="codex")
    seat = registry.register("named-worker", **registration)
    server = RegisteredFileServer(registry, lambda _: True)
    api.state.native_file_transport = server
    credential = server.grant(seat)["credential"]
    base = "http://127.0.0.1:8840"
    initialize = {"protocolVersion": "2025-03-26", "capabilities": {},
                  "clientInfo": {"name": "middleware-test", "version": "1"}}

    async def call(*, token=None, host="127.0.0.1", path=NATIVE_PATH, method="initialize", headers=None):
        request_headers = {"Accept": "application/json, text/event-stream", **(headers or {})}
        if token is not None:
            request_headers["Authorization"] = f"Bearer {token}"
        transport = httpx.ASGITransport(app=api, client=(host, 32000))
        async with httpx.AsyncClient(transport=transport, base_url=base) as client:
            return await client.post(path, headers=request_headers, json={
                "jsonrpc": "2.0", "id": 1, "method": method,
                "params": initialize if method == "initialize" else {},
            })

    async def check():
        async with server.server.session_manager.run():
            initialized = await call(token=credential)
            assert initialized.status_code == 200
            assert initialized.json()["result"]["serverInfo"]["name"] == NATIVE_SERVER
            listed = await call(token=credential, method="tools/list", headers={"Origin": base})
            assert listed.status_code == 200
            assert listed.headers["access-control-allow-origin"] == base
            assert [tool["name"] for tool in listed.json()["result"]["tools"]] == ["workspace_read_file"]

            assert (await call()).status_code == 401
            assert (await call(token=seat["token"])).status_code == 401
            assert (await call(token=secrets.token_urlsafe(32))).status_code == 401
            assert (await call(token=credential, host="192.0.2.1")).status_code == 401
            assert (await call(token=credential, headers={"Origin": "https://foreign.invalid"})).status_code == 403
            browser_headers = {
                "Cookie": f"{SESSION_COOKIE_NAME}={browser_session}; {CSRF_COOKIE_NAME}=fixture",
                CSRF_HEADER_NAME: "fixture",
            }
            assert (await call(headers=browser_headers)).status_code == 401
            for sibling in (NATIVE_PATH + "/other", NATIVE_MOUNT + "/another", "/runtime/other"):
                denied = await call(token=credential, path=sibling)
                assert denied.status_code == 401
                assert denied.json()["error"] == "unauthorized: a valid auth session is required"

            replacement = registry.register("named-worker", **registration)
            assert (await call(token=credential)).status_code == 401
            renewed = server.grant(replacement)["credential"]
            assert (await call(token=renewed)).status_code == 200
            server.revoke_all()
            assert (await call(token=renewed)).status_code == 401

    asyncio.run(check())


def _backend():
    spec = importlib.util.find_spec("app.wrappers.acpx_backend")
    assert spec is not None, "the thin PO-to-acpx adapter does not exist yet"
    return importlib.import_module("app.wrappers.acpx_backend")


def _validated_codex_arguments(repository: Path) -> tuple[str, ...]:
    prompt = (
        "You are durable actor agent-general-01, role worker. "
        "Your private continuity for this repository is repo-local."
    )
    return (
        "-p",
        "agent-general",
        "--enable",
        "hooks",
        "-C",
        str(repository),
        "-c",
        f"developer_instructions={json.dumps(prompt)}",
        "-c",
        "mcp_servers.agent-private-memory.command='C:/Users/test/.local/bin/memory.exe'",
        "-c",
        "mcp_servers.agent-private-memory.args=['server']",
        "-c",
        (
            "mcp_servers.agent-private-memory.env_vars="
            "['MCP_MEMORY_STORAGE_BACKEND','MCP_MEMORY_SQLITE_PATH',"
            "'MCP_MEMORY_BACKUPS_PATH','MCP_INIT_TIMEOUT','PYTHONUTF8',"
            "'PYTHONIOENCODING']"
        ),
        "-c",
        "mcp_servers.agent-private-memory.startup_timeout_sec=120",
        "-c",
        "mcp_servers.agent-private-memory.tool_timeout_sec=180",
        "-c",
        "mcp_servers.agent-private-memory.required=true",
        "-a",
        "untrusted",
    )


def _write_codex_profile(codex_home: Path, profile: str = "agent-general") -> None:
    codex_home.mkdir(parents=True, exist_ok=True)
    (codex_home / f"{profile}.config.toml").write_text(
        "\n".join(
            (
                'approval_policy = "on-request"',
                'default_permissions = "agent-general"',
                'developer_instructions = "profile instructions"',
                "",
                "[features]",
                "profile_feature = true",
                "",
                "[permissions]",
                'default = "agent-general"',
                "",
            )
        ),
        encoding="utf-8",
    )


def test_codex_plan_maps_to_native_codex_acp_environment(tmp_path: Path):
    backend = _backend()
    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()
    executable = (tmp_path / "bin" / "codex.cmd").resolve()
    executable.parent.mkdir()
    executable.write_text("@echo off\n", encoding="utf-8")
    codex_home = tmp_path / "codex-home"
    _write_codex_profile(codex_home)

    environment = backend.build_codex_acp_environment(
        provider_executable=executable,
        provider_args=_validated_codex_arguments(repository),
        environment={"CODEX_HOME": str(codex_home)},
    )

    assert environment["CODEX_PATH"] == str(executable)
    assert environment["NO_BROWSER"] == "1"
    config = json.loads(environment["CODEX_CONFIG"])
    assert config == {
        "approval_policy": "untrusted",
        "developer_instructions": (
            "You are durable actor agent-general-01, role worker. "
            "Your private continuity for this repository is repo-local."
        ),
        "default_permissions": "agent-general",
        "features": {"hooks": True, "profile_feature": True},
        "mcp_servers": {
            "agent-private-memory": {
                "args": ["server"],
                "command": "C:/Users/test/.local/bin/memory.exe",
                "env_vars": [
                    "MCP_MEMORY_STORAGE_BACKEND",
                    "MCP_MEMORY_SQLITE_PATH",
                    "MCP_MEMORY_BACKUPS_PATH",
                    "MCP_INIT_TIMEOUT",
                    "PYTHONUTF8",
                    "PYTHONIOENCODING",
                ],
                "required": True,
                "startup_timeout_sec": 120,
                "tool_timeout_sec": 180,
            }
        },
        "permissions": {"default": "agent-general"},
    }


def test_codex_profile_name_rejects_path_traversal(tmp_path: Path):
    backend = _backend()

    with pytest.raises(ValueError, match="Codex ACP profile name is invalid"):
        backend.build_codex_acp_environment(
            provider_executable=tmp_path / "codex.cmd",
            provider_args=("-p", "../agent-principal"),
            environment={"CODEX_HOME": str(tmp_path / "codex-home")},
        )


def test_codex_profile_fails_closed_when_native_file_is_missing(tmp_path: Path):
    backend = _backend()

    with pytest.raises(ValueError, match="Codex ACP profile could not be loaded"):
        backend.build_codex_acp_environment(
            provider_executable=tmp_path / "codex.cmd",
            provider_args=("-p", "agent-principal"),
            environment={"CODEX_HOME": str(tmp_path / "codex-home")},
        )


def test_codex_profile_fails_closed_when_native_file_is_invalid(tmp_path: Path):
    backend = _backend()
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "agent-principal.config.toml").write_text(
        "permissions = [invalid",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Codex ACP profile could not be loaded"):
        backend.build_codex_acp_environment(
            provider_executable=tmp_path / "codex.cmd",
            provider_args=("-p", "agent-principal"),
            environment={"CODEX_HOME": str(codex_home)},
        )


def test_missing_role_inherits_only_allowlisted_native_defaults(tmp_path: Path):
    backend = _backend()
    (tmp_path / "config.toml").write_text(
        'model="native-model"\nmodel_reasoning_effort="max"\napproval_policy="never"\n'
        'sandbox_mode="danger-full-access"\n'
        '[mcp_servers.unrelated]\ncommand="do-not-copy"\n'
        '[mcp_servers.unrelated.env]\nTOKEN="private-fixture-secret"\n',
        encoding="utf-8",
    )
    inherited = backend._load_codex_profile("agent-general", {"CODEX_HOME": str(tmp_path)})
    assert inherited == {"model": "native-model", "model_reasoning_effort": "max",
                         "approval_policy": "never", "sandbox_mode": "danger-full-access"}
    (tmp_path / "agent-general.config.toml").write_text(
        'approval_policy="on-request"\nsandbox_mode="workspace-write"\n', encoding="utf-8",
    )
    assert backend._load_codex_profile("agent-general", {"CODEX_HOME": str(tmp_path)}) == {
        "approval_policy": "on-request", "sandbox_mode": "workspace-write",
    }


def test_acpx_commands_use_pinned_binary_named_session_and_safe_permissions(tmp_path: Path):
    backend = _backend()
    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()
    node = (tmp_path / "bin" / "node.exe").resolve()
    acpx_entrypoint = (tmp_path / "node_modules" / "acpx" / "dist" / "cli.js").resolve()

    common = [
        str(node),
        str(acpx_entrypoint),
        "--cwd",
        str(repository),
        "--format",
        "quiet",
        "--approve-reads",
        "--non-interactive-permissions",
        "deny",
        "--ttl",
        "300",
        "codex",
    ]
    assert backend.build_acpx_ensure_argv(
        node_executable=node,
        acpx_entrypoint=acpx_entrypoint,
        provider_base="codex",
        project_dir=repository,
        session_name="agent-general-01",
    ) == [*common, "sessions", "ensure", "--name", "agent-general-01"]
    assert backend.build_acpx_turn_argv(
        node_executable=node,
        acpx_entrypoint=acpx_entrypoint,
        provider_base="codex",
        project_dir=repository,
        session_name="agent-general-01",
    ) == [*common, "-s", "agent-general-01", "--file", "-"]


def test_acpx_backend_rejects_unaccepted_provider(tmp_path: Path):
    backend = _backend()
    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()

    try:
        backend.build_acpx_turn_argv(
            node_executable=tmp_path / "node",
            acpx_entrypoint=tmp_path / "cli.js",
            provider_base="invented-agent",
            project_dir=repository,
            session_name="principal",
        )
    except ValueError as exc:
        assert str(exc) == "ACP provider is not accepted: invented-agent"
    else:
        raise AssertionError("unsupported providers must fail closed")


def test_acpx_session_name_is_stable_for_one_room_and_isolated_across_rooms():
    backend = _backend()
    values = {
        "organization_public_id": "workspace-one",
        "project_public_id": "project-one",
        "session_hash": "room-one",
        "repository_public_id": "repository-one",
        "actor_id": "agent-principal-01",
    }

    first = backend.derive_acpx_session_name(**values)

    assert first == backend.derive_acpx_session_name(**values)
    assert first.startswith("pdo-agent-principal-01-")
    assert first != backend.derive_acpx_session_name(
        **{**values, "session_hash": "room-two"}
    )
    assert first != backend.derive_acpx_session_name(
        **{**values, "organization_public_id": "workspace-two"}
    )
    assert first != backend.derive_acpx_session_name(
        **{**values, "project_public_id": "project-two"}
    )
    assert first != backend.derive_acpx_session_name(
        **{**values, "repository_public_id": "repository-two"}
    )
    assert first != backend.derive_acpx_session_name(
        **{**values, "actor_id": "agent-general-01"}
    )


def test_hostile_room_prompt_uses_stdin_not_windows_batch_argv(monkeypatch, tmp_path: Path):
    backend = _backend()
    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()
    node = (tmp_path / "bin" / "node.exe").resolve()
    acpx_entrypoint = (tmp_path / "node_modules" / "acpx" / "dist" / "cli.js").resolve()
    codex = (tmp_path / "bin" / "codex.cmd").resolve()
    codex_home = tmp_path / "codex-home"
    _write_codex_profile(codex_home)
    calls: list[tuple[list[str], dict]] = []

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return subprocess.CompletedProcess(argv, 0, "room reply\n", "")

    monkeypatch.setattr(backend.subprocess, "run", fake_run)
    hostile_prompt = 'safe" & echo ROOM_COMMAND_INJECTION_CONFIRMED & rem "'

    turn = backend.start_acpx_session(
        node_executable=node,
        acpx_entrypoint=acpx_entrypoint,
        provider_base="codex",
        provider_executable=codex,
        provider_args=_validated_codex_arguments(repository),
        project_dir=repository,
        session_name="agent-general-01",
        environment={"CODEX_HOME": str(codex_home)},
    )
    assert turn(hostile_prompt) == "room reply"

    turn_argv, turn_kwargs = calls[1]
    assert turn_argv[:2] == [str(node), str(acpx_entrypoint)]
    assert turn_argv[-2:] == ["--file", "-"]
    assert hostile_prompt not in turn_argv
    assert turn_kwargs["input"] == hostile_prompt
    assert turn_kwargs["shell"] is False


def test_acpx_session_and_turn_delegate_without_shell(monkeypatch, tmp_path: Path):
    backend = _backend()
    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()
    node = (tmp_path / "bin" / "node.exe").resolve()
    acpx_entrypoint = (tmp_path / "node_modules" / "acpx" / "dist" / "cli.js").resolve()
    codex = (tmp_path / "bin" / "codex.cmd").resolve()
    codex_home = tmp_path / "codex-home"
    _write_codex_profile(codex_home)
    calls: list[tuple[list[str], dict]] = []
    activity = backend.get_activity_checker()

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        if "-s" in argv:
            assert activity() is True
            return subprocess.CompletedProcess(argv, 0, "  room reply\r\n", "")
        return subprocess.CompletedProcess(argv, 0, "session-ready\n", "")

    monkeypatch.setattr(backend.subprocess, "run", fake_run)

    turn = backend.start_acpx_session(
        node_executable=node,
        acpx_entrypoint=acpx_entrypoint,
        provider_base="codex",
        provider_executable=codex,
        provider_args=_validated_codex_arguments(repository),
        project_dir=repository,
        session_name="agent-general-01",
        environment={
            "PO_TEST_BASE": "preserved",
            "CODEX_HOME": str(codex_home),
        },
    )
    reply = turn("Report current status.")

    assert reply == "room reply"
    assert activity() is False
    assert backend.capture_terminal() == "room reply"
    assert calls[0][0] == backend.build_acpx_ensure_argv(
        node_executable=node,
        acpx_entrypoint=acpx_entrypoint,
        provider_base="codex",
        project_dir=repository,
        session_name="agent-general-01",
    )
    assert calls[1][0] == backend.build_acpx_turn_argv(
        node_executable=node,
        acpx_entrypoint=acpx_entrypoint,
        provider_base="codex",
        project_dir=repository,
        session_name="agent-general-01",
    )
    for _, kwargs in calls:
        assert kwargs["shell"] is False
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True
        assert kwargs["cwd"] == str(repository)
        assert kwargs["env"]["PO_TEST_BASE"] == "preserved"
        assert kwargs["env"]["CODEX_PATH"] == str(codex)
        assert "profile" not in json.loads(kwargs["env"]["CODEX_CONFIG"])
    assert calls[0][1]["timeout"] == 60
    assert calls[0][1]["input"] is None
    assert calls[1][1]["timeout"] == 1800
    assert calls[1][1]["input"] == "Report current status."


def test_acpx_session_ensure_retries_one_transient_failure(monkeypatch, tmp_path: Path):
    backend = _backend()
    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()
    codex_home = tmp_path / "codex-home"
    _write_codex_profile(codex_home)
    calls = []
    sleeps = []

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return subprocess.CompletedProcess(
            argv,
            17 if len(calls) == 1 else 0,
            "session-ready\n" if len(calls) > 1 else "",
            "transient startup failure" if len(calls) == 1 else "",
        )

    monkeypatch.setattr(backend.subprocess, "run", fake_run)
    monkeypatch.setattr(backend.time, "sleep", sleeps.append)

    turn = backend.start_acpx_session(
        node_executable=tmp_path / "node.exe",
        acpx_entrypoint=tmp_path / "cli.js",
        provider_base="codex",
        provider_executable=tmp_path / "codex.cmd",
        provider_args=_validated_codex_arguments(repository),
        project_dir=repository,
        session_name="agent-general-01",
        environment={"CODEX_HOME": str(codex_home)},
    )

    assert callable(turn)
    assert len(calls) == 2
    assert calls[0][0] == calls[1][0]
    assert sleeps == [1]


def test_acpx_execution_failure_does_not_echo_provider_output(monkeypatch, tmp_path: Path):
    backend = _backend()
    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()
    codex_home = tmp_path / "codex-home"
    _write_codex_profile(codex_home)

    monkeypatch.setattr(
        backend.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(
            argv,
            23,
            "provider secret stdout",
            "provider secret stderr",
        ),
    )
    monkeypatch.setattr(backend.time, "sleep", lambda _seconds: None)

    try:
        backend.start_acpx_session(
            node_executable=tmp_path / "node.exe",
            acpx_entrypoint=tmp_path / "cli.js",
            provider_base="codex",
            provider_executable=tmp_path / "codex.cmd",
            provider_args=_validated_codex_arguments(repository),
            project_dir=repository,
            session_name="agent-general-01",
            environment={"CODEX_HOME": str(codex_home)},
        )
    except backend.AcpxExecutionError as exc:
        assert str(exc) == "acpx session ensure failed (exit 23)"
        assert "secret" not in str(exc)
    else:
        raise AssertionError("acpx failures must fail closed")


def test_run_agent_starts_watcher_on_named_acpx_session(monkeypatch, tmp_path: Path):
    backend = _backend()
    repository = (tmp_path / "client-work").resolve()
    repository.mkdir()
    provider = (tmp_path / "codex.cmd").resolve()
    node = (tmp_path / "node.exe").resolve()
    acpx_entrypoint = (tmp_path / "cli.js").resolve()
    captured: dict = {}

    def fake_start_acpx_session(**kwargs):
        captured["session"] = kwargs
        return lambda prompt: f"reply to {prompt}"

    def fake_start_watcher(turn):
        captured["turn"] = turn

    def stop_wrapper(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(backend, "start_acpx_session", fake_start_acpx_session)
    monkeypatch.setattr(backend.time, "sleep", stop_wrapper)

    backend.run_agent(
        command=str(provider),
        extra_args=list(_validated_codex_arguments(repository)),
        cwd=str(repository),
        env={"PO_BASE": "kept"},
        queue_file=tmp_path / "unused.jsonl",
        agent="codex",
        no_restart=False,
        start_watcher=fake_start_watcher,
        session_name="agent-general-01",
        node_executable=str(node),
        acpx_entrypoint=str(acpx_entrypoint),
        inject_env={"PO_INJECT": "kept-too"},
    )

    assert captured["session"] == {
        "node_executable": node,
        "acpx_entrypoint": acpx_entrypoint,
        "provider_base": "codex",
        "provider_executable": provider,
        "provider_args": list(_validated_codex_arguments(repository)),
        "project_dir": repository,
        "session_name": "agent-general-01",
        "environment": {"PO_BASE": "kept", "PO_INJECT": "kept-too"},
    }
    assert captured["turn"]("status") == "reply to status"
