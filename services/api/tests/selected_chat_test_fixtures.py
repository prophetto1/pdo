"""Synthetic ORM rows and an explicitly guarded, disposable PostgreSQL runner.

Never import product conftest/configure or call repository/bundle provisioners.
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
import uuid

from sqlalchemy.orm import Session

from app.stores.identity_db import User, Organization, OrganizationMembership, Project, ProjectMembership, ChatSession
from app.stores.repository_catalog_db import PlatformRepository, ProjectRepositoryBinding, RepositoryAttachment
from app.stores.session_chats_db import ProjectSession, ProjectSessionChat


def seed_scope(engine, *, catalog=True, same_organization_as=None, same_project=False):
    ids = {name: uuid.uuid4() for name in ("user", "org", "project", "parent", "child", "catalog", "repository", "attachment")}
    suffix = uuid.uuid4().hex
    existing = same_organization_as
    if existing:
        for key in ("user", "org") + (("project", "repository") if same_project else ()):
            ids[key] = uuid.UUID(existing[key])
    with Session(engine) as db:
        if not existing:
            db.add(User(id=ids["user"], email_normalized=f"{suffix}@example.invalid", display_name="Synthetic"))
            db.flush()
            db.add(Organization(id=ids["org"], public_id=f"org_{suffix}", name="Synthetic", created_by_user_id=ids["user"]))
            db.flush()
            db.add(OrganizationMembership(organization_id=ids["org"], user_id=ids["user"], role="owner"))
        if not same_project:
            db.add(Project(id=ids["project"], organization_id=ids["org"], project_public_id=f"proj_{suffix}", name="Synthetic", created_by_user_id=ids["user"]))
            db.flush()
            db.add(ProjectMembership(organization_id=ids["org"], project_id=ids["project"], user_id=ids["user"], role="owner", created_by_user_id=ids["user"]))
        for name in ("parent", "child"):
            db.add(ChatSession(id=ids[name], session_hash=f"{name}_{suffix}", organization_id=ids["org"], project_id=ids["project"], created_by_user_id=ids["user"], title=f"Synthetic {name}"))
        if not same_project:
            db.add(PlatformRepository(id=ids["repository"], public_id=f"repo_{suffix}", organization_id=ids["org"], host_key="synthetic", display_name="Synthetic", canonical_root=f"C:/synthetic/{suffix}", root_fingerprint=suffix * 2, created_by_user_id=ids["user"]))
            db.flush()
            db.add(ProjectRepositoryBinding(organization_id=ids["org"], project_id=ids["project"], repository_id=ids["repository"], bound_by_user_id=ids["user"]))
            db.flush()
        db.add(RepositoryAttachment(id=ids["attachment"], public_id=f"att_{suffix}", organization_id=ids["org"], repository_id=ids["repository"], project_id=ids["project"], chat_session_id=ids["parent"], attached_by_user_id=ids["user"]))
        if catalog:
            db.add(ProjectSession(id=ids["catalog"], organization_id=ids["org"], project_id=ids["project"], session_hash=f"parent_{suffix}", created_by_user_id=ids["user"]))
            db.flush()
            for pos, name in enumerate(("parent", "child")):
                db.add(ProjectSessionChat(project_session_id=ids["catalog"], chat_session_id=ids[name], chat_hash=f"chat_{name}_{suffix}", position=pos, is_main=not pos, is_open=True))
        db.commit()
    return {**{k: str(v) for k, v in ids.items()}, "session_hash": f"parent_{suffix}", "child_session_hash": f"child_{suffix}", "main_hash": f"chat_parent_{suffix}", "child_hash": f"chat_child_{suffix}"}


def runtime_arguments(scope, *, actor="fixture-actor", selected="parent", mapped=True):
    return dict(organization_id=scope["org"], project_id=scope["project"], repository_id=scope["repository"], repository_attachment_id=scope["attachment"], chat_session_id=scope["parent"], actor_id=actor, harness_profile_id="codex", model_profile_id="native-default", provider_base="codex", created_by_user_id=scope["user"], project_session_id=scope["catalog"] if mapped else None, selected_chat_session_id=scope[selected] if mapped else None)


def run_postgres() -> int:
    from scripts.supabase_test_database import _admin_url, build_test_database_url, create_test_database, drop_test_database, validate_test_database_name
    from sqlalchemy import create_engine, text
    from tests.postgres_support import require_test_database_url

    base = os.environ.get("PDO_TEST_DATABASE_ADMIN_URL")
    lane = os.environ.get("PDO_TEST_DATABASE_LANE", "").strip().lower()
    name = "pdo_test_selected_chat_" + uuid.uuid4().hex
    outcome = {"lane": "ci-container" if lane == "ci-container" else "supabase-direct", "generated_database": name, "manager_guard": False, "independent_guard": False, "created": False, "migrated": False, "tests_passed": False, "cleanup": "not_created"}
    keys = ("PDO_TEST_DATABASE_URL", "PDO_DATABASE_URL", "PDO_MIGRATION_DATABASE_URL")
    previous = {k: os.environ.get(k) for k in keys}
    previous["PGCONNECT_TIMEOUT"] = os.environ.get("PGCONNECT_TIMEOUT")
    os.environ["PGCONNECT_TIMEOUT"] = "10"
    stage, failed = "credential", False
    try:
        if not base:
            raise RuntimeError("protected disposable credential unavailable")
        stage = "guards"
        validate_test_database_name(name)
        target = build_test_database_url(base, name, lane=lane)
        outcome["manager_guard"] = True
        os.environ["PDO_TEST_DATABASE_URL"] = target
        require_test_database_url()
        outcome["independent_guard"] = True
        stage = "create"
        create_test_database(base, name, lane=lane)
        outcome["created"] = True
        for key in keys:
            os.environ[key] = target
        stage = "migrate"
        migration = subprocess.run([sys.executable, "-B", "-m", "alembic", "upgrade", "head"], cwd=Path(__file__).resolve().parents[1], env=os.environ.copy(), capture_output=True, text=True, timeout=180)
        outcome["migration_exit"] = migration.returncode
        if migration.returncode:
            # Diagnostic class/phase only: connection exceptions may contain secrets.
            raise RuntimeError("disposable migration failed")
        outcome["migrated"] = True
        stage = "tests"
        suite = unittest.defaultTestLoader.loadTestsFromName("tests.test_runtime_selected_chat_postgres")
        stream = io.StringIO()
        result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
        safe = re.sub(r"postgres(?:ql)?[^\s]*://[^\s]+", "[redacted-database-url]", stream.getvalue())
        print(safe, end="")
        outcome.update(tests_run=result.testsRun, tests_passed=result.wasSuccessful())
        failed = not result.wasSuccessful()
    except Exception as exc:
        failed = True
        outcome.update(failure_stage=stage, failure_class=type(exc).__name__)
    finally:
        if outcome["created"]:
            try:
                # Same immutable generated name and unchanged guard; never an input name.
                drop_test_database(base, name, lane=lane)
                # Verify only that immutable generated identifier, through the
                # same unchanged admin URL guard; never inspect application data.
                verifier = create_engine(_admin_url(base, lane=lane), isolation_level="AUTOCOMMIT")
                try:
                    with verifier.connect() as connection:
                        if connection.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = :name)"), {"name": name}):
                            raise RuntimeError("generated test database still exists")
                finally:
                    verifier.dispose()
                outcome["cleanup"] = "dropped_exact_generated_database_verified_absent"
            except Exception as exc:
                failed = True
                outcome.update(cleanup="failed", cleanup_failure_class=type(exc).__name__)
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    print(json.dumps(outcome, sort_keys=True))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(run_postgres())
