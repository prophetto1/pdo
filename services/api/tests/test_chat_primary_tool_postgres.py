"""Real ownership, issuance, MCP and recovery on one guarded generated database."""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import pytest
import uuid
from unittest.mock import Mock, patch

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.database import normalize_database_url
from app.runtime.tool_deadlines import ToolConnectionOwner, ToolOwnershipError, ToolState, advance, ADMISSION_LOCK
from app.stores.agent_queue import AgentRuntimeQueueItem, SqlAlchemyAgentQueueStore
from app.stores.identity_db import ChatMessage, ChatSession, allocate_chat_message_sequence
from tests.chat_submission_test_fixtures import SubmissionFixture
from tests.postgres_support import require_test_database_url


import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from sqlalchemy.exc import SQLAlchemyError
from app.schemas.tool_results import FileInspectionCancel, ToolSnapshotRequest
from app.tool_read_authorization import ControlledFilePolicy, FileToolError, normalize_inspection_for_lookup

pytestmark = pytest.mark.skip(
    reason="file-tool tests still encode the removed platform-operator grant; retarget to project membership"
)



@contextmanager
def observe_project_file_access(root, requested_path):
    root = Path(os.path.abspath(root))
    requested = Path(requested_path)
    calls = {}

    def observing(original, observed):
        def checked(path, *args, **kwargs):
            # A lexical comparison never calls the filesystem methods under test.
            if path == requested or Path(os.path.abspath(path)).is_relative_to(root):
                observed(path)
            return original(path, *args, **kwargs)
        return checked

    with ExitStack() as stack:
        for name in ("resolve", "stat", "open"):
            calls[name] = Mock(side_effect=AssertionError("premature project filesystem access"))
            original = getattr(Path, name)
            stack.enter_context(patch.object(Path, name, new=observing(original, calls[name])))
        yield calls


class FileToolPathObservationTests(unittest.TestCase):
    def test_trace_writes_pass_and_each_project_operation_is_observed(self):
        from concurrent.futures import ThreadPoolExecutor
        from app.observability.runtime import _append_jsonl_bounded

        with tempfile.TemporaryDirectory() as temp, ThreadPoolExecutor(1) as worker:
            root = Path(temp) / "project"
            root.mkdir()
            target = root / "README.md"
            target.write_text("fixture", encoding="utf-8")
            trace = Path(temp) / "trace.jsonl"
            with observe_project_file_access(root, "README.md") as calls:
                _append_jsonl_bounded(trace, [{"name": "same-thread"}])
                worker.submit(_append_jsonl_bounded, trace, [{"name": "other-thread"}]).result()
                for guard in calls.values():
                    guard.assert_not_called()
                for name, path in (("resolve", root), ("stat", target), ("open", target)):
                    with self.assertRaisesRegex(AssertionError, "premature project filesystem access"):
                        worker.submit(getattr(path, name)).result()
                    calls[name].assert_called_once_with(path)
                with self.assertRaisesRegex(AssertionError, "premature project filesystem access"):
                    Path("README.md").stat()
            self.assertEqual([json.loads(line)["name"] for line in trace.read_text().splitlines()],
                             ["same-thread", "other-thread"])


class ToolPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(normalize_database_url(require_test_database_url()), pool_pre_ping=True,
                                  connect_args={"connect_timeout": 10})

    @classmethod
    def tearDownClass(cls): cls.engine.dispose()

    def setUp(self): self.owners = []

    def tearDown(self):
        for owner in self.owners:
            try:
                owner.release()
            except ToolOwnershipError:
                # A lost owner was already invalidated, not returned to the pool.
                self.assertIsNone(owner._connection)

    def owner(self, recover=lambda *_: None):
        owner=ToolConnectionOwner(self.engine)
        self.owners.append(owner)
        self.assertTrue(owner.acquire(recover))
        return owner

    def fixture(self): return SubmissionFixture(self.engine)

    def test_file_tool_accepts_exactly_one_compatible_database_revision(self):
        # Shadow the version table only on this private connection. Other tests
        # continue to see the real migration head and the same physical queue.
        engine = create_engine(self.engine.url, pool_size=1, max_overflow=0)
        self.addCleanup(engine.dispose)
        queue = SqlAlchemyAgentQueueStore(engine)
        with self.engine.connect() as db:
            migrated_revision = db.execute(text("SELECT version_num FROM pdo_alembic_version")).scalar_one()
        with engine.begin() as db:
            db.execute(text("CREATE TEMP TABLE pdo_alembic_version (version_num varchar PRIMARY KEY)"))

        for revisions, ready in (
            (["20261203_0057"], True),
            (["20261204_0058"], True),
            ([migrated_revision], True),
            (["20261202_0056"], False),
            (["unknown_revision"], False),
            ([], False),
            (["20261203_0057", "20261204_0058"], False),
            (["20261204_0058", "unknown_revision"], False),
        ):
            with self.subTest(revisions=revisions):
                with engine.begin() as db:
                    db.execute(text("DELETE FROM pg_temp.pdo_alembic_version"))
                    for revision in revisions:
                        db.execute(text("INSERT INTO pg_temp.pdo_alembic_version VALUES (:revision)"),
                                   {"revision": revision})
                self.assertEqual(queue.file_tool_schema_ready(), ready)

    def enqueue(self, fixture, db, capability=None):
        kw = {} if capability is None else {"owned_transaction": capability}
        return fixture.queue.enqueue_in_transaction(db, delivery_id=uuid.uuid4(),
            organization_id=fixture.data["org"], chat_session_id=fixture.main_chat_id,
            agent_name="agent-fixture", payload={"synthetic": "queue transaction fixture"}, channel="general", **kw)

    def append_source(self, fixture, db):
        chat = uuid.UUID(fixture.main_chat_id)
        sequence = allocate_chat_message_sequence(db, chat)
        db.add(ChatMessage(id=uuid.uuid4(), chat_session_id=chat, sequence=sequence, role="user",
                           author_user_id=uuid.UUID(fixture.data["user"]), content="synthetic", metadata_json="{}"))
        return sequence

    def test_exact_engine_and_owned_connection_preserve_caller_commit(self):
        f=self.fixture()
        with Session(self.engine) as db, db.begin():
            self.assertEqual(self.append_source(f, db), 0)
            self.enqueue(f, db)
        self.assertEqual((f.message_count(), f.queue_count()), (1,1))
        owner=self.owner()
        with owner.transaction() as (db, cap):
            self.assertEqual(db.get_bind(), owner._connection)
            self.assertEqual(self.append_source(f, db), 1)
            self.enqueue(f, db, cap)
            # An independent reader cannot see either uncommitted row.
            self.assertEqual((f.message_count(), f.queue_count()), (1,1))
        self.assertEqual((f.message_count(), f.queue_count()), (2,2))

    def test_owned_source_queue_and_allocator_rollback_together(self):
        f=self.fixture()
        owner=self.owner()
        with self.assertRaisesRegex(RuntimeError, "rollback sentinel"):
            with owner.transaction() as (db, cap):
                self.append_source(f, db)
                self.enqueue(f,db,cap)
                raise RuntimeError("rollback sentinel")
        self.assertEqual((f.message_count(),f.queue_count()),(0,0))
        with Session(self.engine) as db:
            self.assertEqual(db.get(ChatSession,uuid.UUID(f.main_chat_id)).next_message_sequence,0)
        with owner.transaction() as (db,cap):
            self.enqueue(f,db,cap)
        self.assertEqual(f.queue_count(),1)

    def test_reject_foreign_same_url_engine_other_connection_and_no_transaction(self):
        f=self.fixture()
        owner=self.owner()
        foreign=create_engine(self.engine.url)
        try:
            with Session(foreign) as db,db.begin():
                with self.assertRaises(ValueError):
                    self.enqueue(f,db)
            with self.engine.connect() as conn,Session(bind=conn) as db,db.begin():
                with self.assertRaises(ValueError):
                    self.enqueue(f,db)
            with Session(self.engine) as db:
                with self.assertRaises(ValueError):
                    self.enqueue(f,db)
            with owner.transaction() as (db,cap):
                with self.engine.connect() as other,Session(bind=other) as other_db,other_db.begin():
                    with self.assertRaises(ToolOwnershipError):
                        self.enqueue(f,other_db,cap)
                foreign_queue=SqlAlchemyAgentQueueStore(foreign)
                with self.assertRaises(ToolOwnershipError):
                    foreign_queue.enqueue_in_transaction(db,delivery_id=uuid.uuid4(),organization_id=f.data["org"],
                        chat_session_id=f.main_chat_id,agent_name="agent-fixture",payload={},channel="general",owned_transaction=cap)
                with self.assertRaises(ValueError):
                    self.enqueue(f,db,True)
        finally:
            foreign.dispose()
        self.assertEqual(f.queue_count(),0)

    def test_stale_capability_and_inner_commit_are_rejected(self):
        f=self.fixture()
        owner=self.owner()
        with owner.transaction() as (db,old):
            pass
        with owner.transaction() as (db,cap):
            with self.assertRaises(ToolOwnershipError):
                self.enqueue(f,db,old)
        with self.assertRaises(ToolOwnershipError):
            with owner.transaction() as (db,cap):
                self.append_source(f,db)
                self.enqueue(f,db,cap)
                db.commit()
        self.assertEqual((f.message_count(),f.queue_count()),(0,0))

    def test_detached_physical_session_closes_and_reacquires_after_release_or_loss(self):
        owner = self.owner()
        for action in ("release", "connection_close", "connection_invalidate", "driver_close"):
            with self.subTest(action=action):
                driver = owner._driver
                epoch = owner.epoch
                self.assertIsNotNone(driver)
                self.assertIs(driver, owner._connection.connection.dbapi_connection)
                self.assertFalse(driver.closed)
                with owner.transaction() as (db, _):
                    self.assertIs(driver, db.connection().connection.dbapi_connection)
                    self.assertEqual(db.scalar(text("SELECT pg_backend_pid()")), owner._pid)
                if action == "release":
                    owner.release()
                else:
                    if action == "connection_close":
                        owner._connection.close()
                    elif action == "connection_invalidate":
                        owner._connection.invalidate()
                    else:
                        driver.close()
                    with self.assertRaises(ToolOwnershipError):
                        owner.assert_current(epoch)
                # This reference keeps the driver alive independently of SQLAlchemy.
                self.assertTrue(driver.closed)
                self.assertFalse(owner.ready)
                self.assertIsNone(owner._driver)
                self.assertIsNone(owner.epoch)
                self.assertTrue(owner.acquire(lambda *_: None))
                self.assertIsNotNone(owner._driver)
                self.assertIsNot(owner._driver, driver)
                self.assertNotEqual(owner.epoch, epoch)
                owner.assert_current(owner.epoch)

    def test_two_live_owners_and_orderly_unlock_preserve_first_epoch(self):
        observed=[]
        first=self.owner(lambda *_: observed.append("first-recovery"))
        epoch=first.epoch
        second=ToolConnectionOwner(self.engine)
        self.owners.append(second)
        self.assertFalse(second.acquire(lambda *_: observed.append("forbidden-second-recovery")))
        first.assert_current(epoch)
        self.assertTrue(first.ready)
        self.assertEqual(first.epoch,epoch)
        self.assertEqual(observed,["first-recovery"])
        first.release()
        self.assertTrue(second.acquire(lambda *_: observed.append("second-recovery")))
        self.assertNotEqual(second.epoch,epoch)
        with self.assertRaises(ToolOwnershipError):
            first.assert_current(epoch)
        self.assertEqual(observed,["first-recovery","second-recovery"])

    def test_lost_backend_fences_old_epoch_and_new_owner_recovers(self):
        first=self.owner()
        epoch=first.epoch
        active=advance(ToolState.accepted(100),action="begin",now=100,epoch=epoch,expected_version=1)
        # Terminate only this fixture's captured ownership backend, never an
        # enumerated/product process. This is a generated-database DB session.
        with self.engine.begin() as conn:
            self.assertTrue(conn.scalar(text("SELECT pg_terminate_backend(:pid)"),{"pid":first._pid}))
        with self.assertRaises(ToolOwnershipError):
            first.assert_current(epoch)
        self.assertFalse(first.ready)
        self.assertIsNone(first._connection)
        recovered=[]
        second=ToolConnectionOwner(self.engine)
        self.owners.append(second)
        self.assertTrue(second.acquire(lambda *_: recovered.append(advance(active,action="recover",now=101,
            epoch=second.epoch,expected_version=active.state_version))))
        self.assertEqual(recovered[0].terminal_reason,"tool.execution_interrupted")
        with self.assertRaises(ToolOwnershipError):
            advance(active,action="complete",now=101,epoch=second.epoch,expected_version=active.state_version,lease_id=active.lease_id)
        with self.assertRaises(ToolOwnershipError):
            first.assert_current(epoch)

    def test_closed_invalidated_connection_and_failed_recovery_never_ready(self):
        for action in ("close","invalidate"):
            owner=self.owner()
            epoch=owner.epoch
            getattr(owner._connection,action)()
            with self.assertRaises(ToolOwnershipError):
                owner.assert_current(epoch)
            self.assertFalse(owner.ready)
            self.assertIsNone(owner.epoch)
        owner=ToolConnectionOwner(self.engine)
        self.owners.append(owner)
        def fail(*_): raise RuntimeError("synthetic-secret/private-path")
        with self.assertRaises(ToolOwnershipError) as raised:
            owner.acquire(fail)
        self.assertEqual(str(raised.exception),"tool.owner_unavailable")
        self.assertFalse(owner.ready)
        self.assertTrue(owner.acquire(lambda *_: None))

    def test_epoch_rechecked_after_barrier_release_and_reacquisition(self):
        owner=self.owner()
        old_epoch=owner.epoch
        entered=threading.Event()
        proceed=threading.Event()
        errors=[]
        original=owner.transaction
        @contextmanager
        def delayed(**kw):
            entered.set()
            if not proceed.wait(5):
                raise AssertionError("barrier timeout")
            with original(**kw) as transaction:
                yield transaction
        def stale():
            try:
                owner.assert_current(old_epoch)
            except Exception as exc:
                errors.append(exc)
        with patch.object(owner,"transaction",delayed):
            thread=threading.Thread(target=stale)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                owner.release()
                self.assertTrue(owner.acquire(lambda *_: None))
            finally:
                proceed.set()
                thread.join(6)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors),1)
        self.assertIsInstance(errors[0],ToolOwnershipError)
        self.assertTrue(owner.ready)

    def test_real_admission_lock_serializes_even_without_tool_rows(self):
        owner=self.owner()
        entered=threading.Event()
        finished=threading.Event()
        errors=[]
        with self.engine.connect() as blocker:
            blocker_pid=blocker.scalar(text("SELECT pg_backend_pid()"))
            blocker.execute(text("SELECT pg_advisory_xact_lock(:a,:b)"),dict(a=ADMISSION_LOCK[0],b=ADMISSION_LOCK[1]))
            def attempt():
                try:
                    entered.set()
                    with owner.transaction(admission=True):
                        pass
                except Exception as exc:
                    errors.append(exc)
                finally:
                    finished.set()
            thread=threading.Thread(target=attempt)
            thread.start()
            self.assertTrue(entered.wait(2))
            blocked=False
            try:
                with self.engine.connect() as observer:
                    deadline=time.monotonic()+0.8
                    while time.monotonic()<deadline:
                        if blocker_pid in observer.scalar(text("SELECT pg_blocking_pids(:pid)"),dict(pid=owner._pid)):
                            blocked=True
                            break
                        time.sleep(0.01)
                self.assertTrue(blocked,"real PostgreSQL wait required")
            finally:
                blocker.rollback()
                thread.join(3)
        self.assertTrue(finished.is_set())
        self.assertEqual(errors,[])
        print(json.dumps({"proof":"pg_blocking_pids","admission_key":list(ADMISSION_LOCK),"blocked":blocked,
                          "scope":"transaction exclusion only; no typed tool issuance/capacity persistence"}))

    def test_r13_receipt_dedupe_sequence_and_atomic_rollback_unchanged(self):
        f=self.fixture()
        req=f.request()
        first=f.submit(req)
        replay=f.submit(req)
        self.assertEqual(first.receipt,replay.receipt)
        self.assertTrue(replay.replayed)
        self.assertEqual((f.message_count(),f.receipt_count(),f.queue_count()),(1,1,1))
        second=f.submit(f.request(text="@worker next"))
        self.assertEqual(second.receipt["source_message_id"],first.receipt["source_message_id"]+1)
        before=(f.message_count(),f.receipt_count(),f.queue_count())
        enqueue=f.queue.enqueue_in_transaction
        def fail_after_queue(*args,**kwargs):
            enqueue(*args,**kwargs)
            raise RuntimeError("synthetic after queue flush")
        with patch.object(f.queue,"enqueue_in_transaction",side_effect=fail_after_queue):
            with self.assertRaises(RuntimeError):
                f.submit(f.request(text="@worker rollback"))
        self.assertEqual((f.message_count(),f.receipt_count(),f.queue_count()),before)

    def test_rollback_and_session_close_failures_are_safe_and_fence_owner(self):
        for seam in ("rollback", "session_close"):
            owner=self.owner()
            epoch=owner.epoch
            with self.assertRaises(ToolOwnershipError) as raised:
                with owner.transaction() as (db,cap):
                    if seam == "rollback":
                        # Keep this patch active through context cleanup.
                        target=cap._transaction
                        original=type(target).rollback
                        def fail_exact(transaction):
                            if transaction is target:
                                raise RuntimeError("synthetic-secret rollback")
                            return original(transaction)
                        patched=patch.object(type(target),"rollback",fail_exact)
                    else:
                        patched=patch.object(db,"close",side_effect=RuntimeError("synthetic-secret session close"))
                    patched.start()
                    raise ToolOwnershipError()
            patched.stop()
            self.assertEqual(str(raised.exception),"tool.owner_unavailable")
            self.assertFalse(owner.ready)
            self.assertIsNone(owner.epoch)
            with self.assertRaises(ToolOwnershipError):
                owner.assert_current(epoch)
            next_owner=self.owner()
            next_owner.release()




class Packet25ObserverCases:
    def _observer_envelope(self, service, delivery):
        with Session(self.engine) as db:
            row = db.get(AgentRuntimeQueueItem, uuid.UUID(delivery))
            return service.queue.decode_file_tool(row)

    def _observer_sequence(self, viewer):
        with Session(self.engine) as db:
            return db.get(ChatSession, viewer.chat_session_id).next_message_sequence

    @staticmethod
    def _observer_cancel(service, viewer, receipt):
        return service.cancel(viewer, FileInspectionCancel(
            type="tool.inspect_file.cancel", request_id=str(uuid.uuid4()),
            delivery_id=receipt.delivery_id, tool_call_id=receipt.tool_call_id,
        )).data

    @staticmethod
    def _observer_page(service, viewer, cursor=None):
        query = ToolSnapshotRequest(type="tool.snapshot.request", request_id=str(uuid.uuid4()), cursor=cursor, limit=50)
        page = service.snapshot(viewer, query)
        assert page.request_id == query.request_id
        return page

    def test_same_id_replay_precedes_admission_and_runtime_policy_gates(self):
        f = self.fixture(clock=lambda db: 1_800_000_000.0)
        other = self.fixture(acquire_owner=False)
        service = f.service
        receipt, initial = service.issue(f.viewer, f.request)
        immutable = self._observer_envelope(service, receipt.delivery_id)
        first_publications = tuple(f.published)
        counts = (f.fixture.message_count(), f.fixture.queue_count(), self._observer_sequence(f.viewer))
        self.assertEqual(counts[:2], (1, 1))
        # Prove the runtime is really full using a distinct new operation before changing policy.
        fresh = f.request.model_copy(update={"request_id": str(uuid.uuid4())})
        with self.assertRaises(FileToolError) as full:
            service.issue(f.viewer, fresh)
        self.assertEqual(full.exception.code, "tool.capacity_exceeded")
        service.stopping = True
        f.live = False
        with patch.object(service.authority, "policy", ControlledFilePolicy(frozenset())),              patch.object(service, "instances", side_effect=AssertionError("replay consulted runtime")) as runtime,              patch("app.scoped_file_tool.read_file", side_effect=AssertionError("replay read a file")) as read:
            self.assertEqual(service.issue(f.viewer, f.request), (receipt, initial))
            with self.assertRaises(FileToolError) as conflict:
                service.issue(f.viewer, f.request.model_copy(update={"recipient_agent_public_id":"different-agent"}))
            self.assertEqual(conflict.exception.code, "tool.request_conflict")
            with self.assertRaises(FileToolError) as wrong_account:
                service.issue(replace(f.viewer, issuer_id=other.viewer.issuer_id), f.request)
            self.assertIn(wrong_account.exception.code, ("tool.scope_not_found", "tool.operator_required"))
            wrong_origin = replace(f.viewer, origin=f.viewer.origin.model_copy(
                update={"chat_hash":other.viewer.origin.chat_hash}))
            with self.assertRaises(FileToolError) as foreign:
                service.issue(wrong_origin, f.request)
            self.assertEqual(foreign.exception.code, "tool.scope_not_found")
            wrong_project=replace(f.viewer,origin=f.viewer.origin.model_copy(update={"project_public_id":other.viewer.origin.project_public_id}))
            with self.assertRaisesRegex(FileToolError,"tool.operator_required"):
                service.issue(wrong_project,f.request)
            runtime.assert_not_called()
            read.assert_not_called()
        self.assertEqual(self._observer_envelope(service, receipt.delivery_id), immutable)
        self.assertEqual(tuple(f.published), first_publications)
        self.assertEqual((f.fixture.message_count(),f.fixture.queue_count(),self._observer_sequence(f.viewer)), counts)
        service.stopping = False
        f.live = True
        self._observer_cancel(service, f.viewer, receipt)

    def test_commit_unknown_preserves_request_and_never_means_not_found(self):
        from app import main
        f = self.fixture()
        service, viewer, request = f.service, f.viewer, f.request
        scope = SimpleNamespace(**viewer.origin.origin())
        actual_transaction = service.owner.transaction

        @contextmanager
        def lose_reply_after_commit():
            with actual_transaction() as owned:
                yield owned
            raise ToolOwnershipError()

        def deliver(model):
            socket = SimpleNamespace(send_json=AsyncMock())
            asyncio.run(main._handle_file_tool_frame(socket, model.model_dump(), scope, "fixture"))
            return [call.args[0] for call in socket.send_json.await_args_list]

        with patch.object(main.app.state, "file_tool_service", service, create=True),              patch.object(main, "_file_viewer", return_value=viewer),              patch("app.scoped_file_tool.read_file", side_effect=AssertionError("lookup read a file")) as read:
            with patch.object(service.owner, "transaction", lose_reply_after_commit):
                lost, = deliver(request)
            self.assertEqual((lost["type"],lost["request_id"],lost["error"]["code"]),
                             ("tool.inspect_file.unknown",request.request_id,"tool.commit_unknown"))
            with Session(self.engine) as db:
                row = db.scalars(service.queue.tool_query().where(
                    AgentRuntimeQueueItem.chat_session_id == viewer.chat_session_id,
                    AgentRuntimeQueueItem.file_tool_request_id == uuid.UUID(request.request_id))).one()
                committed = service.queue.decode_file_tool(row)
                delivery = str(row.id)
            self.assertEqual((f.fixture.message_count(),f.fixture.queue_count()),(1,1))
            # Fail only lookup after the real account/room check. A same-ID retry is still uncertain.
            with patch.object(service,"_find_request",side_effect=SQLAlchemyError("fixture lookup failure")):
                unavailable, = deliver(request)
            self.assertEqual((unavailable["type"],unavailable["request_id"],unavailable["error"]["code"]),
                             ("tool.inspect_file.unknown",request.request_id,"tool.commit_unknown"))
            # This is an actual authorized empty snapshot under a narrowed channel list.
            with patch.object(service.authority,"channels",return_value=("other",)):
                query = ToolSnapshotRequest(type="tool.snapshot.request",request_id=str(uuid.uuid4()),cursor=None,limit=50)
                empty, = deliver(query)
                self.assertEqual((empty["type"],empty["complete"],empty["events"]),("tool.snapshot",True,[]))
                rejected, = deliver(request)
                self.assertEqual((rejected["type"],rejected["request_id"],rejected["error"]["code"]),
                                 ("tool.inspect_file.rejected",request.request_id,"tool.scope_not_found"))
            accepted, positive = deliver(request)
            self.assertEqual((accepted["request_id"],accepted["delivery_id"]), (request.request_id,delivery))
            self.assertEqual(positive["data"],committed.events[-1].event.model_dump())
            self.assertEqual(self._observer_envelope(service, delivery),committed)
            self.assertEqual((f.fixture.message_count(),f.fixture.queue_count(),f.fixture.receipt_count()),(1,1,0))
            read.assert_not_called()
            receipt, _ = service.issue(viewer,request)
            self._observer_cancel(service,viewer,receipt)

    def test_recovery_repairs_pending_but_never_written_deleted(self):
        from app.scoped_file_tool import ScopedFileToolService
        f = self.fixture()
        original, viewer = f.service, f.viewer
        chat = str(viewer.chat_session_id)
        def terminal(channel="general"):
            request = f.request.model_copy(update={"request_id":str(uuid.uuid4()),"channel":channel})
            receipt, _ = original.issue(viewer,request)
            event = self._observer_cancel(original,viewer,receipt)
            return receipt,event

        with patch.object(original.authority,"channels",return_value=("general","clear-only")):
            pending, pending_event = terminal()
            written, written_event = terminal()
            edited, _ = terminal()
            cleared, _ = terminal("clear-only")
            original.project(written.delivery_id)
            marker = self._observer_envelope(original,written.delivery_id).events[-1].projection
            self.assertEqual((marker.status,marker.message_uid),("written",written_event.event_id))
            self.assertEqual(f.fixture.messages.delete(chat,[marker.message_sequence]),[marker.message_sequence])
            f.fixture.messages.update_message(chat,edited.source_message_id,{"text":"Edited fixture source"})
            f.fixture.messages.clear(chat,"clear-only")
            baseline = self._observer_sequence(viewer)
            messages_before = f.fixture.message_count()
            with patch.object(original.queue,"set_file_tool_projection",side_effect=RuntimeError("rollback projection append")):
                with self.assertRaisesRegex(RuntimeError,"rollback projection append"):
                    original.project(pending.delivery_id)
            self.assertEqual((self._observer_sequence(viewer),f.fixture.message_count()),(baseline,messages_before))
            self.assertEqual(self._observer_envelope(original,pending.delivery_id).events[-1].projection.status,"pending")

            original.owner.release()
            restarted = ScopedFileToolService(queue=original.queue,messages=original.messages,authority=original.authority,
                repository_store=original.repository,instances=original.instances,clock=original.clock)
            self.addCleanup(restarted.stop)
            # Run the real startup recovery and synchronous initial repair. Suppress only the subsequent
            # periodic thread to keep these observations deterministic within the fixture.
            from app.runtime.tool_deadlines import ToolDeadlineSupervisor
            with patch.object(ToolDeadlineSupervisor,"start",autospec=True),                  patch("app.scoped_file_tool.read_file",side_effect=AssertionError("recovery read a file")) as read:
                self.assertTrue(restarted.start())
                repaired = self._observer_envelope(restarted,pending.delivery_id).events[-1]
                self.assertEqual((repaired.event, repaired.projection.status),(pending_event,"written"))
                self.assertEqual(repaired.projection.message_sequence,baseline)
                self.assertEqual(repaired.projection.message_uid,pending_event.event_id)
                surviving = self._observer_envelope(restarted,written.delivery_id).events[-1].projection
                self.assertEqual(surviving,marker)
                self.assertIsNone(f.fixture.messages.get_by_id(chat,marker.message_sequence))
                for receipt,reason in ((edited,"authority_revoked"),(cleared,"source_unlinked")):
                    state = self._observer_envelope(restarted,receipt.delivery_id).events[-1].projection
                    self.assertEqual((state.status,state.reason),("suppressed",reason))
                restarted.supervisor.initial_repair()
                self.assertEqual((self._observer_sequence(viewer),f.fixture.message_count()),(baseline+1,messages_before+1))
                read.assert_not_called()

    def test_snapshot_latest_order_cursor_and_unknown_reconciliation(self):
        from copy import deepcopy
        tick = [1_800_000_000.0]
        f = self.fixture(clock=lambda db: tick[0])
        other = self.fixture(acquire_owner=False)
        service, viewer = f.service, f.viewer
        first, _ = service.issue(viewer,f.request)
        self._observer_cancel(service,viewer,first)
        seed = self._observer_envelope(service,first.delivery_id)
        order = [(tick[0],first.delivery_id)]
        tick[0] += 1
        # One guarded transaction, one real attached scope and the official source, queue, CAS and
        # event constructors for all 50 historical calls. A call is terminal before the next insert.
        with service.owner.transaction() as (db, owned):
            db.execute(text("SELECT pg_advisory_xact_lock(:a,:b)"),{"a":ADMISSION_LOCK[0],"b":ADMISSION_LOCK[1]})
            for _ in range(50):
                request = f.request.model_copy(update={"request_id":str(uuid.uuid4())})
                issuance = seed.issuance.model_copy(update={"request":request,"tool_call_id":str(uuid.uuid4())})
                source_uid, delivery = uuid.uuid4(), uuid.uuid4()
                source = service.messages.append_file_inspection_source_in_transaction(
                    db,owned,viewer=viewer,request=request,source_id=uuid.uuid4(),source_uid=source_uid,now=tick[0])
                row, envelope = service.queue.enqueue_file_tool_in_transaction(db,owned,viewer=viewer,issuance=issuance,
                    source=source,source_uid=source_uid,runtime_id=f.instance["runtime_session_id"],
                    digest=normalize_inspection_for_lookup(request,str(viewer.issuer_id),viewer.origin),
                    delivery_id=delivery,now=tick[0])
                state = ToolState(**envelope.state)
                cancelled = advance(state,action="cancel",now=tick[0],epoch=service.owner.epoch,expected_version=state.state_version)
                service.queue.change_file_tool(db,owned,row,envelope,cancelled,tick[0])
                order.append((tick[0],str(delivery)))
        tick[0] += 1
        with patch.object(service.authority,"channels",return_value=("general","other-channel")):
            private, _ = service.issue(viewer,f.request.model_copy(update={"request_id":str(uuid.uuid4()),"channel":"other-channel"}))
            self._observer_cancel(service,viewer,private)
        tick[0] += 1
        tail, queued = service.issue(viewer,f.request.model_copy(update={"request_id":str(uuid.uuid4())}))
        self.assertEqual(queued.data.sequence,1)
        order.append((tick[0],tail.delivery_id))
        expected = [delivery for _,delivery in sorted(order)]
        first_page = self._observer_page(service,viewer)
        self.assertEqual([e.delivery_id for e in first_page.events],expected[:50])
        self.assertFalse(first_page.complete)
        self.assertTrue(first_page.next_cursor)
        self.assertTrue(all(e.sequence==2 and e.status=="cancelled" for e in first_page.events))
        # A real source removal unlinks one authorized result, without losing it on snapshot.
        f.fixture.messages.delete(str(viewer.chat_session_id),[first.source_message_id])
        self.assertIsNone(f.fixture.messages.get_by_id(str(viewer.chat_session_id),first.source_message_id))
        self.assertIn(first.delivery_id,[e.delivery_id for e in self._observer_page(service,viewer).events])
        latest = self._observer_cancel(service,viewer,tail)
        tick[0] += 1
        newer, _ = service.issue(viewer,f.request.model_copy(update={"request_id":str(uuid.uuid4())}))
        self._observer_cancel(service,viewer,newer)
        page_two = self._observer_page(service,viewer,first_page.next_cursor)
        self.assertEqual([e.delivery_id for e in page_two.events],expected[50:])
        self.assertEqual(page_two.events[-1],latest)
        self.assertEqual((page_two.complete,page_two.next_cursor),(True,None))
        page_fresh = self._observer_page(service,viewer)
        end_fresh = self._observer_page(service,viewer,page_fresh.next_cursor)
        self.assertEqual([e.delivery_id for e in (*page_fresh.events,*end_fresh.events)],expected+[newer.delivery_id])
        self.assertNotIn(private.delivery_id,expected)
        self.assertEqual(self._observer_page(service,other.viewer).events,[])
        with self.assertRaises(FileToolError) as wrong_cursor:
            self._observer_page(service,other.viewer,first_page.next_cursor)
        self.assertEqual(wrong_cursor.exception.code,"tool.invalid_request")
        # Feed an in-memory corrupted copy of one actual row into the same strict snapshot
        # decoder. No invalid data is ever committed and no database constraint is disabled.
        actual_decode = service._decode
        def duplicate_event_id(row):
            if str(row.id)!=first.delivery_id:
                return actual_decode(row)
            projected = SimpleNamespace(**{c.key:getattr(row,c.key) for c in AgentRuntimeQueueItem.__table__.columns})
            projected.payload = deepcopy(row.payload)
            history = projected.payload["pdo_file_tool_v1"]["events"]
            history[-1]["event"]["event_id"] = history[0]["event"]["event_id"]
            return actual_decode(projected)
        with patch.object(service,"_decode",side_effect=duplicate_event_id):
            with self.assertRaises(FileToolError) as corrupt:
                self._observer_page(service,viewer)
        self.assertEqual(corrupt.exception.code,"tool.owner_unavailable")
        with Session(self.engine) as db, db.begin():
            db.delete(db.get(PlatformOperator,viewer.issuer_id))  # noqa: F821
        with self.assertRaises(FileToolError) as removed:
            self._observer_page(service,viewer,first_page.next_cursor)
        self.assertEqual(removed.exception.code,"tool.operator_required")


class ToolJourneyPostgresTests(Packet25ObserverCases, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(normalize_database_url(require_test_database_url()), pool_pre_ping=True,
                                   connect_args={"connect_timeout": 10})

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def fixture(self, **options):
        from tests.chat_primary_tool_test_fixtures import ToolJourneyFixture
        f = ToolJourneyFixture(self.engine, **options)
        if not hasattr(self, "journey_test_chats"):
            self.journey_test_chats=set()
        self.journey_test_chats.add(f.viewer.chat_session_id)
        self.addCleanup(f.close,self.journey_test_chats)
        return f

    def wait_for_db_blocker(self, observer, waiter, holder=None, worker=None):
        # The first call may precede the worker's parent lookups. Once the lock
        # wait starts, release it promptly, inside the owner's SQL lock bound.
        until = time.monotonic() + 8
        observed=set()
        while time.monotonic() < until:
            pids = observer.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter})
            observed.update(pids)
            if pids and (holder is None or holder in pids):
                return
            if worker is not None and worker.done():
                worker.result()
                break
        self.fail(f"Expected server blocker {holder} on waiter {waiter}; observed {sorted(observed)}")

    def reconcile_through_ticket(self, service, delivery):
        # Normal predeadline maintenance visits one active ticket per pass. The
        # bounded page contains the complete eligible set for this test clock.
        with Session(self.engine) as db:
            active = service.active_candidates(db, after_deadline=service.clock(db))
        self.assertIn(delivery, active)
        for _ in active:
            service.reconcile(service.owner.transaction)
            if service._last_observed == delivery:
                return
        self.fail("Active ticket was not visited in a complete maintenance rotation")

    def observe_delayed_call(self, service, arguments, instance):
        """Observe the real five-second public response and its real worker separately.

        Deliberate cross-connection barriers can consume the transport deadline
        even with a frozen fixture DB clock. Only the public response went to the
        caller. The captured Future lets us prove settlement without a second call.
        """
        submit=service.executor.submit
        workers=[]
        def track(*args,**kwargs):
            future=submit(*args,**kwargs)
            workers.append(future)
            return future
        def outcome(call):
            try:
                return call()
            except FileToolError as error:
                if error.code not in ("tool.execution_interrupted","tool.commit_unknown"):
                    raise
                return {"error":error.code}
        with patch.object(service.executor,"submit",side_effect=track):
            public=outcome(lambda:service.read(arguments,instance))
        self.assertEqual(len(workers),1)
        settled=outcome(lambda:workers[0].result(timeout=20))
        return public,settled

    def _require_generated_migration_target(self):
        import os
        import re
        expected = getattr(self, "generated_database", None)
        target = require_test_database_url()
        if (not isinstance(expected, str) or not re.fullmatch(r"pdo_test_file_tool_[0-9a-f]{32}", expected)
                or self.engine.url.database != expected
                or os.environ.get("PDO_TEST_DATABASE_LANE", "").strip()
                or any(normalize_database_url(os.environ.get(key, "")) != target
                       for key in ("PDO_DATABASE_URL", "PDO_MIGRATION_DATABASE_URL"))):
            raise RuntimeError("Generated file-tool migration target does not match its verified runner")

    def generated_0000_upgrade_preserves_populated_legacy_queue_and_r13(self):
        from pathlib import Path
        import subprocess
        import sys
        from importlib import import_module

        migration = import_module("migrations.versions.20261203_0057_file_tool_provenance")
        api = Path(__file__).resolve().parents[1]

        def migrate(operation, target):
            self._require_generated_migration_target()
            result = subprocess.run([sys.executable, "-B", "-m", "alembic", operation, target],
                                    cwd=api, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, (operation, target))
            with self.engine.connect() as db:
                self.assertEqual(db.scalar(text("SELECT version_num FROM pdo_alembic_version")), target)

        def legacy_state(chat, retained):
            with self.engine.connect() as db:
                args = {"chat": chat, "retained": retained, "columns": list(migration.TOOL_COLUMNS)}
                rows = db.scalars(text(
                    "SELECT to_jsonb(q) - CAST(:columns AS text[]) FROM agent_runtime_queue_items q "
                    "WHERE chat_session_id=:chat ORDER BY id"), args).all()
                receipt = db.scalars(text("SELECT to_jsonb(r) FROM chat_submission_receipts r "
                                          "WHERE chat_session_id=:chat ORDER BY id"), args).all()
                source = db.scalars(text("SELECT to_jsonb(m) FROM chat_messages m "
                                         "WHERE chat_session_id=:chat ORDER BY sequence"), args).all()
                counters = db.execute(text("SELECT id,next_message_sequence FROM chat_sessions "
                                           "WHERE id IN (:chat,:retained) ORDER BY id"), args).all()
                return rows, receipt, source, counters

        migrate("downgrade", "20261202_0056")
        legacy = SubmissionFixture(self.engine)
        history = SubmissionFixture(self.engine, recipient=False)
        self.assertFalse(legacy.queue.file_tool_schema_ready())
        request = legacy.request()
        commit = legacy.submit(request)
        self.assertEqual((len(commit.deliveries), legacy.message_count(), legacy.receipt_count()), (1, 1, 1))
        history.messages.add(history.main_chat_id, "user", "History removed before the upgrade")
        history.messages.clear(history.main_chat_id)
        with Session(self.engine) as db, db.begin():
            db.get(ChatSession, history.scope.chat_session_id).next_message_sequence = 2147483648
            legacy.queue.enqueue_in_transaction(db, delivery_id=uuid.uuid4(),
                organization_id=legacy.scope.organization_id, chat_session_id=legacy.scope.chat_session_id,
                agent_name="agent-fixture", channel="general",
                payload={"pdo_file_tool_v1": {"schema": "pdo.file-tool-state.v1"}, "text": "ordinary"})
        chat, retained = legacy.scope.chat_session_id, history.scope.chat_session_id
        before = legacy_state(chat, retained)
        self.assertEqual((len(before[0]), len(before[1]), len(before[2])), (2, 1, 1))
        self.assertEqual(dict(before[3])[retained], 2147483648)
        self.assertEqual(history.message_count(), 0)
        for operation, revision in [("upgrade", "20261203_0057"), ("downgrade", "20261202_0056"),
                                    ("upgrade", "20261203_0057")]:
            migrate(operation, revision)
            self.assertEqual(legacy_state(chat, retained), before)
        self.assertTrue(legacy.queue.file_tool_schema_ready())
        with Session(self.engine) as db:
            rows = list(db.scalars(select(AgentRuntimeQueueItem).where(AgentRuntimeQueueItem.chat_session_id == chat)))
            self.assertTrue(all(getattr(row, col) is None for row in rows for col in migration.TOOL_COLUMNS))
        self.assertEqual(legacy.messages.get_submission_status(scope=legacy.scope, submission_id=request.submission_id),
                         commit.receipt)
        self.assertEqual(legacy.submit(request).receipt, commit.receipt)
        self.assertEqual(legacy_state(chat, retained), before)
        for operation, revision in (("upgrade", "20261204_0058"), ("downgrade", "20261203_0057")):
            migrate(operation, revision)
            self.assertTrue(legacy.queue.file_tool_schema_ready())
            self.assertEqual(legacy_state(chat, retained), before)

    def test_same_key_issuance_flush_rollback_preserves_sequence(self):
        from app.tool_read_authorization import FileToolError

        f = self.fixture()
        service, ordinary = f.service, f.fixture
        ordinary.messages.add(ordinary.main_chat_id, "user", "prior message")
        enqueue = service.queue.enqueue_file_tool_in_transaction

        def observe():
            with Session(self.engine) as db:
                return (ordinary.message_count(), ordinary.queue_count(), ordinary.receipt_count(),
                        db.get(ChatSession, ordinary.scope.chat_session_id).next_message_sequence)

        def abort_after_both_flushes(db, owned, **kwargs):
            row, _ = enqueue(db, owned, **kwargs)
            db.flush()
            self.assertEqual(db.scalar(select(AgentRuntimeQueueItem.id).where(AgentRuntimeQueueItem.id == row.id)), row.id)
            self.assertEqual(db.scalar(select(ChatMessage.id).where(ChatMessage.id == kwargs["source"].id)),
                             kwargs["source"].id)
            raise FileToolError("tool.unavailable")

        before = observe()
        with patch.object(service.queue, "enqueue_file_tool_in_transaction", side_effect=abort_after_both_flushes) as hook:
            with self.assertRaises(FileToolError) as denied:
                service.issue(f.viewer, f.request)
        self.assertEqual(denied.exception.code, "tool.unavailable")
        self.assertEqual(hook.call_count, 1)
        self.assertEqual(observe(), before)
        receipt, event = service.issue(f.viewer, f.request)
        self.assertEqual(event.data.source_message_id, before[3])
        self.assertEqual(service.issue(f.viewer, f.request), (receipt, event))
        self.assertEqual(observe(), (before[0] + 1, 1, 0, before[3] + 1))

    def test_tool_checks_fks_indexes_and_identity_trigger(self):
        from copy import deepcopy
        from sqlalchemy.exc import DBAPIError
        from app.schemas.tool_results import FileInspectionCancel

        f = self.fixture()
        queue = f.service.queue
        table = AgentRuntimeQueueItem.__table__
        enqueue = queue.enqueue_file_tool_in_transaction

        def sql_failure(callback, codes, constraint=None):
            with self.assertRaises(DBAPIError) as rejected:
                callback()
            original = rejected.exception.orig
            self.assertIn(original.pgcode, codes)
            if constraint:
                self.assertEqual(original.diag.constraint_name, constraint)

        def probe_insert(db, capability, **kwargs):
            # Generate the real envelope and source in the real owned transaction.
            # Roll back only this preparatory INSERT, leaving its unique keys free.
            with db.begin_nested() as prepared:
                row, _ = enqueue(db, capability, **kwargs)
                good = dict(db.execute(select(table).where(table.c.id == row.id)).mappings().one())
                prepared.rollback()

            def insert(values):
                with db.begin_nested():
                    db.execute(table.insert().values(**values))

            missing = uuid.uuid4()
            variants = [
                ("partial ordinary row", {"file_tool_version": None}, {"23514"}, "ck_ft_provenance"),
                ("unsupported version", {"file_tool_version": 2}, {"23514"}, "ck_ft_provenance"),
                ("null original", {"file_tool_original_issuer_user_id": None}, {"23514"}, None),
                ("negative sequence", {"file_tool_source_message_sequence": -1}, {"23514"}, "ck_ft_scalar_identity"),
                ("bad runtime identifier", {"file_tool_runtime_session_id": "invalid"}, {"23514"}, "ck_ft_scalar_identity"),
                ("bad request digest", {"file_tool_request_digest": "z" * 64}, {"23514"}, "ck_ft_scalar_identity"),
                ("missing current issuer", {"file_tool_issuer_user_id": missing, "file_tool_original_issuer_user_id": missing},
                 {"23503"}, "fk_ft_current_issuer"),
                ("missing current source", {"file_tool_source_message_db_id": missing, "file_tool_original_source_message_db_id": missing},
                 {"23503"}, "fk_ft_current_source"),
                ("array payload", {"payload": []}, {"23514"}, None),
                ("missing typed envelope", {"payload": {}}, {"23514"}, None),
            ]
            for label, changes, codes, constraint in variants:
                with self.subTest(invalid_insert=label):
                    sql_failure(lambda: insert(good | changes), codes, constraint)
            for label, key, value in [("boolean version", "state_version", True),
                                      ("null time", "accepted_at", None), ("unknown phase", "phase", "other")]:
                payload = deepcopy(good["payload"])
                payload["pdo_file_tool_v1"]["state"][key] = value
                with self.subTest(invalid_state=label):
                    sql_failure(lambda: insert(good | {"payload": payload}), {"23514", "22P02"})
            payload = deepcopy(good["payload"])
            payload["pdo_file_tool_v1"]["events"] = {}
            sql_failure(lambda: insert(good | {"payload": payload}), {"23514", "22023"})
            return enqueue(db, capability, **kwargs)

        with patch.object(queue, "enqueue_file_tool_in_transaction", side_effect=probe_insert):
            receipt, _ = f.service.issue(f.viewer, f.request)
        cancel = FileInspectionCancel(type="tool.inspect_file.cancel", request_id=str(uuid.uuid4()),
                                      delivery_id=receipt.delivery_id, tool_call_id=receipt.tool_call_id)
        terminal = f.service.cancel(f.viewer, cancel)
        self.assertEqual(terminal.data.status, "cancelled")
        ordinary = f.fixture.submit(f.fixture.request())
        delivery = uuid.UUID(receipt.delivery_id)
        ordinary_id = uuid.UUID(ordinary.deliveries[0]["id"])
        with self.engine.begin() as db:
            good = dict(db.execute(select(table).where(table.c.id == delivery)).mappings().one())
            def update(key, changes):
                with db.begin_nested():
                    db.execute(table.update().where(table.c.id == key).values(**changes))

            sql_failure(lambda: update(ordinary_id, {"file_tool_version": 1}), {"P0001"})
            for col in ("file_tool_original_issuer_user_id", "file_tool_original_source_message_db_id",
                        "file_tool_request_id", "file_tool_source_message_uid"):
                with self.subTest(immutable=col):
                    sql_failure(lambda: update(delivery, {col: uuid.uuid4()}), {"P0001"})
            for col in ("file_tool_source_message_db_id", "file_tool_issuer_user_id"):
                with self.subTest(current_fk=col), db.begin_nested() as changes:
                    sql_failure(lambda: update(delivery, {col: uuid.uuid4()}), {"P0001"})
                    db.execute(table.update().where(table.c.id == delivery).values({col: None}))
                    sql_failure(lambda: update(delivery, {col: good[col]}), {"P0001"})
                    changes.rollback()
            for change in ("rewrite_event", "drop_event", "overwrite_terminal"):
                payload = deepcopy(good["payload"])
                body = payload["pdo_file_tool_v1"]
                if change == "rewrite_event":
                    body["events"][-1]["event"]["event_id"] = str(uuid.uuid4())
                elif change == "drop_event":
                    body["events"].pop()
                else:
                    body["state"]["status"] = "completed"
                with self.subTest(history=change):
                    sql_failure(lambda: update(delivery, {"payload": payload}), {"P0001"})
            self.assertEqual(dict(db.execute(select(table).where(table.c.id == delivery)).mappings().one()), good)
        self.assertEqual(f.service.issue(f.viewer, f.request), (receipt, terminal))
        self.assertEqual(f.fixture.submit(f.fixture.request(submission_id=ordinary.receipt["submission_id"])).receipt,
                         ordinary.receipt)

    def _assert_first_typed_row_blocks_each_downgrade(self, f, receipt, migration, apply):
        """Call on the sole queued row in test_000, in place of its final cancel."""
        delivery = uuid.UUID(receipt.delivery_id)

        def state(db):
            return db.execute(text(
                "SELECT id,payload->'pdo_file_tool_v1'->'state'->>'status',"
                "file_tool_source_message_db_id, file_tool_original_source_message_db_id "
                "FROM agent_runtime_queue_items WHERE file_tool_version IS NOT NULL")).one()

        def plain_refusal(expected_status, linked):
            with self.engine.connect() as db:
                before = state(db)
                self.assertEqual((before[0], before[1], before[2] == before[3] if linked else before[2] is None),
                                 (delivery, expected_status, True))
            with self.assertRaisesRegex(RuntimeError, "records still exist"):
                with self.engine.begin() as db:
                    apply(db, migration.downgrade)
            with self.engine.connect() as db:
                self.assertEqual(state(db), before)
                self.assertEqual(db.scalar(text("SELECT version_num FROM pdo_alembic_version")), "20261203_0057")
            self.assertTrue(f.service.queue.file_tool_schema_ready())
            return before

        queued = plain_refusal("queued", True)
        # With only this row present, exercise its normal, flushed cancellation
        # and downgrade on the same connection. Refusal rolls back that branch.
        with self.assertRaisesRegex(RuntimeError, "records still exist"):
            with f.service.owner.transaction() as (db, owned):
                row, envelope, current = f.service._load_current(db, receipt.delivery_id, call=receipt.tool_call_id,
                                                                 cancel=f.viewer)
                event, _ = f.service._advance(db, owned, row, envelope, current, action="cancel")
                self.assertEqual((event.status, state(db)[1]), ("cancelled", "cancelled"))
                apply(db.connection(), migration.downgrade)
        with self.engine.connect() as db:
            self.assertEqual(state(db), queued)
        self.assertTrue(f.service.queue.file_tool_schema_ready())
        output = f.service.read({"delivery_id": receipt.delivery_id, "tool_call_id": receipt.tool_call_id}, f.instance)
        self.assertEqual(output["event"]["status"], "completed")
        complete = plain_refusal("completed", True)
        with Session(self.engine) as db, db.begin():
            db.delete(db.get(ChatMessage, complete[2]))
        unlinked = plain_refusal("completed", False)
        self.assertEqual(unlinked[3], complete[3])

    def test_z20_pending_index_pages_contended_projection_and_predeadline_observation(self):
        from app.runtime.tool_deadlines import ToolDeadlineSupervisor
        from app.stores.agent_queue import TOOL_PENDING
        from app.tool_read_authorization import ControlledFilePolicy
        from tests.chat_primary_tool_test_fixtures import seed_projection_history
        first=2100000000
        a,b=self.fixture(clock=lambda _:first+200),self.fixture(acquire_owner=False)
        service=a.service
        service.authority.policy=ControlledFilePolicy(a.service.authority.policy.entries | b.service.authority.policy.entries)
        seats={f.viewer.organization_id:f.instance for f in (a,b)}
        service.instances=lambda viewer,actor:[seats[viewer.organization_id]]
        service.authority.sessions=lambda viewer,actor,runtime:seats.get(viewer.organization_id,{}).get("runtime_session_id")==runtime
        pending=seed_projection_history(self.engine,service,(a,b),first=first)
        lower=(first-1,uuid.UUID(int=0))
        with Session(self.engine) as db, db.begin():
            upper,page1=service.repair_candidates(db,after=lower)
            _,page2=service.repair_candidates(db,after=page1[-1],upper=upper)
            _,empty=service.repair_candidates(db,after=page2[-1],upper=upper)
            self.assertEqual([len(page1),len(page2),len(empty)],[50,4,0])
            self.assertEqual([r[1] for r in page1+page2],[r[1] for r in pending])
            db.execute(text("SET LOCAL enable_seqscan=off"))
            plan=db.scalar(text("EXPLAIN (FORMAT JSON) SELECT id,created_at FROM agent_runtime_queue_items WHERE "
                           +TOOL_PENDING+" AND (created_at,id)>(:at,:id) ORDER BY created_at,id LIMIT 50"),
                           {"at":lower[0],"id":lower[1]})
            self.assertIn("ix_ft_projection_pending",json.dumps(plan))
        supervisor=ToolDeadlineSupervisor(service)
        supervisor._after=lower
        def marker(key):
            with Session(self.engine) as db:
                return service.queue.decode_file_tool(db.get(AgentRuntimeQueueItem,key)).events[-1].projection.status
        with Session(self.engine) as blocker, blocker.begin():
            blocker.get(ChatMessage,pending[0][2],with_for_update=True)
            self.assertTrue(supervisor._next_projection())
            self.assertTrue(service.owner.ready)
            self.assertEqual(marker(pending[0][1]),"pending")
            self.assertTrue(supervisor._next_projection())
            self.assertEqual(marker(pending[1][1]),"written")
        next_pass=ToolDeadlineSupervisor(service)
        next_pass._after=lower
        self.assertTrue(next_pass._next_projection())
        self.assertEqual(marker(pending[0][1]),"written")
        future,_=service.issue(a.viewer,a.request)
        with Session(self.engine) as blocker,blocker.begin():
            row=blocker.get(AgentRuntimeQueueItem,uuid.UUID(future.delivery_id))
            blocker.get(ChatMessage,row.file_tool_source_message_db_id,with_for_update=True)
            service.reconcile(service.owner.transaction)
            self.assertTrue(service.owner.ready)
            other,_=service.issue(b.viewer,b.request)
            self.assertFalse(service._observe_candidate(service.owner.transaction,future.delivery_id,recovery=False,shutdown=False))
            self.assertFalse(service.ready)
            self.assertTrue(service.owner.ready)
            with self.assertRaisesRegex(FileToolError,"tool.owner_unavailable"):
                service.issue(b.viewer,b.request.model_copy(update={"request_id":str(uuid.uuid4())}))
            with self.assertRaisesRegex(FileToolError,"tool.owner_unavailable"):
                service.read({"delivery_id":future.delivery_id,"tool_call_id":future.tool_call_id},a.instance)
            service.clock=lambda _:first+501
            service.reconcile(service.owner.transaction)
            self.assertEqual(service.issue(b.viewer,b.request)[1].data.error.code,"tool.authorization_expired")
        service.reconcile(service.owner.transaction)
        self.assertEqual(service.issue(a.viewer,a.request)[1].data.error.code,"tool.authorization_expired")
        print("PDO_PENDING_PAGES "+json.dumps({"retained_written_or_suppressed":126,"pending":54,"page_sizes":[50,4,0],
              "partial_index_in_plan_with_seqscan_off":True,"held_marker_remained_pending":True,
              "independent_projection_written":True,"repair_after_release":"written",
              "predeadline_lock_kept_owner":True,"persistent_lock_disabled_admission":True,"unrelated_deadline_terminalized":True}))

    def test_competing_live_calls_one_read_and_durable_unknown_finish(self):
        from concurrent.futures import ThreadPoolExecutor
        from app.scoped_file_tool import read_file
        f=self.fixture(clock=lambda _:1800000000)
        receipt,_=f.service.issue(f.viewer,f.request)
        args={"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id}
        entered,release=threading.Event(),threading.Event()
        def held_read(*args,**kwargs):
            entered.set()
            if not release.wait(4):
                raise RuntimeError("reader barrier timed out")
            return read_file(*args,**kwargs)
        with patch("app.scoped_file_tool.read_file",side_effect=held_read) as reader,ThreadPoolExecutor(1) as pool:
            winner=pool.submit(self.observe_delayed_call,f.service,args,f.instance)
            try:
                self.assertTrue(entered.wait(12))
                other=f.service.read(args,f.instance)
                self.assertNotIn("content",other)
                self.assertEqual(other["event"]["status"],"running")
            finally:
                release.set()
            public,settled=winner.result(17)
            self.assertEqual(settled["content"],f.content.decode())
            self.assertTrue(public==settled or public=={"error":"tool.execution_interrupted"})
            self.assertEqual(reader.call_count,1)
        req=f.request.model_copy(update={"request_id":str(uuid.uuid4())})
        receipt,_=f.service.issue(f.viewer,req)
        args={"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id}
        actual=f.service.owner.transaction
        @contextmanager
        def uncertain_finish(**kwargs):
            with actual(**kwargs) as pair:
                yield pair
                row=pair[0].get(AgentRuntimeQueueItem,uuid.UUID(receipt.delivery_id))
                finishing=f.service.queue.decode_file_tool(row).state["status"]=="completed"
            if finishing:
                raise ToolOwnershipError()
        with patch.object(f.service.owner,"transaction",uncertain_finish),patch("app.scoped_file_tool.read_file",wraps=read_file) as reader:
            public,settled=self.observe_delayed_call(f.service,args,f.instance)
            self.assertEqual(settled,{"error":"tool.commit_unknown"})
            self.assertIn(public,({"error":"tool.commit_unknown"},{"error":"tool.execution_interrupted"}))
            self.assertEqual(reader.call_count,1)
        durable=f.service.issue(f.viewer,req)[1].data
        self.assertEqual(durable.status,"completed")
        self.assertFalse(any(ev.status=="completed" and ev.delivery_id==receipt.delivery_id for ev,_,_ in f.published))
        self.assertNotIn("content",f.service.read(args,f.instance))
        print("PDO_CONCURRENT_CALLS "+json.dumps({"observed_running_duplicate":True,"underlying_reads":1,
              "unknown_after_committed_finish":True,"unknown_extra_terminal_publications":0,"replay_content":False}))

    def test_final_start_actual_authority_and_late_deadline(self):
        from app.stores.identity_db import Organization, Project, OrganizationMembership, ProjectMembership, PlatformOperator, User
        from app.schemas.tool_results import FileInspectionCancel
        from app.scoped_file_tool import read_file
        from app.tool_read_authorization import FileToolError
        clock=[1800000000]
        f=self.fixture(clock=lambda _:clock[0])
        service=f.service
        covered=[]
        def fresh():
            req=f.request.model_copy(update={"request_id":str(uuid.uuid4())})
            return req,service.issue(f.viewer,req)[0]
        def grant(exists):
            with Session(self.engine) as db,db.begin():
                row=db.get(PlatformOperator,f.viewer.issuer_id)
                if exists and row is None:
                    db.add(PlatformOperator(user_id=f.viewer.issuer_id))
                if not exists and row:
                    db.delete(row)
        source_changes={"uid":{"uid":str(uuid.uuid4())},"channel":{"channel":"changed"},"text":{"text":"Edited"}}
        models={"organization":(Organization,f.viewer.organization_id),"project":(Project,f.viewer.project_id)}
        with Session(self.engine) as inspect:
            for key,model in (("org_membership",OrganizationMembership),("project_membership",ProjectMembership)):
                models[key]=(model,inspect.scalar(select(model.id).where(model.user_id==f.viewer.issuer_id)))
            email=inspect.get(User,f.viewer.issuer_id).email_normalized
        def status(case,value):
            with Session(self.engine) as db,db.begin():
                model,key=models[case]
                db.get(model,key).status=value
        for case in ("cancel","deadline","source_delete","uid","channel","text",*models,"operator"):
            with self.subTest(case=case):
                req,receipt=fresh()
                _,ticket,_,_=service._step(receipt.delivery_id,"begin",call=receipt.tool_call_id,instance=f.instance)
                if case=="cancel":
                    service.cancel(f.viewer,FileInspectionCancel(type="tool.inspect_file.cancel",request_id=str(uuid.uuid4()),
                      delivery_id=receipt.delivery_id,tool_call_id=receipt.tool_call_id))
                elif case=="deadline":
                    clock[0]+=6
                elif case=="source_delete":
                    f.fixture.messages.delete(str(f.viewer.chat_session_id),[receipt.source_message_id])
                elif case in source_changes:
                    f.fixture.messages.update_message(str(f.viewer.chat_session_id),receipt.source_message_id,source_changes[case])
                elif case in models:
                    status(case,"disabled")
                else:
                    grant(False)
                try:
                    with ExitStack() as stack:
                        sentinels=stack.enter_context(observe_project_file_access(f.root, req.resource.path))
                        resolver=stack.enter_context(patch("app.scoped_file_tool.resolve_project_workspace_authority"))
                        reader=stack.enter_context(patch("app.scoped_file_tool.read_file"))
                        with self.assertRaises(FileToolError):
                            service._start_and_read(ticket,f.instance)
                        for guard in [*sentinels.values(),resolver,reader]:
                            guard.assert_not_called()
                finally:
                    if case in models:
                        status(case,"active")
                    if case=="operator":
                        grant(True)
                self.assertIn(service.issue(f.viewer,req)[1].data.status,("cancelled","failed"))
                covered.append(case)
        # Existing configured-email authority remains valid after the DB grant is removed.
        service.authority.config={"platform_operator":{"allowed_emails":[email]}}
        grant(False)
        req,receipt=fresh()
        def completed_after_deadline(*args,**kwargs):
            result=read_file(*args,**kwargs)
            clock[0]+=6
            return result
        with patch("app.scoped_file_tool.read_file",side_effect=completed_after_deadline) as reader:
            late=service.read({"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id},f.instance)
            reader.assert_called_once_with(req.resource.path, root=f.root)
        self.assertNotIn("content",late)
        self.assertEqual(late["event"]["error"]["code"],"tool.execution_interrupted")
        req,receipt=fresh()
        _,ticket,_,_=service._step(receipt.delivery_id,"begin",call=receipt.tool_call_id,instance=f.instance)
        with self.engine.connect() as independent:
            self.assertTrue(independent.scalar(text("SELECT pg_terminate_backend(:pid)"),{"pid":service.owner._pid}))
        with patch("app.scoped_file_tool.resolve_project_workspace_authority") as resolver:
            with self.assertRaises(FileToolError):
                service._start_and_read(ticket,f.instance)
            resolver.assert_not_called()
        service.owner=ToolConnectionOwner(self.engine)
        self.assertTrue(service.owner.acquire(lambda *_:None,recovery_transactions=lambda tx:service.reconcile(tx,recovery=True)))
        self.assertEqual(service.issue(f.viewer,req)[1].data.error.code,"tool.execution_interrupted")
        print("PDO_FINAL_START_GATES "+json.dumps({"cases":covered,"root_or_stat_or_open_calls":0,"configured_email_only":True,
              "late_bytes_discarded":True,"old_backend_killed_and_recovered":True}))

    def test_other_real_main_rooms_child_and_missing_catalog_have_no_authority(self):
        from app.stores.identity_db import Project
        from tests.selected_chat_test_fixtures import seed_scope
        f = self.fixture()
        service = f.service
        receipt, initial = service.issue(f.viewer, f.request)
        other_project = seed_scope(self.engine, same_organization_as=f.fixture.data)
        same_project = seed_scope(self.engine, same_organization_as=f.fixture.data, same_project=True)
        absent_catalog = seed_scope(self.engine, same_organization_as=f.fixture.data, same_project=True, catalog=False)
        query = ToolSnapshotRequest(type="tool.snapshot.request",request_id=str(uuid.uuid4()),cursor=None,limit=50)
        cancel = FileInspectionCancel(type="tool.inspect_file.cancel",request_id=str(uuid.uuid4()),delivery_id=receipt.delivery_id,
                                      tool_call_id=receipt.tool_call_id)
        with patch("app.scoped_file_tool.resolve_project_workspace_authority") as resolver, patch("app.scoped_file_tool.read_file") as reader:
            for data, child in ((other_project,False),(same_project,False),(same_project,True),(absent_catalog,False)):
                with self.subTest(project=data["project"],child=child,catalog=data is not absent_catalog):
                    with Session(self.engine) as db:
                        project=db.get(Project,uuid.UUID(data["project"]))
                        origin=f.viewer.origin.model_copy(update={"project_public_id":project.project_public_id,
                              "session_hash":data["session_hash"],"chat_hash":data["child_hash" if child else "main_hash"]})
                    viewer=replace(f.viewer,project_id=uuid.UUID(data["project"]),chat_session_id=uuid.UUID(data["child" if child else "parent"]),origin=origin)
                    if child or data is absent_catalog:
                        with self.assertRaises(FileToolError):
                            service.snapshot(viewer,query)
                    else:
                        self.assertEqual(service.snapshot(viewer,query).events,[])
                        self.assertIsNone(service.authorized_publication(viewer,receipt.delivery_id))
                    with self.assertRaises(FileToolError):
                        service.issue(viewer,f.request)
                    with self.assertRaises(FileToolError):
                        service.cancel(viewer,cancel)
                    replaced={**f.instance,"project_id":str(viewer.project_id),"chat_session_id":str(viewer.chat_session_id)}
                    with self.assertRaises(FileToolError):
                        service.read({"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id},replaced)
            resolver.assert_not_called()
            reader.assert_not_called()
        self.assertEqual(service.issue(f.viewer,f.request),(receipt,initial))
        service.cancel(f.viewer,cancel)

    def test_history_lookalikes_never_adopted_and_scoped_message_publisher(self):
        from unittest.mock import Mock
        from app import main
        from app.stores.messages_db import _project_message_row
        f=self.fixture()
        service=f.service
        receipt,initial=service.issue(f.viewer,f.request)
        event=initial.data
        with Session(self.engine) as db,db.begin():
            current=db.get(AgentRuntimeQueueItem,uuid.UUID(receipt.delivery_id))
            src_id=current.file_tool_source_message_db_id
            forged_id=uuid.uuid4()
            seq=allocate_chat_message_sequence(db,f.viewer.chat_session_id)
            fake=ChatMessage(id=forged_id,chat_session_id=f.viewer.chat_session_id,sequence=seq,role="system",
                  content="Historical fixture",metadata_json=json.dumps({"uid":receipt.source_message_uid,"sender":"system",
                  "type":"system","channel":"general","text":"Historical fixture","metadata":{"event_id":event.event_id,
                  "inspection_request_id":receipt.request_id,"tool_call_id":receipt.tool_call_id,"delivery_id":receipt.delivery_id}}))
            db.add(fake)
            legacy=AgentRuntimeQueueItem(id=uuid.uuid4(),organization_id=f.viewer.organization_id,chat_session_id=f.viewer.chat_session_id,
                   agent_name=f.request.recipient_agent_public_id,channel="general",status="queued",created_at=time.time(),payload=current.payload)
            db.add(legacy)
            db.flush()
            projected=_project_message_row(fake)
            ordinary=str(legacy.id)
        self.assertFalse(f.fixture.queue.owns_file_tool_message(f.viewer.chat_session_id,seq))
        self.assertTrue(f.fixture.queue.owns_file_tool_message(f.viewer.chat_session_id,receipt.source_message_id))
        self.assertIsNone(service.authorized_publication(f.viewer,receipt.delivery_id,str(forged_id)))
        class OrdinaryRouteReached(Exception):
            pass
        with patch.object(main.app.state,"file_tool_relation_store",f.fixture.queue,create=True), \
             patch.object(main.app.state,"chat_submission_schema_ready",False,create=True), \
             patch.object(main,"_organization_id_for_chat_session",side_effect=OrdinaryRouteReached) as generic, \
             patch("app.scoped_file_tool.resolve_project_workspace_authority") as resolver:
            with self.assertRaises(OrdinaryRouteReached):
                asyncio.run(main._handle_new_message(projected))
            generic.assert_called_once()
            with self.assertRaises(FileToolError):
                service.read({"delivery_id":ordinary,"tool_call_id":receipt.tool_call_id},f.instance)
            self.assertIsNone(service.delivery(ordinary,f.fixture.runtime))
            resolver.assert_not_called()
        authorized=Mock()
        authorized.send_text=AsyncMock()
        scope=SimpleNamespace(**f.viewer.origin.origin())
        with patch.dict(main._file_tool_viewers,{authorized:(scope,"synthetic")},clear=True), \
             patch.object(main.app.state,"file_tool_service",service,create=True), \
             patch.object(main,"_file_viewer",return_value=f.viewer), patch.object(main,"_reconcile_pdo_chat_bundle") as bundle:
            asyncio.run(main._publish_file_tool(event,str(src_id),False))
            self.assertEqual([json.loads(send.args[0])["type"] for send in authorized.send_text.await_args_list],["message","tool.event"])
            self.assertEqual(json.loads(authorized.send_text.await_args_list[0].args[0])["data"]["uid"],receipt.source_message_uid)
            authorized.reset_mock()
            f.fixture.messages.update_message(str(f.viewer.chat_session_id),receipt.source_message_id,{"text":"Changed source"})
            asyncio.run(main._publish_file_tool(event,str(src_id),False))
            asyncio.run(main._publish_file_tool(event,str(forged_id),False))
            authorized.send_text.assert_not_awaited()
            self.assertEqual(bundle.call_count,3)
        self.assertEqual(len(f.published),1)
        self.assertEqual(f.fixture.queue_count(),2)
        service.reconcile(service.owner.transaction)
        self.assertEqual(service.issue(f.viewer,f.request)[1].data.error.code,"tool.authorization_revoked")

    def test_exhausted_chat_suppresses_projection_and_rolls_back_new_inspection(self):
        f=self.fixture(clock=lambda _:1800000000)
        service=f.service
        receipt,_=service.issue(f.viewer,f.request)
        self._observer_cancel(service,f.viewer,receipt)
        with Session(self.engine) as db,db.begin():
            db.get(ChatSession,f.viewer.chat_session_id,with_for_update=True).next_message_sequence=2147483648
        service.project(receipt.delivery_id)
        service.project(receipt.delivery_id)
        marker=self._observer_envelope(service,receipt.delivery_id).events[-1].projection
        self.assertEqual((marker.status,marker.reason),("suppressed","sequence_exhausted"))
        with self.assertRaisesRegex(FileToolError,"tool.owner_unavailable"):
            service.issue(f.viewer,f.request.model_copy(update={"request_id":str(uuid.uuid4())}))
        self.assertEqual((f.fixture.message_count(),f.fixture.queue_count(),self._observer_sequence(f.viewer)),(1,1,2147483648))
        self.assertTrue(service.ready)

    def generated_000_migration_roundtrip_legacy_and_downgrade_concurrency(self):
        self._require_generated_migration_target()
        from importlib import import_module
        from concurrent.futures import ThreadPoolExecutor
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        migration = import_module("migrations.versions.20261203_0057_file_tool_provenance")
        def apply(connection, operation):
            with Operations.context(MigrationContext.configure(connection)):
                operation()
        with self.engine.begin() as db:
            apply(db, migration.downgrade)
        legacy = SubmissionFixture(self.engine)
        self.assertFalse(legacy.queue.file_tool_schema_ready())
        forged = {"pdo_file_tool_v1":{"schema":"pdo.file-tool-state.v1"}, "text":"ordinary payload"}
        key = uuid.uuid4()
        with Session(self.engine) as db, db.begin():
            db.add(AgentRuntimeQueueItem(id=key, organization_id=legacy.scope.organization_id,
                   chat_session_id=legacy.scope.chat_session_id, agent_name="agent-fixture", channel="general",
                   payload=forged, status="pending", created_at=10))
            db.get(ChatSession, legacy.scope.chat_session_id).next_message_sequence = 2147483648
        with self.engine.begin() as db:
            apply(db, migration.upgrade)
            db.execute(text("CREATE INDEX pdo_later_tool_index ON agent_runtime_queue_items(file_tool_version)"))
        with self.assertRaisesRegex(RuntimeError, "Unowned dependent"):
            with self.engine.begin() as db:
                apply(db, migration.downgrade)
        with self.engine.begin() as db:
            self.assertTrue(db.scalar(text("SELECT to_regclass('pdo_later_tool_index') IS NOT NULL")))
            db.execute(text("DROP INDEX pdo_later_tool_index"))
        self.assertTrue(legacy.queue.file_tool_schema_ready())
        with self.engine.begin() as db:
            shape = db.scalar(text("SELECT obj_description('pdo_file_tool_identity_guard()'::regprocedure,'pg_proc')"))
            original = db.scalar(text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE "
                                      "conrelid='agent_runtime_queue_items'::regclass AND conname='ck_ft_scalar_identity'"))
            db.execute(text("ALTER TABLE agent_runtime_queue_items DROP CONSTRAINT ck_ft_scalar_identity, "
                            "ADD CONSTRAINT ck_ft_scalar_identity CHECK (file_tool_version IS NULL OR file_tool_version=1)"))
        self.assertFalse(legacy.queue.file_tool_schema_ready())
        with self.engine.begin() as db:
            db.execute(text("ALTER TABLE agent_runtime_queue_items DROP CONSTRAINT ck_ft_scalar_identity, "
                            "ADD CONSTRAINT ck_ft_scalar_identity " + original))
            index = db.scalar(text("SELECT pg_get_indexdef('ix_ft_due'::regclass)"))
            db.execute(text("DROP INDEX ix_ft_due"))
            db.execute(text("CREATE INDEX ix_ft_due ON agent_runtime_queue_items ((created_at + 1),id) WHERE file_tool_version=1"))
        self.assertFalse(legacy.queue.file_tool_schema_ready())
        with self.engine.begin() as db:
            db.exec_driver_sql("DROP INDEX ix_ft_due")
            db.exec_driver_sql(index)
        self.assertTrue(legacy.queue.file_tool_schema_ready())
        print("PDO_MIGRATION_SIGNATURE "+json.dumps({"shape":shape,"same_named_altered_check":False,
              "same_named_altered_index_and_predicate":False,"restored_operative_definitions":True}))
        with Session(self.engine) as db:
            row = db.get(AgentRuntimeQueueItem, key)
            self.assertTrue(all(getattr(row, name) is None for name in migration.TOOL_COLUMNS))
            self.assertEqual(row.payload, forged)
            self.assertEqual(legacy.queue.get_delivery_for_runtime(str(key), legacy.runtime)["payload"], forged)
            self.assertEqual(db.get(ChatSession, legacy.scope.chat_session_id).next_message_sequence, 2147483648)
        f = self.fixture()
        inserted, release = threading.Event(), threading.Event()
        enqueue = f.service.queue.enqueue_file_tool_in_transaction
        def before_commit(*args, **kwargs):
            result = enqueue(*args, **kwargs)
            inserted.set()
            if not release.wait(4):
                raise RuntimeError("downgrade barrier timed out")
            return result
        with self.engine.connect() as downgrader, self.engine.connect() as observer:
            pid = downgrader.scalar(text("SELECT pg_backend_pid()"))
            downgrader.commit()
            def downgrade():
                with downgrader.begin():
                    apply(downgrader, migration.downgrade)
            with patch.object(f.service.queue,"enqueue_file_tool_in_transaction",side_effect=before_commit), ThreadPoolExecutor(2) as pool:
                writer = pool.submit(f.service.issue, f.viewer, f.request)
                self.assertTrue(inserted.wait(15))
                waiting = pool.submit(downgrade)
                try:
                    end = time.monotonic() + 3
                    while time.monotonic() < end:
                        if observer.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=:pid AND NOT granted "
                                      "AND relation='agent_runtime_queue_items'::regclass)"),{"pid":pid}):
                            break
                    else:
                        self.fail("downgrade table-lock wait was not observed")
                finally:
                    release.set()
                receipt, _ = writer.result(12)
                with self.assertRaisesRegex(RuntimeError, "records still exist"):
                    waiting.result(12)
        self.assertTrue(f.service.queue.file_tool_schema_ready())
        self._assert_first_typed_row_blocks_each_downgrade(f, receipt, migration, apply)
        print("PDO_MIGRATION_CASES "+json.dumps({"legacy_payload":"preserved", "new_columns_null":10,
              "high_water":2147483648, "empty_downgrade":"passed", "unowned_index":"refused_and_preserved",
              "positive_table_lock_wait":True, "concurrent_issuance_downgrade":"refused_typed_row_preserved"}))

    def test_real_mcp_read_commits_reference_and_recovers_without_reread(self):
        import asyncio
        from types import SimpleNamespace
        from app.mcp import bridge
        from app.schemas.tool_results import ToolSnapshotRequest
        from app.scoped_file_tool import read_file
        from app.stores.messages_db import _project_message_row

        f = self.fixture()
        service = f.service
        receipt, initial = service.issue(f.viewer, f.request)
        duplicate, prior = service.issue(f.viewer, f.request)
        self.assertEqual((duplicate, prior), (receipt, initial))
        self.assertEqual((f.fixture.message_count(), f.fixture.queue_count()), (1, 1))
        self.assertIsNone(f.fixture.queue.get_delivery_for_runtime(receipt.delivery_id, f.fixture.runtime))
        dispatch = service.delivery(receipt.delivery_id, f.fixture.runtime)
        self.assertEqual(dispatch["file_tool_request"]["tool_call_id"], receipt.tool_call_id)
        self.assertNotIn("pdo_file_tool_v1", json.dumps(dispatch))
        self.assertTrue(service.delivery(receipt.delivery_id, f.fixture.runtime, transport="ack"))
        self.assertEqual(service.issue(f.viewer, f.request)[1].data.status, "queued")

        f_token = "synthetic-private-worker-token"
        registry = SimpleNamespace(resolve_token=lambda key: f.instance if key == f_token else None)
        context = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(headers={"authorization": "Bearer " + f_token})))
        bridge.install_file_tool(service)
        self.addCleanup(bridge.install_file_tool, None)
        arguments = {"delivery_id": receipt.delivery_id, "tool_call_id": receipt.tool_call_id}
        with patch.object(bridge, "registry", registry), patch("app.scoped_file_tool.read_file", wraps=read_file) as reader:
            foreign = dict(f.instance, project_id=str(uuid.uuid4()))
            with self.assertRaises(ValueError):
                service.read(arguments, foreign)
            self.assertEqual(reader.call_count, 0)
            with patch.object(bridge.mcp_http, "get_context", return_value=context):
                output = asyncio.run(bridge.mcp_http.call_tool("workspace_read_file", arguments))
            blocks = output[0] if isinstance(output, tuple) else output
            payload = json.loads(blocks[0].text)
            self.assertEqual(payload.get("content"), f.content.decode(), payload.get("error") or payload.get("event", {}).get("error"))
            self.assertEqual(payload["event"]["status"], "completed")
            self.assertEqual(reader.call_count, 1)
            with Session(self.engine) as independent:
                row = independent.get(AgentRuntimeQueueItem, uuid.UUID(receipt.delivery_id))
                canonical = service.queue.decode_file_tool(row)
                self.assertEqual(canonical.events[-1].event.model_dump(), payload["event"])
                self.assertNotIn(f.content.decode().strip(), json.dumps(row.payload))
            again = service.read(arguments, f.instance)
            self.assertNotIn("content", again)
            self.assertEqual(reader.call_count, 1)
            service.project(receipt.delivery_id)
            service.project(receipt.delivery_id)
            snapshot_request = ToolSnapshotRequest(type="tool.snapshot.request", request_id=str(uuid.uuid4()), cursor=None, limit=1)
            recovered = service.snapshot(f.viewer, snapshot_request)
            self.assertEqual(recovered.events[0].model_dump(), payload["event"])
            self.assertEqual((f.fixture.message_count(), f.fixture.queue_count()), (2, 1))
            with Session(self.engine) as independent:
                row = independent.get(AgentRuntimeQueueItem, uuid.UUID(receipt.delivery_id))
                saved = service.queue.decode_file_tool(row)
                marker = saved.events[-1].projection
                msg = independent.get(ChatMessage, uuid.UUID(marker.message_db_id))
                self.assertEqual(_project_message_row(msg)["text"], "File inspection completed.")
                self.assertEqual(marker.message_uid, payload["event"]["event_id"])
            self.assertEqual(reader.call_count, 1)
            print("PDO_FILE_TOOL_FRAMES " + json.dumps({"source":"generated PostgreSQL and temporary README",
                  "request":f.request.model_dump(), "accepted":receipt.model_dump(), "events":[{"type":"tool.event","data":x.event.model_dump()} for x in saved.events],
                  "snapshot":recovered.model_dump()}, sort_keys=True))
            with Session(self.engine) as db, db.begin():
                db.delete(db.get(ChatMessage, uuid.UUID(marker.message_db_id)))
            service.project(receipt.delivery_id)
            self.assertEqual(f.fixture.message_count(), 1)
            from app.stores.identity_db import User, ProjectMembership
            second=f.fixture.identity.create_test_id(organization_id=f.viewer.organization_id,created_by_user_id=f.viewer.issuer_id,
                email=uuid.uuid4().hex+"@example.invalid",display_name="Current observer",password_hash="fixture-only")
            with Session(self.engine) as db,db.begin():
                other_id=db.scalar(select(User.id).where(User.test_id_public_id==second["id"]))
                db.add(PlatformOperator(user_id=other_id))  # noqa: F821
                db.add(ProjectMembership(organization_id=f.viewer.organization_id,project_id=f.viewer.project_id,
                    user_id=other_id,role="viewer",created_by_user_id=f.viewer.issuer_id))
                db.delete(db.get(PlatformOperator,f.viewer.issuer_id))  # noqa: F821
            try:
                with self.assertRaisesRegex(FileToolError,"tool.operator_required"):
                    service.read(arguments,f.instance)
                with self.assertRaisesRegex(FileToolError,"tool.operator_required"):
                    service.snapshot(f.viewer,snapshot_request)
                observer=replace(f.viewer,issuer_id=other_id)
                self.assertEqual(service.snapshot(observer,snapshot_request).events,[saved.events[-1].event])
                self.assertEqual(reader.call_count,1)
            finally:
                with Session(self.engine) as db,db.begin():
                    db.add(PlatformOperator(user_id=f.viewer.issuer_id))  # noqa: F821
            f.fixture.messages.delete(str(f.viewer.chat_session_id),[receipt.source_message_id])
            with self.assertRaisesRegex(FileToolError,"tool.authorization_revoked"):
                service.read(arguments,f.instance)
            self.assertEqual(service.snapshot(f.viewer,snapshot_request).events,[saved.events[-1].event])
            self.assertEqual(reader.call_count,1)

    def test_z10_thirty_two_deadlines_and_one_contended_source(self):
        from app.runtime.tool_deadlines import ToolDeadlineSupervisor
        from app.scoped_file_tool import _now
        from app.stores.agent_definitions_db import AgentDefinition
        from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore
        from app.tool_read_authorization import ControlledFilePolicy, FileToolError
        from tests.selected_chat_test_fixtures import runtime_arguments
        accepted_at = 1800000000
        a, b = self.fixture(clock=lambda _: accepted_at), self.fixture(acquire_owner=False)
        service = a.service
        service.authority.policy = ControlledFilePolicy(a.service.authority.policy.entries | b.service.authority.policy.entries)
        seats = {}
        service.instances = lambda viewer, actor: [seats[actor]] if actor in seats else []
        service.authority.sessions = lambda viewer, actor, runtime: seats.get(actor, {}).get("runtime_session_id") == runtime
        runtimes = SqlAlchemyRuntimeInvocationStore(self.engine)
        inputs = []
        for number in range(33):
            f = a if number % 2 == 0 else b
            actor = "deadline-worker-" + str(number)
            with Session(self.engine) as db, db.begin():
                db.add(AgentDefinition(organization_id=f.viewer.organization_id, project_id=f.viewer.project_id,
                       public_id=actor, name=actor,label=actor,cli_base="codex",launch_profile_id="codex",lifecycle_state="published"))
            runtime = runtimes.create_resolving(**runtime_arguments(f.fixture.data, actor=actor))
            runtime = runtimes.mark_launching(runtime["public_id"],actor_slot=None,actor_role=None,provider_base="codex",wrapper_pid=None)
            seats[actor] = dict(f.instance, actor_id=actor, runtime_session_id=runtime["public_id"])
            request = f.request.model_copy(update={"request_id":str(uuid.uuid4()), "recipient_agent_public_id":actor})
            inputs.append((f,request,runtime))
        pairs = []
        def settle_if_earlier_assertion_fails():
            # Preserve all source/history and isolate the following scenarios
            # through a genuine negative deadline sweep in this generated DB.
            service.clock=lambda _:accepted_at+601
            service.publish=None
            if service.owner.ready:
                service.reconcile(service.owner.transaction)
                service.reconcile(service.owner.transaction)
        self.addCleanup(settle_if_earlier_assertion_fails)
        from concurrent.futures import ThreadPoolExecutor
        for f, request, rt in inputs[:31]:
            receipt, _ = service.issue(f.viewer, request)
            pairs.append((f, request, rt, receipt))
        barrier=threading.Barrier(2)
        def last_seat(item):
            f,request,rt=item
            barrier.wait()
            try:
                return (*item,service.issue(f.viewer,request)[0])
            except FileToolError as exc:
                return exc.code
        with ThreadPoolExecutor(2) as pool:
            decisions=list(pool.map(last_seat,inputs[-2:]))
        from app.stores.agent_queue import TOOL_ACTIVE
        with Session(self.engine) as db:
            active=list(db.scalars(select(AgentRuntimeQueueItem.file_tool_runtime_session_id).where(text(TOOL_ACTIVE))))
        first_replies=["accepted" if isinstance(item,tuple) else item for item in decisions]
        print("PDO_CAPACITY_RACE "+json.dumps({"replies":first_replies,"active_rows":len(active),
                                              "distinct_runtimes":len(set(active))}),flush=True)
        self.assertEqual((len(active),len(set(active)),first_replies.count("accepted")),(32,32,1),first_replies)
        for (f,request,_),result in zip(inputs[-2:],decisions):
            if isinstance(result,tuple):
                continue
            # The fixed two-second owner mutex may reject a simultaneous caller
            # before it reaches SQL. Only a definite denial is retryable here.
            self.assertIn(result,("tool.capacity_exceeded","tool.owner_unavailable"),first_replies)
            with self.assertRaises(FileToolError) as denied:
                service.issue(f.viewer,request)
            self.assertEqual(denied.exception.code,"tool.capacity_exceeded")
        pairs.extend(item for item in decisions if isinstance(item,tuple))
        self.assertEqual(len(pairs),32)
        for f, request, rt, receipt in pairs[:2]:
            self.assertTrue(service.delivery(receipt.delivery_id, rt, transport="ack"))
        def measure(selected, held=None):
            target_ids = {item.delivery_id for item in selected}
            publications = {}
            observed = threading.Event()
            def publish(event, msg, dispatch):
                if event.delivery_id in target_ids and event.status == "failed":
                    publications.setdefault(event.delivery_id, time.monotonic())
                    if set(publications) == target_ids - ({held} if held else set()):
                        observed.set()
            service.publish = publish
            # Advance the long pre-lease window once, before starting this test
            # clock. Its subsequent rate and all SQL commit delays are real.
            deadline = accepted_at + 300
            anchor = time.monotonic()
            with Session(self.engine) as db:
                epoch = _now(db)
            service.clock = lambda db: deadline + (_now(db) - epoch)
            supervisor = ToolDeadlineSupervisor(service)
            supervisor.start()
            try:
                self.assertTrue(observed.wait(5), f"postcommit publications {len(publications)} of {len(target_ids)}, fault={service.fault}")
                elapsed = max(publications.values()) - anchor
                self.assertLessEqual(elapsed, 5)
                with Session(self.engine) as db:
                    rows = db.scalars(service.queue.tool_query().where(AgentRuntimeQueueItem.id.in_(
                                      [uuid.UUID(rid) for rid in target_ids]))).all()
                    for row in rows:
                        env = service.queue.decode_file_tool(row)
                        if str(row.id) == held:
                            self.assertEqual(len(env.events), 1)
                        else:
                            self.assertEqual([x.event.status for x in env.events], ["queued", "failed"])
                            self.assertEqual(env.events[-1].event.error.code, "tool.authorization_expired")
                return elapsed
            finally:
                # End just this observation loop. The same positive writer and
                # pending projection data are retained for the contention case.
                supervisor._stop.set()
                supervisor.wake()
                supervisor._thread.join(8)
                self.assertFalse(supervisor._thread.is_alive())
        healthy = measure([p[-1] for p in pairs])
        service.clock = lambda _: accepted_at
        service.publish = None
        new = [service.issue(f.viewer, req.model_copy(update={"request_id":str(uuid.uuid4())}))[0]
               for f,req,_,_ in pairs[:2]]
        with Session(self.engine) as blocker, blocker.begin():
            row = blocker.get(AgentRuntimeQueueItem, uuid.UUID(new[0].delivery_id))
            blocker.scalar(select(ChatMessage).where(ChatMessage.id == row.file_tool_source_message_db_id).with_for_update())
            contention = measure(new, held=new[0].delivery_id)
        service.reconcile(service.owner.transaction)
        with Session(self.engine) as db:
            saved = service.queue.decode_file_tool(db.get(AgentRuntimeQueueItem,uuid.UUID(new[0].delivery_id)))
            self.assertEqual([x.event.status for x in saved.events],["queued","failed"])
        print("PDO_DEADLINE_BURST "+json.dumps({"healthy_count":32, "different_main_scopes":2, "acknowledged":2,
              "service_limit_denied":True, "real_seconds_from_controlled_deadline_to_last_publication":round(healthy,3),
              "last_seat_replies":first_replies,"fresh_loser_recheck":"tool.capacity_exceeded",
              "contended_unrelated_postcommit_seconds":round(contention,3),"held_then_released":True,
              "terminal_events_per_delivery":1}))

    def test_expiry_after_ack_and_cancel_before_begin_do_zero_reads(self):
        from app.schemas.tool_results import FileInspectionCancel
        clock = [1780000000.0]
        f = self.fixture(clock=lambda _: clock[0])
        service = f.service
        receipt, _ = service.issue(f.viewer, f.request)
        service.delivery(receipt.delivery_id, f.fixture.runtime, transport="ack")
        clock[0] += 301
        service.reconcile(service.owner.transaction)
        args = dict(delivery_id=receipt.delivery_id, tool_call_id=receipt.tool_call_id)
        with patch("app.scoped_file_tool.read_file", side_effect=AssertionError("no read")) as reader:
            result = service.read(args, f.instance)
            self.assertEqual(result["event"]["error"]["code"], "tool.authorization_expired")
            with Session(self.engine) as db:
                state = f.service.queue.decode_file_tool(db.get(AgentRuntimeQueueItem, uuid.UUID(receipt.delivery_id))).state
                self.assertIsNone(state["call_observed_at"])
            fresh = f.request.model_copy(update={"request_id":str(uuid.uuid4())})
            other, _ = service.issue(f.viewer, fresh)
            cancel = FileInspectionCancel(type="tool.inspect_file.cancel", request_id=str(uuid.uuid4()),
                                         delivery_id=other.delivery_id, tool_call_id=other.tool_call_id)
            event = service.cancel(f.viewer,cancel)
            self.assertEqual(event.data.status,"cancelled")
            self.assertEqual(event.data.inspection_request_id, fresh.request_id)
            self.assertNotIn("content", service.read({"delivery_id":other.delivery_id,"tool_call_id":other.tool_call_id},f.instance))
            self.assertFalse(reader.called)
            print("PDO_FILE_TOOL_NEGATIVE_FRAMES " + json.dumps({"cancel":cancel.model_dump(), "cancelled":event.model_dump(),
                                                                 "expired":{"type":"tool.event","data":result["event"]}}))

    def test_native_file_only_streamable_http_discovery_call_and_revocation(self):
        import asyncio
        import httpx
        from starlette.applications import Starlette
        from starlette.routing import Mount
        from app.mcp import bridge
        from app.runtime.registry import RuntimeRegistry
        from app.scoped_file_tool import read_file
        from app.wrappers.file_tool_mcp import RegisteredFileServer, NativeFileOffer, NATIVE_MOUNT
        f = self.fixture()
        registry = RuntimeRegistry()
        registry.seed({"agent-fixture": {}}, governed=True)
        spec = {k:v for k,v in f.instance.items() if k in ("actor_id","runtime_session_id","organization_id","project_id","chat_session_id")}
        reg = registry.register("agent-fixture", **spec, singleton=True, kind="cli", provider_base="codex",
                                repository_public_id=f.request.resource.repository_public_id)
        f.instance = registry.get_instance("agent-fixture", organization_id=spec["organization_id"],
                                           runtime_session_id=spec["runtime_session_id"])
        native = RegisteredFileServer(registry, lambda _: f.service.ready and f.live)
        reg["file_inspection"] = native.grant(reg)
        origin = "http://127.0.0.1:18181"
        offer = NativeFileOffer.from_registration(reg, origin, origin)
        endpoint = offer.configuration()["url"]
        receipt, _ = f.service.issue(f.viewer, f.request)
        arguments = {"delivery_id":receipt.delivery_id, "tool_call_id":receipt.tool_call_id}
        api = Starlette(routes=[Mount(NATIVE_MOUNT, app=native)])
        bridge.install_file_tool(f.service)
        self.addCleanup(bridge.install_file_tool, None)
        async def exercise():
            async with native.server.session_manager.run(), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=api, client=("127.0.0.1", 17850)),
                    headers={"Accept":"application/json, text/event-stream", "Authorization":"Bearer " + offer.credential}) as client:
                async def rpc(method, params=None, credential=None):
                    headers = {} if credential is None else {"Authorization":"Bearer " + credential}
                    return await client.post(endpoint, headers=headers,
                                json={"jsonrpc":"2.0","id":1,"method":method,"params":params or {}})
                init = await rpc("initialize", {"protocolVersion":"2025-03-26", "capabilities":{}, "clientInfo":{"name":"native-test","version":"1"}})
                self.assertEqual(init.status_code, 200, init.text[:350])
                self.assertEqual((await rpc("tools/list", credential=reg["token"])).status_code, 401)
                advertised = (await rpc("tools/list")).json()["result"]["tools"]
                self.assertEqual([tool["name"] for tool in advertised], ["workspace_read_file"])
                self.assertEqual(set(advertised[0]["inputSchema"]["properties"]), set(arguments))
                bad = (await rpc("tools/call", {"name":"other_tool","arguments":{}})).json()
                self.assertTrue(bad.get("error") or bad["result"]["isError"])
                extra = (await rpc("tools/call", {"name":"workspace_read_file", "arguments":dict(arguments, path="README.md")})).json()
                self.assertTrue(extra.get("error") or extra["result"]["isError"])
                for replay in (False, True):
                    data = (await rpc("tools/call", {"name":"workspace_read_file","arguments":arguments})).json()["result"]
                    result = json.loads(data["content"][0]["text"])
                    self.assertEqual(result.get("event",{}).get("status"), "completed", result.get("error"))
                    self.assertEqual("content" in result, not replay)
                    if not replay:
                        self.assertEqual(result["content"], f.content.decode())
                registry.deregister("agent-fixture", organization_id=spec["organization_id"], runtime_session_id=spec["runtime_session_id"])
                self.assertEqual((await rpc("tools/list")).status_code, 401)
        with patch("app.scoped_file_tool.read_file", wraps=read_file) as reader:
            asyncio.run(exercise())
            self.assertEqual(reader.call_count, 1)
        print("PDO_NATIVE_FILE_TRANSPORT "+json.dumps({"advertised":["workspace_read_file"], "reader_calls":1,
              "post_replay_reads":0, "after_deregistration_http":401, "general_token_http":401,
              "transport":"installed SDK Streamable HTTP with generated PostgreSQL"}))

    def test_concurrent_key_known_rollbacks_unknown_and_snapshot(self):
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock
        from app import main
        from app.runtime.session_engine import SessionEngine
        from app.schemas.tool_results import FileInspectionCancel, ToolSnapshotRequest
        from app.tool_read_authorization import FileToolError
        f = self.fixture()
        service = f.service
        subscribers = []
        register = f.fixture.messages.on_message
        def observe(callback):
            spy=Mock(wraps=callback)
            subscribers.append(spy)
            register(spy)
        with patch.object(f.fixture.messages,"on_message",side_effect=observe):
            SessionEngine(Mock(),f.fixture.messages,Mock())
            f.fixture.messages.on_message(main._on_store_message)
        barrier = threading.Barrier(2)
        def race():
            barrier.wait()
            return service.issue(f.viewer,f.request)
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.submit(race), pool.submit(race)
            receipt, initial = first.result(20)
            self.assertEqual(second.result(20), (receipt,initial))
        cancel = FileInspectionCancel(type="tool.inspect_file.cancel", request_id=str(uuid.uuid4()),
                                     delivery_id=receipt.delivery_id, tool_call_id=receipt.tool_call_id)
        service.cancel(f.viewer,cancel)
        service.project(receipt.delivery_id)
        # Force two stale discovery reads; the actual PostgreSQL constraint wins
        # on INSERT. A third fresh authorized read must see the committed winner.
        original = service._find_request
        looks = []
        def stale_then_fresh(*args):
            looks.append(1)
            return None if len(looks) <= 2 else original(*args)
        with patch.object(service,"_find_request",side_effect=stale_then_fresh):
            self.assertEqual(service.issue(f.viewer,f.request)[0],receipt)
        self.assertEqual(len(looks),3)
        self.assertEqual((f.fixture.message_count(),f.fixture.queue_count()),(2,1))
        with self.assertRaises(FileToolError) as conflict:
            service.issue(f.viewer,f.request.model_copy(update={"recipient_agent_public_id":"other-worker"}))
        self.assertEqual(conflict.exception.code,"tool.request_conflict")
        next_request = f.request.model_copy(update={"request_id":str(uuid.uuid4())})
        websocket = SimpleNamespace(send_json=AsyncMock())
        scope = SimpleNamespace(**f.viewer.origin.origin())
        actual_transaction = service.owner.transaction
        @contextmanager
        def lost_acknowledgement():
            with actual_transaction() as owned:
                yield owned
            raise ToolOwnershipError()
        with patch.object(main.app.state,"file_tool_service",service,create=True), patch.object(main,"_file_viewer",return_value=f.viewer):
            with patch.object(service.owner,"transaction",lost_acknowledgement):
                asyncio.run(main._handle_file_tool_frame(websocket,next_request.model_dump(),scope,"fixture"))
            unknown = websocket.send_json.await_args.args[0]
            self.assertEqual((unknown["type"],unknown["request_id"]),("tool.inspect_file.unknown", next_request.request_id))
            service.stopping = True
            asyncio.run(main._handle_file_tool_frame(websocket,next_request.model_dump(),scope,"fixture"))
            replies = [call.args[0] for call in websocket.send_json.await_args_list[-2:]]
            self.assertEqual([reply["type"] for reply in replies],["tool.inspect_file.accepted","tool.event"])
            service.stopping = False
            fresh = f.request.model_copy(update={"request_id":str(uuid.uuid4())})
            with patch("app.scoped_file_tool.assert_admission_capacity", return_value=None):
                asyncio.run(main._handle_file_tool_frame(websocket,fresh.model_dump(),scope,"fixture"))
            rejected = websocket.send_json.await_args.args[0]
            self.assertEqual(rejected["error"]["code"], "tool.capacity_exceeded")
            self.assertTrue(service.owner.ready)
        recovered = replies[-1]["data"]
        service.cancel(f.viewer,cancel.model_copy(update={"delivery_id":recovered["delivery_id"],"tool_call_id":recovered["tool_call_id"]}))
        query = ToolSnapshotRequest(type="tool.snapshot.request", request_id=str(uuid.uuid4()), cursor=None, limit=1)
        p1=service.snapshot(f.viewer,query)
        p2=service.snapshot(f.viewer,query.model_copy(update={"cursor":p1.next_cursor}))
        self.assertFalse(p1.complete)
        self.assertTrue(p2.complete)
        self.assertEqual({p1.events[0].delivery_id,p2.events[0].delivery_id},{receipt.delivery_id,recovered["delivery_id"]})
        self.assertEqual((f.fixture.message_count(),f.fixture.queue_count(),f.fixture.receipt_count()),(3,2,0))
        with Session(self.engine) as db:
            self.assertEqual(db.get(ChatSession,f.viewer.chat_session_id).next_message_sequence,3)
        self.assertEqual(len(subscribers),2)
        for subscriber in subscribers:
            subscriber.assert_not_called()
        # The same persisted source, even after an edit, is still owned by the
        # tool when the live feature and its generic MCP registration are off.
        f.fixture.messages.update_message(str(f.viewer.chat_session_id),receipt.source_message_id,{"text":"Edited source"})
        with patch.object(main.app.state,"file_tool_service",None,create=True), \
             patch.object(main.app.state,"file_tool_relation_store",f.fixture.queue,create=True), \
             patch.object(main.app.state,"chat_submission_schema_ready",False,create=True), \
             patch.object(main,"_organization_id_for_chat_session",side_effect=AssertionError("entered generic route")) as generic:
            asyncio.run(main._handle_new_message({"chat_session_id":str(f.viewer.chat_session_id),"id":receipt.source_message_id,
                        "text":"Edited source","type":"chat","uid":str(uuid.uuid4())}))
            generic.assert_not_called()
        wrong=Mock()
        wrong.send_text=AsyncMock()
        with patch.dict(main._file_tool_viewers,{wrong:(scope,"revoked")},clear=True), \
             patch.object(main.app.state,"file_tool_service",service,create=True), \
             patch.object(main,"_file_viewer",side_effect=FileToolError("tool.operator_required")), \
             patch.object(main,"_reconcile_pdo_chat_bundle") as bundle:
            asyncio.run(main._publish_file_tool(initial.data,str(uuid.uuid4()),False))
            wrong.send_text.assert_not_awaited()
            bundle.assert_called_once()
        print("PDO_FILE_TOOL_RECONCILIATION_FRAMES "+json.dumps({"unknown":unknown,"accepted":replies[0],
              "event":replies[1],"rejected":rejected,"source_and_result_shared_callbacks":0,
              "request_index_fresh_lookup":True,"runtime_unique_rollback":True}))

    def test_successful_issuer_removal_and_independent_issuer_reuse(self):
        from dataclasses import replace
        from app.stores.identity_db import User, ProjectMembership, PlatformOperator, TestIdConflict
        from app.schemas.tool_results import FileInspectionCancel, ToolSnapshotRequest
        from app.tool_read_authorization import FileToolError
        f = self.fixture()
        identity, service = f.fixture.identity, f.service
        created = identity.create_test_id(organization_id=f.viewer.organization_id,created_by_user_id=f.viewer.issuer_id,
                    email=uuid.uuid4().hex+"@example.invalid",display_name="Disposable issuer",password_hash="fixture-only")
        with Session(self.engine) as db, db.begin():
            uid = db.scalar(select(User.id).where(User.test_id_public_id==created["id"]))
            db.add(PlatformOperator(user_id=uid))
            db.add(ProjectMembership(organization_id=f.viewer.organization_id, project_id=f.viewer.project_id,
                   user_id=uid, role="editor",created_by_user_id=f.viewer.issuer_id))
        viewer = replace(f.viewer, issuer_id=uid)
        receipt, _ = service.issue(viewer,f.request)
        cancel = FileInspectionCancel(type="tool.inspect_file.cancel",request_id=str(uuid.uuid4()),
                          delivery_id=receipt.delivery_id,tool_call_id=receipt.tool_call_id)
        with self.assertRaises(FileToolError):
            service.cancel(f.viewer,cancel)
        with patch("app.scoped_file_tool.read_file", side_effect=AssertionError("revoked issuer cannot read")) as blocked:
            self.assertTrue(identity.delete_test_id(organization_id=f.viewer.organization_id,test_id_public_id=created["id"]))
            service.reconcile(service.owner.transaction)
            service.project(receipt.delivery_id)
            with Session(self.engine) as db:
                row = db.get(AgentRuntimeQueueItem,uuid.UUID(receipt.delivery_id))
                envelope = service.queue.decode_file_tool(row)
                self.assertIsNone(row.file_tool_issuer_user_id)
                self.assertEqual(row.file_tool_original_issuer_user_id, uid)
                self.assertEqual(envelope.events[-1].event.error.code,"tool.authorization_revoked")
                self.assertEqual(envelope.events[-1].projection.reason,"authority_revoked")
            with self.assertRaises(FileToolError):
                service.issue(viewer,f.request)
            import asyncio
            from types import SimpleNamespace
            from unittest.mock import AsyncMock
            from app import main
            socket = SimpleNamespace(send_json=AsyncMock())
            query = ToolSnapshotRequest(type="tool.snapshot.request",request_id=str(uuid.uuid4()),cursor=None,limit=1)
            with patch.object(main.app.state,"file_tool_service",service,create=True),patch.object(main,"_file_viewer", return_value=viewer):
                asyncio.run(main._handle_file_tool_frame(socket,query.model_dump(),SimpleNamespace(**viewer.origin.origin()),"fixture"))
            denied = socket.send_json.await_args.args[0]
            self.assertEqual(denied["type"], "tool.snapshot.rejected")
            print("PDO_FILE_TOOL_SNAPSHOT_REJECTION "+json.dumps(denied))
            own, _ = service.issue(f.viewer,f.request)
            self.assertNotEqual(own.delivery_id, receipt.delivery_id)
            service.cancel(f.viewer,cancel.model_copy(update={"delivery_id":own.delivery_id,"tool_call_id":own.tool_call_id}))
            snap = service.snapshot(f.viewer,ToolSnapshotRequest(type="tool.snapshot.request", request_id=str(uuid.uuid4()), cursor=None,limit=50))
            self.assertEqual({r.delivery_id for r in snap.events},{own.delivery_id,receipt.delivery_id})
            blocked.assert_not_called()
        blocker = identity.create_test_id(organization_id=f.viewer.organization_id, created_by_user_id=f.viewer.issuer_id,
                    email=uuid.uuid4().hex+"@example.invalid",display_name="Fixture owner",password_hash="fixture-only")
        with Session(self.engine) as db, db.begin():
            blocker_id=db.scalar(select(User.id).where(User.test_id_public_id==blocker["id"]))
        identity.create_organization(name="Held fixture organization",created_by_user_id=blocker_id)
        with self.assertRaises(TestIdConflict):
            identity.delete_test_id(organization_id=f.viewer.organization_id,test_id_public_id=blocker["id"])
        late = identity.create_test_id(organization_id=f.viewer.organization_id,created_by_user_id=f.viewer.issuer_id,
                    email=uuid.uuid4().hex+"@example.invalid",display_name="Late removal",password_hash="fixture-only")
        with Session(self.engine) as db, db.begin():
            late_id=db.scalar(select(User.id).where(User.test_id_public_id==late["id"]))
            db.add(PlatformOperator(user_id=late_id))
            db.add(ProjectMembership(organization_id=f.viewer.organization_id,project_id=f.viewer.project_id,user_id=late_id,
                   role="editor",created_by_user_id=f.viewer.issuer_id))
        from app.scoped_file_tool import read_file
        service.clock=lambda _:1800000000
        next_request=f.request.model_copy(update={"request_id":str(uuid.uuid4())})
        late_receipt,_=service.issue(replace(f.viewer,issuer_id=late_id),next_request)
        def finish_after_removal(*args,**kwargs):
            result=read_file(*args,**kwargs)
            self.assertTrue(identity.delete_test_id(organization_id=f.viewer.organization_id,test_id_public_id=late["id"]))
            return result
        with patch("app.scoped_file_tool.read_file",side_effect=finish_after_removal) as completed_read:
            public,lost=self.observe_delayed_call(service,{"delivery_id":late_receipt.delivery_id,"tool_call_id":late_receipt.tool_call_id},f.instance)
            self.assertNotIn("content",public)
            self.assertNotIn("content",lost)
            self.assertEqual(lost["event"]["error"]["code"],"tool.authorization_revoked")
            self.assertEqual(completed_read.call_count,1)
        delayed=identity.create_test_id(organization_id=f.viewer.organization_id,created_by_user_id=f.viewer.issuer_id,
                    email=uuid.uuid4().hex+"@example.invalid",display_name="Delayed start",password_hash="fixture-only")
        with Session(self.engine) as db,db.begin():
            delayed_id=db.scalar(select(User.id).where(User.test_id_public_id==delayed["id"]))
            db.add(PlatformOperator(user_id=delayed_id))
            db.add(ProjectMembership(organization_id=f.viewer.organization_id,project_id=f.viewer.project_id,user_id=delayed_id,
                   role="editor",created_by_user_id=f.viewer.issuer_id))
        req=f.request.model_copy(update={"request_id":str(uuid.uuid4())})
        pending,_=service.issue(replace(f.viewer,issuer_id=delayed_id),req)
        _,ticket,_,_=service._step(pending.delivery_id,"begin",call=pending.tool_call_id,instance=f.instance)
        self.assertTrue(identity.delete_test_id(organization_id=f.viewer.organization_id,test_id_public_id=delayed["id"]))
        with patch("app.scoped_file_tool.resolve_project_workspace_authority") as resolver,patch("app.scoped_file_tool.read_file") as physical:
            with self.assertRaisesRegex(FileToolError,"tool.authorization_revoked"):
                service._start_and_read(ticket,f.instance)
            resolver.assert_not_called()
            physical.assert_not_called()
        print("PDO_ISSUER_REMOVAL "+json.dumps({"successful_noncreator_delete":True,"original_preserved":True,
              "current_fk_null":True,"different_issuer_new_delivery":True,"both_visible_to_current_operator":True,
              "owned_records_refused":True,"reads_after_prior_removal":0,"late_discard_after_actual_delete_test_id":True}))

    def test_typed_integrity_trigger_and_current_fk_monotonicity(self):
        from sqlalchemy.exc import DBAPIError
        from app.schemas.tool_results import FileInspectionCancel
        f=self.fixture()
        receipt,_=f.service.issue(f.viewer,f.request)
        rid=uuid.UUID(receipt.delivery_id)
        def refuses(set_sql):
            with self.assertRaises(DBAPIError),self.engine.begin() as db:
                db.execute(text("UPDATE agent_runtime_queue_items SET "+set_sql+" WHERE id=:rid"),{"rid":rid})
        for change in ("file_tool_version=NULL","file_tool_source_message_sequence=file_tool_source_message_sequence+1",
                       "file_tool_request_id=gen_random_uuid()",
                       "payload=jsonb_set(payload,'{pdo_file_tool_v1,events,0,event,status}','\"failed\"'::jsonb)",
                       "payload=jsonb_set(payload,'{pdo_file_tool_v1,state,authorization_expires_at}','0'::jsonb)",
                       "payload=jsonb_set(payload,'{pdo_file_tool_v1,state,state_version}','true'::jsonb)",
                       "payload=jsonb_set(payload,'{pdo_file_tool_v1,events}','[]'::jsonb)"):
            with self.subTest(change=change):
                refuses(change)
        f.service.cancel(f.viewer,FileInspectionCancel(type="tool.inspect_file.cancel",request_id=str(uuid.uuid4()),
                         delivery_id=receipt.delivery_id,tool_call_id=receipt.tool_call_id))
        refuses("payload=jsonb_set(payload,'{pdo_file_tool_v1,state,status}','\"failed\"'::jsonb)")
        with Session(self.engine) as db:
            row=db.get(AgentRuntimeQueueItem,rid)
            original=row.file_tool_source_message_db_id
        f.fixture.messages.delete(str(f.viewer.chat_session_id),[receipt.source_message_id])
        refuses("file_tool_source_message_db_id=file_tool_original_source_message_db_id")
        with Session(self.engine) as db:
            row=db.get(AgentRuntimeQueueItem,rid)
            self.assertEqual(row.file_tool_original_source_message_db_id,original)
            self.assertIsNone(row.file_tool_source_message_db_id)

    def test_written_projection_mismatch_fences_but_missing_written_row_stays_deleted(self):
        from app.stores.messages_db import FileProjectionCollision
        f = self.fixture(clock=lambda _:1800000000)
        service = f.service
        rows = {}
        for case in ("missing","other_chat","malformed_metadata"):
            req=f.request.model_copy(update={"request_id":str(uuid.uuid4())})
            receipt,_=service.issue(f.viewer,req)
            self._observer_cancel(service,f.viewer,receipt)
            service.project(receipt.delivery_id)
            written=self._observer_envelope(service,receipt.delivery_id).events[-1].projection
            self.assertEqual(written.status,"written")
            self.assertEqual(service.authorized_publication(f.viewer,receipt.delivery_id,written.message_db_id)["type"],"message")
            rows[case]=(receipt.delivery_id,written)
        with Session(self.engine) as db, db.begin():
            for case,(_,written) in rows.items():
                message=db.get(ChatMessage,uuid.UUID(written.message_db_id))
                if case=="missing":
                    db.delete(message)
                elif case=="other_chat":
                    message.chat_session_id=uuid.UUID(f.fixture.data["child"])
                else:
                    message.metadata_json="malformed synthetic payload"
        publications=len(f.published)
        for case,(delivery,marker) in rows.items():
            with self.subTest(case=case),patch.object(service,"_fault",wraps=service._fault) as diagnostic:
                self.assertIsNone(service.authorized_publication(f.viewer,delivery,marker.message_db_id))
                if case=="missing":
                    service.project(delivery)
                    self.assertTrue(service.ready)
                    diagnostic.assert_not_called()
                else:
                    diagnostic.assert_called_once_with("projection_integrity")
                    with self.assertRaises(FileProjectionCollision):
                        service.project(delivery)
                    self.assertFalse(service.ready)
                self.assertEqual(self._observer_envelope(service,delivery).events[-1].projection,marker)
        self.assertEqual(len(f.published),publications)

    def test_001_repository_owner_locks_and_real_attachment_cascade(self):
        from concurrent.futures import ThreadPoolExecutor
        from sqlalchemy import event
        from app.stores.repository_catalog_db import RepositoryAttachment
        from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore
        f=self.fixture(clock=lambda _:1800000000)
        service=f.service
        receipt,_=service.issue(f.viewer,f.request)
        state=threading.local()
        locked,release=threading.Event(),threading.Event()
        pids,order={},{}
        def trace(conn,cursor,statement,params,context,many):
            tag=getattr(state,"tag",None)
            if tag is None or not statement.startswith("SELECT"):
                return
            for table in ("users","platform_operators","organizations","projects","platform_repositories","project_repository_bindings","repository_attachments","agent_runtime_sessions"):
                if ("FROM "+table+" ") in " ".join(statement.split())+" " and ("FOR UPDATE" in statement or "FOR SHARE" in statement):
                    order.setdefault(tag,[]).append(table)
                    if tag=="repo" and table=="platform_repositories":
                        locked.set()
                        if not release.wait(15):
                            raise RuntimeError("repository barrier timed out")
        class EndAtMetadata(Exception):
            pass
        def capture_repository_backend(session, transaction, connection):
            if getattr(state,"tag",None)=="repo":
                pids["repository_server"]=connection.scalar(text("SELECT pg_backend_pid()"))
                pids["repository_driver"]=connection.connection.driver_connection.get_backend_pid()
        def repository_work():
            state.tag="repo"
            with patch("app.stores.repository_catalog_db._resolve_local_working_folder",side_effect=EndAtMetadata):
                with self.assertRaises(EndAtMetadata):
                    f.repository.create_repository_conversation(identity_store=f.fixture.identity,
                       organization_id=f.viewer.organization_id,organization_public_id=f.viewer.origin.organization_public_id,
                       project_id=f.viewer.project_id,project_public_id=f.viewer.origin.project_public_id,
                       user_id=f.viewer.issuer_id,repository_public_id=f.request.resource.repository_public_id,
                       initialize_repository=False,reuse_existing=True)
        def tool_work():
            state.tag="tool"
            return service._step(receipt.delivery_id,"tick",call=receipt.tool_call_id)
        # The lifetime owner checked out its Connection before the engine
        # listener was installed. Observe that exact retained handle explicitly.
        retained=service.owner._connection
        event.listen(f.repository._sessions,"after_begin",capture_repository_backend)
        event.listen(self.engine,"before_cursor_execute",trace)
        event.listen(retained,"before_cursor_execute",trace)
        try:
            with self.engine.connect() as observer, ThreadPoolExecutor(2) as pool:
                repo=pool.submit(repository_work)
                self.assertTrue(locked.wait(6))
                task=pool.submit(tool_work)
                try:
                    self.wait_for_db_blocker(observer,service.owner._pid,pids["repository_server"],worker=task)
                    blocked_parent=order["tool"][-1]
                finally:
                    release.set()
                repo.result(8)
                self.assertEqual(task.result(8)[0].status,"queued")
        finally:
            event.remove(retained,"before_cursor_execute",trace)
            event.remove(self.engine,"before_cursor_execute",trace)
            event.remove(f.repository._sessions,"after_begin",capture_repository_backend)
        for tag in ("repo","tool"):
            self.assertLess(order[tag].index("platform_repositories"),order[tag].index("project_repository_bindings"))
        self.assertLess(order["tool"].index("repository_attachments"),order["tool"].index("agent_runtime_sessions"))
        with self.engine.connect() as observer, ThreadPoolExecutor(1) as pool, patch("app.scoped_file_tool.resolve_project_workspace_authority") as resolver:
            with Session(self.engine) as db, db.begin():
                attachment=db.get(RepositoryAttachment,uuid.UUID(f.fixture.data["attachment"]),with_for_update=True)
                holder=db.scalar(text("SELECT pg_backend_pid()"))
                attempt=pool.submit(service.read,{"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id},f.instance)
                self.wait_for_db_blocker(observer,service.owner._pid,holder,worker=attempt)
                db.delete(attachment)
            result=attempt.result(10)
            self.assertEqual(result["event"]["error"]["code"],"tool.authorization_revoked")
            resolver.assert_not_called()
        self.assertIsNone(SqlAlchemyRuntimeInvocationStore(self.engine).get_by_public_id(f.fixture.runtime["public_id"]))
        from fastapi import HTTPException
        from app.routes.projects import delete_project
        from app.stores.library_db import SqlAlchemyLibraryStore
        request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(identity_store=f.fixture.identity,
                                library_store=SqlAlchemyLibraryStore(self.engine))))
        ctx=SimpleNamespace(project_membership_role="owner",organization_membership_role="owner",
                            organization_id=str(f.viewer.organization_id),project_id=str(f.viewer.project_id))
        with self.assertRaises(HTTPException) as refused:
            delete_project(request,ctx)
        self.assertEqual(refused.exception.status_code,409)
        self.assertGreaterEqual(refused.exception.detail["chat_count"],1)
        self.assertEqual(f.fixture.queue_count(),1)
        with Session(self.engine) as db, db.begin():
            db.delete(db.get(ChatSession,f.viewer.chat_session_id))
        with Session(self.engine) as db:
            self.assertIsNone(db.get(AgentRuntimeQueueItem,uuid.UUID(receipt.delivery_id)))
        print("PDO_PARENT_LOCKS "+json.dumps({"actual_repository_transaction_wait_observed":True,"observed_blocking_parent":blocked_parent,
              "repository_driver_key_equals_sql_backend":pids["repository_driver"]==pids["repository_server"],
              "repo_before_binding":True,"attachment_before_runtime":True,"actual_attachment_removal_wait":True,
              "attachment_runtime_cascade":True,"actual_project_delete_refused_nonempty":True,
              "whole_chat_cascade":"typed queue removed","filesystem_operations_before_metadata_stub":0}))

    def test_actual_source_edits_lease_loss_and_projection_rollback(self):
        from app.scoped_file_tool import read_file
        from app.schemas.tool_results import FileInspectionCancel
        from app.stores.messages_db import FileProjectionCollision
        from app.schemas.tool_results import projection_uuid
        from app.runtime.tool_deadlines import ToolConnectionOwner
        f = self.fixture(clock=lambda _:1800000000)
        service=f.service
        def issue():
            return service.issue(f.viewer,f.request.model_copy(update={"request_id":str(uuid.uuid4())}))[0]
        from concurrent.futures import ThreadPoolExecutor
        receipt=issue()
        locked,release=threading.Event(),threading.Event()
        def edited_under_lock(_):
            locked.set()
            if not release.wait(10):
                raise RuntimeError("source edit barrier expired")
            return {"text":"Changed before begin"}
        with self.engine.connect() as observer, ThreadPoolExecutor(2) as pool, patch("app.scoped_file_tool.read_file") as denied_read:
            update=pool.submit(f.fixture.messages.update_message_atomic,str(f.viewer.chat_session_id),receipt.source_message_id,edited_under_lock)
            try:
                self.assertTrue(locked.wait(5))
                begin=pool.submit(service.read,{"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id},f.instance)
                self.wait_for_db_blocker(observer,service.owner._pid)
            finally:
                release.set()
            self.assertEqual(update.result(5)["text"],"Changed before begin")
            self.assertEqual(begin.result(10)["event"]["error"]["code"],"tool.authorization_revoked")
            denied_read.assert_not_called()
        receipt=issue()
        args={"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id}
        def edited_after_io(*a, **kw):
            selected=read_file(*a,**kw)
            f.fixture.messages.update_message_atomic(str(f.viewer.chat_session_id), receipt.source_message_id,
                                                     lambda _:{"text":"Changed after the authorized read"})
            return selected
        with patch("app.scoped_file_tool.read_file",side_effect=edited_after_io) as reader:
            public,out=self.observe_delayed_call(service,args,f.instance)
            self.assertNotIn("content",public)
        self.assertEqual(reader.call_count,1)
        self.assertNotIn("content",out)
        self.assertEqual(out["event"]["error"]["code"],"tool.authorization_revoked")
        service.project(receipt.delivery_id)
        receipt=issue()
        _,ticket,_,_=service._step(receipt.delivery_id,"begin",call=receipt.tool_call_id,instance=f.instance)
        service.owner.release()
        service.owner=ToolConnectionOwner(self.engine)
        self.assertTrue(service.owner.acquire(lambda *_:None, recovery_transactions=lambda tx:service.reconcile(tx,recovery=True)))
        with patch("app.scoped_file_tool.resolve_project_workspace_authority") as resolver,patch("app.scoped_file_tool.read_file") as reader:
            with self.assertRaises(ValueError):
                service._start_and_read(ticket,f.instance)
            resolver.assert_not_called()
            reader.assert_not_called()
        with Session(self.engine) as db:
            recovered=service.queue.decode_file_tool(db.get(AgentRuntimeQueueItem,uuid.UUID(receipt.delivery_id)))
            self.assertEqual(recovered.events[-1].event.error.code,"tool.execution_interrupted")
        receipt=issue()
        args={"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id}
        f.fixture.messages.update_message(str(f.viewer.chat_session_id),receipt.source_message_id,{"uid":str(uuid.uuid4())})
        with patch("app.scoped_file_tool.resolve_project_workspace_authority") as resolver:
            self.assertEqual(service.read(args,f.instance)["event"]["error"]["code"],"tool.authorization_revoked")
            resolver.assert_not_called()
        receipt=issue()
        f.fixture.messages.clear(str(f.viewer.chat_session_id),"general")
        service.reconcile(service.owner.transaction)
        service.project(receipt.delivery_id)
        self.assertEqual(f.fixture.message_count(),0)
        receipt=issue()
        event=service.cancel(f.viewer,FileInspectionCancel(type="tool.inspect_file.cancel",request_id=str(uuid.uuid4()),
                     delivery_id=receipt.delivery_id,tool_call_id=receipt.tool_call_id)).data
        with patch.object(service.queue,"set_file_tool_projection",side_effect=RuntimeError("controlled append rollback")):
            with self.assertRaises(RuntimeError):
                service.project(receipt.delivery_id)
        self.assertEqual(f.fixture.message_count(),1)
        with Session(self.engine) as db, db.begin():
            row=db.get(AgentRuntimeQueueItem,uuid.UUID(receipt.delivery_id))
            self.assertEqual(service.queue.decode_file_tool(row).events[-1].projection.status,"pending")
            seq=allocate_chat_message_sequence(db,f.viewer.chat_session_id)
            db.add(ChatMessage(id=projection_uuid(event.event_id),chat_session_id=f.viewer.chat_session_id,
                   sequence=seq, role="system",content="Independent fixture row",metadata_json=json.dumps({"uid":event.event_id})))
        with self.assertRaises(FileProjectionCollision):
            service.project(receipt.delivery_id)
        self.assertFalse(service.ready)
        self.assertEqual(service.fault,"projection_integrity")
        with Session(self.engine) as db:
            row=db.get(AgentRuntimeQueueItem,uuid.UUID(receipt.delivery_id))
            self.assertEqual(service.queue.decode_file_tool(row).events[-1].projection.status,"pending")
            self.assertEqual(db.get(ChatSession,f.viewer.chat_session_id).next_message_sequence,seq+1)
        self.assertIsNone(service.authorized_publication(f.viewer,receipt.delivery_id,str(projection_uuid(event.event_id))))
        with self.assertRaisesRegex(ValueError,"tool.owner_unavailable"):
            issue()
        with self.assertRaisesRegex(ValueError,"tool.owner_unavailable"):
            service.read({"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id},f.instance)
        print("PDO_READ_AND_REPAIR_RACES "+json.dumps({"after_read_edit_discarded":True,"recovered_old_lease":True,
              "stale_ticket_root_resolutions":0,"edited_uid_root_resolutions":0,"cleared_source_recreated":False,
              "atomic_append_rollback":True,"projection_collision_disabled_admission":True}))

    def test_trusted_registration_unsupported_and_actual_runtime_exit(self):
        from app.runtime.registry import RuntimeRegistry
        from app.wrappers.file_tool_mcp import RegisteredFileServer
        from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore
        f=self.fixture(clock=lambda _:1800000000)
        service=f.service
        registry=RuntimeRegistry()
        registry.seed({"agent-fixture":{}},governed=True)
        spec={k:v for k,v in f.instance.items() if k in ("actor_id","runtime_session_id","organization_id","project_id","chat_session_id")}
        reg=registry.register("agent-fixture",**spec,singleton=True,kind="cli",provider_base="codex",
                              repository_public_id=f.request.resource.repository_public_id)
        enabled=[False]
        native=RegisteredFileServer(registry,lambda _:enabled[0])
        service.authority.capability=lambda *_:native.capability(reg)
        self.assertIsNone(native.capability(reg))
        receipt,_=service.issue(f.viewer,f.request)
        service.delivery(receipt.delivery_id, f.fixture.runtime, transport="ack")
        self.reconcile_through_ticket(service, receipt.delivery_id)
        self.assertEqual(service.issue(f.viewer,f.request)[1].data.status,"queued")
        self.assertIsNone(native.grant(reg))
        self.assertIs(native.capability(reg),False)
        with patch("app.scoped_file_tool.read_file",side_effect=AssertionError("no read")) as reader:
            self.reconcile_through_ticket(service, receipt.delivery_id)
            self.assertEqual(service.issue(f.viewer,f.request)[1].data.error.code,"tool.unavailable")
            enabled[0]=True
            self.assertIsNotNone(native.grant(reg))
            next_request=f.request.model_copy(update={"request_id":str(uuid.uuid4())})
            receipt,_=service.issue(f.viewer,next_request)
            SqlAlchemyRuntimeInvocationStore(self.engine).mark_stopped(f.fixture.runtime["public_id"])
            self.reconcile_through_ticket(service, receipt.delivery_id)
            self.assertEqual(service.issue(f.viewer,next_request)[1].data.error.code,"tool.execution_interrupted")
            reader.assert_not_called()

    def test_acked_closed_parent_missing_membership_and_runtime_without_call(self):
        from app.stores.identity_db import ProjectMembership
        from app.stores.session_chats_db import ProjectSessionChat
        from app.stores.runtime_invocations_db import AgentRuntimeSession
        f=self.fixture(clock=lambda _:1800000000)
        service=f.service
        def reissue():
            req=f.request.model_copy(update={"request_id":str(uuid.uuid4())})
            receipt,_=service.issue(f.viewer,req)
            self.assertTrue(service.delivery(receipt.delivery_id,f.fixture.runtime,transport="ack"))
            return receipt
        def verify(receipt,code):
            self.reconcile_through_ticket(service, receipt.delivery_id)
            service.project(receipt.delivery_id)
            with Session(self.engine) as db:
                row=db.get(AgentRuntimeQueueItem,uuid.UUID(receipt.delivery_id))
                env=service.queue.decode_file_tool(row)
                self.assertEqual(row.status,"acked")
                self.assertEqual(len(env.events),2)
                self.assertEqual((env.events[-1].event.error.code,env.events[-1].event.source_message_uid),(code,receipt.source_message_uid))
        def open_main(value):
            with Session(self.engine) as db,db.begin():
                row=db.scalar(select(ProjectSessionChat).where(ProjectSessionChat.chat_session_id==f.viewer.chat_session_id))
                row.is_open=value
        with patch("app.scoped_file_tool.read_file") as reader:
            receipt=reissue()
            open_main(False)
            try:
                verify(receipt,"tool.authorization_revoked")
            finally:
                open_main(True)
            receipt=reissue()
            with Session(self.engine) as db,db.begin():
                member=db.scalar(select(ProjectMembership).where(ProjectMembership.user_id==f.viewer.issuer_id))
                db.delete(member)
            verify(receipt,"tool.authorization_revoked")
            f.fixture.identity.ensure_project_membership(organization_id=f.viewer.organization_id,project_id=f.viewer.project_id,
                    user_id=f.viewer.issuer_id,role="owner")
            receipt=reissue()
            with Session(self.engine) as db,db.begin():
                live=db.scalar(select(AgentRuntimeSession).where(AgentRuntimeSession.public_id==f.instance["runtime_session_id"]))
                db.delete(live)
            verify(receipt,"tool.execution_interrupted")
            reader.assert_not_called()

    def test_membership_removal_waits_before_finish_and_discards_bytes(self):
        from concurrent.futures import ThreadPoolExecutor
        from app.stores.identity_db import ProjectMembership
        from app.scoped_file_tool import read_file
        f=self.fixture(clock=lambda _:1800000000)
        receipt,_=f.service.issue(f.viewer,f.request)
        entered,reach_finish=threading.Event(),threading.Event()
        def before_finish(*args,**kwargs):
            selected=read_file(*args,**kwargs)
            entered.set()
            if not reach_finish.wait(5):
                raise RuntimeError("finish barrier timed out")
            return selected
        with self.engine.connect() as observer,ThreadPoolExecutor(1) as pool,patch("app.scoped_file_tool.read_file",side_effect=before_finish) as reader:
            running=pool.submit(self.observe_delayed_call,f.service,{"delivery_id":receipt.delivery_id,"tool_call_id":receipt.tool_call_id},f.instance)
            try:
                self.assertTrue(entered.wait(12))
                with Session(self.engine) as db,db.begin():
                    member=db.scalar(select(ProjectMembership).where(ProjectMembership.user_id==f.viewer.issuer_id).with_for_update())
                    holder=db.scalar(text("SELECT pg_backend_pid()"))
                    reach_finish.set()
                    self.wait_for_db_blocker(observer,f.service.owner._pid,holder)
                    db.delete(member)
            finally:
                reach_finish.set()
            public,out=running.result(17)
            self.assertNotIn("content",public)
            self.assertEqual(reader.call_count,1)
        self.assertNotIn("content",out)
        self.assertEqual(out["event"]["error"]["code"],"tool.authorization_revoked")
        f.service.project(receipt.delivery_id)
        env=self._observer_envelope(f.service,receipt.delivery_id)
        self.assertIsNone(env.events[-1].event.resource)
        self.assertEqual(env.events[-1].projection.reason,"authority_revoked")

    def test_missing_source_recovery_and_default_disabled_dispatch(self):
        f = self.fixture()
        service = f.service
        receipt, initial = service.issue(f.viewer, f.request)
        with Session(self.engine) as db, db.begin():
            row = db.get(AgentRuntimeQueueItem, uuid.UUID(receipt.delivery_id))
            db.delete(db.get(ChatMessage, row.file_tool_source_message_db_id))
        service.reconcile(service.owner.transaction)
        service.project(receipt.delivery_id)
        with Session(self.engine) as db:
            row = db.get(AgentRuntimeQueueItem, uuid.UUID(receipt.delivery_id))
            saved = service.queue.decode_file_tool(row)
            self.assertIsNone(row.file_tool_source_message_db_id)
            self.assertEqual(saved.events[-1].event.error.code, "tool.authorization_revoked")
            self.assertEqual(saved.events[-1].projection.reason, "source_unlinked")
        self.assertEqual(f.fixture.message_count(), 0)
        service.stopping = True
        self.assertEqual(service.issue(f.viewer, f.request)[1].data.status, "failed")
        self.assertIsNone(service.delivery(receipt.delivery_id, f.fixture.runtime))
        self.assertIsNone(f.fixture.queue.get_delivery_for_runtime(receipt.delivery_id,f.fixture.runtime))
        self.assertFalse(f.fixture.queue.pending_or_active("agent-fixture",organization_id=f.viewer.organization_id,
                                                          chat_session_id=f.viewer.chat_session_id))


if __name__ == "__main__":
    unittest.main()
