"""Governed runtime registry and project-scope invariants."""

from __future__ import annotations

from app.runtime.agents import AgentTrigger
from app.runtime.registry import RuntimeRegistry
from app.terminal.session_manager import (
    ALLOWED_SHELL_NAMES,
    _normalize_allowed_shell,
)


def test_registry_bind_board_scope_on_instance():
    reg = RuntimeRegistry()
    reg.seed({"grok": {"label": "Grok", "color": "#111"}})
    result = reg.register("grok", singleton=True, kind="cli")
    assert result is not None
    assert reg.bind_board_scope(
        result["name"],
        organization_id="ws-1",
        project_id="project-1",
        chat_session_id="chat-1",
    )
    inst = reg.resolve_token(result["token"])
    assert inst is not None
    assert inst["organization_id"] == "ws-1"
    assert inst["project_id"] == "project-1"
    assert inst["chat_session_id"] == "chat-1"


def test_registry_retains_governed_runtime_metadata_through_deregister():
    reg = RuntimeRegistry()
    reg.seed({"agent-general-01": {"label": "General", "color": "#2563eb"}})

    result = reg.register(
        "agent-general-01",
        singleton=True,
        kind="cli",
        organization_id="ws-1",
        project_id="project-1",
        chat_session_id="chat-1",
        actor_id="agent-general-01",
        harness_profile_id="codex",
        model_profile_id=None,
        runtime_session_id="rt_exact",
        repository_public_id="prep_exact",
        provider_base="codex",
    )

    assert result is not None
    resolved = reg.resolve_token(result["token"])
    assert resolved is not None
    assert resolved["organization_id"] == "ws-1"
    assert resolved["project_id"] == "project-1"
    assert resolved["chat_session_id"] == "chat-1"
    assert resolved["runtime_session_id"] == "rt_exact"
    assert resolved["actor_id"] == "agent-general-01"
    assert resolved["harness_profile_id"] == "codex"
    assert resolved["provider_base"] == "codex"

    deregistered = reg.deregister(result["name"])
    assert deregistered is not None
    assert deregistered["runtime_session_id"] == "rt_exact"


def test_registry_scopes_governed_actor_seat_to_workspace_without_token_or_board_theft():
    reg = RuntimeRegistry()
    actor_id = "agent-general-01"
    reg.seed({actor_id: {"label": "General", "color": "#2563eb"}})

    first = reg.register(
        actor_id,
        singleton=True,
        kind="cli",
        organization_id="ws-a",
        project_id="project-a",
        chat_session_id="chat-a",
        actor_id=actor_id,
        harness_profile_id="codex",
        runtime_session_id="rt_a",
        repository_public_id="prep_a",
        provider_base="codex",
    )
    second = reg.register(
        actor_id,
        singleton=True,
        kind="cli",
        organization_id="ws-b",
        project_id="project-b",
        chat_session_id="chat-b",
        actor_id=actor_id,
        harness_profile_id="codex",
        runtime_session_id="rt_b",
        repository_public_id="prep_b",
        provider_base="codex",
    )

    assert first is not None and second is not None
    assert first["name"] == second["name"] == actor_id
    assert first["token"] != second["token"]
    assert reg.resolve_token(first["token"])["runtime_session_id"] == "rt_a"
    assert reg.resolve_token(first["token"])["organization_id"] == "ws-a"
    assert reg.resolve_token(second["token"])["runtime_session_id"] == "rt_b"
    assert reg.resolve_token(second["token"])["organization_id"] == "ws-b"
    assert reg.is_registered(actor_id)
    assert reg.is_registered(actor_id, organization_id="ws-a")
    assert reg.is_registered(actor_id, organization_id="ws-b")
    assert reg.resolve_to_instances(actor_id) == [actor_id]
    assert {
        (
            instance["organization_id"],
            instance["project_id"],
            instance["chat_session_id"],
            instance["runtime_session_id"],
        )
        for instance in reg.get_instances_for(actor_id)
    } == {
        ("ws-a", "project-a", "chat-a", "rt_a"),
        ("ws-b", "project-b", "chat-b", "rt_b"),
    }

    assert not reg.touch_presence(
        actor_id,
        organization_id="ws-a",
        runtime_session_id="rt_a",
    )
    assert not reg.touch_presence(
        actor_id,
        organization_id="ws-b",
        runtime_session_id="rt_b",
    )
    assert reg.set_socket_connected(
        actor_id,
        connected=True,
        organization_id="ws-a",
        runtime_session_id="rt_a",
    )
    assert reg.set_socket_connected(
        actor_id,
        connected=True,
        organization_id="ws-b",
        runtime_session_id="rt_b",
    )
    assert reg.touch_presence(
        actor_id,
        organization_id="ws-a",
        runtime_session_id="rt_a",
    )
    assert reg.touch_presence(
        actor_id,
        organization_id="ws-b",
        runtime_session_id="rt_b",
    )

    agents = AgentTrigger(reg)
    assert agents.get_status(organization_id="ws-a", chat_session_id="chat-a")[actor_id][
        "available"
    ]
    assert agents.get_status(organization_id="ws-b", chat_session_id="chat-b")[actor_id][
        "available"
    ]

    removed = reg.deregister(
        actor_id,
        organization_id="ws-a",
        runtime_session_id="rt_a",
    )
    assert removed is not None
    assert removed["runtime_session_id"] == "rt_a"
    assert reg.resolve_token(first["token"]) is None
    assert reg.resolve_token(second["token"])["runtime_session_id"] == "rt_b"
    assert not agents.get_status(
        organization_id="ws-a", chat_session_id="chat-a"
    ).get(actor_id)
    assert agents.get_status(organization_id="ws-b", chat_session_id="chat-b")[actor_id][
        "available"
    ]


def test_clean_governed_deregister_marks_exact_runtime_stopped(monkeypatch):
    from app import main

    calls: list[tuple[str, str, int | None]] = []

    class Store:
        @staticmethod
        def mark_stopped(runtime_session_id: str):
            calls.append(("stopped", runtime_session_id, None))
            return {"status": "stopped"}

    monkeypatch.setattr(main.app.state, "runtime_invocation_store", Store(), raising=False)

    assert main._reconcile_governed_deregistration(
        {"runtime_session_id": "rt_exact"},
        clean=True,
    )
    assert calls == [("stopped", "rt_exact", None)]


def test_crash_governed_deregister_marks_exact_runtime_exited(monkeypatch):
    from app import main

    calls: list[tuple[str, str, int | None]] = []

    class Store:
        @staticmethod
        def mark_process_exited(runtime_session_id: str, returncode: int | None):
            calls.append(("exited", runtime_session_id, returncode))
            return {"status": "failed"}

    monkeypatch.setattr(main.app.state, "runtime_invocation_store", Store(), raising=False)

    assert main._reconcile_governed_deregistration(
        {"runtime_session_id": "rt_exact"},
        clean=False,
    )
    assert calls == [("exited", "rt_exact", None)]


def test_shell_allowlist_accepts_powershell_rejects_arbitrary():
    assert _normalize_allowed_shell("") == "powershell.exe"
    assert _normalize_allowed_shell("pwsh") == "pwsh.exe"
    assert _normalize_allowed_shell(r"C:\Windows\System32\cmd.exe") == "cmd.exe"
    try:
        _normalize_allowed_shell("bash")
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "not allowed" in str(exc)
    try:
        _normalize_allowed_shell(r"C:\evil\malware.exe")
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "not allowed" in str(exc)
    assert "powershell.exe" in ALLOWED_SHELL_NAMES
