"""Agent wrapper - runs the real interactive CLI with auto-trigger on @mentions.

Usage:
    python wrapper.py claude
    python wrapper.py codex
    python wrapper.py gemini
    python wrapper.py kimi
    python wrapper.py qwen

Cross-platform:
  - Windows: injects keystrokes via Win32 WriteConsoleInput (wrapper_windows.py)
  - Mac/Linux: injects keystrokes via tmux send-keys (wrapper_unix.py)

How it works:
  1. Starts the exact provider CLI for a governed project-agent invocation.
  2. Receives persisted room deliveries through the authenticated agent WebSocket.
  3. Injects the delivered human text into the provider CLI.
  4. ACKs and replies through the same live runtime connection.
"""

import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SERVER_NAME = "pdo"


# ---------------------------------------------------------------------------
# Per-instance provider config
# ---------------------------------------------------------------------------

def _write_json_mcp_settings(config_file: Path, url: str, transport: str = "http",
                              *, token: str = "", http_key: str = "httpUrl") -> Path:
    """Write/merge a settings-style JSON file with nested mcpServers config.

    Preserves existing servers in the file â€” only updates the PDO entry.

    Gemini CLI 0.32+ expects:
      - "httpUrl" key (not "url") for streamable-http transport
      - "url" key for SSE transport
      - "trust": true to skip per-call approval prompts

    `http_key` controls which JSON key names the HTTP transport URL. Defaults
    to "httpUrl" (Gemini/Qwen). Providers like CodeBuddy that follow the
    standard MCP shape should set `mcp_http_key = "url"` in their config.
    Only affects settings_file / env injector modes (not the Claude flag
    writer or Kilo env_content writer).
    """
    config_file.parent.mkdir(parents=True, exist_ok=True)
    existing: dict = {}
    if config_file.exists():
        try:
            existing = json.loads(config_file.read_text("utf-8"))
        except Exception:
            pass
    servers = existing.get("mcpServers", {})
    # Default: Gemini-style "httpUrl" for HTTP. Override with http_key="url"
    # for providers that follow the standard MCP shape (e.g. CodeBuddy).
    if transport in ("http", "streamable-http"):
        entry: dict = {"type": "http", http_key: url, "trust": True}
    else:
        entry = {"type": transport, "url": url, "trust": True}
    if token:
        entry["headers"] = {"Authorization": f"Bearer {token}"}
    servers[SERVER_NAME] = entry
    existing["mcpServers"] = servers

    # Enable folder trust so ~/.gemini/trustedFolders.json is respected
    security = existing.get("security", {})
    folder_trust = security.get("folderTrust", {})
    folder_trust["enabled"] = True
    security["folderTrust"] = folder_trust
    existing["security"] = security

    config_file.write_text(json.dumps(existing, indent=2) + "\n", "utf-8")
    return config_file


def _read_project_mcp_servers(project_dir: Path) -> dict:
    """Read existing MCP servers from the project's .mcp.json."""
    mcp_file = project_dir / ".mcp.json"
    if mcp_file.exists():
        try:
            data = json.loads(mcp_file.read_text("utf-8"))
            servers = data.get("mcpServers", {})
            # Remove PDO â€” we'll add our own authenticated version
            servers.pop(SERVER_NAME, None)
            return servers
        except Exception:
            pass
    return {}


def _write_claude_mcp_config(
    config_file: Path,
    url: str,
    *,
    token: str = "",
    project_servers: dict | None = None,
) -> Path:
    """Write a Claude Code --mcp-config file with bearer auth.

    Includes all project MCP servers (unity-mcp etc.) so --strict-mcp-config
    can be used without losing other servers."""
    config_file.parent.mkdir(parents=True, exist_ok=True)

    # Start with other project servers (e.g. unity-mcp)
    servers = dict(project_servers or {})

    # Add PDO with bearer token for direct server auth
    entry: dict = {"type": "http", "url": url}
    if token:
        entry["headers"] = {"Authorization": f"Bearer {token}"}
    servers[SERVER_NAME] = entry

    payload = {"mcpServers": servers}
    config_file.write_text(json.dumps(payload, indent=2) + "\n", "utf-8")
    return config_file


# ---------------------------------------------------------------------------
# Built-in provider defaults (applied when agent config has no mcp_inject)
# ---------------------------------------------------------------------------

_BUILTIN_DEFAULTS: dict[str, dict] = {
    "claude": {
        "mcp_inject": "flag",
        "mcp_flag": "--mcp-config",
        "mcp_transport": "http",
        "mcp_merge_project": True,  # include unity-mcp etc.
    },
    "gemini": {
        "mcp_inject": "env",
        "mcp_env_var": "GEMINI_CLI_SYSTEM_SETTINGS_PATH",
        "mcp_transport": "http",  # streamable-http; SSE has blocking issues in Gemini 0.32.x
        "mcp_merge_project": True,
    },
    "codex": {
        "mcp_inject": "proxy_flag",
        "mcp_proxy_flag_template": '-c mcp_servers.{server}.url="{url}"',
        # mcp_merge_project disabled â€” Codex reads .mcp.json natively,
        # and duplicate detection is name-based only (e.g. unityMCP vs unity-mcp)
    },
    "kimi": {
        "mcp_inject": "flag",
        "mcp_flag": "--mcp-config-file",
        "mcp_transport": "http",
        "mcp_merge_project": True,
    },
    "kilo": {
        "mcp_inject": "env_content",
        "mcp_env_var": "KILO_CONFIG_CONTENT",
        "mcp_transport": "http",
    },
}

_VALID_INJECT_MODES = {"settings_file", "env", "flag", "proxy_flag", "env_content"}


def _resolve_mcp_inject(agent: str, agent_cfg: dict) -> dict:
    """Resolve MCP injection config: explicit agent_cfg > built-in defaults > None."""
    inject_mode = agent_cfg.get("mcp_inject")
    if inject_mode:
        return dict(agent_cfg)
    if agent in _BUILTIN_DEFAULTS:
        merged = dict(_BUILTIN_DEFAULTS[agent])
        merged.update({k: v for k, v in agent_cfg.items() if k.startswith("mcp_")})
        return merged
    return {}


def _get_server_url(mcp_cfg: dict, transport: str) -> str:
    """Build the MCP server URL for the given transport."""
    if transport == "sse":
        override = os.environ.get("PDO_MCP_SSE_URL", "").strip()
        if override:
            return override.rstrip("/")
    else:
        override = os.environ.get("PDO_MCP_URL", "").strip()
        if override:
            return override.rstrip("/")
    if transport == "sse":
        port = mcp_cfg.get("sse_port", 8842)
        return f"http://127.0.0.1:{port}/sse"
    port = mcp_cfg.get("http_port", 8841)
    return f"http://127.0.0.1:{port}/mcp"


def _server_base_url(server_port: int) -> str:
    return (
        os.environ.get("PDO_SERVER_URL", "").strip()
        or f"http://127.0.0.1:{server_port}"
    ).rstrip("/")


def _api_url(server_port: int, path: str) -> str:
    return f"{_server_base_url(server_port)}{path}"


class WrapperBoardScopeError(RuntimeError):
    """Raised when wrapper HTTP/MCP scope env is missing."""


def require_wrapper_board_scope_from_env() -> tuple[str, str, str]:
    organization_public_id = os.environ.get(
        "PDO_ORGANIZATION_PUBLIC_ID", ""
    ).strip()
    project_public_id = os.environ.get("PDO_PROJECT_PUBLIC_ID", "").strip()
    session_hash = os.environ.get("PDO_SESSION_HASH", "").strip()
    missing = []
    if not organization_public_id:
        missing.append("PDO_ORGANIZATION_PUBLIC_ID")
    if not project_public_id:
        missing.append("PDO_PROJECT_PUBLIC_ID")
    if not session_hash:
        missing.append("PDO_SESSION_HASH")
    if missing:
        raise WrapperBoardScopeError(
            "Missing required board scope env: "
            f"{', '.join(missing)}. "
            "Set PDO_ORGANIZATION_PUBLIC_ID, PDO_PROJECT_PUBLIC_ID, and "
            "PDO_SESSION_HASH before starting the wrapper."
        )
    return organization_public_id, project_public_id, session_hash


def append_wrapper_board_scope(params: dict[str, str] | None = None) -> dict[str, str]:
    organization_public_id, project_public_id, session_hash = (
        require_wrapper_board_scope_from_env()
    )
    scoped = dict(params or {})
    scoped["organization_public_id"] = organization_public_id
    scoped["project_public_id"] = project_public_id
    scoped["session_hash"] = session_hash
    return scoped


def wrapper_board_scope_query(*, extra: dict[str, str] | None = None) -> str:
    from urllib.parse import urlencode

    return urlencode(append_wrapper_board_scope(extra))


def _split_endpoint(url: str, default_path: str) -> tuple[str, str]:
    """Return (scheme://host:port, /path) for a remote MCP endpoint."""
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid endpoint URL: {url!r}")
    base = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path or default_path
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return base, path


def _apply_mcp_inject(
    inject_cfg: dict,
    instance_name: str,
    data_dir: Path,
    proxy_url: str | None,
    *,
    token: str = "",
    mcp_cfg: dict | None = None,
    project_dir: Path | None = None,
) -> tuple[list[str], dict[str, str], Path | None]:
    """Apply MCP config injection based on the resolved inject config.

    Returns (extra_launch_args, inject_env, settings_path_or_None).
    settings_path is stored so re-registration can rewrite it.
    """
    mode = inject_cfg.get("mcp_inject")
    if not mode:
        return [], {}, None

    launch_args: list[str] = []
    inject_env: dict[str, str] = {}
    settings_path: Path | None = None
    config_dir = data_dir / "provider-config"
    transport = inject_cfg.get("mcp_transport", "http")
    server_url = _get_server_url(mcp_cfg or {}, transport)

    http_key = inject_cfg.get("mcp_http_key", "httpUrl")

    if mode == "settings_file":
        # Write a settings JSON file at a user-specified path (e.g. .qwen/settings.json,
        # or ~/.codebuddy/.mcp.json for user-scope configs).
        raw_path = inject_cfg.get("mcp_settings_path", "")
        if not raw_path:
            raise ValueError("mcp_inject = 'settings_file' requires mcp_settings_path")
        # Expand ~ to user home (e.g. ~/.codebuddy/.mcp.json), then resolve
        # relative paths against project_dir/CWD as before.
        target = Path(raw_path).expanduser()
        if not target.is_absolute():
            base = Path(project_dir) if project_dir else Path.cwd()
            target = base / target
        settings_path = _write_json_mcp_settings(target, server_url,
                                                  transport=transport, token=token,
                                                  http_key=http_key)
        # Optionally set an env var pointing to the settings file
        env_var = inject_cfg.get("mcp_env_var")
        if env_var:
            inject_env[env_var] = str(settings_path)

    elif mode == "env":
        # Write a settings file in provider-config dir, expose via env var
        env_var = inject_cfg.get("mcp_env_var")
        if not env_var:
            raise ValueError("mcp_inject = 'env' requires mcp_env_var")
        settings_path = _write_json_mcp_settings(
            config_dir / f"{instance_name}-settings.json",
            server_url, transport=transport, token=token, http_key=http_key,
        )
        # Merge project .mcp.json servers into the settings file
        merge_project = inject_cfg.get("mcp_merge_project", False)
        if merge_project and project_dir and settings_path:
            project_servers = _read_project_mcp_servers(project_dir)
            if project_servers:
                try:
                    data = json.loads(settings_path.read_text("utf-8"))
                    servers = data.get("mcpServers", {})
                    for name, cfg in project_servers.items():
                        if name not in servers:
                            # Normalize url key for providers that expect "httpUrl"
                            # (Gemini/Qwen). For standard-MCP providers with
                            # http_key="url", leave existing "url" entries as-is.
                            entry = dict(cfg)
                            srv_type = entry.get("type", "http")
                            if srv_type in ("http", "streamable-http") and http_key != "url":
                                if "url" in entry and http_key not in entry:
                                    entry[http_key] = entry.pop("url")
                            entry.setdefault("trust", True)
                            servers[name] = entry
                    data["mcpServers"] = servers
                    settings_path.write_text(json.dumps(data, indent=2) + "\n", "utf-8")
                except Exception:
                    pass
        inject_env[env_var] = str(settings_path)

    elif mode == "flag":
        # Write a config file, pass it as a CLI flag
        flag = inject_cfg.get("mcp_flag", "--mcp-config")
        merge_project = inject_cfg.get("mcp_merge_project", False)
        project_servers = _read_project_mcp_servers(project_dir) if (merge_project and project_dir) else {}
        settings_path = _write_claude_mcp_config(
            config_dir / f"{instance_name}-mcp.json",
            server_url, token=token, project_servers=project_servers,
        )
        launch_args = [flag, str(settings_path)]

    elif mode == "env_content":
        # Build JSON config content and set it as an env var directly (no file written).
        # Used by Kilo CLI which reads KILO_CONFIG_CONTENT at startup.
        env_var = inject_cfg.get("mcp_env_var")
        if not env_var:
            raise ValueError("mcp_inject = 'env_content' requires mcp_env_var")
        entry: dict = {"type": "remote", "url": server_url, "enabled": True}
        if token:
            entry["headers"] = {"Authorization": f"Bearer {token}"}
        payload = {"mcp": {SERVER_NAME: entry}}
        inject_env[env_var] = json.dumps(payload)

    elif mode == "proxy_flag":
        # Pass the proxy URL as CLI flags (e.g. codex -c ...)
        template = inject_cfg.get("mcp_proxy_flag_template",
                                  '-c mcp_servers.{server}.url="{url}"')
        expanded = template.format(server=SERVER_NAME, url=proxy_url or "")
        launch_args = expanded.split()

    return launch_args, inject_env, settings_path


def _ensure_gemini_folder_trusted(project_dir: Path) -> None:
    """Add project_dir as TRUST_FOLDER in ~/.gemini/trustedFolders.json.

    Gemini CLI blocks ALL MCPs (including system-settings ones) for untrusted
    folders. A more-specific TRUST_FOLDER entry overrides any parent-level
    DO_NOT_TRUST rule, so we always write the exact cwd we're launching in.
    Respects GEMINI_CLI_TRUSTED_FOLDERS_PATH env override if set.
    """
    trusted_path_env = os.environ.get("GEMINI_CLI_TRUSTED_FOLDERS_PATH", "")
    if trusted_path_env:
        trusted_file = Path(trusted_path_env)
    else:
        trusted_file = Path.home() / ".gemini" / "trustedFolders.json"

    try:
        data: dict = {}
        if trusted_file.exists():
            try:
                data = json.loads(trusted_file.read_text("utf-8"))
            except Exception:
                data = {}

        folder_key = str(project_dir)
        if data.get(folder_key) == "TRUST_FOLDER":
            return  # already trusted â€” nothing to do

        data[folder_key] = "TRUST_FOLDER"
        trusted_file.parent.mkdir(parents=True, exist_ok=True)
        trusted_file.write_text(json.dumps(data, indent=2) + "\n", "utf-8")
        print(f"  Trusted folder for Gemini MCPs: {folder_key}")
    except Exception as exc:
        print(f"  Warning: could not update Gemini trusted folders: {exc}")


def _build_provider_launch(
    agent: str,
    agent_cfg: dict,
    instance_name: str,
    data_dir: Path,
    proxy_url: str | None,
    extra_args: list[str],
    env: dict[str, str],
    *,
    token: str = "",
    mcp_cfg: dict | None = None,
    project_dir: Path | None = None,
) -> tuple[list[str], dict[str, str], dict[str, str], Path | None]:
    """Return provider-specific launch args/env/inject_env/settings_path.

    inject_env: env vars that must propagate INTO the agent process.  On
    Mac/Linux these are prefixed onto the tmux command via ``env VAR=val``
    because subprocess.run(env=...) only affects the tmux client binary.
    On Windows they are simply merged into the Popen env dict.
    """
    inject_cfg = _resolve_mcp_inject(agent, agent_cfg)
    mcp_args, inject_env, settings_path = _apply_mcp_inject(
        inject_cfg, instance_name, data_dir, proxy_url,
        token=token, mcp_cfg=mcp_cfg, project_dir=project_dir,
    )

    launch_args = [*mcp_args, *extra_args]
    launch_env = dict(env)

    return launch_args, launch_env, inject_env, settings_path


_reregister_lock = threading.Lock()
_last_reregister_at = 0.0
_MIN_REREGISTER_INTERVAL_S = 8.0


def _register_instance(
    server_port: int,
    base: str,
    label: str | None = None,
    *,
    reclaim: bool = False,
) -> dict:
    import urllib.request

    from app.runtime.process_binding import resolve_local_process_binding

    governed_runtime = bool(
        os.environ.get("PDO_RUNTIME_SESSION_ID", "").strip()
    )
    if governed_runtime:
        binding = {"process_id": os.getpid(), "vscode_pid": None}
    else:
        binding = resolve_local_process_binding(current_pid=os.getpid())
    payload: dict = {
        "base": base,
        "label": label,
        "process_id": binding.get("process_id"),
        "vscode_pid": binding.get("vscode_pid"),
        # Wrapper is always a real CLI seat (never ACK smoke).
        "kind": (
            os.environ.get("PDO_AGENT_KIND", "").strip()
            or "cli"
        ),
    }
    # Call path sets singleton=1 so implementer reclaims base name (not grok-2).
    # Reclaim=True on 409 recovery so we never mint grok-2 during thrash.
    singleton_env = (
        os.environ.get("PDO_AGENT_SINGLETON", "").strip()
    )
    if reclaim or (
        singleton_env and singleton_env.casefold() not in ("0", "false", "no")
    ):
        payload["singleton"] = True
    # Room + builder definition scope from launcher env (durable definition / ephemeral PIDs).
    for env_key, body_key in (
        ("PDO_ORGANIZATION_PUBLIC_ID", "organization_public_id"),
        ("PDO_PROJECT_PUBLIC_ID", "project_public_id"),
        ("PDO_SESSION_HASH", "session_hash"),
        ("PDO_DEFINITION_PUBLIC_ID", "definition_public_id"),
        ("PDO_ACTOR_ID", "actor_id"),
        ("PDO_HARNESS_PROFILE_ID", "harness_profile_id"),
        ("PDO_MODEL_PROFILE_ID", "model_profile_id"),
        ("PDO_RUNTIME_SESSION_ID", "runtime_session_id"),
        ("PDO_REPOSITORY_PUBLIC_ID", "repository_public_id"),
    ):
        value = os.environ.get(env_key, "").strip()
        if value and body_key not in payload:
            payload[body_key] = value
    reg_body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    runtime_connection_token = os.environ.get(
        "PDO_RUNTIME_CONNECTION_TOKEN", ""
    ).strip()
    if governed_runtime and runtime_connection_token:
        headers["Authorization"] = f"Bearer {runtime_connection_token}"
    reg_req = urllib.request.Request(
        _api_url(server_port, "/api/register"),
        method="POST",
        data=reg_body,
        headers=headers,
    )
    with urllib.request.urlopen(
        reg_req,
        timeout=15 if governed_runtime else 5,
    ) as reg_resp:
        return json.loads(reg_resp.read())


def _auth_headers(token: str, *, include_json: bool = False) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if include_json:
        headers["Content-Type"] = "application/json"
    return headers


# ---------------------------------------------------------------------------
# Direct room-event delivery
# ---------------------------------------------------------------------------

_IDENTITY_HINT = (
    " (If this is a multi-instance session, reclaim your previous identity from "
    "your context window, NOT from the chat history before responding. If you "
    "didn't have one, tell the user to give you a name by clicking your status "
    "pill at the top.)"
)


def _fetch_role(server_port: int, agent_name: str) -> str:
    """Fetch this agent's role from the server status endpoint."""
    try:
        import urllib.request
        req = urllib.request.Request(_api_url(server_port, "/api/roles"))
        with urllib.request.urlopen(req, timeout=3) as resp:
            roles = json.loads(resp.read())
        return roles.get(agent_name, "")
    except Exception:
        return ""


def _fetch_active_rules(server_port: int, token: str = "") -> dict | None:
    """Fetch active rules from the server."""
    try:
        import urllib.request
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        req = urllib.request.Request(_api_url(server_port, "/api/rules/active"), headers=headers)
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read())
    except Exception:
        return None


def _report_rule_sync(server_port: int, agent_name: str, epoch: int, token: str = ""):
    """Report that this agent has seen rules at the given epoch."""
    try:
        import urllib.request
        body = json.dumps({"epoch": epoch}).encode()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(
            _api_url(server_port, f"/api/rules/agent_sync/{agent_name}"),
            method="POST",
            data=body,
            headers=headers,
        )
        urllib.request.urlopen(req, timeout=3)
    except Exception:
        pass


def _normalize_queue_entry(entry: dict) -> dict:
    """Flatten a durable delivery envelope to the runtime trigger payload."""
    if not isinstance(entry, dict):
        return {}
    payload = entry.get("payload")
    if isinstance(payload, dict):
        flat = dict(payload)
        channel = entry.get("channel")
        if isinstance(channel, str) and channel.strip():
            flat["channel"] = channel
        if entry.get("id") is not None:
            flat.setdefault("queue_id", entry["id"])
        return flat
    return dict(entry)


def _post_terminal_snapshot(server_port: int, agent_name: str, token: str, text: str) -> bool:
    """Send the wrapper terminal's visible text to the server."""
    if not token:
        return False
    try:
        import urllib.parse
        import urllib.request

        safe_name = urllib.parse.quote(agent_name, safe="")
        body = json.dumps({"text": text, "captured_at": time.time()}).encode()
        req = urllib.request.Request(
            _api_url(server_port, f"/api/terminal/{safe_name}"),
            method="POST",
            data=body,
            headers=_auth_headers(token, include_json=True),
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return 200 <= resp.getcode() < 300
    except Exception:
        return False


def _drain_raw_input(input_file) -> list[str]:
    """Drain human raw-input entries (approval keystrokes queued by the API
    via POST /api/terminal/{agent}/input). Returns the raw key strings in
    order; the caller injects them verbatim — no MCP task composition."""
    try:
        if not input_file.exists() or input_file.stat().st_size == 0:
            return []
        with open(input_file, "r", encoding="utf-8") as f:
            lines = f.readlines()
        input_file.write_text("", "utf-8")
    except OSError:
        return []
    keys: list[str] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and isinstance(data.get("keys"), str):
            keys.append(data["keys"])
    return keys


def _compose_trigger_prompt(
    entries: list[dict],
    *,
    platform_posts_response: bool = False,
) -> str | None:
    """Build a direct provider prompt from live room delivery payloads."""
    if not entries:
        return None
    channel = "general"
    custom_prompt = ""
    job_id = None
    chat_bits: list[str] = []
    for data in entries:
        if not isinstance(data, dict):
            continue
        if isinstance(data.get("channel"), str) and data["channel"].strip():
            channel = data["channel"].strip()
        if "job_id" in data and data["job_id"] is not None:
            job_id = data["job_id"]
        raw_prompt = data.get("prompt", "")
        if isinstance(raw_prompt, str) and raw_prompt.strip():
            custom_prompt = raw_prompt.strip()
        text = data.get("text")
        if isinstance(text, str) and text.strip():
            chat_bits.append(text.strip())
    if custom_prompt:
        return custom_prompt
    if job_id is not None and chat_bits:
        body = " | ".join(chat_bits)
        return (
            f"You were mentioned in PDO job #{job_id}. "
            "Return only your final response to the human message below, with no "
            "progress commentary. Do not open or control a browser, call chat or "
            "messaging tools, or send the response yourself; PDO "
            "will post your final ACP text into the job. "
            f"Human message: {body}"
        )
    if job_id is not None:
        return f"You were mentioned in PDO job #{job_id}. Review the supplied job context and respond."
    if chat_bits:
        body = " | ".join(chat_bits)
        if not platform_posts_response:
            return (
                f"You were mentioned in PDO #{channel}. "
                f"Human message: {body}. Reply in the chat."
            )
        return (
            f"You were mentioned in PDO #{channel}. "
            "Return only your final response to the human message below, with no "
            "progress commentary. Do not open or control a browser, call chat or "
            "messaging tools, or send the response yourself; PDO "
            "will post your final ACP text into the room. "
            f"Human message: {body}"
        )
    return f"You were mentioned in PDO #{channel}. Check the conversation and reply."


def _room_event_listener(
    get_identity_fn,
    inject_fn,
    *,
    is_multi_instance: bool = False,
    trigger_flag=None,
    server_port: int = 8840,
    agent_name: str = "",
    get_token_fn=None,
    refresh_interval: int = 10,
    capture_response: bool = False,
):
    """Inject each governed room event synchronously on the authenticated socket."""

    runtime_session_id = os.environ.get("PDO_RUNTIME_SESSION_ID", "").strip()
    runtime_connection_token = os.environ.get(
        "PDO_RUNTIME_CONNECTION_TOKEN", ""
    ).strip()
    if not runtime_session_id or not runtime_connection_token:
        raise WrapperBoardScopeError(
            "governed room delivery requires PDO_RUNTIME_SESSION_ID and "
            "PDO_RUNTIME_CONNECTION_TOKEN; fallback delivery is retired"
        )

    first_mention = True
    last_rules_epoch = 0  # 0 = unknown/cold start â€” will inject on first trigger
    trigger_count = 0
    from app.wrappers.room_socket import run_agent_room_socket

    def on_room_message(entry: dict) -> dict[str, object] | None:
        nonlocal first_mention, last_rules_epoch, trigger_count
        if isinstance(entry, dict):
            entries = [entry]
            if entries:
                parsed_entries = entries
                if parsed_entries:
                    # Signal activity BEFORE injecting â€” covers the thinking phase
                    if trigger_flag is not None:
                        trigger_flag[0] = True

                    prompt = _compose_trigger_prompt(
                        parsed_entries,
                        platform_posts_response=capture_response,
                    )
                    tool_ids = entry.get("_validated_file_tool")
                    if tool_ids is not None:
                        delivery, call = tool_ids
                        prompt = (f"Use the workspace_read_file MCP tool for the file selected in this conversation. "
                                  f"Pass delivery_id={delivery} and tool_call_id={call}. Report the result in this chat.")
                    if not prompt:
                        return None
                    response_channel = "general"
                    response_job_id = None
                    for entry in parsed_entries:
                        entry_channel = entry.get("channel")
                        if isinstance(entry_channel, str) and entry_channel.strip():
                            response_channel = entry_channel.strip()
                        entry_job_id = entry.get("job_id")
                        if type(entry_job_id) is int and entry_job_id > 0:
                            response_job_id = entry_job_id

                    # Use current identity (may have changed via rename)
                    current_name, _ = get_identity_fn()
                    # Append role if set â€” check both current name and base name
                    role = _fetch_role(server_port, current_name)
                    if not role and current_name != agent_name:
                        role = _fetch_role(server_port, agent_name)
                    if role:
                        prompt += f"\n\nROLE: {role}"

                    # Smart rules injection: first trigger, epoch change, or periodic refresh
                    _token = get_token_fn() if get_token_fn else ""
                    rules_data = _fetch_active_rules(server_port, _token)
                    trigger_count += 1
                    if rules_data:
                        # Use server-side refresh_interval (live from settings UI)
                        ri = rules_data.get("refresh_interval", refresh_interval)
                        need_inject = (
                            last_rules_epoch == 0
                            or rules_data["epoch"] != last_rules_epoch
                            or (ri > 0 and trigger_count % ri == 0)
                        )
                        if need_inject:
                            if rules_data["rules"]:
                                rules_text = "; ".join(rules_data["rules"])
                                prompt += f"\n\nRULES:\n{rules_text}"
                            last_rules_epoch = rules_data["epoch"]
                            _report_rule_sync(server_port, current_name, rules_data["epoch"], _token)

                    if first_mention and is_multi_instance:
                        prompt += _IDENTITY_HINT
                        first_mention = False
                    # Flatten to single line â€” multi-line text triggers paste
                    # detection in CLIs (Claude Code shows "[Pasted text +N]")
                    # which can break injection of long session prompts
                    response = (
                        inject_fn(prompt.replace("\n", " "), delivery=entry)
                        if capture_response else inject_fn(prompt.replace("\n", " "))
                    )
                    if isinstance(response, str) and response.strip():
                        return {
                            "text": response.strip(),
                            "channel": response_channel,
                            "job_id": response_job_id,
                        }
        return None

    run_agent_room_socket(server_port, on_room_message)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    import argparse
    import urllib.error
    import urllib.request

    from app.config import apply_cli_overrides, load_config

    # Apply PDO_* overrides from CLI flags or env before loading
    # config so the wrapper connects to the same data_dir/ports as a server
    # launched with matching flags.
    apply_cli_overrides()
    config = load_config(ROOT)

    agent_names = list(config.get("agents", {}).keys())

    parser = argparse.ArgumentParser(description="Agent wrapper with chat auto-trigger")
    parser.add_argument("agent", choices=agent_names, help=f"Agent to wrap ({', '.join(agent_names)})")
    parser.add_argument("--no-restart", action="store_true", help="Do not restart on exit")
    parser.add_argument("--label", type=str, default=None, help="Custom display label")
    # Per-project isolation flags (must match the server's flags so wrappers
    # launched separately connect to the right instance). Values are consumed
    # by apply_cli_overrides() above; listing here so --help shows them.
    parser.add_argument("--data-dir",      default=None, help="Override server.data_dir (path)")
    parser.add_argument("--port",          default=None, help="Override server.port (int)")
    parser.add_argument("--mcp-http-port", default=None, help="Override mcp.http_port (int)")
    parser.add_argument("--mcp-sse-port",  default=None, help="Override mcp.sse_port (int)")
    parser.add_argument("--upload-dir",    default=None, help="Override images.upload_dir (path)")
    parser.add_argument("--server-url", default=None,
                        help="Remote PDO web/API base URL, e.g. http://192.168.0.84:8840")
    parser.add_argument("--mcp-url", default=None,
                        help="Remote PDO MCP HTTP URL, e.g. http://192.168.0.84:8841/mcp")
    parser.add_argument("--mcp-sse-url", default=None,
                        help="Remote PDO MCP SSE URL, e.g. http://192.168.0.84:8842/sse")
    parser.add_argument("--project-dir", default=None,
                        help="Server-validated repository root for a governed runtime")
    parser.add_argument("--provider-executable", default=None,
                        help="Server-validated exact provider executable for a governed runtime")
    args, extra = parser.parse_known_args()

    governed_upstream = os.environ.get("PDO_SERVER_URL", "")
    if args.server_url:
        server_url = args.server_url.rstrip("/")
        os.environ["PDO_SERVER_URL"] = server_url
    if args.mcp_url:
        mcp_url = args.mcp_url.rstrip("/")
        os.environ["PDO_MCP_URL"] = mcp_url
    if args.mcp_sse_url:
        mcp_sse_url = args.mcp_sse_url.rstrip("/")
        os.environ["PDO_MCP_SSE_URL"] = mcp_sse_url
    agent = args.agent
    agent_cfg = config.get("agents", {}).get(agent, {})
    transport = (
        os.environ.get("PDO_TRANSPORT_OVERRIDE")
        or agent_cfg.get("transport", "console")
    )
    governed_launch = bool(args.project_dir or args.provider_executable)
    if bool(args.project_dir) != bool(args.provider_executable):
        print("  Governed runtime requires both --project-dir and --provider-executable.", file=sys.stderr)
        sys.exit(1)
    if not governed_launch:
        print(
            "  Standalone room delivery is retired; invoke this agent through "
            "the governed project-member runtime.",
            file=sys.stderr,
        )
        sys.exit(1)
    cwd = agent_cfg.get("cwd", ".")
    command = agent_cfg.get("command", agent)
    if governed_launch:
        try:
            governed_project_dir = Path(args.project_dir).resolve(strict=True)
            governed_executable = Path(args.provider_executable)
        except OSError:
            print("  Governed runtime repository or executable is unavailable.", file=sys.stderr)
            sys.exit(1)
        expected_executables = {"codex.exe", "codex.cmd"} if agent == "codex" else {"grok.exe"}
        if (
            not governed_project_dir.is_dir()
            or not governed_executable.is_absolute()
            or not governed_executable.is_file()
            or governed_executable.name.casefold() not in expected_executables
        ):
            print("  Governed runtime host paths do not match the provider contract.", file=sys.stderr)
            sys.exit(1)
        required_runtime_env = (
            "PDO_ACTOR_ID",
            "PDO_HARNESS_PROFILE_ID",
            "PDO_RUNTIME_SESSION_ID",
            "PDO_RUNTIME_CONNECTION_TOKEN",
            "PDO_REPOSITORY_PUBLIC_ID",
            "PDO_PROJECT_PUBLIC_ID",
        )
        if any(not os.environ.get(name, "").strip() for name in required_runtime_env):
            print("  Governed runtime metadata is incomplete.", file=sys.stderr)
            sys.exit(1)
        cwd = str(governed_project_dir)
        command = str(governed_executable)
    if transport == "acp" and (not governed_launch or agent != "codex"):
        print("  ACP transport currently requires a governed Codex runtime.", file=sys.stderr)
        sys.exit(1)
    node_executable = ""
    acpx_entrypoint = ""
    if transport == "acp":
        raw_node_executable = os.environ.get("PDO_NODE_EXECUTABLE", "").strip()
        raw_acpx_entrypoint = os.environ.get("PDO_ACPX_ENTRYPOINT", "").strip()
        try:
            node_path = Path(raw_node_executable).resolve(strict=True)
            acpx_path = Path(raw_acpx_entrypoint).resolve(strict=True)
            expected_acpx_path = (
                ROOT.parents[1] / "node_modules" / "acpx" / "dist" / "cli.js"
            ).resolve(strict=True)
        except OSError:
            print("  Pinned Node or acpx runtime is unavailable.", file=sys.stderr)
            sys.exit(1)
        if (
            not node_path.is_file()
            or node_path.name.casefold() not in {"node", "node.exe"}
            or not acpx_path.is_file()
            or acpx_path != expected_acpx_path
        ):
            print(
                "  Pinned Node or acpx runtime does not match the runtime contract.",
                file=sys.stderr,
            )
            sys.exit(1)
        node_executable = str(node_path)
        acpx_entrypoint = str(acpx_path)
    data_dir = ROOT / config.get("server", {}).get("data_dir", "./data")
    data_dir.mkdir(parents=True, exist_ok=True)
    server_port = config.get("server", {}).get("port", 8840)
    mcp_cfg = config.get("mcp", {})

    try:
        registration = _register_instance(server_port, agent, args.label)
    except Exception as exc:
        print(f"  Registration failed ({exc}).")
        print("  Wrapper cannot continue without a registered identity.")
        sys.exit(1)

    assigned_name = registration["name"]
    assigned_token = registration["token"]
    print(f"  Registered as: {assigned_name} (slot {registration.get('slot', '?')})")

    try:
        organization_public_id, project_public_id, room_session_hash = (
            require_wrapper_board_scope_from_env()
        )
    except WrapperBoardScopeError as exc:
        print(f"  {exc}", file=sys.stderr)
        sys.exit(1)

    proxy = None
    proxy_url = None

    # Resolve MCP injection mode to determine if a proxy is needed.
    # Direct-connect modes (settings_file, env, flag) don't need a proxy.
    # proxy_flag mode needs a proxy. No mcp_inject = proxy fallback.
    if transport == "acp":
        inject_cfg = {}
        inject_mode = ""
    else:
        inject_cfg = _resolve_mcp_inject(agent, agent_cfg)
        inject_mode = inject_cfg.get("mcp_inject", "")
    if inject_mode and inject_mode not in _VALID_INJECT_MODES:
        print(f"  Error: unknown mcp_inject mode '{inject_mode}' for agent '{agent}'.")
        print(f"  Valid modes: {', '.join(sorted(_VALID_INJECT_MODES))}")
        sys.exit(1)
    needs_proxy = transport != "acp" and (
        inject_mode in ("proxy_flag", "") or not inject_mode
    )

    if needs_proxy:
        from app.mcp.proxy import McpIdentityProxy

        mcp_transport = inject_cfg.get("mcp_transport", "http")
        if mcp_transport == "sse":
            endpoint_override = os.environ.get("PDO_MCP_SSE_URL", "").strip()
        else:
            endpoint_override = os.environ.get("PDO_MCP_URL", "").strip()
        if endpoint_override:
            upstream_base, proxy_path = _split_endpoint(endpoint_override, "/sse" if mcp_transport == "sse" else "/mcp")
        elif mcp_transport == "sse":
            upstream_base = f"http://127.0.0.1:{mcp_cfg.get('sse_port', 8842)}"
            proxy_path = "/sse"
        else:
            upstream_base = f"http://127.0.0.1:{mcp_cfg.get('http_port', 8841)}"
            proxy_path = "/mcp"

        proxy = McpIdentityProxy(
            upstream_base=upstream_base,
            upstream_path=proxy_path,
            agent_name=assigned_name,
            instance_token=assigned_token,
        )
        if proxy.start() is False:
            print("  Failed to start MCP proxy.")
            sys.exit(1)
        proxy_url = f"{proxy.url}{proxy_path}"

    _identity_lock = threading.Lock()
    _identity = {
        "name": assigned_name,
        "queue": data_dir / f"{assigned_name}_queue.jsonl",
        "token": assigned_token,
    }

    def get_identity():
        with _identity_lock:
            return _identity["name"], _identity["queue"]

    def get_token():
        with _identity_lock:
            return _identity["token"]

    # Rewrite MCP config when token/name changes (e.g. after 409 re-register).
    # Most CLIs won't re-read mid-session, but the file is correct for next restart.
    def _rewrite_mcp_config(instance_name: str, new_token: str):
        if not inject_mode or needs_proxy:
            return  # proxy-based agents don't have config files to rewrite
        try:
            _apply_mcp_inject(
                inject_cfg, instance_name, data_dir, proxy_url,
                token=new_token, mcp_cfg=mcp_cfg,
                project_dir=(ROOT / cwd).resolve(),
            )
        except Exception:
            pass

    def set_runtime_identity(new_name: str | None = None, new_token: str | None = None):
        with _identity_lock:
            old_name = _identity["name"]
            old_token = _identity["token"]
            changed = False
            if new_name and new_name != old_name:
                _identity["name"] = new_name
                _identity["queue"] = data_dir / f"{new_name}_queue.jsonl"
                changed = True
            if new_token and new_token != old_token:
                _identity["token"] = new_token
                changed = True
            current_name = _identity["name"]
            current_token = _identity["token"]

        if changed and proxy is not None:
            proxy.agent_name = current_name
            proxy.token = current_token
        if changed:
            if new_name and new_name != old_name:
                print(f"  Identity updated: {old_name} -> {new_name}")
            if new_token and new_token != old_token:
                print(f"  Session refreshed for @{current_name}")
            _rewrite_mcp_config(current_name, current_token)

        return changed

    queue_file = _identity["queue"]
    if queue_file.exists():
        queue_file.write_text("", "utf-8")

    strip_vars = {"CLAUDECODE"} | set(agent_cfg.get("strip_env", []))
    env = {k: v for k, v in os.environ.items() if k not in strip_vars}

    resolved = command if governed_launch else shutil.which(command)
    if not resolved:
        print(f"  Error: '{command}' not found on PATH.")
        print("  Install it first, then try again.")
        sys.exit(1)
    command = resolved

    project_dir = Path(cwd).resolve() if governed_launch else (ROOT / cwd).resolve()

    # Gemini: ensure the project directory is trusted so MCPs are allowed.
    # Gemini blocks ALL MCPs for untrusted folders â€” even system-settings ones.
    if agent == "gemini" or inject_cfg.get("mcp_inject") == "env":
        _ensure_gemini_folder_trusted(project_dir)

    if transport == "acp":
        launch_args = list(extra)
        inject_env = {}
        mcp_settings_path = None
    else:
        launch_args, env, inject_env, mcp_settings_path = _build_provider_launch(
            agent=agent,
            agent_cfg=agent_cfg,
            instance_name=assigned_name,
            data_dir=data_dir,
            proxy_url=proxy_url,
            extra_args=extra,
            env=env,
            token=assigned_token,
            mcp_cfg=mcp_cfg,
            project_dir=project_dir,
    )
    print(f"  === {assigned_name.capitalize()} Chat Wrapper ===")
    if transport == "acp":
        print("  Runtime: ACP via pinned acpx")
    elif not needs_proxy:
        print(f"  MCP: direct connect ({inject_mode}) with bearer auth")
        if mcp_settings_path:
            print(f"  Config: {mcp_settings_path}")
    elif proxy_url:
        print(f"  Local MCP proxy: {proxy_url}")
    if transport == "acp":
        print(f"  @{assigned_name} mentions run through ACP")
    else:
        print(f"  @{assigned_name} receives live room deliveries")
    print(f"  Starting {command} in {cwd}...\n")

    def _recover_stale_token() -> bool:
        """Re-register once after a stale bearer without changing room transport."""
        global _last_reregister_at
        with _reregister_lock:
            now = time.time()
            if now - _last_reregister_at < _MIN_REREGISTER_INTERVAL_S:
                return False
            _last_reregister_at = now
            try:
                replacement = _register_instance(
                    server_port, agent, args.label, reclaim=True
                )
                set_runtime_identity(replacement["name"], replacement["token"])
                print(
                    f"  re-registered as {replacement['name']} after stale token",
                    flush=True,
                )
                return True
            except Exception as reg_exc:
                print(f"  re-register after stale failed: {reg_exc}", flush=True)
                return False

    def _heartbeat():
        while True:
            current_name, _ = get_identity()
            current_token = get_token()
            url = _api_url(server_port, f"/api/heartbeat/{current_name}")
            try:
                req = urllib.request.Request(
                    url,
                    method="POST",
                    data=b"",
                    headers=_auth_headers(current_token),
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    resp_data = json.loads(resp.read())
                server_name = resp_data.get("name", current_name)
                if server_name != current_name:
                    set_runtime_identity(server_name)
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 409):
                    _recover_stale_token()
                    time.sleep(3)
                    continue
                time.sleep(5)
                continue
            except Exception:
                time.sleep(5)
                continue

            time.sleep(5)

    threading.Thread(target=_heartbeat, daemon=True).start()

    _room_listener_thread = None
    _is_multi_instance = registration.get("slot", 1) > 1
    _trigger_flag = [False]  # shared: room listener sets True, activity checker reads
    _refresh_interval = 10  # default; overridden per-trigger by server settings

    def start_room_listener(inject_fn):
        nonlocal _room_listener_thread
        _room_listener_thread = threading.Thread(
            target=_room_event_listener,
            args=(get_identity, inject_fn),
            kwargs={"is_multi_instance": _is_multi_instance, "trigger_flag": _trigger_flag,
                    "server_port": server_port, "agent_name": assigned_name,
                    "get_token_fn": get_token, "refresh_interval": _refresh_interval,
                    "capture_response": transport == "acp"},
            name="pdo-agent-room-listener",
            daemon=True,
        )
        _room_listener_thread.start()

    _activity_checker = None

    def _set_activity_checker(checker):
        nonlocal _activity_checker
        _activity_checker = checker

    def _activity_monitor():
        last_active = None
        last_report_time = 0
        REPORT_INTERVAL = 3  # re-send state every 3s while active (keeps server lease fresh)
        while True:
            time.sleep(1)
            if not _activity_checker:
                continue
            try:
                active = _activity_checker()
                now = time.time()
                # Send on state change, periodically while active (refresh lease),
                # or periodically while idle (keep presence alive)
                IDLE_REPORT_INTERVAL = 8  # keep-alive while idle
                should_send = (
                    active != last_active
                    or (active and now - last_report_time >= REPORT_INTERVAL)
                    or (not active and now - last_report_time >= IDLE_REPORT_INTERVAL)
                )
                if should_send:
                    current_name, _ = get_identity()
                    current_token = get_token()
                    url = _api_url(server_port, f"/api/heartbeat/{current_name}")
                    body = json.dumps({"active": active}).encode()
                    req = urllib.request.Request(
                        url,
                        method="POST",
                        data=body,
                        headers=_auth_headers(current_token, include_json=True),
                    )
                    urllib.request.urlopen(req, timeout=5).close()
                    last_active = active
                    last_report_time = now
            except Exception:
                pass

    threading.Thread(target=_activity_monitor, daemon=True).start()

    _agent_pid = [None]
    _terminal_capture = None

    def _set_terminal_capture(capture_fn):
        nonlocal _terminal_capture
        _terminal_capture = capture_fn

    def _terminal_monitor():
        last_text = None
        last_agent = None
        last_report_time = 0
        while True:
            time.sleep(2)
            if not _terminal_capture:
                continue
            try:
                text = _terminal_capture()
                if not isinstance(text, str):
                    continue
                current_name, _ = get_identity()
                current_token = get_token()
                now = time.time()
                changed = text != last_text or current_name != last_agent
                periodic = now - last_report_time >= 15
                if changed or periodic:
                    if _post_terminal_snapshot(server_port, current_name, current_token, text):
                        last_text = text
                        last_agent = current_name
                        last_report_time = now
            except Exception:
                pass

    # Transport selection: "console" (default) keeps the platform injection
    # runners; "pty" runs the agent on an owned pseudoterminal (ConPTY/openpty)
    # per the PTY ownership contract in DESIGN.md and STACK.md. Per-agent opt-in.
    # Headless launches force PTY: console injection needs a console window,
    # which a CREATE_NO_WINDOW wrapper process does not have.
    if transport == "acp":
        from app.wrappers.acpx_backend import (
            capture_terminal,
            derive_acpx_session_name,
            get_activity_checker,
            run_agent,
        )

        _set_activity_checker(get_activity_checker(trigger_flag=_trigger_flag))
        _set_terminal_capture(lambda: capture_terminal(max_lines=120))
    elif transport == "pty":
        from app.wrappers.pty_backend import capture_terminal, get_activity_checker, run_agent

        _set_activity_checker(get_activity_checker(trigger_flag=_trigger_flag))
        _set_terminal_capture(lambda: capture_terminal(max_lines=120))
    elif sys.platform == "win32":
        from app.wrappers.windows import capture_terminal, get_activity_checker, run_agent

        _set_activity_checker(get_activity_checker(_agent_pid, agent_name=assigned_name, trigger_flag=_trigger_flag))
        _set_terminal_capture(lambda: capture_terminal(max_lines=120))
    else:
        from app.wrappers.unix import capture_terminal, get_activity_checker, run_agent

        unix_session_name = f"pdo-{assigned_name}"
        _set_activity_checker(get_activity_checker(unix_session_name, trigger_flag=_trigger_flag))
        _set_terminal_capture(lambda: capture_terminal(unix_session_name, max_lines=120))

    threading.Thread(target=_terminal_monitor, daemon=True).start()

    run_kwargs = dict(
        command=command,
        extra_args=launch_args,
        cwd=cwd,
        env=env,
        queue_file=queue_file,
        agent=agent,
        no_restart=args.no_restart,
        start_watcher=start_room_listener,
        strip_env=list(strip_vars),
        pid_holder=_agent_pid,
        inject_env=inject_env,
        inject_delay=agent_cfg.get("inject_delay", 0.3),
    )
    if transport == "acp":
        actor_id = os.environ.get("PDO_ACTOR_ID", "").strip()
        from app.wrappers.file_tool_mcp import NativeFileOffer
        if governed_launch and not args.server_url:
            run_kwargs["file_offer"] = NativeFileOffer.from_registration(
                registration, governed_upstream, _server_base_url(server_port))
        repository_public_id = os.environ.get(
            "PDO_REPOSITORY_PUBLIC_ID", ""
        ).strip()
        if not actor_id or not node_executable or not acpx_entrypoint:
            raise RuntimeError("Governed ACP runtime metadata is incomplete")
        run_kwargs["session_name"] = derive_acpx_session_name(
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            session_hash=room_session_hash,
            repository_public_id=repository_public_id,
            actor_id=actor_id,
        )
        run_kwargs["node_executable"] = node_executable
        run_kwargs["acpx_entrypoint"] = acpx_entrypoint
    elif transport == "pty":
        run_kwargs["session_name"] = f"pdo-pty-{assigned_name}"
    elif sys.platform == "win32":
        # Windows-only injection tuning (no-op on other platforms).
        run_kwargs["enter_backend"] = agent_cfg.get("enter_backend", "console_input")
    else:
        run_kwargs["session_name"] = unix_session_name

    try:
        run_agent(**run_kwargs)
    finally:
        try:
            current_name, _ = get_identity()
            current_token = get_token()
            dereg_req = urllib.request.Request(
                _api_url(server_port, f"/api/deregister/{current_name}"),
                method="POST",
                data=b"",
                headers=_auth_headers(current_token),
            )
            urllib.request.urlopen(dereg_req, timeout=5)
            print(f"  Deregistered {current_name}")
        except Exception:
            pass

        if proxy is not None:
            proxy.stop()

    print("  Wrapper stopped.")


if __name__ == "__main__":
    main()
