"""Database configuration helpers for PDO API-owned persistence."""

from __future__ import annotations

from concurrent.futures import Future, wait
from dataclasses import dataclass
from functools import lru_cache
import math
import os
from pathlib import Path
import threading
from time import monotonic, sleep
from typing import Any

import psycopg2
import sqlalchemy
from alembic.config import Config
from alembic.script import ScriptDirectory
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker


DATABASE_URL_ENV = "PDO_DATABASE_URL"
MIGRATION_DATABASE_URL_ENV = "PDO_MIGRATION_DATABASE_URL"
_SQLALCHEMY_INSTRUMENTED = False
_ENGINE_CACHE: dict[str, Engine] = {}
_ENGINE_CACHE_LOCK = threading.Lock()
_API_ROOT = Path(__file__).resolve().parents[1]
_ALEMBIC_CONFIG_PATH = _API_ROOT / "alembic.ini"
_ALEMBIC_SCRIPT_PATH = _API_ROOT / "migrations"


class DatabaseConfigurationError(RuntimeError):
    """Raised when database mode is enabled without a usable URL."""


@dataclass(frozen=True)
class DatabaseSettings:
    mode: str
    url: str


def database_settings(config: dict[str, Any]) -> DatabaseSettings:
    database = config.get("database", {})
    mode = str(database.get("mode", "postgres") or "postgres").strip().lower()
    url = str(database.get("url", "") or "").strip() or None
    if mode != "postgres":
        raise DatabaseConfigurationError(
            "database.mode must be postgres; file-backed product persistence is disabled"
        )
    if not url:
        raise DatabaseConfigurationError(
            f"database.mode=postgres requires {DATABASE_URL_ENV} or database.url"
        )
    normalized_url = normalize_database_url(url)
    if not normalized_url:
        raise DatabaseConfigurationError(
            f"database.mode=postgres requires {DATABASE_URL_ENV} or database.url"
        )
    return DatabaseSettings(mode=mode, url=normalized_url)


def normalize_database_url(url: str | None) -> str | None:
    if not url:
        return None
    if url.startswith("postgres://"):
        return "postgresql+psycopg2://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://") :]
    return url


def _positive_env_int(name: str, default: int | None = None) -> int | None:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise DatabaseConfigurationError(f"{name} must be a positive integer") from None
    if value < 1:
        raise DatabaseConfigurationError(f"{name} must be a positive integer")
    return value


def _database_connect_timeout() -> int:
    return _positive_env_int("PDO_DATABASE_CONNECT_TIMEOUT_SECONDS", 10)


def _initial_postgres_disconnect(error: psycopg2.OperationalError) -> bool:
    # libpq can report a separate cause for each resolved address. A mixed
    # authentication/transport failure must retain its original diagnostic.
    transport_errors = {
        "ssl syscall error: eof detected",
        "ssl error: unexpected eof while reading",
        "ssl syscall error: connection reset by peer",
        "connection reset by peer",
    }
    causes = [
        line.rsplit(" failed: ", 1)[-1].strip().lower()
        for line in str(error).splitlines() if line.strip()
    ]
    return error.pgcode is None and bool(causes) and all(
        cause in transport_errors for cause in causes
    )


def connect_for_migrations(dialect, _connection_record, args, params):
    """Acquire the initial physical connection before SQLAlchemy issues any SQL."""
    if dialect.name != "postgresql" or dialect.driver != "psycopg2":
        return None  # Delegate other explicitly selected dialects to SQLAlchemy.

    deadline = monotonic() + _database_connect_timeout()
    result = Future()
    timeout_message = "PostgreSQL migration connection exceeded its startup time budget"
    # A libpq DSN or service can supply an explicit timeout outside the URL
    # fields SQLAlchemy parsed. Preserve those options under the outer deadline.
    uses_libpq_timeout = (
        any(args) or any(key in params for key in ("connect_timeout", "dsn", "service"))
        or os.getenv("PGCONNECT_TIMEOUT") or os.getenv("PGSERVICE")
    )

    def acquire():
        try:
            while (remaining := deadline - monotonic()) > 0:
                options = params.copy()
                if not uses_libpq_timeout:
                    options["connect_timeout"] = math.ceil(remaining)
                try:
                    connection = dialect.connect(*args, **options)
                except psycopg2.OperationalError as error:
                    if not _initial_postgres_disconnect(error):
                        raise
                    sleep(min(1.0, max(0.0, deadline - monotonic())))
                else:
                    result.set_result(connection)
                    return
            raise TimeoutError(timeout_message)
        except BaseException as error:
            result.set_exception(error)

    # libpq can apply its own timeout to each host or resolved address. Keep
    # one overall deadline and close any connection that arrives after it.
    def close_late_connection(future):
        if future.exception() is None:
            future.result().close()

    threading.Thread(target=acquire, name="pdo-migration-connect", daemon=True).start()
    try:
        done, _ = wait((result,), timeout=max(0.0, deadline - monotonic()))
        if not done or monotonic() >= deadline:
            raise TimeoutError(timeout_message)
        return result.result()
    except BaseException:
        result.add_done_callback(close_late_connection)
        raise


def create_database_engine(config: dict[str, Any] | str) -> Engine:
    url = normalize_database_url(config) if isinstance(config, str) else database_settings(config).url
    if not url:
        raise DatabaseConfigurationError(f"{DATABASE_URL_ENV} is not configured")
    configure_sqlalchemy_instrumentation()
    with _ENGINE_CACHE_LOCK:
        cached = _ENGINE_CACHE.get(url)
        if cached is not None:
            return cached
        limit = _positive_env_int("PDO_DATABASE_POOL_LIMIT")
        pool_options = {} if limit is None else {"pool_size": limit, "max_overflow": 0}
        timeout = _database_connect_timeout()
        engine = sqlalchemy.create_engine(
            url,
            pool_pre_ping=True,
            future=True,
            connect_args={"connect_timeout": timeout},
            **pool_options,
        )
        _ENGINE_CACHE[url] = engine
        return engine


def dispose_cached_database_engines(url: str | None = None) -> None:
    normalized_url = normalize_database_url(url) if url else None
    with _ENGINE_CACHE_LOCK:
        if normalized_url:
            engines = [_ENGINE_CACHE.pop(normalized_url)] if normalized_url in _ENGINE_CACHE else []
        else:
            engines = list(_ENGINE_CACHE.values())
            _ENGINE_CACHE.clear()
    for engine in engines:
        engine.dispose()


def create_session_factory(config: dict[str, Any] | str) -> sessionmaker:
    return sessionmaker(bind=create_database_engine(config), autoflush=False, expire_on_commit=False)


def configure_sqlalchemy_instrumentation() -> None:
    global _SQLALCHEMY_INSTRUMENTED
    if _SQLALCHEMY_INSTRUMENTED:
        return
    SQLAlchemyInstrumentor().instrument()
    _SQLALCHEMY_INSTRUMENTED = True


def _code_migrations() -> ScriptDirectory:
    config = Config(str(_ALEMBIC_CONFIG_PATH))
    config.set_main_option("script_location", str(_ALEMBIC_SCRIPT_PATH))
    return ScriptDirectory.from_config(config)


@lru_cache(maxsize=1)
def _code_alembic_heads() -> tuple[str, ...]:
    return tuple(sorted(_code_migrations().get_heads()))


@lru_cache(maxsize=1)
def code_migration_revisions_since(baseline: str) -> frozenset[str]:
    """Return exact revision IDs on the packaged migration path from the baseline."""
    return frozenset(
        script.revision for script in _code_migrations().walk_revisions(base=baseline, head="head")
    )


def check_database(engine: Engine) -> bool:
    with engine.connect() as connection:
        database_revisions = tuple(
            str(revision).strip()
            for revision in connection.execute(
                text("SELECT version_num FROM pdo_alembic_version")
            )
            .scalars()
            .all()
        )
        code_heads = _code_alembic_heads()
        if len(code_heads) != 1:
            raise DatabaseConfigurationError(
                "database readiness requires exactly one Alembic code head"
            )
        if len(database_revisions) != 1:
            raise RuntimeError(
                "database readiness requires exactly one Alembic database revision"
            )
        if database_revisions[0] != code_heads[0]:
            raise RuntimeError("database schema revision does not match the Alembic code head")
    return True
