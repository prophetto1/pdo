from __future__ import annotations

import os
import platform
import signal
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from app.launch.pdo_launcher import BuiltCommand, build_command
from app.runtime_contract import DEFAULT_API_PORT


REGISTRATION_DEADLINE_MS = 30_000
SERVICE_ROOT = Path(__file__).resolve().parents[2]
REPOSITORY_ROOT = SERVICE_ROOT.parents[1]
ACPX_VERSION = "0.13.0"
ACPX_ENTRYPOINT = REPOSITORY_ROOT / "node_modules" / "acpx" / "dist" / "cli.js"
_RUNTIME_PROCESS_LOCK = threading.Lock()
_RUNTIME_PROCESSES: dict[str, subprocess.Popen] = {}
_GOVERNED_HOST_ENV_KEYS = frozenset(
    {
        "APPDATA",
        "COLORTERM",
        "COMSPEC",
        "CODEX_HOME",
        "FORCE_COLOR",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LOCALAPPDATA",
        "NO_COLOR",
        "PATH",
        "PATHEXT",
        "PDO_VSCODE_PID",
        "PROGRAMDATA",
        "SYSTEMROOT",
        "TEMP",
        "TERM",
        "TMP",
        "TMPDIR",
        "USERNAME",
        "USERPROFILE",
        "VSCODE_PID",
        "WINDIR",
    }
)


class VisibleAgentLaunchError(RuntimeError):
    """Raised when a profile is not eligible for visible agent launch."""


class VisibleAgentPreflightError(VisibleAgentLaunchError):
    """Raised when a visible agent profile fails preflight checks."""


class RuntimeProcessUnownedError(RuntimeError):
    """The durable session exists, but this API process owns no live handle."""


class RuntimeStopError(RuntimeError):
    """The API owns the wrapper handle but could not stop its process tree."""


def _inject_wrapper_board_scope(
    env: dict[str, str],
    *,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
    definition_public_id: str | None = None,
    agent_kind: str | None = None,
    singleton: bool | None = None,
    server_url: str | None = None,
) -> None:
    organization_public_id = str(organization_public_id or "").strip()
    project_public_id = str(project_public_id or "").strip()
    session_hash = str(session_hash or "").strip()
    if not organization_public_id or not project_public_id or not session_hash:
        raise VisibleAgentLaunchError(
            "organization_public_id, project_public_id, and session_hash are required"
        )
    env["PDO_ORGANIZATION_PUBLIC_ID"] = organization_public_id
    env["PDO_PROJECT_PUBLIC_ID"] = project_public_id
    env["PDO_SESSION_HASH"] = session_hash
    if definition_public_id:
        env["PDO_DEFINITION_PUBLIC_ID"] = definition_public_id
    # Seat model: Call path always marks wrapper as kind=cli; singleton default true.
    kind = (agent_kind or "cli").strip().casefold() or "cli"
    env["PDO_AGENT_KIND"] = kind
    if singleton is not None:
        flag = "1" if singleton else "0"
        env["PDO_AGENT_SINGLETON"] = flag
    # Preserve VS Code host PID when the invoker was started from an IDE terminal.
    # Ephemeral runtime bind only — not durable identity.
    for key in ("VSCODE_PID", "PDO_VSCODE_PID"):
        value = str(env.get(key) or os.environ.get(key) or "").strip()
        if value:
            env.setdefault("VSCODE_PID", value)
            env.setdefault("PDO_VSCODE_PID", value)
            break
    # Point wrappers at the local API that owns the live agent-room socket and
    # durable reconnect replay.
    env["PDO_SERVER_URL"] = _trusted_local_server_url(
        server_url or f"http://127.0.0.1:{DEFAULT_API_PORT}"
    )


def _trusted_local_server_url(value: str) -> str:
    candidate = str(value or "").strip()
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError as exc:
        raise VisibleAgentLaunchError("runtime server URL is invalid") from exc
    host = str(parsed.hostname or "").casefold()
    if (
        parsed.scheme.casefold() != "http"
        or host not in {"127.0.0.1", "localhost", "::1"}
        or port is None
        or not 1 <= port <= 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise VisibleAgentLaunchError("runtime server URL must be loopback HTTP")
    normalized_host = f"[{host}]" if ":" in host else host
    return f"http://{normalized_host}:{port}"


def start_governed_agent(
    *,
    provider_base: str,
    provider_executable: Path,
    project_dir: Path,
    provider_args: list[str] | tuple[str, ...],
    adapter_env: dict[str, str],
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
    actor_id: str,
    harness_profile_id: str,
    model_profile_id: str | None,
    runtime_session_id: str,
    repository_public_id: str,
    headless: bool,
    server_url: str | None = None,
    on_registration_deadline: Callable[[str], None] | None = None,
    on_exit: Callable[[str, int | None], None] | None = None,
) -> dict[str, Any]:
    """Start one validated repo actor through the existing wrapper/PTY owner."""
    base = str(provider_base or "").strip().casefold()
    if base not in {"codex", "grok"}:
        raise VisibleAgentLaunchError("governed provider base is not supported")
    executable = Path(provider_executable)
    if not executable.is_absolute() or not executable.is_file():
        raise VisibleAgentPreflightError("exact provider executable is unavailable")
    try:
        selected_root = Path(project_dir).resolve(strict=True)
    except OSError as exc:
        raise VisibleAgentPreflightError("selected repository is unavailable") from exc
    if not selected_root.is_dir():
        raise VisibleAgentPreflightError("selected repository is not a directory")

    command = build_command(f"agent.{base}")
    _require_visible_cli(command)
    if not (command.cwd / "wrapper.py").is_file():
        raise VisibleAgentPreflightError("wrapper.py not found")
    if command.argv[:4] != ["uv", "run", "python", "wrapper.py"] or command.argv[-1] != base:
        raise VisibleAgentLaunchError("wrapper profile does not match provider base")

    runtime_id = str(runtime_session_id or "").strip()
    if not runtime_id.startswith("rt_"):
        raise VisibleAgentLaunchError("runtime session ID is invalid")
    with _RUNTIME_PROCESS_LOCK:
        existing = _RUNTIME_PROCESSES.get(runtime_id)
        if existing is not None and existing.poll() is None:
            raise VisibleAgentLaunchError("runtime session process is already owned")
        _RUNTIME_PROCESSES.pop(runtime_id, None)

    env = _governed_host_environment()
    _merge_extra_env(env, adapter_env)
    _inject_wrapper_board_scope(
        env,
        organization_public_id=organization_public_id,
        project_public_id=project_public_id,
        session_hash=session_hash,
        agent_kind="cli",
        singleton=True,
        server_url=server_url,
    )
    env.update(
        {
            "PDO_ACTOR_ID": actor_id,
            "PDO_HARNESS_PROFILE_ID": harness_profile_id,
            "PDO_MODEL_PROFILE_ID": model_profile_id or "",
            "PDO_RUNTIME_SESSION_ID": runtime_id,
            "PDO_REPOSITORY_PUBLIC_ID": repository_public_id,
        }
    )
    if base == "codex":
        raw_node_executable = shutil.which("node")
        if raw_node_executable is None:
            raise VisibleAgentPreflightError("Node.js not found on PATH")
        try:
            node_executable = Path(raw_node_executable).resolve(strict=True)
            acpx_entrypoint = ACPX_ENTRYPOINT.resolve(strict=True)
        except OSError:
            raise VisibleAgentPreflightError("pinned acpx runtime is unavailable")
        if not node_executable.is_file() or not acpx_entrypoint.is_file():
            raise VisibleAgentPreflightError("pinned acpx runtime is unavailable")
        env["PDO_TRANSPORT_OVERRIDE"] = "acp"
        env["PDO_NODE_EXECUTABLE"] = str(node_executable)
        env["PDO_ACPX_ENTRYPOINT"] = str(acpx_entrypoint)
        try:
            acpx_check = subprocess.run(
                [str(node_executable), str(acpx_entrypoint), "--version"],
                cwd=str(REPOSITORY_ROOT),
                env=env,
                shell=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise VisibleAgentPreflightError("pinned acpx runtime failed preflight") from exc
        if acpx_check.returncode != 0 or acpx_check.stdout.strip() != ACPX_VERSION:
            raise VisibleAgentPreflightError(
                f"pinned acpx runtime must report version {ACPX_VERSION}"
            )
    elif headless:
        env["PDO_TRANSPORT_OVERRIDE"] = "pty"

    argv = [
        # The API already runs in the prepared service environment. A second
        # package-manager bootstrap can spend the entire registration window.
        sys.executable,
        *command.argv[3:],
        "--project-dir",
        str(selected_root),
        "--provider-executable",
        str(executable),
        *[str(value) for value in provider_args],
    ]
    popen_kwargs: dict[str, Any] = {
        "cwd": str(SERVICE_ROOT),
        "env": env,
        "shell": False,
    }
    if platform.system() == "Windows":
        popen_kwargs["creationflags"] = getattr(
            subprocess,
            "CREATE_NO_WINDOW" if headless else "CREATE_NEW_CONSOLE",
            0,
        )
    else:
        popen_kwargs["start_new_session"] = True
    if headless:
        popen_kwargs.update(
            {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
        )
    proc = subprocess.Popen(argv, **popen_kwargs)
    with _RUNTIME_PROCESS_LOCK:
        _RUNTIME_PROCESSES[runtime_id] = proc
    if on_registration_deadline is not None or on_exit is not None:
        threading.Thread(
            target=_monitor_governed_process,
            args=(runtime_id, proc),
            kwargs={
                "registration_deadline_ms": REGISTRATION_DEADLINE_MS,
                "on_registration_deadline": on_registration_deadline,
                "on_exit": on_exit,
            },
            name=f"runtime-monitor-{runtime_id[-8:]}",
            daemon=True,
        ).start()
    return {
        "accepted": True,
        "pid": proc.pid,
        "registration_deadline_ms": REGISTRATION_DEADLINE_MS,
    }


def _monitor_governed_process(
    runtime_session_id: str,
    proc: subprocess.Popen,
    *,
    registration_deadline_ms: int,
    on_registration_deadline: Callable[[str], None] | None,
    on_exit: Callable[[str, int | None], None] | None,
) -> None:
    """Reap one exact wrapper handle and fire lifecycle callbacks once."""
    deadline_at = time.monotonic() + max(0, registration_deadline_ms) / 1000
    deadline_notified = False
    while proc.poll() is None:
        if not deadline_notified and time.monotonic() >= deadline_at:
            deadline_notified = True
            if on_registration_deadline is not None:
                try:
                    on_registration_deadline(runtime_session_id)
                except Exception:
                    pass
        if proc.poll() is None:
            time.sleep(0.1)

    returncode = proc.poll()
    with _RUNTIME_PROCESS_LOCK:
        if _RUNTIME_PROCESSES.get(runtime_session_id) is proc:
            _RUNTIME_PROCESSES.pop(runtime_session_id, None)
    if on_exit is not None:
        try:
            on_exit(runtime_session_id, returncode)
        except Exception:
            pass


def _governed_host_environment() -> dict[str, str]:
    """Return only host values required to start and authenticate the wrapper."""
    return {
        key: value
        for key, value in os.environ.items()
        if key.upper() in _GOVERNED_HOST_ENV_KEYS
    }


def stop_governed_agent(runtime_session_id: str) -> dict[str, bool]:
    """Stop only the wrapper process tree owned under the exact runtime ID."""
    runtime_id = str(runtime_session_id or "").strip()
    with _RUNTIME_PROCESS_LOCK:
        proc = _RUNTIME_PROCESSES.get(runtime_id)
    if proc is None:
        raise RuntimeProcessUnownedError("runtime process is not owned by this API process")
    if proc.poll() is not None:
        with _RUNTIME_PROCESS_LOCK:
            if _RUNTIME_PROCESSES.get(runtime_id) is proc:
                _RUNTIME_PROCESSES.pop(runtime_id, None)
        return {"stopped": True, "already_dead": True}

    try:
        if platform.system() == "Windows":
            completed = subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if completed.returncode != 0 and proc.poll() is None:
                raise RuntimeStopError("wrapper process tree termination failed")
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        proc.wait(timeout=8)
    except RuntimeStopError:
        raise
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeStopError("wrapper process tree termination failed") from exc
    if proc.poll() is None:
        raise RuntimeStopError("wrapper process tree did not stop")
    with _RUNTIME_PROCESS_LOCK:
        if _RUNTIME_PROCESSES.get(runtime_id) is proc:
            _RUNTIME_PROCESSES.pop(runtime_id, None)
    return {"stopped": True, "already_dead": False}


def owned_governed_runtime_ids() -> set[str]:
    """Snapshot exact runtime IDs whose wrapper handles are still live here."""
    with _RUNTIME_PROCESS_LOCK:
        return {
            runtime_id
            for runtime_id, proc in _RUNTIME_PROCESSES.items()
            if proc.poll() is None
        }


def _merge_extra_env(
    env: dict[str, str],
    extra_env: Mapping[str, str] | None,
) -> None:
    if not extra_env:
        return
    for key, value in extra_env.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise VisibleAgentLaunchError("launcher environment must contain string values")
        env[key] = value


def _require_visible_cli(command: BuiltCommand) -> None:
    if command.kind != "cli-agent" or not command.visible_terminal:
        raise VisibleAgentLaunchError(f"Profile {command.profile_id} is not a visible CLI profile")


