#!/usr/bin/env python
"""Inspect or retire one explicitly named, unused legacy PDO default project."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError


AUDIT_DIRECTORY = Path(__file__).resolve().parents[1] / "data" / "project-retirement"
AUDIT_SCHEMA = "pdo.default-project-retirement.v1"
logger = logging.getLogger(__name__)

# These references are the children deliberately removed by the operation and
# session context pointers cleared by the existing ON DELETE SET NULL rules.
ALLOWED_REFERENCES = {
    ("projects", "public", "chat_sessions"),
    ("projects", "public", "project_memberships"),
    ("projects", "public", "auth_sessions"),
    ("chat_sessions", "public", "auth_sessions"),
}

INCOMING_REFERENCES = text("""
    SELECT parent.relname AS target, ns.nspname AS schema, child.relname AS relation,
           array_agg(src.attname ORDER BY keys.ord) AS source_columns,
           array_agg(dst.attname ORDER BY keys.ord) AS target_columns
    FROM pg_catalog.pg_constraint AS fk
    JOIN pg_catalog.pg_class AS parent ON parent.oid = fk.confrelid
    JOIN pg_catalog.pg_class AS child ON child.oid = fk.conrelid
    JOIN pg_catalog.pg_namespace AS ns ON ns.oid = child.relnamespace
    CROSS JOIN LATERAL unnest(fk.conkey, fk.confkey)
        WITH ORDINALITY AS keys(source_key, target_key, ord)
    JOIN pg_catalog.pg_attribute AS src
        ON src.attrelid = child.oid AND src.attnum = keys.source_key
    JOIN pg_catalog.pg_attribute AS dst
        ON dst.attrelid = parent.oid AND dst.attnum = keys.target_key
    WHERE fk.contype = 'f'
      AND fk.confrelid IN ('public.projects'::regclass, 'public.chat_sessions'::regclass)
    GROUP BY fk.oid, parent.relname, ns.nspname, child.relname
""")


def _database_url() -> URL:
    raw = os.environ.get("PDO_DATABASE_URL", "").strip()
    if not raw:
        raise ValueError("PDO_DATABASE_URL is required")
    try:
        url = make_url(raw)
        if url.drivername == "postgres":
            url = url.set(drivername="postgresql")
        test_raw = os.environ.get("PDO_TEST_DATABASE_URL", "").strip()
        test_url = make_url(test_raw) if test_raw else None
        if test_url is not None and test_url.drivername == "postgres":
            test_url = test_url.set(drivername="postgresql")
    except ArgumentError:
        raise ValueError("Invalid PostgreSQL database URL") from None
    if url.get_backend_name() != "postgresql" or not url.host or not url.database:
        raise ValueError("PDO_DATABASE_URL must explicitly name a PostgreSQL host and database")
    if url.database.casefold() == "pdo_test" or "pdo_test_" in url.database.casefold():
        raise ValueError("Refusing a disposable PostgreSQL test database")
    if test_url is not None and (
        url.host, url.port or 5432, url.database
    ) == (test_url.host, test_url.port or 5432, test_url.database):
        raise ValueError("Refusing the configured PostgreSQL test database")
    if {"host", "hostaddr", "port", "dbname", "database", "service"}.intersection(url.query):
        raise ValueError("Refusing connection-routing parameters in PDO_DATABASE_URL")
    if any(os.environ.get(name) for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")):
        raise ValueError("Refusing libpq connection-routing overrides")
    return url


def _public_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        raise argparse.ArgumentTypeError("Expected a PDO public ID")
    return value


def _dependent_relations(connection, keys: dict) -> list[str]:
    quote = connection.dialect.identifier_preparer.quote_identifier
    queries = []
    names = {}
    for reference in connection.execute(INCOMING_REFERENCES).mappings():
        target, schema, relation = (reference[key] for key in ("target", "schema", "relation"))
        if (target, schema, relation) in ALLOWED_REFERENCES:
            continue
        join = " AND ".join(
            f"child.{quote(source)} = parent.{quote(destination)}"
            for source, destination in zip(reference["source_columns"], reference["target_columns"], strict=True)
        )
        scope_column = "id" if target == "projects" else "project_id"
        parameter = f"relation_{len(queries)}"
        names[parameter] = f"{schema}.{relation}"
        queries.append(
            f"SELECT :{parameter} AS relation WHERE EXISTS ("
            f"SELECT 1 FROM {quote(schema)}.{quote(relation)} AS child "
            f"JOIN public.{quote(target)} AS parent ON {join} "
            f"WHERE parent.{scope_column} = :project_id AND parent.organization_id = :organization_id)"
        )
    if not queries:
        return []
    return sorted(set(connection.execute(text(" UNION ALL ".join(queries)), {**keys, **names}).scalars()))


def _inspect_target(connection, organization_public_id: str, project_public_id: str, *, lock: bool):
    selector = {"organization_public_id": organization_public_id, "project_public_id": project_public_id}
    cursor = connection.execute(
        text("""
            SELECT p.id, p.organization_id, p.name, p.is_default, p.created_by_user_id
            FROM public.projects AS p
            JOIN public.organizations AS org ON org.id = p.organization_id
            WHERE org.public_id = :organization_public_id AND p.project_public_id = :project_public_id
        """ + (" FOR UPDATE OF p" if lock else "")),
        selector,
    )
    row = cursor.mappings().one_or_none()
    report = {**selector, "schema": AUDIT_SCHEMA, "safe_to_delete": False}
    if row is None or not row["is_default"]:
        return {**report, "result": "default_project_not_found"}, None

    keys = {"project_id": row["id"], "organization_id": row["organization_id"]}
    chats = connection.execute(
        text("""
            SELECT id, title, mode, status, archived_at, created_by_user_id
            FROM public.chat_sessions
            WHERE organization_id = :organization_id AND project_id = :project_id
            ORDER BY id
        """ + (" FOR UPDATE" if lock else "")),
        keys,
    ).mappings().all()
    counts = connection.execute(
        text("""
            SELECT
                (SELECT count(*) FROM public.chat_messages AS m
                 JOIN public.chat_sessions AS c ON c.id = m.chat_session_id
                 WHERE c.organization_id = :organization_id AND c.project_id = :project_id)
                 AS message_count,
                (SELECT count(*) FROM public.organization_library_assets
                 WHERE organization_id = :organization_id AND project_id = :project_id)
                 AS asset_count,
                (SELECT count(*) FROM public.project_repository_bindings
                 WHERE organization_id = :organization_id AND project_id = :project_id)
                 AS binding_count,
                (SELECT count(*) FROM public.projects
                 WHERE organization_id = :organization_id AND id <> :project_id AND is_default)
                 AS other_defaults,
                (SELECT count(*) FROM public.home_conversations AS h
                 JOIN public.chat_sessions AS c ON c.session_hash = h.uid AND c.organization_id = h.organization_id
                 WHERE c.organization_id = :organization_id AND c.project_id = :project_id)
                 AS conversation_count
        """),
        keys,
    ).mappings().one()
    legacy_chats = all(
        chat["title"] == "Default session" and chat["mode"] == "scratch"
        and chat["status"] == "active" and chat["archived_at"] is None
        and chat["created_by_user_id"] == row["created_by_user_id"]
        for chat in chats
    )
    dependencies = _dependent_relations(connection, keys)
    safe = row["name"] == "Default project" and legacy_chats and not any(counts.values()) and not dependencies
    return {
        **report, **counts, "project_name": row["name"], "chat_count": len(chats),
        "legacy_chat_metadata": legacy_chats, "dependent_relations": dependencies,
        "safe_to_delete": safe, "result": "dry_run",
    }, keys


def _write_receipt(path: Path, receipt: dict) -> None:
    with path.open("x", encoding="utf-8") as output:
        json.dump(receipt, output, indent=2, sort_keys=True)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())


def _run_retirement(
    engine,
    *,
    organization_public_id: str,
    project_public_id: str,
    expected_database: str,
    apply: bool,
    audit_directory: Path,
    report,
) -> int:
    with engine.begin() as connection:
        if not apply:
            connection.execute(text("SET TRANSACTION READ ONLY"))
        if connection.execute(text("SELECT current_database()")).scalar_one() != expected_database:
            raise ValueError("Connected PostgreSQL database differs from the explicitly configured target")
        details, keys = _inspect_target(connection, organization_public_id, project_public_id, lock=apply)
        report(details)
        if not apply:
            return 0 if keys is not None else 1
        if not details["safe_to_delete"]:
            return 1

        now = datetime.now(UTC)
        audit_directory.mkdir(parents=True, exist_ok=True)
        audit_path = audit_directory / f"{now.strftime('%Y%m%dT%H%M%S%fZ')}-{project_public_id}.json"
        receipt = {**details, "checked_at": now.isoformat(), "result": "pending"}
        _write_receipt(audit_path, receipt)
        deleted_chats = connection.execute(
            text("DELETE FROM public.chat_sessions WHERE organization_id = :organization_id AND project_id = :project_id"),
            keys,
        )
        deleted_project = connection.execute(
            text("DELETE FROM public.projects WHERE organization_id = :organization_id AND id = :project_id"),
            keys,
        )
        if deleted_chats.rowcount != details["chat_count"] or deleted_project.rowcount != 1:
            raise ValueError("Retirement changed an unexpected number of rows")

    receipt.update(result="deleted", deleted_at=datetime.now(UTC).isoformat())
    completed_path = audit_path.with_suffix(".tmp")
    _write_receipt(completed_path, receipt)
    completed_path.replace(audit_path)
    logger.info("project.default.retired %s", json.dumps(receipt, sort_keys=True))
    report(receipt)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization-public-id", required=True, type=_public_id)
    parser.add_argument("--project-public-id", required=True, type=_public_id)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        url = _database_url()
        engine = create_engine(url, hide_parameters=True)
        try:
            return _run_retirement(
                engine,
                organization_public_id=args.organization_public_id,
                project_public_id=args.project_public_id,
                expected_database=url.database,
                apply=args.apply,
                audit_directory=AUDIT_DIRECTORY,
                report=lambda row: print(json.dumps(row, indent=2, sort_keys=True), flush=True),
            )
        finally:
            engine.dispose()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, SQLAlchemyError) as exc:
        print(f"Project retirement could not be confirmed ({type(exc).__name__}). Check any pending audit receipt.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
