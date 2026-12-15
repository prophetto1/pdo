"""Synthetic receipt fixture and protected generated PostgreSQL lifecycle.

The manager and independent guard are reused unchanged. No product conftest,
configure, bundle provisioner, private-memory or provider runtime is imported.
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

from sqlalchemy import select, func
from sqlalchemy.orm import Session
from app.stores.identity_db import ChatMessage, Organization, Project, SqlAlchemyIdentityStore
from app.stores.agent_definitions_db import AgentDefinition
from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore
from app.stores.messages_db import SqlAlchemyMessageStore, ChatSubmissionReceipt
from app.stores.agent_queue import SqlAlchemyAgentQueueStore, AgentRuntimeQueueItem
from app.schemas.chat_submissions import MessageSubmission, SubmissionOrigin, SubmissionScope, normalize_submission
from app.runtime.routing import Router, HumanRoutingSnapshot
from tests.selected_chat_test_fixtures import seed_scope, runtime_arguments


class SubmissionFixture:
    def __init__(self, engine, *, recipient=True, scope_data=None):
        self.engine = engine
        self.data = scope_data or seed_scope(engine)
        self.main_chat_id = self.data["parent"]
        self.messages = SqlAlchemyMessageStore(engine)
        self.queue = SqlAlchemyAgentQueueStore(engine)
        self.identity = SqlAlchemyIdentityStore(engine)
        self.router = Router(["worker"], default_mention="none")
        self.snapshot = HumanRoutingSnapshot("none", frozenset({"worker", "missing"}), frozenset({"agent-fixture"}))
        self.runtime = None
        with Session(engine) as db:
            org, project = db.get(Organization, uuid.UUID(self.data["org"])), db.get(Project, uuid.UUID(self.data["project"]))
            self.origin = SubmissionOrigin(organization_public_id=org.public_id,
                project_public_id=project.project_public_id, session_hash=self.data["session_hash"], chat_hash=self.data["main_hash"])
            if recipient:
                db.add(AgentDefinition(organization_id=org.id, project_id=project.id, public_id="agent-fixture",
                    name="worker", label="Worker", cli_base="codex", launch_profile_id="codex", lifecycle_state="published"))
                db.commit()
        if recipient:
            runtimes = SqlAlchemyRuntimeInvocationStore(engine)
            self.runtime = runtimes.create_resolving(**runtime_arguments(self.data, actor="agent-fixture"))
            # Database-only fixture transition; no token/process/provider launch.
            self.runtime = runtimes.mark_launching(self.runtime["public_id"],
                actor_slot=None, actor_role=None, provider_base="codex", wrapper_pid=None)
        self.scope = SubmissionScope(*(uuid.UUID(self.data[key]) for key in ("user", "org", "project", "parent", "parent")), self.origin)

    def request(self, **changes):
        return MessageSubmission.model_validate(dict(type="message.submit", submission_id=str(uuid.uuid4()),
            text="@worker hello", channel="general", **self.origin.origin()) | changes)

    def submit(self, request, **changes):
        args = dict(scope=self.scope, request=normalize_submission(request, self.scope), queue_store=self.queue,
                    router=self.router, routing_snapshot=self.snapshot, channels=("general",))
        args.update(changes)
        return self.messages.commit_human_submission(**args)

    def message_count(self):
        with Session(self.engine) as db:
            return db.scalar(select(func.count()).select_from(ChatMessage).where(ChatMessage.chat_session_id==uuid.UUID(self.main_chat_id)))

    def queue_count(self):
        with Session(self.engine) as db:
            return db.scalar(select(func.count()).select_from(AgentRuntimeQueueItem).where(AgentRuntimeQueueItem.chat_session_id==uuid.UUID(self.main_chat_id)))

    def receipt_count(self):
        with Session(self.engine) as db:
            return db.scalar(select(func.count()).select_from(ChatSubmissionReceipt).where(ChatSubmissionReceipt.chat_session_id==uuid.UUID(self.main_chat_id)))


def run_postgres() -> int:
    from scripts.supabase_test_database import _admin_url, build_test_database_url, create_test_database, drop_test_database, validate_test_database_name
    from sqlalchemy import create_engine, text
    from tests.postgres_support import require_test_database_url

    base = os.environ.get("PDO_TEST_DATABASE_ADMIN_URL")
    lane = os.environ.get("PDO_TEST_DATABASE_LANE", "").strip().lower()
    name = "pdo_test_chat_submission_" + uuid.uuid4().hex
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
        from tests.test_chat_submission_receipts import ReceiptPostgresTests
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(ReceiptPostgresTests)
        for case in suite:
            if case._testMethodName == "test_00_migration_populated_integer_max_and_restrictive_high_water":
                case.generated_migration_database = name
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
