"""Dedicated PostgreSQL targets for tests that temporarily change an entire schema."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlparse
import uuid

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.database import normalize_database_url
from scripts.supabase_test_database import (
    _admin_url, build_test_database_url, create_test_database, drop_test_database,
)
from tests.postgres_support import (
    CI_CONTAINER_LANE, WINDOWS_DEV_POOLER_LANE, _validate_ci_container_test_database_url,
    require_test_database_url, validate_disposable_supabase_test_database_url,
    validate_windows_dev_pooler_test_database_url,
)


@dataclass(frozen=True)
class MigrationDatabase:
    engine: Engine
    name: str
    target: str = field(repr=False)

    def migrate(self, operation: str, revision: str) -> None:
        environment = dict(os.environ, PDO_TEST_DATABASE_URL=self.target,
                           PDO_DATABASE_URL=self.target, PDO_MIGRATION_DATABASE_URL=self.target,
                           PGCONNECT_TIMEOUT="10", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        child = subprocess.run(
            [sys.executable, "-B", "-m", "alembic", operation, revision],
            cwd=Path(__file__).resolve().parents[1], env=environment,
            capture_output=True, timeout=180,
        )
        if child.returncode:
            raise RuntimeError(f"Generated migration {operation} {revision} failed")


def require_allocated_receipt_database(engine: Engine, name: str) -> None:
    target = require_test_database_url()
    if (not re.fullmatch(r"pdo_test_chat_submission_[0-9a-f]{32}", name)
            or engine.url.database != name
            or any(normalize_database_url(os.environ.get(key)) != target
                   for key in ("PDO_DATABASE_URL", "PDO_MIGRATION_DATABASE_URL"))):
        raise RuntimeError("Receipt migration target differs from its generated runner")
    with engine.connect() as connection:
        if connection.scalar(text("SELECT current_database()")) != name:
            raise RuntimeError("Receipt migration connection reached a different database")


@contextmanager
def fresh_migration_database(family: str):
    if family not in {"chat_submission", "selected_chat", "voice_profiles"}:
        raise ValueError("Unknown migration test family")
    lane = os.environ.get("PDO_TEST_DATABASE_LANE", "").strip().lower()
    shared = require_test_database_url()
    base = os.environ.get("PDO_TEST_DATABASE_ADMIN_URL")
    if lane == CI_CONTAINER_LANE:
        # Hosted PRs supply the manager's canonical loopback pdo_test service.
        # A local verifier using its own generated parent supplies the canonical
        # administrative URL for that same PostgreSQL instance.
        base = base or shared
    if not base:
        raise RuntimeError("A protected administrative test database is required")
    if lane == WINDOWS_DEV_POOLER_LANE:
        from scripts import pdo_test_run_receipt as lane_receipt

        run_dir = lane_receipt.require_run_dir()
        effective_base = lane_receipt.resolve_lane_admin_url(base, run_dir)
        admin = urlparse(effective_base)
    else:
        admin = urlparse(base)
    parent = urlparse(shared)
    same_host = admin.hostname == parent.hostname
    if lane == CI_CONTAINER_LANE:
        same_host = {admin.hostname, parent.hostname} <= {"127.0.0.1", "localhost"}
    if not same_host or (admin.port or 5432) != (parent.port or 5432):
        raise RuntimeError("Migration fixture must use the same test PostgreSQL instance")
    name = f"pdo_test_{family}_{uuid.uuid4().hex}"
    target = build_test_database_url(base, name, lane=lane)
    if lane == CI_CONTAINER_LANE:
        _validate_ci_container_test_database_url(target)
    elif lane == WINDOWS_DEV_POOLER_LANE:
        validate_windows_dev_pooler_test_database_url(target)
    else:
        validate_disposable_supabase_test_database_url(target)

    create_test_database(base, name, lane=lane, purpose=f"migration_{family}")
    engine = None
    try:
        engine = create_engine(target, connect_args={"connect_timeout": 10})
        with engine.connect() as connection:
            if connection.scalar(text("SELECT current_database()")) != name:
                raise RuntimeError("Migration fixture reached a different database")
        fixture = MigrationDatabase(engine, name, target)
        fixture.migrate("upgrade", "head")
        yield fixture
    finally:
        try:
            if engine is not None:
                engine.dispose()
        finally:
            drop_test_database(base, name, lane=lane)
            verifier = create_engine(_admin_url(base, lane=lane), isolation_level="AUTOCOMMIT")
            try:
                with verifier.connect() as connection:
                    if connection.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname=:name)"),
                                         {"name": name}):
                        raise RuntimeError("Generated migration database remains after cleanup")
            finally:
                verifier.dispose()
            print("PDO_MIGRATION_CASE_CLEANUP " + json.dumps({
                "family": family, "generated_database": name, "manager_guard": True,
                "independent_guard": True, "cleanup": "dropped_exact_generated_database_verified_absent",
            }))
