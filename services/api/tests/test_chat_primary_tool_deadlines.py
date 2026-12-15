"""Controlled-clock transition proof, separate from durable PostgreSQL proof."""
from dataclasses import replace
import unittest
import uuid
from unittest.mock import MagicMock, Mock, patch
from sqlalchemy import create_engine
from app.runtime.tool_deadlines import ToolState, advance, assert_reader_start, ToolOwnershipError, ToolConnectionOwner, assert_admission_capacity


class DetachedConnectionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("postgresql+psycopg2://invalid.invalid/disallowed")
        self.addCleanup(self.engine.dispose)

    @staticmethod
    def driver():
        driver = Mock(closed=False)
        driver.close.side_effect = lambda: setattr(driver, "closed", True)
        return driver

    def test_acquisition_requires_same_non_null_dbapi_before_any_sql(self):
        attached = self.driver()
        cases = ((None, None, True), (self.driver(), None, True),
                 (self.driver(), self.driver(), True), (attached, attached, False))
        for before, after, detached in cases:
            with self.subTest(missing_before=before is None, missing_after=after is None, detached=detached):
                connection = Mock(closed=False, invalidated=False)
                connection.connection.is_detached = False
                connection.connection.dbapi_connection = before

                def detach():
                    connection.connection.is_detached = detached
                    connection.connection.dbapi_connection = after

                connection.detach.side_effect = detach
                connection.begin.side_effect = AssertionError("no SQL before physical identity")
                recover = Mock()
                owner = ToolConnectionOwner(self.engine)
                with patch.object(self.engine, "connect", return_value=connection):
                    with self.assertRaises(ToolOwnershipError):
                        owner.acquire(recover)
                connection.begin.assert_not_called()
                recover.assert_not_called()
                self.assertFalse(owner.ready)
                self.assertIsNone(owner.epoch)
                if before is not None:
                    before.close.assert_called_once_with()
                if after is not None and after is not before:
                    after.close.assert_not_called()

    def test_each_probe_rejects_missing_or_replaced_physical_identity(self):
        for retained, live in ((None, None), (self.driver(), None), (self.driver(), self.driver())):
            with self.subTest(missing_retained=retained is None, missing_live=live is None):
                owner = ToolConnectionOwner(self.engine)
                connection = Mock(engine=self.engine, closed=False, invalidated=False)
                connection.connection.is_detached = True
                connection.connection.dbapi_connection = live
                connection.connection.driver_connection = retained
                owner._connection = connection
                owner._driver = retained
                owner.epoch = str(uuid.uuid4())
                owner.ready = True
                with self.assertRaises(ToolOwnershipError):
                    owner._valid_connection()
                self.assertFalse(owner.ready)
                self.assertIsNone(owner._connection)
                self.assertIsNone(owner.epoch)
                connection.execute.assert_not_called()
                connection.invalidate.assert_not_called()
                if retained is not None:
                    retained.close.assert_called_once_with()
                if live is not None:
                    live.close.assert_not_called()


    def test_uncertain_physical_close_quarantines_handle_and_blocks_reacquisition(self):
        owner = ToolConnectionOwner(self.engine)
        driver = self.driver()
        driver.close.side_effect = RuntimeError("synthetic close failure")
        owner._connection = Mock(closed=False)
        owner._driver = driver
        owner._lose()
        self.assertTrue(owner.cleanup_uncertain)
        self.assertIn(driver, owner._quarantined)
        with patch.object(self.engine, "connect") as checkout:
            with self.assertRaises(ToolOwnershipError):
                owner.acquire(lambda *_: self.fail("recovery must be fenced"))
            checkout.assert_not_called()


    def test_release_and_refusal_confirm_physical_close_after_proxy_returns(self):
        for action in ("release", "refusal"):
            for outcome in ("closed", "still_open", "close_error"):
                with self.subTest(action=action, outcome=outcome):
                    driver = self.driver()
                    if outcome == "still_open":
                        driver.close.side_effect = None
                    elif outcome == "close_error":
                        driver.close.side_effect = RuntimeError("synthetic close failure")
                    connection = MagicMock(engine=self.engine, closed=False, invalidated=False)
                    connection.connection.is_detached = True
                    connection.connection.dbapi_connection = driver
                    # Model the SQLAlchemy finalizer swallowing a close error.
                    connection.close.return_value = None
                    owner = ToolConnectionOwner(self.engine)
                    recover = Mock()
                    if action == "release":
                        owner._connection = connection
                        owner._driver = driver
                        owner._pid = 41
                        owner.epoch = str(uuid.uuid4())
                        owner.ready = True
                        connection.execute.return_value.one.return_value = (41, True)
                        connection.scalar.return_value = True
                        run = owner.release
                    else:
                        connection.scalar.return_value = False
                        def run():
                            return owner.acquire(recover)
                    with patch.object(self.engine, "connect", return_value=connection):
                        if outcome == "closed":
                            self.assertIs(run(), False if action == "refusal" else None)
                            self.assertTrue(driver.closed)
                            self.assertFalse(owner.cleanup_uncertain)
                        else:
                            with self.assertRaises(ToolOwnershipError):
                                run()
                            self.assertFalse(driver.closed)
                            self.assertTrue(owner.cleanup_uncertain)
                            self.assertIn(driver, owner._quarantined)
                            with self.assertRaises(ToolOwnershipError):
                                owner.acquire(recover)
                    driver.close.assert_called_once_with()
                    recover.assert_not_called()
                    self.assertFalse(owner.ready)
                    self.assertIsNone(owner.epoch)

    def test_revalidated_sqlalchemy_checkout_returns_to_pool_without_invalidation(self):
        from sqlalchemy.engine import Engine, URL
        from sqlalchemy.engine.default import DefaultDialect
        from sqlalchemy.pool import QueuePool

        class DriverConnection:
            def __init__(self):
                self.closed = False
                self.rollbacks = 0

            def close(self):
                self.closed = True

            def rollback(self):
                if self.closed:
                    raise RuntimeError("closed test connection")
                self.rollbacks += 1

        dialect = DefaultDialect(paramstyle="named")
        pool = QueuePool(DriverConnection, dialect=dialect)
        engine = Engine(pool, dialect, URL.create("postgresql"))
        self.addCleanup(engine.dispose)
        owner = ToolConnectionOwner(self.engine)
        with engine.connect() as connection, patch.object(owner, "engine", engine):
            original = connection.connection.dbapi_connection
            connection.detach()
            owner._driver = original
            owner._connection = connection
            owner.epoch = str(uuid.uuid4())
            owner.ready = True
            connection.invalidate()
            replacement = connection.connection.dbapi_connection
            self.assertIsNot(replacement, original)
            self.assertFalse(connection.connection.is_detached)
            with self.assertRaises(ToolOwnershipError):
                owner._valid_connection()
            self.assertTrue(original.closed)
            self.assertFalse(replacement.closed)
            self.assertFalse(owner.cleanup_uncertain)
            self.assertFalse(owner.ready)
        with engine.connect() as ordinary:
            self.assertIs(ordinary.connection.dbapi_connection, replacement)
            before = replacement.rollbacks
            with ordinary.begin() as transaction:
                transaction.rollback()
            self.assertEqual(replacement.rollbacks, before + 1)


class BoundedShutdownTests(unittest.TestCase):
    def test_stalled_supervisor_has_bounded_shutdown_and_fences(self):
        import time
        import threading
        from unittest.mock import Mock
        from app.runtime.tool_deadlines import ToolDeadlineSupervisor, TERMINALIZATION_TARGET_SECONDS
        service=Mock()
        supervisor=ToolDeadlineSupervisor(service)
        release=threading.Event()
        supervisor._thread=threading.Thread(target=release.wait,daemon=True)
        supervisor._thread.start()
        start=time.monotonic()
        try:
            supervisor.stop()
            elapsed=time.monotonic()-start
            self.assertGreaterEqual(elapsed,TERMINALIZATION_TARGET_SECONDS - 0.25)
            self.assertLess(elapsed,TERMINALIZATION_TARGET_SECONDS + 0.5)
            service.owner.fence.assert_called_once()
            service._fault.assert_called_once_with("shutdown_unsettled")
        finally:
            release.set()
            supervisor._thread.join(2)


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.epoch = str(uuid.uuid4())
        self.state = ToolState.accepted(100.0)

    def step(self, state=None, action="tick", now=100.0, **kw):
        state = state or self.state
        return advance(state, action=action, now=now, epoch=self.epoch, expected_version=state.state_version, **kw)

    def test_no_call_ack_and_busy_do_not_extend_permission(self):
        for action in ("ack", "busy", "reply", "tick"):
            state = self.step(action=action, now=399.0)
            self.assertEqual(state, self.state)
            expired = self.step(state, action=action, now=400.0)
            self.assertEqual((expired.status, expired.terminal_reason), ("failed", "tool.authorization_expired"))
            self.assertIsNone(expired.call_observed_at)

    def test_known_unsupported_and_runtime_exit_but_not_disconnect(self):
        self.assertEqual(self.step(capability=False).terminal_reason, "tool.unavailable")
        self.assertEqual(self.step(capability=None), self.state)
        self.assertEqual(self.step(action="disconnect"), self.state)
        self.assertEqual(self.step(action="runtime_exit").terminal_reason, "tool.execution_interrupted")

    def test_lease_deadline_and_delayed_reader_starts_fail_closed(self):
        active = self.step(action="begin", now=399.0)
        self.assertEqual(active.lease_expires_at, 400.0)
        self.assertEqual(self.step(active, action="begin", now=399.5), active)
        assert_reader_start(active, now=399.5, epoch=self.epoch, lease_id=active.lease_id, expected_version=active.state_version)
        for stale in (dict(now=400.0), dict(epoch=str(uuid.uuid4())), dict(owner_live=False), dict(authority_current=False)):
            args=dict(now=399.5, epoch=self.epoch, lease_id=active.lease_id, expected_version=active.state_version)
            args.update(stale)
            with self.assertRaises(ToolOwnershipError):
                assert_reader_start(active, **args)
        expired = self.step(active, now=400.0)
        self.assertEqual(expired.terminal_reason, "tool.execution_interrupted")
        self.assertEqual(self.step(expired, action="complete", now=401.0, lease_id=active.lease_id), expired)

    def test_cancel_complete_deadline_have_one_sticky_winner(self):
        active=self.step(action="begin")
        for action in ("cancel", "stop", "runtime_exit", "revoke", "complete"):
            done=self.step(active, action=action, now=101.0, lease_id=active.lease_id)
            self.assertEqual(done.phase,"terminal")
            self.assertEqual(self.step(done, action="complete", now=102.0, lease_id=active.lease_id), done)
            with self.assertRaises(ToolOwnershipError):
                assert_reader_start(done, now=102.0, epoch=self.epoch, lease_id=active.lease_id, expected_version=done.state_version)
        self.assertEqual(self.step(active, action="complete", now=105.0, lease_id=active.lease_id).terminal_reason,"tool.execution_interrupted")

    def test_stale_version_epoch_and_recovery_require_positive_owner(self):
        active=self.step(action="begin")
        with self.assertRaises(ToolOwnershipError):
            advance(active,action="complete",now=101.0,epoch=str(uuid.uuid4()),expected_version=active.state_version,lease_id=active.lease_id)
        with self.assertRaises(ToolOwnershipError):
            advance(active,action="complete",now=101.0,epoch=self.epoch,expected_version=1,lease_id=active.lease_id)
        with self.assertRaises(ToolOwnershipError):
            self.step(active,action="recover",owner_live=False)
        recovered=advance(active,action="recover",now=101.0,epoch=str(uuid.uuid4()),expected_version=active.state_version)
        self.assertEqual(recovered.terminal_reason,"tool.execution_interrupted")

    def test_bounded_capacity_and_healthy_clock_targets_not_durable_claim(self):
        assert_admission_capacity(tuple(str(i) for i in range(31)), "new")
        for ids in (tuple(str(i) for i in range(32)), ("runtime",)):
            with self.assertRaisesRegex(ToolOwnershipError, "capacity_exceeded"):
                assert_admission_capacity(ids, "runtime")
        states = [ToolState.accepted(100.0 + i / 32) for i in range(32)]
        for state in states:
            done = self.step(state, now=state.authorization_expires_at + 1)
            self.assertEqual(done.phase, "terminal")
            self.assertLessEqual(state.authorization_expires_at + 1, state.authorization_expires_at + 5)

    def test_forged_state_and_primitive_coercion_are_rejected(self):
        for changes in ({"state_version": True}, {"authorization_expires_at": 401},
                        {"phase": "active_lease"}, {"status": "completed"}, {"accepted_at": float("nan")}):
            with self.assertRaises((ValueError, TypeError)):
                replace(self.state, **changes)

    def test_connection_failure_is_safe_and_does_not_execute_recovery(self):
        # Engine construction alone performs no connection, process or network.
        engine = create_engine("postgresql+psycopg2://invalid.invalid/disallowed")
        owner = ToolConnectionOwner(engine)
        with patch.object(engine, "connect", side_effect=RuntimeError("synthetic-secret C:/private")), \
             patch("socket.socket", side_effect=AssertionError("network forbidden")):
            with self.assertRaises(ToolOwnershipError) as error:
                owner.acquire(lambda *args: self.fail("recovery cannot run"))
        self.assertEqual(str(error.exception), "tool.owner_unavailable")
        self.assertFalse(owner.ready)
        self.assertIsNone(owner.epoch)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
