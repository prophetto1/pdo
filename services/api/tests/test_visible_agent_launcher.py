import subprocess
import sys

import pytest


def test_governed_launch_passes_exact_provider_cwd_args_and_runtime_metadata(monkeypatch, tmp_path):
    from app.launch import visible_agent_launcher as launcher

    captured = {}
    project_dir = tmp_path / "client-work"
    project_dir.mkdir()
    provider_executable = tmp_path / "tools" / "codex.cmd"
    provider_executable.parent.mkdir()
    provider_executable.write_text("@echo off\n", encoding="utf-8")
    node_executable = tmp_path / "bin" / "node.exe"
    node_executable.parent.mkdir(parents=True)
    node_executable.write_text("node\n", encoding="utf-8")
    acpx_entrypoint = tmp_path / "node_modules" / "acpx" / "dist" / "cli.js"
    acpx_entrypoint.parent.mkdir(parents=True)
    acpx_entrypoint.write_text("// acpx\n", encoding="utf-8")

    class FakeProcess:
        pid = 54321

        @staticmethod
        def poll():
            return None

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured.update(kwargs)
        captured["process"] = FakeProcess()
        return captured["process"]

    launcher._RUNTIME_PROCESSES.clear()
    monkeypatch.setattr(launcher, "REPOSITORY_ROOT", tmp_path)
    monkeypatch.setattr(launcher, "ACPX_ENTRYPOINT", acpx_entrypoint)
    monkeypatch.setattr(launcher.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        launcher.shutil,
        "which",
        lambda command: str(node_executable) if command == "node" else None,
    )
    monkeypatch.setattr(launcher.subprocess, "Popen", fake_popen)
    preflight = []

    def fake_run(argv, **kwargs):
        preflight.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "0.13.0\n", "")

    monkeypatch.setattr(launcher.subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 134217728, raising=False)
    monkeypatch.setenv("VIRTUAL_ENV", "C:/unsafe/venv")
    monkeypatch.setenv("PDO_REMOTE_AGENT_TOKEN", "required-wrapper-token")
    monkeypatch.setenv("CODEX_HOME", "C:/Users/test/.codex")
    monkeypatch.setenv("USERNAME", "test-operator")
    monkeypatch.setenv("PDO_DATABASE_URL", "postgresql://must-not-reach-agent")
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-reach-agent")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "must-not-reach-agent")

    result = launcher.start_governed_agent(
        provider_base="codex",
        provider_executable=provider_executable,
        project_dir=project_dir,
        provider_args=["-p", "agent-general", "-C", str(project_dir.resolve())],
        adapter_env={
            "PDO_ACTOR_ID": "agent-general-01",
            "PDO_SERVER_URL": "http://127.0.0.1:6553",
        },
        organization_public_id="organization-one",
        project_public_id="project-one",
        session_hash="room-one",
        actor_id="agent-general-01",
        harness_profile_id="codex",
        model_profile_id=None,
        runtime_session_id="rt_1234567890abcdef1234567890abcdef",
        repository_public_id="prep_repository",
        headless=True,
        server_url="http://localhost:18842",
    )

    assert result == {
        "accepted": True,
        "pid": 54321,
        "registration_deadline_ms": launcher.REGISTRATION_DEADLINE_MS,
    }
    assert captured["cwd"] == str(launcher.SERVICE_ROOT)
    assert captured["shell"] is False
    assert captured["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert captured["stdin"] is subprocess.DEVNULL
    assert captured["stdout"] is subprocess.DEVNULL
    assert captured["stderr"] is subprocess.DEVNULL
    assert captured["argv"] == [
        sys.executable,
        "wrapper.py",
        "codex",
        "--project-dir",
        str(project_dir.resolve()),
        "--provider-executable",
        str(provider_executable),
        "-p", "agent-general", "-C", str(project_dir.resolve()),
    ]
    assert captured["env"]["PDO_ACTOR_ID"] == "agent-general-01"
    assert captured["env"]["PDO_HARNESS_PROFILE_ID"] == "codex"
    assert captured["env"]["PDO_RUNTIME_SESSION_ID"] == "rt_1234567890abcdef1234567890abcdef"
    assert captured["env"]["PDO_REPOSITORY_PUBLIC_ID"] == "prep_repository"
    assert captured["env"]["PDO_ORGANIZATION_PUBLIC_ID"] == "organization-one"
    assert captured["env"]["PDO_PROJECT_PUBLIC_ID"] == "project-one"
    assert captured["env"]["PDO_SESSION_HASH"] == "room-one"
    assert captured["env"]["PDO_SERVER_URL"] == "http://localhost:18842"
    assert captured["env"]["PDO_ACTOR_ID"] == "agent-general-01"
    assert captured["env"]["PDO_TRANSPORT_OVERRIDE"] == "acp"
    assert captured["env"]["PDO_NODE_EXECUTABLE"] == str(node_executable.resolve())
    assert captured["env"]["PDO_ACPX_ENTRYPOINT"] == str(acpx_entrypoint.resolve())
    assert "PDO_REMOTE_AGENT_TOKEN" not in captured["env"]
    assert captured["env"]["CODEX_HOME"] == "C:/Users/test/.codex"
    assert captured["env"]["USERNAME"] == "test-operator"
    assert "VIRTUAL_ENV" not in captured["env"]
    assert "PDO_DATABASE_URL" not in captured["env"]
    assert "OPENAI_API_KEY" not in captured["env"]
    assert "AWS_SECRET_ACCESS_KEY" not in captured["env"]
    assert preflight == [
        (
            [
                str(node_executable.resolve()),
                str(acpx_entrypoint.resolve()),
                "--version",
            ],
            {
                "cwd": str(tmp_path),
                "env": captured["env"],
                "shell": False,
                "capture_output": True,
                "text": True,
                "timeout": 10,
            },
        )
    ]
    assert launcher._RUNTIME_PROCESSES["rt_1234567890abcdef1234567890abcdef"] is captured["process"]


@pytest.mark.parametrize(
    "server_url",
    [
        "https://127.0.0.1:8840",
        "http://example.com:8840",
        "http://127.0.0.1:8840/api",
        "http://user:secret@127.0.0.1:8840",
    ],
)
def test_runtime_server_url_rejects_credential_redirection(server_url):
    from app.launch import visible_agent_launcher as launcher

    with pytest.raises(launcher.VisibleAgentLaunchError, match="loopback HTTP"):
        launcher._trusted_local_server_url(server_url)


def test_stop_governed_agent_uses_owned_windows_process_tree_and_is_idempotent(monkeypatch):
    from app.launch import visible_agent_launcher as launcher

    class FakeProcess:
        pid = 65432
        returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout):
            assert timeout == 8
            self.returncode = 0
            return 0

    wrapper = FakeProcess()
    launcher._RUNTIME_PROCESSES.clear()
    launcher._RUNTIME_PROCESSES["rt_owned"] = wrapper
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured.update(kwargs)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(launcher.platform, "system", lambda: "Windows")
    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    assert launcher.stop_governed_agent("rt_owned") == {"stopped": True, "already_dead": False}
    assert captured["argv"] == ["taskkill", "/PID", "65432", "/T", "/F"]
    assert captured["shell"] is False
    assert captured["timeout"] == 8
    assert "rt_owned" not in launcher._RUNTIME_PROCESSES

    launcher._RUNTIME_PROCESSES["rt_dead"] = wrapper
    assert launcher.stop_governed_agent("rt_dead") == {"stopped": True, "already_dead": True}
    assert "rt_dead" not in launcher._RUNTIME_PROCESSES


def test_stop_governed_agent_fails_closed_without_current_process_handle():
    from app.launch import visible_agent_launcher as launcher

    launcher._RUNTIME_PROCESSES.clear()
    with pytest.raises(launcher.RuntimeProcessUnownedError):
        launcher.stop_governed_agent("rt_from_previous_api_process")


def test_owned_governed_runtime_ids_returns_only_live_current_handles():
    from app.launch import visible_agent_launcher as launcher

    class Process:
        def __init__(self, returncode):
            self.returncode = returncode

        def poll(self):
            return self.returncode

    launcher._RUNTIME_PROCESSES.clear()
    launcher._RUNTIME_PROCESSES.update(
        {
            "rt_live": Process(None),
            "rt_finished": Process(0),
        }
    )

    assert launcher.owned_governed_runtime_ids() == {"rt_live"}


def test_process_monitor_removes_finished_handle_and_reports_exit():
    from app.launch import visible_agent_launcher as launcher

    runtime_id = "rt_finished"

    class FinishedProcess:
        @staticmethod
        def poll():
            return 17

    process = FinishedProcess()
    launcher._RUNTIME_PROCESSES.clear()
    launcher._RUNTIME_PROCESSES[runtime_id] = process
    exits: list[tuple[str, int | None]] = []

    launcher._monitor_governed_process(
        runtime_id,
        process,
        registration_deadline_ms=30_000,
        on_registration_deadline=None,
        on_exit=lambda requested_runtime_id, returncode: exits.append(
            (requested_runtime_id, returncode)
        ),
    )

    assert runtime_id not in launcher._RUNTIME_PROCESSES
    assert exits == [(runtime_id, 17)]


def test_process_monitor_enforces_registration_deadline_once():
    from app.launch import visible_agent_launcher as launcher

    runtime_id = "rt_deadline"

    class DeadlineProcess:
        alive = True

        def poll(self):
            return None if self.alive else 0

    process = DeadlineProcess()
    launcher._RUNTIME_PROCESSES.clear()
    launcher._RUNTIME_PROCESSES[runtime_id] = process
    deadlines: list[str] = []
    exits: list[tuple[str, int | None]] = []

    def deadline(requested_runtime_id: str):
        deadlines.append(requested_runtime_id)
        process.alive = False

    launcher._monitor_governed_process(
        runtime_id,
        process,
        registration_deadline_ms=0,
        on_registration_deadline=deadline,
        on_exit=lambda requested_runtime_id, returncode: exits.append(
            (requested_runtime_id, returncode)
        ),
    )

    assert deadlines == [runtime_id]
    assert exits == [(runtime_id, 0)]
    assert runtime_id not in launcher._RUNTIME_PROCESSES

