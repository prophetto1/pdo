"""Shared test helpers for PDO unittest classes.

Used by tests that need to configure() the PDO FastAPI app. FastAPI
allows `add_middleware` only before the app has started; once a TestClient
makes its first request, the middleware stack is locked. So when multiple
test classes (or multiple test files) each call `app.configure()`, only
the first call succeeds. Subsequent calls in the same pytest process hit:

    RuntimeError: Cannot add middleware after an application has started

`pdo_test_configure` handles both first-call and subsequent-call cases:

- First call: full `app.configure(cfg, session_token=...)` (installs middleware).
- Subsequent calls: re-plumb the runtime event stream and session token holder
  to the new tmpdir without touching middleware.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from app import main as app

# The shared bootstrap below mints its session through /auth/local-session,
# which the product now closes unless internal_open is on. Internal mode is the
# sanctioned test door; product authority stays the password login path, and
# tests that assert the closed behavior override this with PDO_INTERNAL_OPEN=0.
os.environ.setdefault("PDO_INTERNAL_OPEN", "1")
# The product default is single-owner (closed signup) when a config carries no
# [auth] section, and most test configs do not. Tests exercise the multi-tenant
# account paths, so the lane defaults to open enrollment here; single-owner
# behavior is covered by test_single_owner_auth, whose fixture sets this to 1,
# and by test_auth_session_hardening, which sets it to 0 explicitly.
os.environ.setdefault("PDO_SINGLE_OWNER", "0")
from app.runtime_contract import (
    DEFAULT_API_PORT,
    DEFAULT_FRONTEND_PORT,
    DEFAULT_MCP_HTTP_PORT,
    DEFAULT_MCP_SSE_PORT,
)
from tests.postgres_support import postgres_database_config, require_test_database_url


LOCAL_OWNER_EMAIL = "owner@local.pdo"
LOCAL_TEST_WORKSPACE_PUBLIC_ID = "local-test-workspace"


def pytest_configure(config) -> None:
    del config
    require_test_database_url()


def pytest_sessionfinish(session, exitstatus) -> None:
    from tests.postgres_support import release_process_test_database_lock

    release_process_test_database_lock()


@pytest.fixture(scope="module")
def app_telemetry_directory(tmp_path_factory):
    from app.observability import runtime

    directory = tmp_path_factory.mktemp("api-telemetry")
    set_export_paths = runtime.set_export_paths
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runtime, "set_export_paths", lambda _data_dir: set_export_paths(directory))
        yield directory


def pdo_test_configure(
    data_dir: str | Path,
    session_token: str = "ui-test-token",
    *,
    extra_cfg: dict[str, Any] | None = None,
) -> str:
    """Configure (or re-plumb) PDO's app for a test class.

    Returns the configured session token for convenience.
    """
    data_dir_str = str(data_dir)
    cfg: dict[str, Any] = {
        "server": {
            "port": DEFAULT_API_PORT,
            "data_dir": data_dir_str,
            "remote_agent_token": "remote-test-token",
        },
        "frontend": {"dev_host": "127.0.0.1", "dev_port": DEFAULT_FRONTEND_PORT},
        "agents": {},
        "routing": {"default": "none", "max_agent_hops": 4},
        "images": {
            "upload_dir": str(Path(data_dir_str) / "uploads"),
            "max_size_mb": 10,
        },
        "mcp": {"http_port": DEFAULT_MCP_HTTP_PORT, "sse_port": DEFAULT_MCP_SSE_PORT},
    }
    if extra_cfg:
        # Shallow merge — callers can override or extend top-level cfg keys.
        cfg.update(extra_cfg)
    cfg.update(postgres_database_config())

    if app.app.middleware_stack is None:
        app.configure(cfg, session_token=session_token)
    else:
        # Already configured by a prior test class. Re-plumb runtime substrate
        # to the new data_dir without re-installing middleware.
        from app.events import JsonlEventStream, RUNTIME_EVENT_SCHEMA_VERSION
        from app.observability import set_export_paths
        from app.runtime.agents import AgentTrigger
        from app.runtime.session_engine import SessionEngine
        from app.stores.factory import (
            create_agent_queue_store,
            create_hat_store,
            create_message_store,
            create_model_provider_store,
            create_runtime_state_store,
            create_schedule_store,
            create_session_store,
            create_settings_store,
            create_summary_store,
        )

        data_dir_path = Path(data_dir_str)
        data_dir_path.mkdir(parents=True, exist_ok=True)
        app.config = cfg
        app.ws_clients.clear()
        app.ws_clients_by_chat_session.clear()
        app.ws_client_chat_session_ids.clear()
        app.session_token = session_token
        app._session_token_holder[0] = session_token
        app.model_providers = create_model_provider_store(
            cfg,
            str(data_dir_path / "model_providers.json"),
        )
        app.model_providers.on_change(
            lambda action, _provider: app.log.debug("model_provider %s", action)
        )
        app.settings_store = create_settings_store(cfg)
        app.app.state.settings_store = app.settings_store
        app.summaries = create_summary_store(cfg, "")
        app.schedules = create_schedule_store(cfg, "")
        app.session_store = create_session_store(
            cfg,
            "",
            templates_dir=str(Path(app.__file__).resolve().parents[1] / "session_templates"),
        )
        app.hat_store = create_hat_store(cfg, "")
        app.agent_queue_store = create_agent_queue_store(cfg, "")
        app.runtime_state_store = create_runtime_state_store(cfg)
        app.app.state.hat_store = app.hat_store
        app.app.state.runtime_state_store = app.runtime_state_store
        app.store = create_message_store(cfg, str(data_dir_path / "pdo_log.jsonl"))
        app.store.on_todo(app._on_todo_change)
        app.store.on_message(app._on_store_message)
        app.store.on_transcript_change(app._on_store_transcript_change)
        app.agents = AgentTrigger(app.registry, queue_store=app.agent_queue_store)
        app.session_engine = SessionEngine(app.session_store, app.store, app.agents, app.registry)
        app.session_store.on_change(app._on_session_change)
        from app.mcp import bridge as mcp_bridge

        mcp_bridge.bind_runtime_context(app.runtime_context)
        app.runtime_event_stream = JsonlEventStream(
            data_dir_path / "runtime_diagnostics.ndjson",
            schema_version=RUNTIME_EVENT_SCHEMA_VERSION,
        )
        # OTel providers were installed on the first configure() and cannot
        # be reinstalled; only re-point the JSON-lines exporter file paths.
        set_export_paths(data_dir_path)
        app._sync_runtime_context()
    from app import main as _app_module
    return mint_test_session(_app_module)


# --- Phase 0 auth unification: tests authenticate with real auth sessions ---
TEST_SESSION_TOKEN: str = ""
TEST_CSRF_TOKEN: str = ""
TEST_BOARD_SCOPE: dict[str, str] = {}


def mint_test_session(app_module) -> str:
    """Attach a Postgres identity store and mint the local owner's PDO session
    via /auth/local-session."""
    global TEST_SESSION_TOKEN, TEST_CSRF_TOKEN, TEST_BOARD_SCOPE
    from fastapi.testclient import TestClient

    from app.stores.identity_db import SqlAlchemyIdentityStore
    from tests.postgres_support import require_test_database_url, reset_shared_test_database

    engine = reset_shared_test_database()
    identity_store = SqlAlchemyIdentityStore(engine)
    app_module.app.state.identity_store = identity_store
    owner = identity_store.create_user(email=LOCAL_OWNER_EMAIL, display_name="Owner")
    workspace = identity_store.create_organization(
        name="Local Test Workspace",
        created_by_user_id=owner["id"],
        public_id=LOCAL_TEST_WORKSPACE_PUBLIC_ID,
    )
    identity_store.add_membership(
        organization_id=workspace["id"],
        user_id=owner["id"],
        role="owner",
    )
    project = identity_store.create_project(
        organization_id=workspace["id"],
        created_by_user_id=owner["id"],
        name="Local Test Project",
    )
    identity_store.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=owner["id"],
        project_id=project["id"],
        title="Local Test Session",
        mode="scratch",
    )
    from app.stores.visual_manifest_db import SqlAlchemyVisualManifestStore

    app_module.app.state.visual_manifest_store = SqlAlchemyVisualManifestStore(
        require_test_database_url(),
    )
    from app.stores.platform_voice_config_db import SqlAlchemyPlatformVoiceConfigStore

    app_module.app.state.platform_voice_config_store = SqlAlchemyPlatformVoiceConfigStore(
        require_test_database_url(),
    )
    client = TestClient(app_module.app)  # no context manager: do not run app lifespan here
    try:
        response = client.post("/auth/local-session", json={})
    finally:
        client.close()
    assert response.status_code == 200, f"local-session bootstrap failed: {response.status_code} {response.text}"
    from app.auth.session_transport import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME

    payload = response.json()
    TEST_SESSION_TOKEN = response.cookies.get(SESSION_COOKIE_NAME) or payload.get("token", "")
    assert TEST_SESSION_TOKEN, "expected session cookie or legacy token field"
    TEST_CSRF_TOKEN = response.cookies.get(CSRF_COOKIE_NAME) or ""
    assert TEST_CSRF_TOKEN, "expected csrf cookie"
    TEST_BOARD_SCOPE = {
        "organization_public_id": payload["organization"]["public_id"],
        "project_public_id": payload["project"]["project_id"],
        "session_hash": payload["chat_session"]["session_hash"],
    }
    session_chat_store = app_module.app.state.session_chat_store
    project = identity_store.get_project_by_public_id(
        organization_id=workspace["id"],
        project_public_id=payload["project"]["project_id"],
    )
    assert project is not None
    catalog = session_chat_store.list_chats(
        organization_id=workspace["id"],
        project_id=project["id"],
        session_hash=payload["chat_session"]["session_hash"],
    )
    main_chat = next(chat for chat in catalog["items"] if chat["is_main"])
    TEST_BOARD_SCOPE["chat_hash"] = main_chat["chat_hash"]
    return TEST_SESSION_TOKEN


def board_scope_params() -> dict[str, str]:
    return dict(TEST_BOARD_SCOPE)


def ws_room_url() -> str:
    """Build a scoped /ws URL using the minted local-session board scope."""
    scope = board_scope_params()
    return (
        f"/ws?organization_public_id={scope['organization_public_id']}"
        f"&project_public_id={scope['project_public_id']}"
        f"&session_hash={scope['session_hash']}"
        f"&chat_hash={scope['chat_hash']}"
    )


def ws_session_cookies(token: str | None = None) -> dict[str, str]:
    from app.auth.session_transport import SESSION_COOKIE_NAME

    return {SESSION_COOKIE_NAME: token or TEST_SESSION_TOKEN}


def session_headers(token: str | None = None) -> dict:
    from app.auth.session_transport import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME

    session_token = token or TEST_SESSION_TOKEN
    return {
        "Cookie": f"{SESSION_COOKIE_NAME}={session_token}; {CSRF_COOKIE_NAME}={TEST_CSRF_TOKEN}",
        CSRF_HEADER_NAME: TEST_CSRF_TOKEN,
    }


@pytest.fixture(scope="session")
def postgres_engine():
    from tests.postgres_support import get_shared_test_engine

    engine = get_shared_test_engine()
    yield engine
    engine.dispose()


@pytest.fixture
def postgres_db():
    from tests.postgres_support import _reset_lock, reset_shared_test_database

    with _reset_lock:
        engine = reset_shared_test_database()
        yield engine
