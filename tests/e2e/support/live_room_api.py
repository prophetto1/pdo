#!/usr/bin/env python3
"""Real isolated API process for disposable PDO browser acceptance.

The disposable Supabase database, mounted owner setup/login, project and `.pdo`
routes, agent definition routes, room sockets, and governed runtime launcher are
all production seams. Controlled launchers and direct registration simulations
belong only under tests/mock-e2e/.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import uvicorn


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
API_ROOT = REPOSITORY_ROOT / "services" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))


def _record_selected_loop_factory():
    """Return the selected PDO loop and record its class in the run receipt."""
    from uvicorn.importer import import_from_string

    loop_path = _required_env("PDO_E2E_LOOP_FACTORY_PATH")
    loop = import_from_string(loop_path)()
    proactor = getattr(loop, "_proactor", None)
    proactor_class = (
        f"{type(proactor).__module__}.{type(proactor).__qualname__}"
        if proactor is not None
        else None
    )
    record = {
        "loop_factory_path": loop_path,
        "loop_class": f"{type(loop).__module__}.{type(loop).__qualname__}",
        "proactor_class": proactor_class,
        "selected_repaired_proactor": type(proactor).__name__ == "_ListenerSafeIocpProactor",
        "used_stock_fallback": type(proactor).__name__ != "_ListenerSafeIocpProactor",
    }
    artifact_root = Path(_required_env("PDO_E2E_ARTIFACT_DIR")).resolve()
    (artifact_root / "loop-selection.json").write_text(
        json.dumps(record, indent=2) + "\n",
        encoding="utf-8",
    )
    return loop


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def _configure_live_process() -> None:
    api_port = int(os.environ.get("PDO_E2E_API_PORT", "18840"))
    web_port = int(os.environ.get("PDO_E2E_WEB_PORT", "18800"))
    artifact_root = Path(_required_env("PDO_E2E_ARTIFACT_DIR")).resolve()
    database_url = _required_env("PDO_TEST_DATABASE_URL")
    owner_email = _required_env("PDO_E2E_OWNER_EMAIL")
    data_dir = artifact_root / f"api-data-{api_port}"
    data_dir.mkdir(parents=True, exist_ok=True)

    os.environ["PDO_DATABASE_URL"] = database_url
    os.environ["PDO_DATABASE_MODE"] = "postgres"
    os.environ["PDO_INTERNAL_OPEN"] = "1"
    os.environ["PDO_SINGLE_OWNER"] = "1"
    os.environ["PDO_ALLOWED_ORIGINS"] = f"http://127.0.0.1:{web_port}"
    os.environ["PDO_SERVER_URL"] = f"http://127.0.0.1:{api_port}"

    from app import cli as app_cli
    from app import main as app_main

    loop_setting = app_cli._uvicorn_loop_factory_path()
    if loop_setting != "auto":
        os.environ["PDO_E2E_LOOP_FACTORY_PATH"] = loop_setting
        loop_setting = "tests.e2e.support.live_room_api:_record_selected_loop_factory"

    cfg: dict[str, Any] = {
        "server": {
            "host": "127.0.0.1",
            "port": api_port,
            "data_dir": str(data_dir),
            "remote_agent_token": "e2e-remote-token-disabled-for-registration",
        },
        "frontend": {"dev_host": "127.0.0.1", "dev_port": web_port},
        "agents": {},
        "routing": {"default": "none", "max_agent_hops": 4},
        "chat_submission": {"enabled": os.environ.get("PDO_E2E_REAL_PROVIDER") == "1"},
        "images": {
            "upload_dir": str(data_dir / "uploads"),
            "max_size_mb": 10,
        },
        "mcp": {"http_port": 8841, "sse_port": 8842},
        "database": {"mode": "postgres", "url": database_url},
        "auth": {"internal_open": True, "single_owner": True},
        "platform_operator": {"allowed_emails": [owner_email]},
        "security": {"allowed_origins": [f"http://127.0.0.1:{web_port}"]},
    }
    app_main.configure(cfg, session_token="e2e-server-session-token")
    uvicorn.run(
        app_main.app,
        host="127.0.0.1",
        port=api_port,
        log_level="info",
        loop=loop_setting,
    )


if __name__ == "__main__":
    _configure_live_process()
