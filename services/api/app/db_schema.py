"""Postgres schema drift helpers for dev/runtime surfaces."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

MIGRATE_DEV_HINT = "database schema not migrated; run: pnpm run supabase:dev:migrate"
POSTGRES_BOARD_TABLES = ("chat_messages", "chat_message_pins", "board_rules")


def postgres_table_missing(exc: BaseException, table: str) -> bool:
    from sqlalchemy.exc import ProgrammingError

    if not isinstance(exc, ProgrammingError):
        return False
    return table.lower() in str(exc).lower()


def log_missing_postgres_tables(
    engine: Engine,
    tables: tuple[str, ...],
    logger: logging.Logger,
) -> list[str]:
    from sqlalchemy import inspect

    inspector = inspect(engine)
    missing = [name for name in tables if not inspector.has_table(name)]
    if missing:
        logger.error(
            "postgres schema missing table(s): %s — %s",
            ", ".join(missing),
            MIGRATE_DEV_HINT,
        )
    return missing
