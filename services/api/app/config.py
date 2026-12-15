"""Shared config loader — merges config.toml + config.local.toml.

Used by run.py, wrapper.py, and wrapper_api.py so the server and all
wrappers see the same agent definitions.

Per-invocation overrides: the following environment variables, if set,
override values from config.toml. This lets dotfiles/launcher layers run
isolated instances per project without editing the repo's config file.

  PDO_DATA_DIR        → server.data_dir
  PDO_HOST            → server.host
  PDO_PORT            → server.port           (int)
  PDO_MCP_HTTP_PORT   → mcp.http_port         (int)
  PDO_MCP_SSE_PORT    → mcp.sse_port          (int)
  PDO_UPLOAD_DIR      → images.upload_dir
  PDO_OBJECT_STORAGE_MODE -> object_storage.mode ("r2"; local file mode is disabled)
  PDO_OBJECT_STORAGE_KEY_PREFIX -> object_storage.key_prefix
  PDO_R2_BUCKET -> r2.bucket
  PDO_R2_ACCOUNT_ID -> r2.account_id
  PDO_R2_ACCESS_KEY_ID -> r2.access_key_id
  PDO_R2_SECRET_ACCESS_KEY -> r2.secret_access_key
  PDO_R2_SESSION_TOKEN -> r2.session_token
  PDO_R2_ENDPOINT_URL -> r2.endpoint_url
  R2_* / STORAGE_* names are accepted directly by the R2 adapter when loaded
  through SOPS, matching the repository's existing storage secret files.
Relative paths in env var overrides resolve against the current working
directory (where the user invoked the command from), not PDO's
install directory.
"""

import os
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Runtime tuning keys a config.local.toml entry may overlay onto an agent that
# already exists in config.toml. Everything else (command, cwd, label, mcp_*)
# is identity-level and stays protected from local override.
LOCAL_AGENT_RUNTIME_KEYS = {"transport", "inject_delay", "enter_backend"}


# Mapping: env var name → (config section, key, is_int)
_ENV_OVERRIDES = [
    ("PDO_DATA_DIR", "server", "data_dir", False),
    ("PDO_PORT", "server", "port", True),
    ("PDO_MCP_HTTP_PORT", "mcp", "http_port", True),
    ("PDO_MCP_SSE_PORT", "mcp", "sse_port", True),
    ("PDO_UPLOAD_DIR", "images", "upload_dir", False),
]

# Mapping: CLI flag → env var (for apply_cli_overrides)
CLI_OVERRIDE_FLAGS = [
    ("--data-dir", "PDO_DATA_DIR"),
    ("--port", "PDO_PORT"),
    ("--mcp-http-port", "PDO_MCP_HTTP_PORT"),
    ("--mcp-sse-port", "PDO_MCP_SSE_PORT"),
    ("--upload-dir", "PDO_UPLOAD_DIR"),
]


def apply_cli_overrides(argv: list[str] | None = None) -> None:
    """Scan argv for --data-dir/--port/etc and set matching env vars in-place.

    Called by run.py, wrapper.py, and wrapper_api.py BEFORE load_config() so
    all entry points respect the same overrides when launched with the same
    flags. No effect if a flag isn't present. Supports both `--flag value`
    and `--flag=value` forms.

    Arguments after a literal `--` are treated as pass-through (e.g. for the
    agent CLI in wrapper.py) and are NOT scanned — `python wrapper.py claude
    -- --port 9999` sets `--port 9999` on the agent, not on PDO.
    """
    if argv is None:
        argv = sys.argv

    # Truncate at pass-through separator so agent CLI args don't leak in.
    try:
        end = argv.index("--")
        scan = argv[:end]
    except ValueError:
        scan = argv

    for flag, env in CLI_OVERRIDE_FLAGS:
        # Iterate in order; first match wins (ignore later duplicates).
        for i, arg in enumerate(scan):
            if arg == flag and i + 1 < len(scan):
                value = scan[i + 1]
                os.environ[env] = value
                break
            if arg.startswith(flag + "="):
                value = arg.split("=", 1)[1]
                os.environ[env] = value
                break


def _apply_env_overrides(config: dict) -> None:
    """Apply PDO_* environment variables to config in-place."""
    for env_var, section, key, is_int in _ENV_OVERRIDES:
        raw = os.environ.get(env_var)
        if raw is None or raw == "":
            continue
        if is_int:
            try:
                value = int(raw)
            except ValueError:
                print(f"  Warning: {env_var}={raw!r} is not a valid integer, ignoring")
                continue
        else:
            # Path values: resolve relative paths against current working dir,
            # not against PDO's install directory.
            p = Path(raw)
            if not p.is_absolute():
                p = (Path.cwd() / p).resolve()
            value = str(p)
        config.setdefault(section, {})[key] = value

    server = config.setdefault("server", {})
    host = (
        os.environ.get("PDO_HOST", "").strip()
        or os.environ.get("PDO_API_HOST", "").strip()
    )
    if host:
        server["host"] = host

    port = os.environ.get("PORT", "").strip()
    if port and not os.environ.get("PDO_PORT"):
        try:
            server["port"] = int(port)
        except ValueError:
            print(f"  Warning: PORT={port!r} is not a valid integer, ignoring")

    database = config.setdefault("database", {})
    database_url = os.environ.get("PDO_DATABASE_URL", "").strip()
    database_mode = os.environ.get("PDO_DATABASE_MODE", "").strip().lower()
    if database_url:
        database["url"] = database_url
    if database_mode:
        database["mode"] = database_mode
    elif database_url:
        database["mode"] = "postgres"
    database.setdefault("mode", "postgres")

    # Internal open auth (no login): env wins over config.toml.
    # PDO_INTERNAL_OPEN=1|true|on  → on
    # PDO_INTERNAL_OPEN=0|false|off → off
    auth = config.setdefault("auth", {})
    internal_open_env = os.environ.get("PDO_INTERNAL_OPEN", "").strip().lower()
    if internal_open_env in ("1", "true", "yes", "on"):
        auth["internal_open"] = True
    elif internal_open_env in ("0", "false", "no", "off"):
        auth["internal_open"] = False
    else:
        auth.setdefault("internal_open", False)

    allowed_origins = os.environ.get("PDO_ALLOWED_ORIGINS", "").strip()
    if allowed_origins:
        config.setdefault("security", {})["allowed_origins"] = [
            origin.strip().rstrip("/")
            for origin in allowed_origins.split(",")
            if origin.strip()
        ]

    object_storage_mode = os.environ.get("PDO_OBJECT_STORAGE_MODE", "").strip().lower()
    if object_storage_mode:
        config.setdefault("object_storage", {})["mode"] = object_storage_mode
    object_storage_prefix = os.environ.get("PDO_OBJECT_STORAGE_KEY_PREFIX", "").strip()
    if object_storage_prefix:
        config.setdefault("object_storage", {})["key_prefix"] = object_storage_prefix

    r2_env_map = {
        "PDO_R2_BUCKET": "bucket",
        "PDO_R2_ACCOUNT_ID": "account_id",
        "PDO_R2_ACCESS_KEY_ID": "access_key_id",
        "PDO_R2_SECRET_ACCESS_KEY": "secret_access_key",
        "PDO_R2_SESSION_TOKEN": "session_token",
        "PDO_R2_ENDPOINT_URL": "endpoint_url",
    }
    for env_var, key in r2_env_map.items():
        raw = os.environ.get(env_var, "").strip()
        if raw:
            config.setdefault("r2", {})[key] = raw

    local_runtime = config.setdefault("local_runtime", {})
    local_runtime.setdefault("gateway_host", "0.0.0.0")
    local_runtime.setdefault("gateway_port", 7110)
    local_runtime.setdefault("reflection", False)
    local_runtime.setdefault("allow_insecure_loopback", False)

    public_target = os.environ.get("PDO_LOCAL_RUNTIME_PUBLIC_TARGET", "").strip()
    gateway_host = os.environ.get("PDO_LOCAL_RUNTIME_GATEWAY_HOST", "").strip()
    gateway_port = os.environ.get("PDO_LOCAL_RUNTIME_GATEWAY_PORT", "").strip()
    if public_target:
        local_runtime["public_target"] = public_target
    if gateway_host:
        local_runtime["gateway_host"] = gateway_host
    if gateway_port:
        try:
            local_runtime["gateway_port"] = int(gateway_port)
        except ValueError as error:
            raise ValueError("PDO_LOCAL_RUNTIME_GATEWAY_PORT must be an integer") from error

    for env_var, key in (
        ("PDO_LOCAL_RUNTIME_REFLECTION", "reflection"),
        ("PDO_LOCAL_RUNTIME_ALLOW_INSECURE_LOOPBACK", "allow_insecure_loopback"),
    ):
        raw = os.environ.get(env_var, "").strip().lower()
        if not raw:
            continue
        if raw in {"1", "true", "yes", "on"}:
            local_runtime[key] = True
        elif raw in {"0", "false", "no", "off"}:
            local_runtime[key] = False
        else:
            raise ValueError(f"{env_var} must be a boolean")


def load_config(root: Path | None = None) -> dict:
    """Load config.toml and merge config.local.toml if it exists.

    config.local.toml is gitignored and intended for user-specific agents
    (e.g. local LLM endpoints) and optional [server]/[home] tweaks
    that shouldn't be committed.
    The [agents] section merges additively — local entries are added alongside
    (not replacing) the agents defined in config.toml.
    The [server] and [home] sections, if present, update keys in the main blocks.

    PDO_* environment variables override values from config.toml.
    (see module docstring for the list).
    """
    root = root or ROOT
    config_path = root / "config.toml"

    with open(config_path, "rb") as f:
        config = tomllib.load(f)

    local_path = root / "config.local.toml"
    if local_path.exists():
        with open(local_path, "rb") as f:
            local = tomllib.load(f)

        # Merge [agents] section — local agents are added if they don't already
        # exist. For agents that DO exist in config.toml, only runtime tuning
        # keys overlay (LOCAL_AGENT_RUNTIME_KEYS); identity keys like command/
        # cwd/label stay protected so the "holy trinity" (claude, codex, gemini)
        # cannot be repointed from a local file.
        local_agents = local.get("agents", {})
        config_agents = config.setdefault("agents", {})
        for name, agent_cfg in local_agents.items():
            if name not in config_agents:
                config_agents[name] = agent_cfg
                continue
            if not isinstance(agent_cfg, dict) or not isinstance(config_agents[name], dict):
                print(f"  Warning: Ignoring local agent '{name}' (already defined in config.toml)")
                continue
            ignored = []
            for key, value in agent_cfg.items():
                if key in LOCAL_AGENT_RUNTIME_KEYS:
                    config_agents[name][key] = value
                else:
                    ignored.append(key)
            if ignored:
                print(
                    f"  Warning: Ignoring local agent '{name}' keys {sorted(ignored)} "
                    f"(identity keys are protected; only {sorted(LOCAL_AGENT_RUNTIME_KEYS)} overlay)"
                )

        # Merge [server] — optional local overrides for bind address, ports, paths, etc.
        local_server = local.get("server")
        if isinstance(local_server, dict):
            config.setdefault("server", {}).update(local_server)

        # Merge [home] — optional local repository roots and home-start settings.
        local_home = local.get("home")
        if isinstance(local_home, dict):
            config.setdefault("home", {}).update(local_home)

        # Allow a deployment to open or drain new ordinary chat submissions.
        local_submission = local.get("chat_submission")
        if isinstance(local_submission, dict) and "enabled" in local_submission:
            config.setdefault("chat_submission", {})["enabled"] = local_submission["enabled"] is True

    _apply_env_overrides(config)

    return config
