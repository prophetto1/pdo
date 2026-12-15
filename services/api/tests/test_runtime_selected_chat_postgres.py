"""Real PostgreSQL proof, exclusively through the guarded generated database."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.runtime.chat_scope import RuntimeChatScopeError
from app.stores.identity_db import ChatSession, SqlAlchemyIdentityStore
from app.stores.runtime_invocations_db import ACTIVE_STATUSES, ActorRuntimeActiveError, AgentRuntimeSession, SqlAlchemyRuntimeInvocationStore
from app.stores.session_chats_db import ProjectSession, SessionChatError, SqlAlchemySessionChatStore, lock_runtime_chat_scope
from tests.postgres_support import create_test_engine, require_test_database_url
from tests.selected_chat_test_fixtures import seed_scope, runtime_arguments


class RuntimeSelectedChatPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_test_database_url()
        cls.engine = create_test_engine()

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        if self._testMethodName == "test_unique_main_backfill_and_unresolved_null":
            from tests.migration_case_database import fresh_migration_database
            self.engine = self.enterContext(fresh_migration_database("selected_chat")).engine
        self.scope = seed_scope(self.engine)
        self.runtime = SqlAlchemyRuntimeInvocationStore(self.engine)
        self.chats = SqlAlchemySessionChatStore(self.engine)

    def create(self, **kwargs):
        return self.runtime.create_resolving(**runtime_arguments(self.scope, **kwargs))

    def stop_fixture(self, row):
        self.runtime.mark_launching(row["public_id"], actor_slot=None, actor_role=None, provider_base="codex", wrapper_pid=None)
        self.runtime.mark_stopping(row["public_id"])
        return self.runtime.mark_stopped(row["public_id"])

    def read(self, chat_hash, **kwargs):
        return self.chats.read_runtime_chat_scope(organization_id=self.scope["org"], project_id=self.scope["project"], parent_chat_session_id=self.scope["parent"], chat_hash=chat_hash, **kwargs)

    def close(self, **kwargs):
        return self.chats.update_chat(organization_id=self.scope["org"], project_id=self.scope["project"], session_hash=self.scope["session_hash"], chat_hash=self.scope["child_hash"], is_open=False, **kwargs)

    def migration(self):
        path = Path(__file__).resolve().parents[1] / "migrations/versions/20261202_0055_runtime_selected_chat_scope.py"
        spec = importlib.util.spec_from_file_location("selected_scope_migration", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_parent_attachment_fk_unchanged(self):
        fk = next(x for x in inspect(self.engine).get_foreign_keys("agent_runtime_sessions") if x["name"] == "fk_agent_runtime_sessions_attachment_scope")
        self.assertEqual(fk["constrained_columns"], ["repository_attachment_id", "organization_id", "project_id", "repository_id", "chat_session_id"])
        self.assertEqual(fk["options"]["ondelete"], "CASCADE")
        index = next(x for x in inspect(self.engine).get_indexes("agent_runtime_sessions") if x["name"] == "uq_agent_runtime_sessions_active_org_actor")
        self.assertEqual(index["column_names"], ["organization_id", "actor_id"])

    def test_pair_and_four_scope_constraints_commit(self):
        row = self.create(selected="child")
        checks = [
            ("ck_runtime_selected_chat_pair", {"selected_chat_session_id": None}),
            ("fk_runtime_scope_catalog", {"project_session_id": uuid.uuid4()}),
            ("fk_runtime_parent_membership", {"chat_session_id": uuid.uuid4()}),
            ("fk_runtime_selected_membership", {"selected_chat_session_id": uuid.uuid4()}),
            ("fk_runtime_selected_project", {"selected_chat_session_id": uuid.uuid4()}),
        ]
        for name, values in checks:
            with self.subTest(constraint=name), self.assertRaises(IntegrityError) as caught:
                with self.engine.begin() as connection:
                    connection.execute(update(AgentRuntimeSession).where(AgentRuntimeSession.public_id == row["public_id"]).values(**values))
                    if name.startswith("fk_"):
                        connection.execute(text(f'SET CONSTRAINTS "{name}" IMMEDIATE'))
            self.assertEqual(caught.exception.orig.diag.constraint_name, name)
        self.assertEqual(self.runtime.get_by_public_id(row["public_id"])["selected_chat_session_id"], self.scope["child"])

    def test_unique_main_backfill_and_unresolved_null(self):
        with self.engine.connect() as connection:
            self.assertEqual(connection.scalar(text("SELECT count(*) FROM agent_runtime_sessions")), 0)
        main = self.create()
        self.stop_fixture(main)
        legacy = seed_scope(self.engine, catalog=False)
        legacy_row = self.runtime.create_resolving(**runtime_arguments(legacy, mapped=False))
        wrong = seed_scope(self.engine)
        wrong_row = self.runtime.create_resolving(**runtime_arguments(wrong))
        with self.engine.begin() as connection:
            connection.execute(update(ProjectSession).where(ProjectSession.id == uuid.UUID(wrong["catalog"])).values(session_hash="wrong_" + uuid.uuid4().hex))
            with Operations.context(MigrationContext.configure(connection)):
                self.migration().downgrade()
                self.migration().upgrade()
        self.assertEqual(self.runtime.get_by_public_id(main["public_id"])["selected_chat_session_id"], self.scope["parent"])
        self.assertIsNone(self.runtime.get_by_public_id(legacy_row["public_id"])["selected_chat_session_id"])
        self.assertIsNone(self.runtime.get_by_public_id(wrong_row["public_id"])["selected_chat_session_id"])

    def test_wrong_main_hash_and_closed_or_foreign_child_denied(self):
        foreign = seed_scope(self.engine)
        self.assertIsNone(self.read(foreign["child_hash"]))
        self.close()
        self.assertIsNone(self.read(self.scope["child_hash"]))
        with self.assertRaises(LookupError):
            self.create(selected="child")
        with self.engine.begin() as connection:
            connection.execute(update(ProjectSession).where(ProjectSession.id == uuid.UUID(self.scope["catalog"])).values(session_hash="wrong_" + uuid.uuid4().hex))
        with self.assertRaises(RuntimeChatScopeError):
            self.create()
        with self.assertRaises(RuntimeChatScopeError):
            self.read(self.scope["main_hash"])

    def test_valid_other_project_and_other_parent_children_denied(self):
        other_project = seed_scope(self.engine, same_organization_as=self.scope)
        other_parent = seed_scope(self.engine, same_organization_as=self.scope, same_project=True)
        for foreign in (other_project, other_parent):
            with self.subTest(project=foreign["project"]):
                self.assertIsNone(self.read(foreign["child_hash"]))
                arguments = runtime_arguments(self.scope)
                arguments["selected_chat_session_id"] = foreign["child"]
                with self.assertRaises((LookupError, RuntimeChatScopeError)):
                    self.runtime.create_resolving(**arguments)
                self.assertEqual(self.runtime.list_for_room(organization_id=self.scope["org"], project_id=self.scope["project"], chat_session_id=self.scope["parent"], repository_attachment_id=self.scope["attachment"]), [])
        self.create()
        with self.assertRaises(ActorRuntimeActiveError):
            self.runtime.create_resolving(**runtime_arguments(other_project))

    def test_legacy_archive_guard_cannot_bypass(self):
        scope = seed_scope(self.engine, catalog=False)
        row = self.runtime.create_resolving(**runtime_arguments(scope, mapped=False))
        identity = SqlAlchemyIdentityStore(self.engine)
        for status in sorted(ACTIVE_STATUSES):
            with self.engine.begin() as connection:
                connection.execute(update(AgentRuntimeSession).where(AgentRuntimeSession.public_id == row["public_id"]).values(status=status))
            with self.subTest(status=status), self.assertRaises(SessionChatError) as caught:
                identity.update_chat_session_metadata_for_member(organization_id=scope["org"], project_id=scope["project"], user_id=scope["user"], session_hash=scope["session_hash"], archived=True)
            self.assertEqual(caught.exception.code, "chat.runtime_active")
        # Catalog-owned identity fallback retains its existing refusal.
        self.assertIsNone(identity.update_chat_session_metadata_for_member(organization_id=self.scope["org"], project_id=self.scope["project"], user_id=self.scope["user"], session_hash=self.scope["session_hash"], archived=True))

    def test_standalone_active_archive_rejected_before_early_commit(self):
        scope = seed_scope(self.engine, catalog=False)
        self.runtime.create_resolving(**runtime_arguments(scope, mapped=False))
        with self.assertRaises(SessionChatError):
            self.chats.update_chat_session_metadata(organization_id=scope["org"], project_id=scope["project"], chat_session_hash=scope["session_hash"], archived=True)
        with Session(self.engine) as db:
            self.assertIsNone(db.get(ChatSession, uuid.UUID(scope["parent"])).archived_at)

    def test_parent_and_selected_archive_guard_all_active_states(self):
        row = self.create(selected="child")
        for status in sorted(ACTIVE_STATUSES):
            with self.engine.begin() as connection:
                connection.execute(update(AgentRuntimeSession).where(AgentRuntimeSession.public_id == row["public_id"]).values(status=status))
            for hash_value in (self.scope["session_hash"], self.scope["child_session_hash"]):
                with self.subTest(status=status, scope=hash_value), self.assertRaises(SessionChatError) as caught:
                    self.chats.update_chat_session_metadata(organization_id=self.scope["org"], project_id=self.scope["project"], chat_session_hash=hash_value, archived=True)
                self.assertEqual(caught.exception.code, "chat.runtime_active")
            with self.assertRaises(SessionChatError):
                self.close()

    def test_active_actor_race_has_one_winner(self):
        barrier = threading.Barrier(2)
        results = []
        def call():
            barrier.wait(timeout=5)
            try:
                results.append(SqlAlchemyRuntimeInvocationStore(self.engine).create_resolving(**runtime_arguments(self.scope)))
            except Exception as exc:
                results.append(exc)
        threads = [threading.Thread(target=call) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
            self.assertFalse(t.is_alive())
        self.assertEqual(sum(isinstance(x, dict) for x in results), 1)
        self.assertEqual(sum(isinstance(x, ActorRuntimeActiveError) for x in results), 1)

    def test_terminal_mapping_survives_new_store(self):
        row = self.create(selected="child")
        self.stop_fixture(row)
        self.close()
        persisted = SqlAlchemyRuntimeInvocationStore(self.engine).get_by_public_id(row["public_id"])
        self.assertEqual(persisted["chat_session_id"], self.scope["parent"])
        self.assertEqual(persisted["selected_chat_session_id"], self.scope["child"])
        self.assertEqual(self.chats.read_persisted_runtime_scope(persisted).chat_hash, self.scope["child_hash"])

    def test_downgrade_refuses_non_main_terminal_history(self):
        row = self.create(selected="child")
        self.stop_fixture(row)
        with self.engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            with self.assertRaisesRegex(RuntimeError, "non-main runtime history"):
                self.migration().downgrade()
        self.assertIn("selected_chat_session_id", {x["name"] for x in inspect(self.engine).get_columns("agent_runtime_sessions")})
        self.assertEqual(self.runtime.get_by_public_id(row["public_id"])["selected_chat_session_id"], self.scope["child"])

    def test_referenced_catalog_delete_is_restricted(self):
        self.create()
        with self.assertRaises(IntegrityError), self.engine.begin() as connection:
            connection.execute(text("DELETE FROM project_sessions WHERE id = :id"), {"id": self.scope["catalog"]})

    def test_parent_equals_selected_locks_once(self):
        from app.stores import session_chats_db as module
        with Session(self.engine) as db, patch.object(module, "_scoped_chat", wraps=module._scoped_chat) as lookup:
            locked = lock_runtime_chat_scope(db, organization_id=self.scope["org"], project_id=self.scope["project"], parent_chat_session_id=self.scope["parent"], selected_chat_session_id=self.scope["parent"])
            self.assertIs(locked.parent, locked.selected)
            self.assertEqual(lookup.call_count, 1)

    def test_adoption_after_discovery_retries_and_revalidates(self):
        from app.stores import session_chats_db as module
        scope = seed_scope(self.engine, catalog=False)
        original = module.lock_runtime_chat_scope
        calls = []
        def adopt_then_lock(db, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                SqlAlchemySessionChatStore(self.engine).ensure_project_session(organization_id=scope["org"], project_id=scope["project"], session_hash=scope["session_hash"])
            return original(db, **kwargs)
        with patch.object(module, "lock_runtime_chat_scope", side_effect=adopt_then_lock):
            with self.assertRaises(SessionChatError) as caught:
                self.chats.update_chat_session_metadata(organization_id=scope["org"], project_id=scope["project"], chat_session_hash=scope["session_hash"], archived=True)
        self.assertEqual(caught.exception.code, "last_open_chat_required")
        self.assertEqual(len(calls), 2)

    def test_close_and_launch_serialize_in_both_orders(self):
        for first_kind in ("launch", "close"):
            with self.subTest(first=first_kind):
                scope = seed_scope(self.engine)
                held, release, second_started = threading.Event(), threading.Event(), threading.Event()
                outcomes, second_pid = {}, []
                def pause():
                    held.set()
                    if not release.wait(10):
                        raise AssertionError("lock release timeout")
                def worker(kind, first):
                    try:
                        with self.engine.connect() as connection:
                            connection.execute(text("SET lock_timeout = '8s'"))
                            pid = connection.scalar(text("SELECT pg_backend_pid()"))
                            connection.commit()
                            class TestSession(Session):
                                def commit(inner):
                                    if first and kind == "launch" and any(isinstance(x, AgentRuntimeSession) for x in inner.new):
                                        pause()
                                    super().commit()

                            def factory():
                                return TestSession(bind=connection, expire_on_commit=False, autoflush=False)

                            if not first:
                                second_pid.append(pid)
                                second_started.set()
                            if kind == "launch":
                                store = SqlAlchemyRuntimeInvocationStore(self.engine)
                                store._sessions = factory
                                outcomes[kind] = store.create_resolving(**runtime_arguments(scope, selected="child"))
                            else:
                                store = SqlAlchemySessionChatStore(self.engine)
                                store._sessions = factory
                                outcomes[kind] = store.update_chat(organization_id=scope["org"], project_id=scope["project"], session_hash=scope["session_hash"], chat_hash=scope["child_hash"], is_open=False, before_commit=(lambda _: pause()) if first else None)
                    except Exception as exc:
                        outcomes[kind] = exc
                second_kind = "close" if first_kind == "launch" else "launch"
                a = threading.Thread(target=worker, args=(first_kind, True))
                b = threading.Thread(target=worker, args=(second_kind, False))
                a.start()
                try:
                    self.assertTrue(held.wait(5))
                    b.start()
                    self.assertTrue(second_started.wait(5))
                    blocked = False
                    deadline = time.monotonic() + 5
                    with self.engine.connect() as observer:
                        while time.monotonic() < deadline:
                            blocked = bool(observer.scalar(text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": second_pid[0]}))
                            if blocked:
                                break
                    self.assertTrue(blocked, "actual PostgreSQL waiter must be observed")
                finally:
                    release.set()
                    a.join(10)
                    if b.ident is not None:
                        b.join(10)
                self.assertFalse(a.is_alive())
                self.assertFalse(b.is_alive())
                self.assertIsInstance(outcomes[first_kind], dict)
                self.assertIsInstance(outcomes[second_kind], SessionChatError if first_kind == "launch" else LookupError)


if __name__ == "__main__":
    unittest.main()
