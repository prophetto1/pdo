from __future__ import annotations

import ast
import hashlib
import json
import logging
import re
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable, Sequence


_ACCEPTED_PROVIDERS = {"codex"}
_CODEX_PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
_CODEX_CONFIG_KEYS = {
    "developer_instructions",
    "sandbox_mode",
    "mcp_servers.agent-private-memory.args",
    "mcp_servers.agent-private-memory.command",
    "mcp_servers.agent-private-memory.env_vars",
    "mcp_servers.agent-private-memory.required",
    "mcp_servers.agent-private-memory.startup_timeout_sec",
    "mcp_servers.agent-private-memory.tool_timeout_sec",
}
_STATE_LOCK = threading.Lock()
_TURN_ACTIVE = False
_LAST_CAPTURE = ""
log = logging.getLogger(__name__)


class AcpxExecutionError(RuntimeError):
    """Raised when the accepted ACP runtime cannot create or run a session."""


def derive_acpx_session_name(
    *,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
    repository_public_id: str,
    actor_id: str,
) -> str:
    """Derive one stable harness session without crossing room boundaries."""
    components = tuple(
        str(value or "").strip()
        for value in (
            organization_public_id,
            project_public_id,
            session_hash,
            repository_public_id,
            actor_id,
        )
    )
    if any(not value for value in components):
        raise ValueError("ACP session scope is incomplete")
    actor_slug = re.sub(r"[^A-Za-z0-9_-]+", "-", components[-1]).strip("-_")
    actor_slug = actor_slug[:48] or "actor"
    digest = hashlib.sha256("\0".join(components).encode("utf-8")).hexdigest()[:20]
    return f"pdo-{actor_slug}-{digest}"


def _parse_config_value(raw_value: str) -> Any:
    if raw_value == "true":
        return True
    if raw_value == "false":
        return False
    if raw_value == "null":
        return None
    try:
        return ast.literal_eval(raw_value)
    except (SyntaxError, ValueError) as exc:
        raise ValueError("Codex ACP config value is invalid") from exc


def _set_nested(config: dict[str, Any], dotted_key: str, value: Any) -> None:
    cursor = config
    parts = dotted_key.split(".")
    for part in parts[:-1]:
        child = cursor.setdefault(part, {})
        if not isinstance(child, dict):
            raise ValueError(f"Codex ACP config path conflicts: {dotted_key}")
        cursor = child
    cursor[parts[-1]] = value


def _merge_config(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = _merge_config(current, value)
        else:
            merged[key] = value
    return merged


def _load_codex_profile(profile_name: str, environment: Mapping[str, str]) -> dict[str, Any]:
    if (_CODEX_PROFILE_NAME.fullmatch(profile_name) is None
            or profile_name not in {"agent-general", "agent-maintainer", "agent-principal"}):
        raise ValueError("Codex ACP profile name is invalid")

    codex_home_value = environment.get("CODEX_HOME")
    if codex_home_value:
        codex_home = Path(codex_home_value)
    elif environment.get("USERPROFILE"):
        codex_home = Path(environment["USERPROFILE"]) / ".codex"
    else:
        codex_home = Path.home() / ".codex"

    try:
        role_path = codex_home / f"{profile_name}.config.toml"
        if role_path.exists():
            with role_path.open("rb") as profile_file:
                return tomllib.load(profile_file)
        # Role identity is supplied by PDO. A missing transferred role file is
        # not a reason to invent a second host permission/model configuration.
        # ACP logs CODEX_CONFIG: never copy native MCP/env/provider credentials.
        with (codex_home / "config.toml").open("rb") as native_file:
            native = tomllib.load(native_file)
        safe_keys = {"model", "model_provider", "model_reasoning_effort", "model_reasoning_summary",
                     "model_verbosity", "service_tier", "approval_policy", "sandbox_mode"}
        selected = {key: native[key] for key in safe_keys if key in native}
        if any(not isinstance(value, str) or not value.strip() or len(value) > 256 for value in selected.values()):
            raise ValueError("Codex native defaults are invalid")
        return selected
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        raise ValueError("Codex ACP profile could not be loaded") from None


def build_codex_acp_environment(
    *,
    provider_executable: Path,
    provider_args: Sequence[str],
    environment: Mapping[str, str] | None = None,
    file_offer=None,
) -> dict[str, str]:
    config: dict[str, Any] = {}
    profile_name: str | None = None
    index = 0
    while index < len(provider_args):
        flag = provider_args[index]
        if index + 1 >= len(provider_args):
            raise ValueError(f"Codex ACP argument is incomplete: {flag}")
        value = provider_args[index + 1]

        if flag in {"-p", "--profile"}:
            profile_name = value
        elif flag == "--enable" and value == "hooks":
            config.setdefault("features", {})["hooks"] = True
        elif flag in {"-C", "--cd"}:
            pass
        elif flag in {"-a", "--ask-for-approval"}:
            config["approval_policy"] = value
        elif flag in {"-c", "--config"}:
            dotted_key, separator, raw_value = value.partition("=")
            if not separator or dotted_key not in _CODEX_CONFIG_KEYS:
                raise ValueError(f"Codex ACP config is not accepted: {dotted_key}")
            _set_nested(config, dotted_key, _parse_config_value(raw_value))
        else:
            raise ValueError(f"Codex ACP argument is not accepted: {flag}")
        index += 2

    if profile_name is not None:
        config = _merge_config(
            _load_codex_profile(profile_name, environment or {}),
            config,
        )
    # The role profile may contain an old memory server definition. This
    # platform-owned server has an exact contract, with no inherited env map.
    memory_config = config.get("mcp_servers", {}).get("agent-private-memory")
    if isinstance(memory_config, dict):
        memory_config.pop("env", None)

    from app.wrappers.file_tool_mcp import NATIVE_SERVER, NativeFileOffer
    servers = config.get("mcp_servers", {})
    # The native role file and provider arguments cannot install this server.
    servers.pop(NATIVE_SERVER, None)
    if type(file_offer) is NativeFileOffer:
        config.setdefault("mcp_servers", {})[NATIVE_SERVER] = file_offer.configuration()

    return {
        "CODEX_CONFIG": json.dumps(config, separators=(",", ":"), sort_keys=True),
        "CODEX_PATH": str(provider_executable),
        "NO_BROWSER": "1",
    }


def _acpx_common_argv(
    *,
    node_executable: Path,
    acpx_entrypoint: Path,
    provider_base: str,
    project_dir: Path,
    structured: bool = False,
    full_access: bool = False,
) -> list[str]:
    if provider_base not in _ACCEPTED_PROVIDERS:
        raise ValueError(f"ACP provider is not accepted: {provider_base}")
    return [
        str(node_executable),
        str(acpx_entrypoint),
        "--cwd",
        str(project_dir),
        "--format",
        "json" if structured else "quiet",
        *(["--json-strict"] if structured else []),
        "--approve-all" if full_access else "--approve-reads",
        *([] if full_access else ["--non-interactive-permissions", "deny"]),
        "--ttl",
        "300",
        provider_base,
    ]


def build_acpx_ensure_argv(
    *,
    node_executable: Path,
    acpx_entrypoint: Path,
    provider_base: str,
    project_dir: Path,
    session_name: str,
    full_access: bool = False,
) -> list[str]:
    return [
        *_acpx_common_argv(
            node_executable=node_executable,
            acpx_entrypoint=acpx_entrypoint,
            provider_base=provider_base,
            project_dir=project_dir,
            full_access=full_access,
        ),
        "sessions",
        "ensure",
        "--name",
        session_name,
    ]


def build_acpx_turn_argv(
    *,
    node_executable: Path,
    acpx_entrypoint: Path,
    provider_base: str,
    project_dir: Path,
    session_name: str,
    structured: bool = False,
    full_access: bool = False,
) -> list[str]:
    return [
        *_acpx_common_argv(
            node_executable=node_executable,
            acpx_entrypoint=acpx_entrypoint,
            provider_base=provider_base,
            project_dir=project_dir,
            structured=structured,
            full_access=full_access,
        ),
        "-s",
        session_name,
        "--file",
        "-",
    ]


def _set_turn_active(active: bool) -> None:
    global _TURN_ACTIVE
    with _STATE_LOCK:
        _TURN_ACTIVE = active


def _set_capture(text: str) -> None:
    global _LAST_CAPTURE
    with _STATE_LOCK:
        _LAST_CAPTURE = text


def capture_terminal(max_lines: int = 120) -> str:
    with _STATE_LOCK:
        lines = _LAST_CAPTURE.splitlines()
    return "\n".join(lines[-max_lines:])


def get_activity_checker(trigger_flag=None):
    def check() -> bool:
        if trigger_flag is not None and trigger_flag[0]:
            trigger_flag[0] = False
            return True
        with _STATE_LOCK:
            return _TURN_ACTIVE

    return check


def _run_acpx(
    argv: Sequence[str],
    *,
    project_dir: Path,
    environment: dict[str, str],
    timeout: int,
    operation: str,
    input_text: str | None = None,
) -> str:
    try:
        completed = subprocess.run(
            list(argv),
            cwd=str(project_dir),
            env=environment,
            shell=False,
            capture_output=True,
            input=input_text,
            text=True,
            encoding="utf-8",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise AcpxExecutionError(f"acpx {operation} failed to execute") from None
    if completed.returncode != 0:
        raise AcpxExecutionError(f"acpx {operation} failed (exit {completed.returncode})")
    return completed.stdout.strip()


def completed_acp_turn(output: str) -> tuple[str, str]:
    """Read only this prompt's final-answer chunks and matching end_turn.

    acpx 0.13 emits both outbound and inbound JSON-RPC. Session load can replay
    old messages before session/prompt; those are deliberately excluded.
    """
    prompt_id, session_id, terminal = None, None, False
    chunks: list[str] = []
    try:
        for line in output.splitlines():
            frame = json.loads(line)
            if not isinstance(frame, dict):
                raise ValueError()
            if frame.get("method") == "session/prompt":
                if prompt_id is not None:
                    raise ValueError()
                prompt_id = frame["id"]
                session_id = frame["params"]["sessionId"]
                if not isinstance(session_id, str) or not session_id:
                    raise ValueError()
                continue
            if prompt_id is None:
                continue
            if frame.get("id") == prompt_id and "result" in frame:
                if terminal or frame["result"].get("stopReason") != "end_turn":
                    raise ValueError()
                terminal = True
                continue
            if frame.get("id") == prompt_id and "error" in frame:
                raise ValueError()
            if frame.get("method") == "session/update" and not terminal:
                params = frame.get("params", {})
                if params.get("sessionId") != session_id:
                    raise ValueError()
                update = params.get("update", {})
                if (update.get("sessionUpdate") == "agent_message_chunk"
                        and update.get("_meta", {}).get("codex", {}).get("phase") == "final_answer"):
                    content = update.get("content", {})
                    if content.get("type") == "text" and isinstance(content.get("text"), str):
                        chunks.append(content["text"])
        response = "".join(chunks).strip()
        if not terminal or not response:
            raise ValueError()
        return response, str(session_id) + ":" + str(prompt_id)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise AcpxExecutionError("acpx turn has no verified completed final answer") from None


def _memory_call(environment: Mapping[str, str], request: dict[str, Any]) -> dict[str, Any]:
    from app.private_memory_mcp import BRIDGE_ENV_KEYS
    bridge = Path(__file__).resolve().parents[1] / "private_memory_mcp.py"
    allowed = {key.upper() for key in BRIDGE_ENV_KEYS} | {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
    }
    child_env = {key: value for key, value in environment.items() if key.upper() in allowed}
    try:
        result = subprocess.run([sys.executable, str(bridge), "--automatic"],
                                input=json.dumps(request), text=True, encoding="utf-8",
                                capture_output=True, timeout=180, env=child_env, shell=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode != 0 or len(result.stdout) > 1_048_576:
            raise ValueError()
        payload = json.loads(result.stdout)
        if payload.get("ok") is not True or not isinstance(payload.get("result"), dict):
            # Only defined safe error codes may reach operational logs.
            code = payload.get("error", "memory.bridge_failed")
            if not isinstance(code, str) or re.fullmatch(r"memory\.[a-z_]+", code) is None:
                code = "memory.bridge_failed"
            log.warning("codex_memory_failed operation=%s code=%s", request["operation"], code)
            return {"errors": [code]}
        return payload["result"]
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        log.warning("codex_memory_failed operation=%s code=memory.bridge_failed", request["operation"])
        return {"errors": ["memory.bridge_failed"]}


def start_acpx_session(
    *,
    node_executable: Path,
    acpx_entrypoint: Path,
    provider_base: str,
    provider_executable: Path,
    provider_args: Sequence[str],
    project_dir: Path,
    session_name: str,
    environment: dict[str, str],
    file_offer=None,
) -> Callable[[str], str]:
    from app.wrappers.file_tool_mcp import NativeFileOffer, TOKEN_ENV
    child_environment = {
        **environment,
        **build_codex_acp_environment(
            provider_executable=provider_executable,
            provider_args=provider_args,
            environment=environment,
            file_offer=file_offer,
        ),
    }
    # Codex ACP logs CODEX_CONFIG and inherits this environment. Credentials
    # remain in the owning wrapper/bridge; MCP receives only scoped references.
    for key in tuple(child_environment):
        if key.upper() in {"PDO_LIA_MEMORY_TOKEN", "PDO_RUNTIME_CONNECTION_TOKEN", TOKEN_ENV}:
            child_environment.pop(key)
    if type(file_offer) is NativeFileOffer:
        child_environment[TOKEN_ENV] = file_offer.credential
    memory_enabled = bool(environment.get("PDO_PRIVATE_MEMORY_BINDING"))
    native_config = json.loads(child_environment["CODEX_CONFIG"])
    full_access = (native_config.get("approval_policy") == "never"
                   and native_config.get("sandbox_mode") == "danger-full-access")
    ensure_argv = build_acpx_ensure_argv(
        node_executable=node_executable,
        acpx_entrypoint=acpx_entrypoint,
        provider_base=provider_base,
        project_dir=project_dir,
        session_name=session_name,
        full_access=full_access,
    )
    for attempt in range(2):
        try:
            _run_acpx(
                ensure_argv,
                project_dir=project_dir,
                environment=child_environment,
                timeout=60,
                operation="session ensure",
            )
            break
        except AcpxExecutionError:
            if attempt == 1:
                raise
            time.sleep(1)

    def turn(prompt: str, *, delivery: dict[str, Any] | None = None) -> str:
        _set_turn_active(True)
        try:
            source = None
            if memory_enabled and isinstance(delivery, dict):
                from app.runtime.memory_delivery import delivery_memory_source
                try:
                    binding = json.loads(environment["PDO_PRIVATE_MEMORY_BINDING"])["binding"]
                    source = delivery_memory_source(delivery, chat_id=binding["chat_id"])
                except (ValueError, KeyError, TypeError):
                    raise AcpxExecutionError("acpx memory binding is invalid") from None
            if source is not None:
                prepared = _memory_call(environment, {"operation": "prepare", "delivery": delivery})
                if prepared.get("cached_response"):
                    _set_capture(prepared["cached_response"])
                    return prepared["cached_response"]
                if prepared.get("context"):
                    prompt += "\n\n" + prepared["context"]
            response = _run_acpx(
                build_acpx_turn_argv(
                    node_executable=node_executable,
                    acpx_entrypoint=acpx_entrypoint,
                    provider_base=provider_base,
                    project_dir=project_dir,
                    session_name=session_name,
                    structured=memory_enabled,
                    full_access=full_access,
                ),
                project_dir=project_dir,
                environment=child_environment,
                timeout=1800,
                operation="turn",
                input_text=prompt,
            )
            if memory_enabled:
                response, run_id = completed_acp_turn(response)
                if source is not None:
                    _memory_call(environment, {"operation": "complete", "delivery": delivery,
                                              "assistant": response, "run_id": run_id,
                                              "stop_reason": "end_turn"})
            _set_capture(response)
            return response
        finally:
            _set_turn_active(False)

    return turn


def run_agent(
    command,
    extra_args,
    cwd,
    env,
    queue_file,
    agent,
    no_restart,
    start_watcher,
    session_name=None,
    node_executable=None,
    acpx_entrypoint=None,
    inject_env=None,
    file_offer=None,
    **_ignored,
):
    """Keep the wrapper alive while acpx owns the named ACP session."""
    if not session_name:
        raise ValueError("ACP session name is required")
    if not node_executable or not acpx_entrypoint:
        raise ValueError("Pinned Node and acpx entrypoint are required")

    environment = {**env, **(inject_env or {})}
    turn = start_acpx_session(
        node_executable=Path(node_executable).resolve(),
        acpx_entrypoint=Path(acpx_entrypoint).resolve(),
        provider_base=agent,
        provider_executable=Path(command).resolve(),
        provider_args=extra_args,
        project_dir=Path(cwd).resolve(),
        session_name=session_name,
        environment=environment,
        **({"file_offer": file_offer} if file_offer is not None else {}),
    )
    start_watcher(turn)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return
