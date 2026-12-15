"""Create and drop disposable PDO test databases on Supabase or explicit loopback."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from urllib.parse import ParseResult, urlparse

from sqlalchemy import create_engine, text

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from app.database import normalize_database_url  # noqa: E402


TEST_DATABASE_ADMIN_URL_ENV = "PDO_TEST_DATABASE_ADMIN_URL"
TEST_DATABASE_LANE_ENV = "PDO_TEST_DATABASE_LANE"
LOOPBACK_LANE = "ci-container"
WINDOWS_DEV_POOLER_LANE = "windows-dev-pooler"
TEST_DATABASE_PREFIX = "pdo_test_"
_DATABASE_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_PROTECTED_DATABASE_NAMES = {"pdo_prod", "pdo_dev", "pdo_test", "postgres", "template0", "template1"}
_CANONICAL_BASE_DATABASES = {"pdo_test", "postgres"}


def _parsed_base_url(raw_url: str, *, lane: str = "") -> tuple[str, ParseResult]:
    lane = lane.strip().lower()
    if lane not in ("", LOOPBACK_LANE, WINDOWS_DEV_POOLER_LANE):
        raise RuntimeError("unsupported test database lane")
    if lane == WINDOWS_DEV_POOLER_LANE:
        from scripts import pdo_test_run_receipt as lane_receipt

        run_dir = lane_receipt.require_run_dir()
        resolved = lane_receipt.resolve_lane_admin_url(raw_url, run_dir)
        lane_receipt.validate_windows_dev_pooler_admin_url(resolved)
        return resolved, urlparse(resolved)
    normalized = normalize_database_url(raw_url.strip())
    if not normalized:
        raise RuntimeError(f"{TEST_DATABASE_ADMIN_URL_ENV} is required")

    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    database_name = parsed.path.lstrip("/")
    if not parsed.scheme.lower().startswith("postgresql"):
        raise RuntimeError(f"{TEST_DATABASE_ADMIN_URL_ENV} must be a PostgreSQL URL")
    if lane == LOOPBACK_LANE:
        if host not in {"127.0.0.1", "localhost"} or database_name != "pdo_test":
            raise RuntimeError(f"{TEST_DATABASE_ADMIN_URL_ENV} must target loopback pdo_test")
        if parsed.query or parsed.fragment:
            raise RuntimeError("loopback test database URL must not contain query parameters or a fragment")
        return normalized, parsed
    if not host.endswith(".supabase.co"):
        raise RuntimeError(f"{TEST_DATABASE_ADMIN_URL_ENV} must target a direct Supabase endpoint")
    if "-pooler." in host:
        raise RuntimeError(f"{TEST_DATABASE_ADMIN_URL_ENV} must be a direct URL")
    if database_name not in _CANONICAL_BASE_DATABASES:
        raise RuntimeError(
            f"{TEST_DATABASE_ADMIN_URL_ENV} must target a canonical base database "
            f"({', '.join(sorted(_CANONICAL_BASE_DATABASES))}) before a disposable database is derived"
        )
    return normalized, parsed


def validate_test_database_name(database_name: str) -> str:
    normalized = database_name.strip().lower()
    if normalized in _PROTECTED_DATABASE_NAMES:
        raise RuntimeError(f"refusing protected database name: {normalized}")
    if not normalized.startswith(TEST_DATABASE_PREFIX):
        raise RuntimeError(f"test database names must start with {TEST_DATABASE_PREFIX}")
    if not _DATABASE_NAME_PATTERN.fullmatch(normalized):
        raise RuntimeError("test database name contains unsafe characters or exceeds 63 characters")
    return normalized


def build_test_database_url(base_url: str, database_name: str, *, lane: str = "") -> str:
    _normalized, parsed = _parsed_base_url(base_url, lane=lane)
    safe_name = validate_test_database_name(database_name)
    target = parsed._replace(path=f"/{safe_name}").geturl()
    if lane.strip().lower() == WINDOWS_DEV_POOLER_LANE:
        from scripts import pdo_test_run_receipt as lane_receipt

        lane_receipt.validate_windows_dev_pooler_test_url(target)
    return target


def _admin_url(base_url: str, *, lane: str = "") -> str:
    _normalized, parsed = _parsed_base_url(base_url, lane=lane)
    return parsed._replace(path="/postgres").geturl()


def create_test_database(base_url: str, database_name: str, *, lane: str = "", purpose: str = "") -> None:
    safe_name = validate_test_database_name(database_name)
    if lane.strip().lower() == WINDOWS_DEV_POOLER_LANE:
        from scripts import pdo_test_run_receipt as lane_receipt

        lane_receipt.create_lane_database(base_url, safe_name, purpose=purpose)
        return
    engine = create_engine(_admin_url(base_url, lane=lane), isolation_level="AUTOCOMMIT", future=True)
    try:
        with engine.connect() as connection:
            exists = connection.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": safe_name},
            ).scalar()
            if exists:
                raise RuntimeError(f"refusing to reuse existing test database: {safe_name}")
            quoted_name = connection.dialect.identifier_preparer.quote(safe_name)
            connection.execute(text(f"CREATE DATABASE {quoted_name}"))
    finally:
        engine.dispose()


def drop_test_database(base_url: str, database_name: str, *, lane: str = "") -> None:
    safe_name = validate_test_database_name(database_name)
    if lane.strip().lower() == WINDOWS_DEV_POOLER_LANE:
        from scripts import pdo_test_run_receipt as lane_receipt

        lane_receipt.drop_lane_database(base_url, safe_name)
        return
    engine = create_engine(_admin_url(base_url, lane=lane), isolation_level="AUTOCOMMIT", future=True)
    try:
        with engine.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": safe_name},
            )
            quoted_name = connection.dialect.identifier_preparer.quote(safe_name)
            connection.execute(text(f"DROP DATABASE IF EXISTS {quoted_name}"))
    finally:
        engine.dispose()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage one disposable PDO test database on Supabase or the explicit loopback lane."
    )
    parser.add_argument("action", choices=("create", "drop"))
    parser.add_argument("--database-name", required=True)
    parser.add_argument("--purpose", default="")
    return parser


def main() -> int:
    args = _parser().parse_args()
    lane = os.environ.get(TEST_DATABASE_LANE_ENV, "").strip().lower()
    base_url = os.environ.get(TEST_DATABASE_ADMIN_URL_ENV, "").strip()
    if not base_url:
        print(
            f"{TEST_DATABASE_ADMIN_URL_ENV} is required",
            file=sys.stderr,
        )
        return 1

    try:
        if args.action == "create":
            create_test_database(base_url, args.database_name, lane=lane, purpose=args.purpose)
            print(f"temporary test database created: {args.database_name}")
        else:
            drop_test_database(base_url, args.database_name, lane=lane)
            print(f"temporary test database dropped: {args.database_name}")
    except Exception as exc:
        try:
            from scripts import pdo_test_run_receipt as lane_receipt

            safe_error = lane_receipt.redact_sensitive_text(str(exc))
        except Exception:
            safe_error = type(exc).__name__
        print(safe_error or type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
