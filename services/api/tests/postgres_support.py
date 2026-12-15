"""Shared Postgres test harness for services/api pytest suite."""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from urllib.parse import unquote, urlparse

from alembic import command
from alembic.config import Config
from alembic.util.exc import CommandError
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError

from app.database import create_database_engine, normalize_database_url

TEST_DATABASE_URL_ENV = "PDO_TEST_DATABASE_URL"
TEST_DATABASE_PREFIX = "pdo_test_"
_TEST_DATABASE_NAME_PATTERN = re.compile(r"^pdo_test_[a-z0-9_]{1,54}$")
TEST_DATABASE_LANE_ENV = "PDO_TEST_DATABASE_LANE"
CI_CONTAINER_LANE = "ci-container"
WINDOWS_DEV_POOLER_LANE = "windows-dev-pooler"
_CI_CONTAINER_HOSTS = {"localhost", "127.0.0.1"}
ALEMBIC_VERSION_TABLE = "pdo_alembic_version"
_SERVICE_ROOT = Path(__file__).resolve().parents[1]

_engine: Engine | None = None
_migrated = False
_reset_lock = threading.RLock()
_process_lock_guard = threading.RLock()
_process_lock_engine: Engine | None = None
_process_lock_connection: Connection | None = None


def _register_all_models() -> None:
    import app.stores.agent_queue  # noqa: F401
    import app.stores.hats  # noqa: F401
    import app.stores.home_start_db  # noqa: F401
    import app.stores.identity_db  # noqa: F401
    import app.stores.issues_db  # noqa: F401
    import app.stores.jobs_db  # noqa: F401
    import app.stores.knowledge_bases_db  # noqa: F401
    import app.stores.library_db  # noqa: F401
    import app.stores.local_runtime_bindings_db  # noqa: F401
    import app.stores.messages_db  # noqa: F401
    import app.stores.model_providers_db  # noqa: F401
    import app.stores.platform_voice_config_db  # noqa: F401
    import app.stores.routines_db  # noqa: F401
    import app.stores.runtime_state  # noqa: F401
    import app.stores.schedules  # noqa: F401
    import app.stores.sessions  # noqa: F401
    import app.stores.settings  # noqa: F401
    import app.stores.skills_db  # noqa: F401
    import app.stores.routing_decisions_db  # noqa: F401
    import app.stores.rules_db  # noqa: F401
    import app.stores.summaries  # noqa: F401
    import app.stores.visual_manifest_db  # noqa: F401


def validate_disposable_supabase_test_database_url(raw: str) -> str:
    url = normalize_database_url(raw.strip())
    if not url:
        raise RuntimeError(f"{TEST_DATABASE_URL_ENV} is not a valid database URL")
    if not url.lower().startswith("postgresql"):
        raise RuntimeError(f"{TEST_DATABASE_URL_ENV} must be a Postgres URL")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    database_name = unquote(parsed.path.lstrip("/"))
    if not host.endswith(".supabase.co") or "-pooler." in host:
        raise RuntimeError(f"{TEST_DATABASE_URL_ENV} must use a direct Supabase endpoint")
    if not database_name.startswith(TEST_DATABASE_PREFIX):
        raise RuntimeError(
            f"{TEST_DATABASE_URL_ENV} must target a disposable {TEST_DATABASE_PREFIX}* database; "
            "canonical postgres is forbidden for tests"
        )
    if not _TEST_DATABASE_NAME_PATTERN.fullmatch(database_name):
        raise RuntimeError(
            f"{TEST_DATABASE_URL_ENV} must target a safely named disposable Supabase database"
        )
    return url


def _validate_ci_container_test_database_url(raw: str) -> str:
    """CI lane: a throwaway postgres service container on the runner.

    Fail-closed: only localhost targets with a pdo_test* database name are
    accepted, so a mis-set lane can never point tests at a remote database.
    """
    url = normalize_database_url(raw.strip())
    if not url:
        raise RuntimeError(f"{TEST_DATABASE_URL_ENV} is not a valid database URL")
    if not url.lower().startswith("postgresql"):
        raise RuntimeError(f"{TEST_DATABASE_URL_ENV} must be a Postgres URL")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    database_name = unquote(parsed.path.lstrip("/"))
    if host not in _CI_CONTAINER_HOSTS:
        raise RuntimeError(
            f"{TEST_DATABASE_URL_ENV} must target localhost when "
            f"{TEST_DATABASE_LANE_ENV}={CI_CONTAINER_LANE}"
        )
    if not database_name.startswith("pdo_test"):
        raise RuntimeError(
            f"{TEST_DATABASE_URL_ENV} must target a pdo_test* database in the "
            f"{CI_CONTAINER_LANE} lane"
        )
    return url


def validate_windows_dev_pooler_test_database_url(raw: str) -> str:
    from scripts import pdo_test_run_receipt as lane_receipt

    url = normalize_database_url(raw.strip())
    if not url:
        raise RuntimeError(f"{TEST_DATABASE_URL_ENV} is not a valid database URL")
    lane_receipt.validate_windows_dev_pooler_test_url(url)
    return url


def require_test_database_url() -> str:
    raw = os.environ.get(TEST_DATABASE_URL_ENV, "").strip()
    if not raw:
        raise RuntimeError(
            f"{TEST_DATABASE_URL_ENV} is required for Postgres-backed API tests. "
            "Run them through: pnpm run test:api"
        )
    lane = os.environ.get(TEST_DATABASE_LANE_ENV, "").strip().lower()
    if lane == CI_CONTAINER_LANE:
        return _validate_ci_container_test_database_url(raw)
    if lane == WINDOWS_DEV_POOLER_LANE:
        return validate_windows_dev_pooler_test_database_url(raw)
    return validate_disposable_supabase_test_database_url(raw)


def create_test_engine() -> Engine:
    return create_database_engine(require_test_database_url())


def _rebuild_public_schema(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
        connection.execute(text("GRANT ALL ON SCHEMA public TO public"))


def escape_alembic_config_url(url: str) -> str:
    """Escape percent signs for Alembic's ConfigParser-interpolated option."""
    return url.replace("%", "%%")


def set_alembic_database_url(alembic_cfg: Config, url: str) -> None:
    alembic_cfg.set_main_option("sqlalchemy.url", escape_alembic_config_url(url))


def ensure_migrated(engine: Engine | None = None) -> None:
    global _migrated
    if _migrated:
        return
    _register_all_models()
    url = require_test_database_url()
    alembic_cfg = Config(str(_SERVICE_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_SERVICE_ROOT / "migrations"))
    set_alembic_database_url(alembic_cfg, url)

    previous_db_url = os.environ.get("PDO_DATABASE_URL")
    previous_migration_url = os.environ.get("PDO_MIGRATION_DATABASE_URL")
    os.environ["PDO_DATABASE_URL"] = url
    os.environ["PDO_MIGRATION_DATABASE_URL"] = url
    try:
        try:
            command.upgrade(alembic_cfg, "head")
        except CommandError as exc:
            if "Can't locate revision identified by" not in str(exc) or engine is None:
                raise
            _rebuild_public_schema(engine)
            command.upgrade(alembic_cfg, "head")
        _migrated = True
    finally:
        if previous_db_url is None:
            os.environ.pop("PDO_DATABASE_URL", None)
        else:
            os.environ["PDO_DATABASE_URL"] = previous_db_url
        if previous_migration_url is None:
            os.environ.pop("PDO_MIGRATION_DATABASE_URL", None)
        else:
            os.environ["PDO_MIGRATION_DATABASE_URL"] = previous_migration_url

    if engine is not None:
        with engine.connect() as connection:
            connection.execute(text("select 1"))


_TEST_DB_RESET_LOCK_KEY = 7_241_009_001
_TEST_DB_PROCESS_LOCK_KEY = 7_241_009_002


def acquire_process_test_database_lock() -> None:
    """Serialize pytest processes that share PDO_TEST_DATABASE_URL.

    The in-process reset lock cannot protect against a second pytest process
    truncating the shared database while this process is between committed store
    operations. A session-level advisory lock keeps those processes queued until
    pytest_sessionfinish releases it.
    """
    global _process_lock_connection, _process_lock_engine
    with _process_lock_guard:
        if _process_lock_connection is not None:
            return
        engine = create_test_engine()
        connection = engine.connect()
        connection.execute(
            text("SELECT pg_advisory_lock(:key)"),
            {"key": _TEST_DB_PROCESS_LOCK_KEY},
        )
        connection.commit()
        _process_lock_engine = engine
        _process_lock_connection = connection


def release_process_test_database_lock() -> None:
    global _process_lock_connection, _process_lock_engine
    with _process_lock_guard:
        connection = _process_lock_connection
        engine = _process_lock_engine
        _process_lock_connection = None
        _process_lock_engine = None
        try:
            if connection is None or connection.closed:
                return
            try:
                if not connection.invalidated:
                    connection.execute(
                        text("SELECT pg_advisory_unlock(:key)"),
                        {"key": _TEST_DB_PROCESS_LOCK_KEY},
                    )
                    connection.commit()
            except DBAPIError as exc:
                # PostgreSQL releases the session lock when its connection ends.
                if not exc.connection_invalidated:
                    raise
            finally:
                connection.close()
        finally:
            if engine is not None:
                engine.dispose()


def _dispose_store_engine(store: object | None) -> None:
    store_engine = getattr(store, "_engine", None)
    if isinstance(store_engine, Engine):
        store_engine.dispose()


def _dispose_known_app_store_engines() -> None:
    """Close app-owned SQLAlchemy pools before resetting the shared test DB."""
    try:
        from app import main as app_module
    except Exception:
        app_module = None

    if app_module is not None:
        for name in ("store", "rules", "jobs", "model_providers"):
            _dispose_store_engine(getattr(app_module, name, None))
        _dispose_store_engine(getattr(app_module, "settings_store", None))
        _dispose_store_engine(getattr(app_module.app.state, "identity_store", None))
        _dispose_store_engine(getattr(app_module.app.state, "settings_store", None))
        _dispose_store_engine(getattr(app_module.app.state, "library_store", None))
        _dispose_store_engine(getattr(app_module.app.state, "knowledge_base_store", None))
        _dispose_store_engine(getattr(app_module.app.state, "visual_manifest_store", None))

    try:
        from app.routes import home_start
    except Exception:
        return

    cached = getattr(home_start, "_STORE_CACHE", None)
    if cached is not None:
        _dispose_store_engine(cached[1])
        home_start._STORE_CACHE = None


def truncate_application_tables(engine: Engine) -> None:
    _register_all_models()
    _dispose_known_app_store_engines()
    inspector = inspect(engine)
    table_names = [
        name for name in inspector.get_table_names() if name != ALEMBIC_VERSION_TABLE
    ]
    if not table_names:
        return
    quoted = ", ".join(f'"{name}"' for name in table_names)
    with engine.begin() as connection:
        # Serialize resets with in-flight HTTP handler threads (FastAPI runs sync
        # routes on a worker thread; TRUNCATE would otherwise deadlock with them).
        connection.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": _TEST_DB_RESET_LOCK_KEY},
        )
        connection.execute(text("SET LOCAL lock_timeout = '10s'"))
        connection.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))


def get_shared_test_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_test_engine()
        ensure_migrated(_engine)
    return _engine


def reset_shared_test_database() -> Engine:
    global _engine
    with _reset_lock:
        acquire_process_test_database_lock()
        engine = get_shared_test_engine()
        truncate_application_tables(engine)
        return engine


def bootstrap_chat_session(engine: Engine) -> str:
    from app.stores.identity_db import SqlAlchemyIdentityStore

    identity = SqlAlchemyIdentityStore(engine)
    user = identity.create_user(email="owner@example.com", display_name="Owner")
    workspace = identity.create_organization(name="Acme", created_by_user_id=user["id"])
    project = identity.create_project(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        name="Test project",
    )
    chat_session = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="Test session",
        mode="scratch",
    )
    return chat_session["id"]


def bootstrap_chat_session_pair(engine: Engine) -> tuple[str, str]:
    from app.stores.identity_db import SqlAlchemyIdentityStore

    identity = SqlAlchemyIdentityStore(engine)
    user = identity.create_user(email="pair@example.com", display_name="Pair")
    workspace = identity.create_organization(name="Pair WS", created_by_user_id=user["id"])
    project = identity.create_project(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        name="Pair project",
    )
    session_a = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="A",
        mode="scratch",
    )
    session_b = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="B",
        mode="scratch",
    )
    return session_a["id"], session_b["id"]


def postgres_database_config() -> dict:
    return {
        "database": {
            "mode": "postgres",
            "url": require_test_database_url(),
        }
    }
