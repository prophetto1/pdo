from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from alembic.script import ScriptDirectory
from sqlalchemy import engine_from_config, event, inspect, pool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.database import (  # noqa: E402
    DATABASE_URL_ENV,
    MIGRATION_DATABASE_URL_ENV,
    connect_for_migrations,
    normalize_database_url,
)
from app.stores.base import Base  # noqa: E402
import app.stores.rules_db  # noqa: E402, F401
import app.stores.jobs_db  # noqa: E402, F401
import app.stores.home_start_db  # noqa: E402, F401
import app.stores.routing_decisions_db  # noqa: E402, F401
import app.stores.identity_db  # noqa: E402, F401
import app.stores.harness_catalog_db  # noqa: E402, F401
import app.stores.image_dock_db  # noqa: E402, F401
import app.stores.knowledge_bases_db  # noqa: E402, F401
import app.stores.library_db  # noqa: E402, F401
import app.stores.model_providers_db  # noqa: E402, F401
import app.stores.messages_db  # noqa: E402, F401
import app.stores.platform_voice_config_db  # noqa: E402, F401
import app.stores.repository_catalog_db  # noqa: E402, F401
import app.stores.visual_manifest_db  # noqa: E402, F401
import app.stores.locked_db  # noqa: E402, F401

config = context.config
VERSION_TABLE = "pdo_alembic_version"
VERSION_TABLE_SUFFIX = "_alembic_version"
ALEMBIC_ADVISORY_LOCK_ID = 7_241_009_003

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _database_url() -> str:
    url = normalize_database_url(
        os.environ.get(MIGRATION_DATABASE_URL_ENV, "")
        or os.environ.get(DATABASE_URL_ENV, "")
    )
    if not url:
        raise RuntimeError(
            f"{MIGRATION_DATABASE_URL_ENV} or {DATABASE_URL_ENV} is required to run API migrations"
        )
    return url


ALEMBIC_LOCK_WAIT_SECONDS = 10.0
ALEMBIC_LOCK_POLL_SECONDS = 0.25


def _advisory_lock_holders(connection) -> list[str]:
    rows = connection.exec_driver_sql(
        f"""
        SELECT l.pid, a.state, a.usename, coalesce(a.application_name, '-')
        FROM pg_locks l
        JOIN pg_stat_activity a ON a.pid = l.pid
        WHERE l.locktype = 'advisory'
          AND ((l.classid::bigint << 32) | l.objid::bigint) = {ALEMBIC_ADVISORY_LOCK_ID}
          AND a.pid <> pg_backend_pid()
        ORDER BY l.pid
        """
    ).fetchall()
    return [
        f"pid {pid} (state={state}, user={user}, app={application})"
        for pid, state, user, application in rows
    ]


def _acquire_advisory_lock(connection) -> None:
    """Take the migration lock without waiting indefinitely.

    pg_advisory_lock() blocks until the session-level lock frees. Migrations run over
    a pooled connection (Supabase terminates even 5432 at Supavisor), so an interrupted
    run can leave the lock held by an idle backend long after the client is gone. The
    next run then blocks for the full statement_timeout and fails with a message that
    points at a timeout rather than at the lock.
    """
    deadline = time.monotonic() + ALEMBIC_LOCK_WAIT_SECONDS
    while True:
        acquired = connection.exec_driver_sql(
            f"SELECT pg_try_advisory_lock({ALEMBIC_ADVISORY_LOCK_ID})"
        ).scalar()
        if acquired:
            return
        if time.monotonic() >= deadline:
            holders = ", ".join(_advisory_lock_holders(connection)) or "an unknown session"
            raise RuntimeError(
                f"Migration lock {ALEMBIC_ADVISORY_LOCK_ID} is held by {holders}. "
                "This is normally a stale lock left by an interrupted migration on a "
                "pooled connection. Inspect it with `pnpm run db:locks`, clear the "
                "reported pid, then re-run the migration."
            )
        time.sleep(ALEMBIC_LOCK_POLL_SECONDS)


def _release_advisory_lock(connection) -> None:
    """Release the migration lock, including on failure paths.

    The unlock must be explicit. A pooled backend outlives the client, so closing the
    connection does not reliably release a session-level advisory lock.
    """
    try:
        connection.rollback()
    except Exception:  # noqa: BLE001 - cleanup must not mask the original failure
        pass
    try:
        connection.exec_driver_sql(
            f"SELECT pg_advisory_unlock({ALEMBIC_ADVISORY_LOCK_ID})"
        )
    except Exception as error:  # noqa: BLE001
        print(
            f"warning: could not release migration lock {ALEMBIC_ADVISORY_LOCK_ID}: {error}",
            file=sys.stderr,
        )


@contextmanager
def _migration_lock(connection):
    _acquire_advisory_lock(connection)
    try:
        yield
    finally:
        _release_advisory_lock(connection)


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        version_table=VERSION_TABLE,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    event.listen(connectable, "do_connect", connect_for_migrations)

    with connectable.connect() as connection, _migration_lock(connection):
        inspector = inspect(connection)
        has_pdo_version_table = inspector.has_table(VERSION_TABLE)
        legacy_version_tables = [
            table_name
            for table_name in inspector.get_table_names()
            if table_name.endswith(VERSION_TABLE_SUFFIX) and table_name != VERSION_TABLE
        ]
        if len(legacy_version_tables) > 1:
            raise RuntimeError(
                "Alembic version-table transition blocked: multiple non-PDO "
                "version tables exist"
            )
        if legacy_version_tables and has_pdo_version_table:
            raise RuntimeError(
                "Alembic version-table transition blocked: both a non-PDO "
                f"version table and {VERSION_TABLE} exist"
            )
        if legacy_version_tables:
            legacy_version_table = legacy_version_tables[0]
            legacy_columns = {
                column["name"] for column in inspector.get_columns(legacy_version_table)
            }
            if legacy_columns != {"version_num"}:
                raise RuntimeError(
                    "Alembic version-table transition blocked: the non-PDO "
                    "candidate does not have the Alembic version-table schema"
                )
            quoted_legacy_table = connection.dialect.identifier_preparer.quote(
                legacy_version_table
            )
            quoted_version_table = connection.dialect.identifier_preparer.quote(
                VERSION_TABLE
            )
            legacy_revisions = set(
                connection.exec_driver_sql(
                    f"SELECT version_num FROM {quoted_legacy_table}"
                ).scalars()
            )
            pdo_revisions = {
                migration.revision
                for migration in ScriptDirectory.from_config(config).walk_revisions()
            }
            if not legacy_revisions or not legacy_revisions.issubset(pdo_revisions):
                raise RuntimeError(
                    "Alembic version-table transition blocked: the non-PDO "
                    "candidate does not contain PDO migration revisions"
                )
            connection.exec_driver_sql(
                f"ALTER TABLE {quoted_legacy_table} RENAME TO {quoted_version_table}"
            )
        # Inspector queries autobegin a SQLAlchemy transaction. End it before
        # Alembic opens its migration transaction; otherwise a fresh database's
        # entire upgrade is rolled back when this connection closes.
        connection.commit()

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table=VERSION_TABLE,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
