"""Inactive file-tool ownership and transition core; no scheduler or registration.

The state reducer is not a durable queue store. A future single supervisor must
persist its compare-and-set plus event in one transaction. No public method here
issues a grant, opens a file, scans tools, launches a runtime or enables ingress.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
import math
import threading
from typing import Callable, Iterator
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Engine, Connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

OWNER_LOCK = (5260367, 0)
ADMISSION_LOCK = (5260367, 1)
AUTHORIZATION_SECONDS = 300.0
READ_LEASE_SECONDS = 5.0
SWEEP_INTERVAL_SECONDS = 1.0
TERMINALIZATION_TARGET_SECONDS = 5.0
MAX_ACTIVE = 32
MAX_ACTIVE_PER_RUNTIME = 1
SQL_WAIT_MS = 1000
MUTEX_WAIT_SECONDS = 2.0


class ToolOwnershipError(ValueError):
    def __init__(self, code="tool.owner_unavailable"):
        self.code = code
        super().__init__(code)


class ToolMaintenanceBusy(ToolOwnershipError):
    """A negative maintenance transaction rolled back and proved its writer again."""


class OwnedQueueTransaction:
    """Ephemeral capability created only by this owner's current transaction.

    Not serializable, not an epoch string supplied by a caller, and never a read
    grant. Exact object, Session, Connection, transaction and thread must match.
    """
    def __init__(self, owner, db, transaction):
        self._owner = owner
        self._db = db
        self._transaction = transaction
        self._epoch = owner.epoch
        self._thread = threading.get_ident()

    def validate(self, db: Session, engine: Engine) -> None:
        owner = self._owner
        if (type(self) is not OwnedQueueTransaction or owner._current is not self
                or self._thread != threading.get_ident() or db is not self._db
                or self._epoch != owner.epoch or owner.engine is not engine
                or db.get_bind() is not owner._connection or not db.is_active
                or not db.in_transaction() or not self._transaction.is_active
                or owner._connection.get_transaction() is not self._transaction):
            raise ToolOwnershipError()
        owner._probe()


class ToolConnectionOwner:
    """One retained PostgreSQL session; explicit acquisition/recovery/release.

    Connection-pool checkout alone is not ownership. Every operation probes the
    same backend/lock without transparently reconnecting. Product route/session
    affinity is not established by this class or its disposable tests.
    """
    def __init__(self, engine: Engine):
        if not isinstance(engine, Engine) or engine.dialect.name != "postgresql":
            raise ValueError("PostgreSQL Engine required")
        self.engine = engine
        self.epoch: str | None = None
        self.ready = False
        self._connection: Connection | None = None
        self._driver = None
        self._pid = None
        self._mutex = threading.Lock()
        self._current: OwnedQueueTransaction | None = None
        self._recovering = False
        self.cleanup_uncertain = False
        self._quarantined = []
        self._fenced = threading.Event()

    def _retains_driver(self, connection):
        if self._driver is None or connection.closed or connection.invalidated:
            return False
        proxy = connection.connection
        return proxy.is_detached and proxy.dbapi_connection is self._driver

    def _valid_connection(self):
        c = self._connection
        if (self._fenced.is_set() or c is None or c.engine is not self.engine
                or self.epoch is None or not (self.ready or self._recovering)
                or not self._retains_driver(c)):
            self._lose()
            raise ToolOwnershipError()
        return c

    def _probe(self):
        c = self._valid_connection()
        try:
            row = c.execute(text("SELECT pg_backend_pid(), EXISTS (SELECT 1 FROM pg_locks "
                "WHERE locktype='advisory' AND pid=pg_backend_pid() AND classid=:a AND objid=:b "
                "AND objsubid=2 AND granted)"), {"a": OWNER_LOCK[0], "b": OWNER_LOCK[1]}).one()
            if row[0] != self._pid or not row[1]:
                raise ToolOwnershipError()
        except Exception:
            self._lose()
            raise ToolOwnershipError() from None

    def _close_driver(self):
        driver, self._driver = self._driver, None
        if driver is None:
            return
        # SQLAlchemy can discard its detached reference on invalidation or
        # swallow a DBAPI close error. Verify the synchronous driver's marker.
        try:
            if not driver.closed:
                driver.close()
            if not driver.closed:
                raise ToolOwnershipError()
        except Exception:
            self.cleanup_uncertain = True
            self._quarantined.append(driver)

    def _close_detached(self, connection):
        if not self._retains_driver(connection):
            raise ToolOwnershipError()
        connection.close()
        self._close_driver()
        self._connection = None
        if self.cleanup_uncertain:
            raise ToolOwnershipError()

    def _lose(self):
        # Never put an uncertain session (possibly still holding a lock) back in
        # the pool. Do not dispose unrelated Engine connections.
        self.ready = False
        self._recovering = False
        self.epoch = None
        self._current = None
        connection, self._connection = self._connection, None
        self._pid = None
        if connection is not None and not connection.closed:
            try:
                if not connection.invalidated:
                    proxy = connection.connection
                    if self._driver is not None and proxy.dbapi_connection is self._driver:
                        connection.invalidate()
                    elif proxy.is_detached and proxy.dbapi_connection is not None:
                        # Closing this wrapper would close an unidentified
                        # detached session. Retain it for reconciliation.
                        raise ToolOwnershipError()
                # A revalidated pool checkout belongs back in its pool.
                connection.close()
            except Exception:
                self.cleanup_uncertain = True
                self._quarantined.append(connection)
        self._close_driver()

    @staticmethod
    def _bound_waits(connection):
        connection.execute(text(f"SET LOCAL statement_timeout = '{SQL_WAIT_MS}ms'"))
        connection.execute(text(f"SET LOCAL lock_timeout = '{SQL_WAIT_MS}ms'"))
        connection.execute(text("SET LOCAL idle_in_transaction_session_timeout = '5000ms'"))

    def acquire(self, recover: Callable[[Session, OwnedQueueTransaction], None], *, recovery_transactions=None) -> bool:
        if not self._mutex.acquire(timeout=MUTEX_WAIT_SECONDS):
            raise ToolOwnershipError()
        try:
            if self._connection is not None or self.cleanup_uncertain:
                raise ToolOwnershipError()
            self._fenced.clear()
            try:
                connection = self.engine.connect()
            except Exception:
                self.ready = False
                raise ToolOwnershipError() from None
            self._connection = connection
            try:
                # Detach this single checkout. The pool's driver_connection
                # accessor loses its record on detach. The DBAPI object stays
                # on the proxy and must match before any ownership SQL runs.
                self._driver = connection.connection.dbapi_connection
                connection.detach()
                if not self._retains_driver(connection):
                    raise ToolOwnershipError()
                with connection.begin():
                    self._bound_waits(connection)
                    acquired = connection.scalar(text("SELECT pg_try_advisory_lock(:a, :b)"),
                                                 {"a": OWNER_LOCK[0], "b": OWNER_LOCK[1]})
                    pid = connection.scalar(text("SELECT pg_backend_pid()")) if acquired else None
                if not acquired:
                    self._close_detached(connection)
                    return False
                self._pid = pid
                self.epoch = str(uuid.uuid4())
                self._recovering = True
                # Positive lock acquisition, then recovery, then readiness. A
                # different epoch alone is never evidence that another owner died.
                with self._transaction_locked() as (db, capability):
                    recover(db, capability)
                if recovery_transactions is not None:
                    # Separate short transactions retain the same positive owner
                    # while each row acquires its own parents before its queue.
                    recovery_transactions(self._transaction_locked)
                self._recovering = False
                self.ready = True
                return True
            except Exception:
                self._lose()
                raise ToolOwnershipError() from None
        finally:
            self._mutex.release()

    @contextmanager
    def _transaction_locked(self, *, maintenance=False):
        connection = self._valid_connection()
        if connection.in_transaction():
            raise ToolOwnershipError()
        transaction = connection.begin()
        db = Session(bind=connection, autoflush=False, expire_on_commit=False, join_transaction_mode="rollback_only")
        committing = False
        try:
            self._bound_waits(connection)
            if maintenance:
                connection.execute(text("SET LOCAL lock_timeout='100ms'"))
            db.begin()
            capability = OwnedQueueTransaction(self, db, transaction)
            self._current = capability
            capability.validate(db, self.engine)
            yield db, capability
            capability.validate(db, self.engine)
            db.flush()
            committing = True
            transaction.commit()
        except DBAPIError as error:
            if (maintenance and not committing and not error.connection_invalidated
                    and getattr(error.orig, "pgcode", None) in ("55P03", "40P01")):
                try:
                    if transaction.is_active:
                        transaction.rollback()
                    db.close()
                    # A short lock wait is not proof of ownership loss. No
                    # mutation escaped rollback, and no replacement checkout
                    # may stand in for the retained advisory-lock holder.
                    with connection.begin():
                        self._bound_waits(connection)
                        self._probe()
                except Exception:
                    self._lose()
                    raise ToolOwnershipError() from None
                raise ToolMaintenanceBusy() from None
            self._lose()
            raise ToolOwnershipError() from None
        finally:
            self._current = None
            cleanup_failed = False
            try:
                if transaction.is_active:
                    transaction.rollback()
            except Exception:
                cleanup_failed = True
            try:
                db.close()
            except Exception:
                cleanup_failed = True
            if cleanup_failed:
                self._lose()
                raise ToolOwnershipError() from None

    @contextmanager
    def transaction(self, *, admission: bool = False, maintenance: bool = False) -> Iterator[tuple[Session, OwnedQueueTransaction]]:
        if (type(admission) is not bool or type(maintenance) is not bool or (admission and maintenance)
                or not self._mutex.acquire(timeout=MUTEX_WAIT_SECONDS)):
            raise ToolOwnershipError()
        try:
            if not self.ready:
                raise ToolOwnershipError()
            with self._transaction_locked(maintenance=maintenance) as (db, capability):
                if admission:
                    db.execute(text("SELECT pg_advisory_xact_lock(:a, :b)"),
                               {"a": ADMISSION_LOCK[0], "b": ADMISSION_LOCK[1]})
                yield db, capability
        finally:
            self._mutex.release()

    def assert_current(self, epoch: str) -> None:
        with self.transaction():
            # The expected epoch is checked under the same mutex/transaction as
            # the ownership probe; release/reacquire cannot swap it in between.
            if epoch != self.epoch:
                raise ToolOwnershipError()

    def fence(self):
        """Immediately revoke future starts and commits, then quarantine this checkout."""
        self._fenced.set()
        self.ready = False
        def close_owned():
            with self._mutex:
                # A later positive owner cannot acquire while this handle survives.
                if self._fenced.is_set():
                    self._lose()
        threading.Thread(target=close_owned, name="pdo-file-tool-quarantine", daemon=True).start()

    def release(self) -> None:
        if not self._mutex.acquire(timeout=MUTEX_WAIT_SECONDS):
            # Deny future use immediately; keep the connection out of the pool.
            self.ready = False
            raise ToolOwnershipError()
        try:
            connection = self._connection
            if connection is None:
                self.ready = False
                return
            try:
                self._valid_connection()
                with connection.begin():
                    self._bound_waits(connection)
                    self._probe()
                    if not connection.scalar(text("SELECT pg_advisory_unlock(:a, :b)"),
                                             {"a": OWNER_LOCK[0], "b": OWNER_LOCK[1]}):
                        raise ToolOwnershipError()
                self._close_detached(connection)
                self._pid = self.epoch = None
                self.ready = False
            except Exception:
                self._lose()
                raise ToolOwnershipError() from None
        finally:
            self._mutex.release()


@dataclass(frozen=True)
class ToolState:
    state_version: int
    accepted_at: float
    authorization_expires_at: float
    phase: str = "pre_lease"
    status: str = "queued"
    next_deadline_at: float | None = None
    lease_id: str | None = None
    lease_owner_epoch: str | None = None
    lease_started_at: float | None = None
    lease_expires_at: float | None = None
    call_observed_at: float | None = None
    terminal_reason: str | None = None

    def __post_init__(self):
        _time(self.accepted_at)
        _time(self.authorization_expires_at)
        if (type(self.state_version) is not int or self.state_version < 1
                or self.authorization_expires_at != self.accepted_at + AUTHORIZATION_SECONDS):
            raise ToolOwnershipError("tool.invalid_request")
        if self.phase not in ("pre_lease", "active_lease", "terminal"):
            raise ToolOwnershipError("tool.invalid_request")
        lease = (self.lease_id, self.lease_owner_epoch, self.lease_started_at, self.lease_expires_at, self.call_observed_at)
        if any(x is not None for x in lease):
            if any(x is None for x in lease):
                raise ToolOwnershipError("tool.invalid_request")
            for value in (self.lease_started_at, self.lease_expires_at, self.call_observed_at):
                _time(value)
            if (self.lease_started_at < self.accepted_at or self.call_observed_at != self.lease_started_at
                    or self.lease_expires_at != min(self.authorization_expires_at, self.lease_started_at + READ_LEASE_SECONDS)
                    or self.lease_expires_at <= self.lease_started_at):
                raise ToolOwnershipError("tool.invalid_request")
            for value in (self.lease_id, self.lease_owner_epoch):
                if type(value) is not str or value != str(uuid.UUID(value)):
                    raise ToolOwnershipError("tool.invalid_request")
        if self.phase == "pre_lease":
            valid = self.status == "queued" and all(x is None for x in lease) and self.next_deadline_at == self.authorization_expires_at and self.terminal_reason is None
        elif self.phase == "active_lease":
            valid = self.status in ("starting", "running") and all(x is not None for x in lease) and self.next_deadline_at == self.lease_expires_at and self.terminal_reason is None
        else:
            valid = self.next_deadline_at is None and (
                (self.status == "completed" and self.terminal_reason is None and self.lease_id is not None)
                or (self.status == "cancelled" and self.terminal_reason == "tool.cancelled")
                or (self.status == "failed" and self.terminal_reason in ("tool.authorization_expired", "tool.authorization_revoked", "tool.execution_interrupted", "tool.unavailable", "tool.read_failed")))
        if not valid:
            raise ToolOwnershipError("tool.invalid_request")

    @classmethod
    def accepted(cls, now: float):
        _time(now)
        return cls(1, now, now + AUTHORIZATION_SECONDS, next_deadline_at=now + AUTHORIZATION_SECONDS)


def _time(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ToolOwnershipError("tool.invalid_request")


def _terminal(state, status, reason):
    return replace(state, state_version=state.state_version + 1, phase="terminal",
                   status=status, next_deadline_at=None, terminal_reason=reason)


def advance(state: ToolState, *, action: str, now: float, epoch: str, expected_version: int,
            lease_id: str | None = None, owner_live: bool = True, authority_current: bool = True,
            capability: bool | None = None) -> ToolState:
    """Pure transition; caller must persist version CAS under its owned DB lock.

    owner_live/authority_current/capability are trusted owner observations, never
    request booleans. This function does not turn them into a read grant.
    """
    _time(now)
    if capability is not None and type(capability) is not bool:
        raise ToolOwnershipError("tool.invalid_request")
    if action not in {"tick", "ack", "busy", "reply", "disconnect", "begin", "start", "complete", "fail", "cancel", "stop", "runtime_exit", "revoke", "recover"}:
        raise ToolOwnershipError("tool.invalid_request")
    if owner_live is not True or type(expected_version) is not int or expected_version != state.state_version:
        raise ToolOwnershipError()
    try:
        if epoch != str(uuid.UUID(epoch)):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ToolOwnershipError() from None
    if state.phase == "terminal":
        return state
    if now < state.accepted_at:
        raise ToolOwnershipError()
    if state.phase == "active_lease" and state.lease_owner_epoch != epoch:
        if action == "recover":
            return _terminal(state, "failed", "tool.execution_interrupted")
        raise ToolOwnershipError()
    deadline = state.lease_expires_at if state.phase == "active_lease" else state.authorization_expires_at
    if now >= deadline:
        return _terminal(state, "failed", "tool.execution_interrupted" if state.phase == "active_lease" else "tool.authorization_expired")
    if authority_current is not True or action == "revoke":
        return _terminal(state, "failed", "tool.authorization_revoked")
    if action in ("cancel", "stop"):
        return _terminal(state, "cancelled", "tool.cancelled")
    if action == "runtime_exit":
        return _terminal(state, "failed", "tool.execution_interrupted")
    if capability is False:
        return _terminal(state, "failed", "tool.unavailable")
    if action == "begin" and state.phase == "pre_lease":
        expires = min(state.authorization_expires_at, now + READ_LEASE_SECONDS)
        return replace(state, state_version=state.state_version + 1, phase="active_lease", status="starting",
                       next_deadline_at=expires, lease_id=str(uuid.uuid4()), lease_owner_epoch=epoch,
                       lease_started_at=now, lease_expires_at=expires, call_observed_at=now)
    if action in ("start", "complete", "fail"):
        assert_reader_start(state, now=now, epoch=epoch, lease_id=lease_id, expected_version=expected_version,
                            owner_live=owner_live, authority_current=authority_current)
        if action == "start":
            return state if state.status == "running" else replace(state, state_version=state.state_version+1, status="running")
        return _terminal(state, "completed" if action == "complete" else "failed", None if action == "complete" else "tool.read_failed")
    return state


def assert_reader_start(state: ToolState, *, now: float, epoch: str, lease_id: str,
                        expected_version: int, owner_live: bool = True, authority_current: bool = True) -> None:
    """Recheck at delayed executor start, before *any* root/stat/open/read.

    This assertion performs no I/O and is not an executor. A later adapter must
    load state/authority from its owner and discard late bytes after a second CAS.
    Cancelling a waiter never proves already-issued OS I/O was cancelled.
    """
    _time(now)
    if (owner_live is not True or authority_current is not True or type(expected_version) is not int
            or state.state_version != expected_version or state.phase != "active_lease"
            or state.status not in ("starting", "running") or lease_id is None or state.lease_id != lease_id
            or state.lease_owner_epoch != epoch or now < state.lease_started_at
            or now >= min(state.authorization_expires_at, state.lease_expires_at)):
        raise ToolOwnershipError()


def assert_admission_capacity(active_runtime_ids: tuple[str, ...], runtime_id: str) -> None:
    """Pure count rule; future caller holds ADMISSION_LOCK for count + insert.

    This does not count JSON, create a grant or establish a durable32-row bound.
    The current schema lacks the reviewed typed issuance provenance.
    """
    if type(active_runtime_ids) is not tuple or any(type(x) is not str for x in active_runtime_ids):
        raise ToolOwnershipError("tool.invalid_request")
    if len(active_runtime_ids) >= MAX_ACTIVE or active_runtime_ids.count(runtime_id) >= MAX_ACTIVE_PER_RUNTIME:
        raise ToolOwnershipError("tool.capacity_exceeded")


class ToolDeadlineSupervisor:
    """One durable queue sweeper per positively owned PostgreSQL session."""
    def __init__(self, service):
        self.service = service
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="pdo-file-tool-deadlines", daemon=True)
        self._upper = self._after = None
        self._pending = []
        self._busy_cycle = False

    def wake(self):
        self._wake.set()

    def _next_projection(self):
        if not self._pending:
            with self.service.owner.transaction() as (db, _):
                self._upper, self._pending = self.service.repair_candidates(db, self._after, self._upper)
            if not self._pending:
                self._upper = self._after = None
                if self._busy_cycle:
                    self._busy_cycle = False
                    raise ToolMaintenanceBusy()
                return False
        target = self._pending.pop(0)
        self._after = tuple(target)
        try:
            self.service.project(str(target[1]))
        except ToolMaintenanceBusy:
            # Advance this cycle's cursor, leave the durable marker pending,
            # and retry after visiting the other origins up to the same bound.
            self._busy_cycle = True
        return True

    def initial_repair(self):
        while self._next_projection():
            self.service.reconcile(self.service.owner.transaction, recovery=True)

    def start(self):
        self._thread.start()

    def _run(self):
        import time
        while not self._stop.is_set():
            cycle_start = time.monotonic()
            try:
                self.service.reconcile(self.service.owner.transaction)
                self._next_projection()
            except Exception:
                self.service._fault("ownership_lost" if not self.service.owner.ready else "projection_backlog")
                if not self.service.owner.ready:
                    return
            self._wake.wait(max(0, SWEEP_INTERVAL_SECONDS - (time.monotonic()-cycle_start)))
            self._wake.clear()

    def stop(self):
        import time
        deadline = time.monotonic() + TERMINALIZATION_TARGET_SECONDS
        self._stop.set()
        self.wake()
        if self._thread.is_alive():
            self._thread.join(max(0, deadline-time.monotonic()))
        def release():
            try:
                if self.service.owner.ready:
                    self.service.reconcile(self.service.owner.transaction, shutdown=True)
                    self.service.owner.release()
            except Exception:
                self.service._fault("shutdown_unsettled")
                self.service.owner.fence()
        if not self._thread.is_alive():
            worker = threading.Thread(target=release, name="pdo-file-tool-release", daemon=True)
            worker.start()
            worker.join(max(0, deadline-time.monotonic()))
            if not worker.is_alive():
                return
        self.service._fault("shutdown_unsettled")
        self.service.owner.fence()
