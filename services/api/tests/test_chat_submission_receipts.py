"""Real PostgreSQL durability/authorization tests, run only by the guarded fixture."""
import asyncio
from dataclasses import replace
import importlib
import json
import threading
import time
import unittest
import uuid
from unittest.mock import Mock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.schemas.chat_submissions import SubmissionError
from app.stores.identity_db import ChatMessage, ChatSession, User, OrganizationMembership, ProjectMembership, SqlAlchemyIdentityStore
from app.stores.messages_db import ChatSubmissionReceipt, SqlAlchemyMessageStore
from app.stores.agent_queue import AgentRuntimeQueueItem
from app.stores.session_chats_db import ProjectSessionChat, SqlAlchemySessionChatStore
from app.runtime.agent_room_socket import AgentRoomSocketHub
from tests.postgres_support import require_test_database_url
from tests.chat_submission_test_fixtures import SubmissionFixture
from tests.selected_chat_test_fixtures import seed_scope


class ReceiptPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.database import normalize_database_url
        cls.engine = create_engine(normalize_database_url(require_test_database_url()))

    @classmethod
    def tearDownClass(cls): cls.engine.dispose()

    def fixture(self, **kwargs): return SubmissionFixture(self.engine, **kwargs)

    def serialize(self, first, second):
        """Two real connections; hold first commit, prove second is a DB waiter."""
        held, release, started = threading.Event(), threading.Event(), threading.Event()
        outcomes, pids = {}, {}
        def worker(name, operation):
            try:
                with self.engine.connect() as connection:
                    connection.execute(text("SET lock_timeout = '8s'"))
                    pids[name] = connection.scalar(text("SELECT pg_backend_pid()"))
                    connection.commit()
                    class PausedSession(Session):
                        def commit(inner):
                            if name == "first":
                                held.set()
                                if not release.wait(10):
                                    raise AssertionError("release timeout")
                            return super().commit()

                    def factory():
                        return PausedSession(bind=connection, expire_on_commit=False, autoflush=False)

                    if name == "second":
                        started.set()
                    outcomes[name] = operation(factory)
            except Exception as exc:
                outcomes[name] = exc
        a = threading.Thread(target=worker, args=("first", first))
        b = threading.Thread(target=worker, args=("second", second))
        a.start()
        blocked = False
        try:
            self.assertTrue(held.wait(5), "first operation must hold its transaction")
            b.start()
            self.assertTrue(started.wait(5))
            deadline = time.monotonic() + 5
            with self.engine.connect() as observer:
                while time.monotonic() < deadline:
                    blockers = observer.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": pids["second"]})
                    if pids["first"] in blockers:
                        blocked = True
                        break
                    time.sleep(0.02)
            self.assertTrue(blocked, "actual PostgreSQL lock wait must be observed")
        finally:
            release.set()
            a.join(12)
            if b.ident is not None:
                b.join(12)
        self.assertFalse(a.is_alive())
        self.assertFalse(b.is_alive())
        print(json.dumps({"proof": "pg_blocking_pids", "serialized": blocked,
                          "independent_connections": len(set(pids.values()))}))
        return outcomes["first"], outcomes["second"]

    def submit_with_sessions(self, fixture, request, sessions):
        store = SqlAlchemyMessageStore(self.engine)
        store._sessions = sessions
        from app.schemas.chat_submissions import normalize_submission
        return store.commit_human_submission(scope=fixture.scope,
            request=normalize_submission(request, fixture.scope), queue_store=fixture.queue,
            router=fixture.router, routing_snapshot=fixture.snapshot, channels=("general",))

    def test_00_migration_populated_integer_max_and_restrictive_high_water(self):
        from tests.migration_case_database import fresh_migration_database, require_allocated_receipt_database
        allocated = getattr(self, "generated_migration_database", None)
        if allocated is None:
            self.engine = self.enterContext(fresh_migration_database("chat_submission")).engine
        else:
            require_allocated_receipt_database(self.engine, allocated)
        f = self.fixture(recipient=False)
        migration = importlib.import_module("migrations.versions.20261202_0056_chat_submission_receipts")
        with self.engine.begin() as connection:
            with patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
                migration.downgrade()
                connection.execute(text("INSERT INTO chat_messages(id,chat_session_id,sequence,role,content,metadata_json,created_at) VALUES(:id,:chat,2147483647,'user','synthetic','{}',now())"),
                    {"id": uuid.uuid4(), "chat": uuid.UUID(f.main_chat_id)})
                migration.upgrade()
        with Session(self.engine) as db:
            self.assertEqual(db.get(ChatSession, uuid.UUID(f.main_chat_id)).next_message_sequence, 2147483648)
        with self.assertRaisesRegex(SubmissionError, "sequence_exhausted"):
            f.submit(f.request(text="text"))
        f.messages.clear(f.main_chat_id)
        with self.engine.begin() as connection:
            with patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
                with self.assertRaisesRegex(RuntimeError, "High-water downgrade refused"):
                    migration.downgrade()
        # Empty chats still start at zero; no invented deleted pre-cutover history.
        empty = self.fixture(recipient=False)
        with Session(self.engine) as db:
            self.assertEqual(db.get(ChatSession, uuid.UUID(empty.main_chat_id)).next_message_sequence, 0)

    def test_same_id_same_payload_commits_one_message_and_delivery_set(self):
        f = self.fixture()
        req = f.request()
        first = f.submit(req)
        second = f.submit(req)
        self.assertEqual(first.receipt, second.receipt)
        self.assertTrue(second.replayed)
        self.assertEqual((f.message_count(), f.receipt_count(), f.queue_count()), (1, 1, 1))
        self.assertNotEqual(first.source_message_db_id, first.receipt["source_message_uid"])

    def test_receipt_timestamp_keeps_full_utc_precision_across_recovery_and_replay(self):
        from datetime import datetime, timedelta, timezone
        from sqlalchemy import event
        f = self.fixture()
        request = f.request()
        timestamp = datetime(2026, 12, 3, 17, 20, 31, 123456, tzinfo=timezone.utc)

        def use_local_database_zone(session, transaction, connection):
            connection.exec_driver_sql("SET LOCAL TIME ZONE 'America/Phoenix'")

        event.listen(f.messages._sessions, "after_begin", use_local_database_zone)
        try:
            with patch("app.stores.messages_db._now", return_value=timestamp):
                first = f.submit(request)
            with f.messages._sessions() as db:
                stored = db.scalar(select(ChatSubmissionReceipt.committed_at).where(
                    ChatSubmissionReceipt.submission_id == uuid.UUID(request.submission_id)))
                self.assertEqual(stored.utcoffset(), timedelta(hours=-7))
                self.assertEqual(stored.microsecond, timestamp.microsecond)
            recovered = f.messages.get_submission_status(scope=f.scope, submission_id=request.submission_id)
            replay = f.submit(request)
            self.assertEqual(first.receipt["committed_at"], timestamp.isoformat())
            self.assertEqual(recovered, first.receipt)
            self.assertEqual(replay.receipt, first.receipt)
            self.assertTrue(replay.replayed)
            self.assertEqual((f.message_count(), f.receipt_count(), f.queue_count()), (1, 1, 1))
        finally:
            event.remove(f.messages._sessions, "after_begin", use_local_database_zone)

    def test_changed_payload_conflicts(self):
        f = self.fixture()
        req = f.request()
        f.submit(req)
        with self.assertRaisesRegex(SubmissionError, "submission_conflict"):
            f.submit(req.model_copy(update={"text": "changed"}))
        self.assertEqual(f.message_count(), 1)

    def test_same_id_other_scope_is_isolated(self):
        first = self.fixture()
        other = self.fixture()
        req = first.request()
        first.submit(req)
        other.submit(other.request(submission_id=req.submission_id))
        self.assertEqual(first.message_count(), 1)
        self.assertEqual(other.message_count(), 1)

    def test_concurrent_submit_uses_database_uniqueness_and_real_chat_lock(self):
        f = self.fixture()
        req = f.request()
        pids, outcomes, errors = [], [], []
        entered = threading.Event()
        class ObservedStore(SqlAlchemyMessageStore):
            @staticmethod
            def _submission_scope(db, scope, *, writing=False):
                pids.append(db.scalar(text("SELECT pg_backend_pid()")))
                entered.set()
                return SqlAlchemyMessageStore._submission_scope(db, scope, writing=writing)
        def submit():
            try:
                local = SubmissionFixture.__new__(SubmissionFixture)
                local.__dict__.update(f.__dict__)
                local.messages = ObservedStore(self.engine)
                outcomes.append(local.submit(req))
            except BaseException as exc:
                errors.append(exc)
        with self.engine.connect() as blocker:
            transaction = blocker.begin()
            blocker_pid = blocker.scalar(text("SELECT pg_backend_pid()"))
            blocker.execute(select(ChatSession.id).where(ChatSession.id==uuid.UUID(f.main_chat_id)).with_for_update())
            threads = [threading.Thread(target=submit) for _ in range(2)]
            for thread in threads:
                thread.start()
            self.assertTrue(entered.wait(5))
            proof = False
            with self.engine.connect() as inspector:
                for _ in range(100):
                    proof = any(blocker_pid in inspector.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}) for pid in list(pids))
                    if proof:
                        break
                    time.sleep(0.02)
            transaction.commit()
            for thread in threads:
                thread.join(10)
        self.assertTrue(proof, "pg_blocking_pids must establish the actual row-lock wait")
        self.assertFalse(errors, [type(e).__name__ for e in errors])
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(outcomes[0].receipt, outcomes[1].receipt)
        self.assertEqual((f.message_count(), f.queue_count()), (1, 1))
        print(json.dumps({"proof": "pg_blocking_pids", "blocked_on_chat_lock": proof, "independent_submit_connections": len(set(pids))}))

    def test_failure_before_commit_rolls_back_every_row_and_counter(self):
        f = self.fixture()
        with patch.object(f.queue, "enqueue_in_transaction", side_effect=RuntimeError("synthetic insert failure")):
            with self.assertRaisesRegex(RuntimeError, "synthetic"):
                f.submit(f.request())
        self.assertEqual((f.message_count(), f.receipt_count(), f.queue_count()), (0, 0, 0))
        with Session(self.engine) as db:
            self.assertEqual(db.get(ChatSession, uuid.UUID(f.main_chat_id)).next_message_sequence, 0)

    def test_lost_commit_response_recovers_original_receipt(self):
        from app.schemas.chat_submissions import SubmissionCommitUnknown
        f = self.fixture()
        req = f.request()
        class LostCommitResponse(Session):
            def commit(inner):
                super().commit()
                raise OperationalError("synthetic commit response lost", None, RuntimeError("synthetic"))
        with patch.object(f.messages, "_sessions", side_effect=lambda: LostCommitResponse(bind=self.engine, autoflush=False, expire_on_commit=False)):
            with self.assertRaises(SubmissionCommitUnknown):
                f.submit(req)
        recovered = f.messages.get_submission_status(scope=f.scope, submission_id=req.submission_id)
        self.assertEqual(recovered["state"], "committed")
        self.assertEqual(f.submit(req).receipt, recovered)
        self.assertEqual((f.message_count(), f.receipt_count(), f.queue_count()), (1, 1, 1))

    def test_inactive_attachment_denies_new_recipient_and_pending_dispatch(self):
        from app.stores.repository_catalog_db import RepositoryAttachment
        f = self.fixture()
        result = f.submit(f.request())
        with Session(self.engine) as db:
            attachment = db.get(RepositoryAttachment, uuid.UUID(f.data["attachment"]))
            attachment.state = "detached"
            db.commit()
        with self.assertRaisesRegex(SubmissionError, "recipient_unavailable"):
            f.submit(f.request())
        self.assertEqual(f.queue.pending_submissions(f.runtime), [])
        self.assertIsNone(f.queue.get_delivery_for_runtime(result.deliveries[0]["id"], f.runtime))
        self.assertEqual((f.message_count(), f.queue_count()), (1, 1))

    def test_queue_insert_uses_message_session_without_own_commit(self):
        f = self.fixture()
        with patch.object(f.queue, "_sessions", side_effect=AssertionError("independent queue transaction")):
            result = f.submit(f.request())
        self.assertEqual(len(result.deliveries), 1)

    def test_both_legacy_writers_share_high_water(self):
        f = self.fixture(recipient=False)
        first = f.messages.add(f.main_chat_id, "user", "one")
        f.messages.clear(f.main_chat_id)
        second = f.identity.append_message(chat_session_id=f.main_chat_id, role="user", content="two")
        third = f.submit(f.request(text="three"))
        self.assertEqual(first["id"], 0)
        self.assertEqual(second["sequence"], 1)
        self.assertEqual(third.receipt["source_message_id"], 2)

    def test_concurrent_legacy_writers_and_submission_share_one_allocator(self):
        for first_kind in ("messages", "identity"):
            f = self.fixture(recipient=False)
            def write(kind, sessions):
                if kind == "messages":
                    store = SqlAlchemyMessageStore(self.engine)
                    store._sessions = sessions
                    return store.add(f.main_chat_id, "user", "one")["id"]
                store = SqlAlchemyIdentityStore(self.engine)
                store._sessions = sessions
                return store.append_message(chat_session_id=f.main_chat_id, role="user", content="two")["sequence"]
            second_kind = "identity" if first_kind == "messages" else "messages"
            first, second = self.serialize(lambda factory: write(first_kind, factory),
                                           lambda factory: write(second_kind, factory))
            self.assertEqual((first, second), (0, 1))
            self.assertEqual(f.submit(f.request(text="three")).receipt["source_message_id"], 2)

    def test_reply_delete_serializes_and_revalidates_both_orders(self):
        for first_kind in ("reply", "delete"):
            f = self.fixture(recipient=False)
            quote = f.messages.add(f.main_chat_id, "user", "quote")
            req = f.request(text="reply", reply_to=quote["id"])
            def operation(kind, sessions):
                if kind == "reply":
                    return self.submit_with_sessions(f, req, sessions)
                store = SqlAlchemyMessageStore(self.engine)
                store._sessions = sessions
                return store.delete(f.main_chat_id, [quote["id"]])
            second_kind = "delete" if first_kind == "reply" else "reply"
            first, second = self.serialize(lambda factory: operation(first_kind, factory),
                                           lambda factory: operation(second_kind, factory))
            if first_kind == "reply":
                self.assertEqual(first.receipt["state"], "committed")
                self.assertEqual(second, [quote["id"]])
                self.assertEqual(f.receipt_count(), 1)
            else:
                self.assertEqual(first, [quote["id"]])
                self.assertIsInstance(second, SubmissionError)
                self.assertEqual(second.code, "message.reply_not_found")
                self.assertEqual(f.receipt_count(), 0)

    def test_close_submit_serializes_and_revalidates_both_orders(self):
        for first_kind in ("submit", "close"):
            f = self.fixture(recipient=False)
            req = f.request(text="hello")
            def operation(kind, sessions):
                if kind == "submit":
                    return self.submit_with_sessions(f, req, sessions)
                store = SqlAlchemySessionChatStore(self.engine)
                store._sessions = sessions
                return store.update_chat(organization_id=f.data["org"], project_id=f.data["project"],
                    session_hash=f.data["session_hash"], chat_hash=f.data["main_hash"], is_open=False)
            second_kind = "close" if first_kind == "submit" else "submit"
            first, second = self.serialize(lambda factory: operation(first_kind, factory),
                                           lambda factory: operation(second_kind, factory))
            if first_kind == "submit":
                self.assertEqual(first.receipt["state"], "committed")
                self.assertIsInstance(second, dict)
                self.assertEqual(f.receipt_count(), 1)
            else:
                self.assertIsInstance(first, dict)
                self.assertIsInstance(second, SubmissionError)
                self.assertEqual(second.code, "message.scope_not_found")
                self.assertEqual(f.receipt_count(), 0)

    def test_adoption_wait_revalidates_exact_catalog_and_rejects_stale_origin(self):
        data = seed_scope(self.engine, catalog=False)
        f = self.fixture(recipient=False, scope_data=data)
        req = f.request(text="hello")
        def adopt(sessions):
            store = SqlAlchemySessionChatStore(self.engine)
            store._sessions = sessions
            return store.ensure_project_session(organization_id=data["org"], project_id=data["project"],
                                                session_hash=data["session_hash"])
        first, second = self.serialize(adopt, lambda sessions: self.submit_with_sessions(f, req, sessions))
        self.assertIsInstance(first, dict)
        self.assertIsInstance(second, SubmissionError)
        self.assertEqual(second.code, "message.scope_not_found")
        self.assertEqual(f.message_count(), 0)
        with Session(self.engine) as db:
            current = db.scalar(select(ProjectSessionChat).where(ProjectSessionChat.chat_session_id==uuid.UUID(f.main_chat_id)))
            exact_origin = f.origin.model_copy(update={"chat_hash": current.chat_hash})
        f.scope = replace(f.scope, public_origin=exact_origin)
        f.origin = exact_origin
        self.assertEqual(f.submit(f.request(text="fresh exact origin")).receipt["state"], "committed")

    def test_receipt_foreign_keys_reject_valid_other_scope_and_missing_source_author(self):
        f = self.fixture()
        result = f.submit(f.request())
        foreign = seed_scope(self.engine, same_organization_as=f.data)
        with Session(self.engine) as db:
            row = db.scalar(select(ChatSubmissionReceipt).where(ChatSubmissionReceipt.submission_id==uuid.UUID(result.receipt["submission_id"])))
            columns = {column.name: getattr(row, column.name) for column in ChatSubmissionReceipt.__table__.columns}
        for changes in ({"chat_session_id": uuid.UUID(foreign["parent"])},
                        {"parent_chat_session_id": uuid.UUID(foreign["parent"])},
                        {"source_message_db_id": uuid.uuid4()}, {"author_user_id": uuid.uuid4()}):
            with self.subTest(fields=list(changes)):
                candidate = columns | {"id":uuid.uuid4(), "submission_id":uuid.uuid4(), "source_message_db_id":None} | changes
                with self.assertRaises(IntegrityError), Session(self.engine) as db:
                    db.add(ChatSubmissionReceipt(**candidate))
                    db.commit()
        self.assertEqual(f.receipt_count(), 1)

    def test_revoked_organization_or_project_membership_denies_submit_and_status(self):
        for model in (OrganizationMembership, ProjectMembership):
            f = self.fixture()
            req = f.request()
            f.submit(req)
            with Session(self.engine) as db:
                db.execute(update(model).where(model.organization_id==uuid.UUID(f.data["org"]),
                    model.user_id==uuid.UUID(f.data["user"])).values(status="disabled"))
                db.commit()
            with self.assertRaisesRegex(SubmissionError, "scope_not_found"):
                f.submit(req)
            with self.assertRaisesRegex(SubmissionError, "scope_not_found"):
                f.messages.get_submission_status(scope=f.scope, submission_id=req.submission_id)
            self.assertEqual((f.message_count(), f.queue_count()), (1, 1))

    def test_delete_then_retry_returns_tombstone_and_preserves_reconnect_row(self):
        f = self.fixture()
        req = f.request()
        first = f.submit(req)
        f.messages.delete(f.main_chat_id, [first.receipt["source_message_id"]])
        again = f.submit(req)
        self.assertEqual(again.receipt["state"], "deleted")
        self.assertEqual(again.receipt["deliveries"], first.receipt["deliveries"])
        self.assertEqual((f.message_count(), f.queue_count()), (0, 1))
        self.assertEqual(f.queue.pending_submissions(f.runtime), [])
        self.assertIsNotNone(f.queue.get_delivery_for_runtime(first.deliveries[0]["id"], f.runtime))

    def test_clear_then_retry_does_not_resurrect(self):
        f = self.fixture()
        req = f.request()
        first = f.submit(req)
        f.messages.clear(f.main_chat_id)
        again = f.submit(req)
        self.assertEqual(again.receipt["state"], "deleted")
        later = f.submit(f.request())
        self.assertGreater(later.receipt["source_message_id"], first.receipt["source_message_id"])

    def test_replay_precedes_changed_channel_reply_and_router_policy(self):
        f = self.fixture()
        original = f.messages.add(f.main_chat_id, "user", "quoted")
        req = f.request(reply_to=original["id"])
        first = f.submit(req)
        f.messages.delete(f.main_chat_id, [original["id"]])
        with patch.object(f.router, "plan_human_targets", side_effect=AssertionError("must not reroute")):
            again = f.submit(req, channels=("different",))
        self.assertEqual(first.receipt, again.receipt)

    def test_human_agent_label_collision_and_plan_non_capture(self):
        f = self.fixture()
        with Session(self.engine) as db:
            user = db.get(User, uuid.UUID(f.data["user"]))
            user.display_name="worker"
            db.commit()
        result = f.submit(f.request(msg_type="plan"))
        with Session(self.engine) as db:
            message = db.get(ChatMessage, uuid.UUID(result.source_message_db_id))
            self.assertEqual(message.role, "user")
            self.assertEqual(message.author_user_id, uuid.UUID(f.data["user"]))
        self.assertNotIn("memory_source", result.deliveries[0]["payload"])
        chat = f.submit(f.request())
        self.assertEqual(chat.deliveries[0]["payload"]["memory_source"]["chat_id"], f.main_chat_id)

    def test_command_and_missing_recipient_rejection_have_zero_effects(self):
        f = self.fixture()
        for body, code in [("@worker /clear", "command_not_retryable"), ("@missing hi", "recipient_unavailable")]:
            with self.assertRaisesRegex(SubmissionError, code):
                f.submit(f.request(text=body))
        self.assertEqual((f.message_count(), f.queue_count(), f.receipt_count()), (0, 0, 0))
        self.assertEqual(f.router._channels, {})
        self.assertEqual(f.submit(f.request(text="/tmp/readme")).receipt["deliveries"], [])

    def test_old_forged_metadata_is_not_a_receipt(self):
        f = self.fixture()
        forged = f.messages.add(f.main_chat_id, "user", "old", metadata={"pdo_submission_v1": {"receipt_id": str(uuid.uuid4())}})
        self.assertIsNone(f.messages.get_submission_for_message(f.main_chat_id, forged["id"]))
        result = f.submit(f.request())
        self.assertIsNotNone(f.messages.get_submission_for_message(f.main_chat_id, result.receipt["source_message_id"]))
        with Session(self.engine) as db:
            row = db.get(AgentRuntimeQueueItem, uuid.UUID(result.deliveries[0]["id"]))
            payload = dict(row.payload)
            payload["pdo_submission_v1"] = dict(payload["pdo_submission_v1"], source_message_uid=str(uuid.uuid4()))
            row.payload = payload
            db.commit()
        self.assertEqual(f.queue.pending_submissions(f.runtime), [])

    def test_ack_cannot_be_downgraded_and_repeated_ack_preserves_time(self):
        f = self.fixture()
        result=f.submit(f.request())
        item=result.deliveries[0]["id"]
        args=dict(agent_name="agent-fixture", organization_id=f.data["org"], chat_session_id=f.main_chat_id)
        self.assertTrue(f.queue.ack(item, **args))
        with Session(self.engine) as db:
            first=db.get(AgentRuntimeQueueItem, uuid.UUID(item)).acked_at
        self.assertFalse(f.queue.mark_delivered_exact(item, **args))
        self.assertTrue(f.queue.ack(item, **args))
        with Session(self.engine) as db:
            row=db.get(AgentRuntimeQueueItem, uuid.UUID(item))
            self.assertEqual(row.status,"acked")
            self.assertEqual(row.acked_at, first)
        self.assertFalse(f.queue.ack(item, **(args|{"agent_name":"foreign"})))

    def test_same_org_other_project_other_parent_and_child_denied(self):
        f = self.fixture()
        other_project=seed_scope(self.engine, same_organization_as=f.data)
        other_parent=seed_scope(self.engine, same_organization_as=f.data, same_project=True)
        for row in (other_project, other_parent, f.data):
            bad=replace(f.scope, chat_session_id=uuid.UUID(row["child"]))
            with self.assertRaises(SubmissionError):
                f.submit(f.request(), scope=bad)
        self.assertEqual(f.message_count(), 0)

    def test_closed_main_denied(self):
        f = self.fixture()
        with Session(self.engine) as db:
            db.execute(update(ProjectSessionChat).where(ProjectSessionChat.chat_session_id==uuid.UUID(f.main_chat_id)).values(is_open=False))
            db.commit()
        with self.assertRaisesRegex(SubmissionError,"scope_not_found"):
            f.submit(f.request())

    def test_crash_after_commit_recovers_receipt_and_existing_dispatch(self):
        f=self.fixture()
        req=f.request()
        committed=f.submit(req)
        recovered=SqlAlchemyMessageStore(self.engine).get_submission_status(scope=f.scope, submission_id=req.submission_id)
        self.assertEqual(recovered,committed.receipt)
        class Wire:
            frames=[]
            async def send_json(self, frame): self.frames.append(frame)
        wire=Wire()
        hub=AgentRoomSocketHub(queue_store=f.queue, runtime_store=Mock(get_by_public_id=lambda _:f.runtime),registry=Mock())
        hub._connections[f.runtime["public_id"]]=(wire,f.runtime)
        hub._advance_generation(f.runtime["public_id"])
        async def recover(): await hub.drain_pending((await hub.owned_runtime_handles())[0])
        asyncio.run(recover())
        self.assertEqual(wire.frames[0]["delivery_id"],committed.deliveries[0]["id"])
        self.assertEqual(f.queue_count(),1)

    def test_nonempty_receipt_downgrade_refuses(self):
        f=self.fixture()
        f.submit(f.request())
        migration=importlib.import_module("migrations.versions.20261202_0056_chat_submission_receipts")
        with self.engine.begin() as connection:
            with patch.object(migration,"op",Operations(MigrationContext.configure(connection))):
                with self.assertRaisesRegex(RuntimeError,"Receipt downgrade refused"):
                    migration.downgrade()


if __name__ == "__main__":
    unittest.main()
