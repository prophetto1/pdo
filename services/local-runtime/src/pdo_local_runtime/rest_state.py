"""Non-secret local custody/spool state for the Phase 3 REST runtime host.

Lives in the same user-scoped SQLite database as the legacy gRPC bindings but
uses its own tables so the legacy schema/version stays compatible. No cloud
credentials, access tokens, refresh tokens or message bodies are stored here.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pdo_local_runtime.config import RestBindingConfig

REST_SCHEMA_VERSION = 1
_PENDING_STATES = frozenset({"fetched", "confirmed"})
_SPOOL_STATES = frozenset({"pending", "committed", "interrupted_unverified"})


_SAFE_SPOOL_KEYS: dict[str, tuple[str, ...]] = {
    "pair": ("host_id", "host_public_id", "local_runtime_binding_id", "organization_public_id", "project_public_id", "host_credential_expires_at", "server_time"),
    "enroll": ("host_id", "host_public_id", "local_runtime_binding_id", "organization_public_id", "project_public_id", "host_credential_expires_at", "server_time"),
    "register": ("runtime_registration_id", "runtime_registration_public_id", "server_time"),
    "refresh": ("runtime_registration_id", "runtime_registration_public_id", "server_time"),
    "claim": ("attempt_id", "attempt_number", "fence", "status", "lease_seconds", "lease_expires_at"),
    "heartbeat": ("attempt_id", "status", "lease_expires_at"),
    "inbox_read": ("cursor", "message_count"),
    "read_inbox": ("cursor", "message_count"),
    "read": ("cursor", "message_count"),
    "message": ("message_id", "status"),
    "receipt": ("receipt_id", "message_id", "basis", "status"),
    "action": ("action_id", "outcome", "status"),
    "complete": ("attempt_id", "status", "artifact_id", "handoff_id", "run_status"),
    "fail": ("attempt_id", "status", "error_code", "retry_scheduled", "run_status", "stage_status"),
    "release": ("attempt_id", "status", "released_at"),
}


def safe_spool_response(operation: str, response: Any) -> dict[str, Any]:
    """Project an upstream response to non-secret operation metadata only.

    Bearers, prompts/context, inbox bodies, receipt nonces/proofs and tool
    evidence are never stored, even if a caller passes the raw response.
    """
    if not isinstance(response, dict):
        return {}
    allowed = _SAFE_SPOOL_KEYS.get(str(operation or "").strip().lower())
    if not allowed:
        return {}
    projected: dict[str, Any] = {}
    for key in allowed:
        if key not in response:
            continue
        value = response[key]
        if value is None or isinstance(value, (bool, int, float)):
            projected[key] = value
        elif isinstance(value, str):
            if len(value) > 200 or any(character in value for character in "\r\n\0"):
                continue
            projected[key] = value
    return projected


class RestStateError(RuntimeError):
    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        super().__init__(safe_message)


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class RuntimeRegistrationRecord:
    runtime_registration_public_id: str
    runtime_registration_id: str
    binding_public_id: str
    agent_public_id: str
    room_session_id: str
    harness_profile_id: str
    model_profile_id: str | None
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class PendingInboxItem:
    runtime_registration_public_id: str
    agent_public_id: str
    run_id: str
    message_id: str
    inbox_sequence: int
    content_sha256: str
    fetch_attempt_id: str
    fetch_nonce_hash: str
    state: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredAttempt:
    runtime_registration_public_id: str
    attempt_id: str
    attempt_number: int
    fence: int
    run_id: str
    run_stage_id: str
    stage_key: str
    agent_public_id: str
    context_json: str
    lease_expires_at: float
    status: str
    terminal_outcome: str | None
    updated_at: str


@dataclass(frozen=True, slots=True)
class SpoolOperation:
    scope_kind: str
    scope_key: str
    operation: str
    idempotency_key: str
    attempt_id: str | None
    fence: int | None
    request_sha256: str
    payload_ref: str | None
    state: str
    response_json: str | None
    created_at: str
    updated_at: str


_REST_TABLES = (
    """
    CREATE TABLE IF NOT EXISTS rest_bindings (
      binding_public_id TEXT PRIMARY KEY,
      host_id TEXT NOT NULL,
      host_public_id TEXT NOT NULL,
      organization_public_id TEXT NOT NULL,
      project_public_id TEXT NOT NULL,
      installation_id TEXT NOT NULL,
      runtime_base_url TEXT NOT NULL,
      allow_insecure_loopback INTEGER NOT NULL CHECK (allow_insecure_loopback IN (0, 1)),
      credential_account TEXT NOT NULL UNIQUE,
      status TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runtime_registrations (
      runtime_registration_public_id TEXT PRIMARY KEY,
      runtime_registration_id TEXT NOT NULL,
      binding_public_id TEXT NOT NULL REFERENCES rest_bindings(binding_public_id) ON DELETE CASCADE,
      agent_public_id TEXT NOT NULL,
      room_session_id TEXT NOT NULL,
      harness_profile_id TEXT NOT NULL,
      model_profile_id TEXT,
      status TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rest_runtime_targets (
      binding_public_id TEXT NOT NULL REFERENCES rest_bindings(binding_public_id) ON DELETE CASCADE,
      agent_public_id TEXT NOT NULL,
      room_session_id TEXT NOT NULL,
      harness_profile_id TEXT NOT NULL,
      model_profile_id TEXT,
      harness_kind TEXT NOT NULL,
      harness_command TEXT,
      harness_args_json TEXT,
      workspace_directory TEXT,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      PRIMARY KEY (binding_public_id, agent_public_id, room_session_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS registration_cursors (
      runtime_registration_public_id TEXT NOT NULL,
      agent_public_id TEXT NOT NULL,
      run_id TEXT NOT NULL,
      cursor_floor INTEGER NOT NULL DEFAULT 0 CHECK (cursor_floor >= 0),
      cursor_sequence INTEGER NOT NULL DEFAULT 0 CHECK (cursor_sequence >= 0),
      cursor_message_id TEXT,
      updated_at TEXT NOT NULL,
      PRIMARY KEY (runtime_registration_public_id, agent_public_id, run_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_inbox (
      runtime_registration_public_id TEXT NOT NULL,
      agent_public_id TEXT NOT NULL,
      run_id TEXT NOT NULL,
      message_id TEXT NOT NULL,
      inbox_sequence INTEGER NOT NULL CHECK (inbox_sequence > 0),
      content_sha256 TEXT NOT NULL,
      fetch_attempt_id TEXT NOT NULL,
      fetch_nonce_hash TEXT NOT NULL,
      state TEXT NOT NULL CHECK (state IN ('fetched', 'confirmed')),
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      PRIMARY KEY (runtime_registration_public_id, agent_public_id, run_id, message_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS attempt_state (
      runtime_registration_public_id TEXT NOT NULL,
      attempt_id TEXT PRIMARY KEY,
      attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
      fence INTEGER NOT NULL CHECK (fence >= 0),
      run_id TEXT NOT NULL,
      run_stage_id TEXT NOT NULL,
      stage_key TEXT NOT NULL,
      agent_public_id TEXT NOT NULL,
      context_json TEXT NOT NULL,
      lease_expires_at REAL NOT NULL,
      status TEXT NOT NULL CHECK (status IN ('active', 'terminal')),
      terminal_outcome TEXT,
      updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sse_cursors (
      runtime_registration_public_id TEXT PRIMARY KEY,
      last_event_id TEXT,
      updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pairing_operations (
      installation_id TEXT NOT NULL,
      runtime_base_url TEXT NOT NULL,
      idempotency_key TEXT NOT NULL,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      PRIMARY KEY (installation_id, runtime_base_url)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS spool_operations (
      scope_kind TEXT NOT NULL,
      scope_key TEXT NOT NULL,
      operation TEXT NOT NULL,
      idempotency_key TEXT NOT NULL,
      attempt_id TEXT,
      fence INTEGER,
      request_sha256 TEXT NOT NULL,
      payload_ref TEXT,
      state TEXT NOT NULL CHECK (state IN ('pending', 'committed', 'interrupted_unverified')),
      response_json TEXT,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      PRIMARY KEY (scope_kind, scope_key, operation, idempotency_key)
    )
    """,
)


class RestRuntimeState:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            for statement in _REST_TABLES:
                connection.execute(statement)
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(registration_cursors)").fetchall()
            }
            for column, definition in (
                ("cursor_sequence", "INTEGER NOT NULL DEFAULT 0"),
                ("cursor_message_id", "TEXT"),
            ):
                if column not in columns:
                    connection.execute(f"ALTER TABLE registration_cursors ADD COLUMN {column} {definition}")
            attempt_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(attempt_state)").fetchall()
            }
            if "terminal_outcome" not in attempt_columns:
                connection.execute("ALTER TABLE attempt_state ADD COLUMN terminal_outcome TEXT")
            target_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(rest_runtime_targets)").fetchall()
            }
            for column, definition in (
                ("harness_command", "TEXT"),
                ("harness_args_json", "TEXT"),
                ("workspace_directory", "TEXT"),
            ):
                if column not in target_columns:
                    connection.execute(f"ALTER TABLE rest_runtime_targets ADD COLUMN {column} {definition}")
            connection.commit()
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def close(self) -> None:
        pass

    def add_rest_binding(self, config: RestBindingConfig) -> None:
        now = _now()
        try:
            with self._transaction() as connection:
                connection.execute(
                    """
                    INSERT INTO rest_bindings(
                      binding_public_id, host_id, host_public_id, organization_public_id,
                      project_public_id, installation_id, runtime_base_url,
                      allow_insecure_loopback, credential_account, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                    """,
                    (
                        config.binding_public_id, config.host_id, config.host_public_id,
                        config.organization_public_id, config.project_public_id,
                        str(config.installation_id), config.runtime_base_url,
                        int(config.allow_insecure_loopback), config.credential_account, now, now,
                    ),
                )
        except sqlite3.IntegrityError:
            raise RestStateError("binding_conflict", "local REST binding configuration conflicts") from None

    @staticmethod
    def _rest_binding_from_row(row: sqlite3.Row) -> RestBindingConfig:
        return RestBindingConfig(
            binding_public_id=row["binding_public_id"],
            host_id=row["host_id"],
            host_public_id=row["host_public_id"],
            organization_public_id=row["organization_public_id"],
            project_public_id=row["project_public_id"],
            installation_id=uuid.UUID(row["installation_id"]),
            runtime_base_url=row["runtime_base_url"],
            allow_insecure_loopback=bool(row["allow_insecure_loopback"]),
            credential_account=row["credential_account"],
        )

    def list_active_rest_bindings(self) -> tuple[RestBindingConfig, ...]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM rest_bindings WHERE status = 'active' ORDER BY created_at, binding_public_id"
            ).fetchall()
            return tuple(self._rest_binding_from_row(row) for row in rows)
        finally:
            connection.close()

    def get_rest_binding(self, binding_public_id: str) -> RestBindingConfig | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM rest_bindings WHERE binding_public_id = ?", (str(binding_public_id),)
            ).fetchone()
            return None if row is None else self._rest_binding_from_row(row)
        finally:
            connection.close()

    def mark_rest_binding_revoked(self, binding_public_id: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "UPDATE rest_bindings SET status='revoked', updated_at=? WHERE binding_public_id=?",
                (_now(), str(binding_public_id)),
            )

    def add_runtime_target(
        self,
        *,
        binding_public_id: str,
        agent_public_id: str,
        room_session_id: str,
        harness_profile_id: str,
        harness_kind: str,
        model_profile_id: str | None = None,
        harness_command: str | None = None,
        harness_args: list[str] | tuple[str, ...] | None = None,
        workspace_directory: str | None = None,
    ) -> None:
        now = _now()
        if harness_kind not in {"codex", "hermes"}:
            raise RestStateError("invalid_harness_kind", "harness_kind must be codex or hermes")
        if workspace_directory is not None:
            candidate = Path(str(workspace_directory)).expanduser()
            if not candidate.is_dir():
                raise RestStateError("workspace_unapproved", "workspace_directory must be an existing approved project folder")
            workspace_directory = str(candidate.resolve())
        args_json = json.dumps(list(harness_args), separators=(",", ":")) if harness_args is not None else None
        with self._transaction() as connection:
            connection.execute(
                """
                INSERT INTO rest_runtime_targets(
                  binding_public_id, agent_public_id, room_session_id, harness_profile_id,
                  model_profile_id, harness_kind, harness_command, harness_args_json,
                  workspace_directory, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(binding_public_id, agent_public_id, room_session_id) DO UPDATE SET
                  harness_profile_id=excluded.harness_profile_id,
                  model_profile_id=excluded.model_profile_id,
                  harness_kind=excluded.harness_kind,
                  harness_command=excluded.harness_command,
                  harness_args_json=excluded.harness_args_json,
                  workspace_directory=excluded.workspace_directory,
                  updated_at=excluded.updated_at
                """,
                (binding_public_id, agent_public_id, room_session_id, harness_profile_id,
                 model_profile_id, harness_kind, harness_command, args_json,
                 workspace_directory, now, now),
            )

    def list_runtime_targets(self, binding_public_id: str | None = None) -> tuple[dict[str, Any], ...]:
        connection = self._connect()
        try:
            if binding_public_id is None:
                rows = connection.execute("SELECT * FROM rest_runtime_targets ORDER BY created_at").fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM rest_runtime_targets WHERE binding_public_id=? ORDER BY created_at",
                    (str(binding_public_id),),
                ).fetchall()
            targets: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                raw_args = item.pop("harness_args_json", None)
                item["harness_args"] = json.loads(raw_args) if raw_args else []
                targets.append(item)
            return tuple(targets)
        finally:
            connection.close()

    def delete_runtime_target(self, *, binding_public_id: str, agent_public_id: str, room_session_id: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "DELETE FROM rest_runtime_targets WHERE binding_public_id=? AND agent_public_id=? AND room_session_id=?",
                (binding_public_id, agent_public_id, room_session_id),
            )

    def upsert_registration(
        self,
        *,
        runtime_registration_public_id: str,
        runtime_registration_id: str,
        binding_public_id: str,
        agent_public_id: str,
        room_session_id: str,
        harness_profile_id: str,
        model_profile_id: str | None = None,
    ) -> None:
        now = _now()
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT created_at FROM runtime_registrations WHERE runtime_registration_public_id = ?",
                (runtime_registration_public_id,),
            ).fetchone()
            created = now if existing is None else existing["created_at"]
            connection.execute(
                """
                INSERT INTO runtime_registrations(
                  runtime_registration_public_id, runtime_registration_id, binding_public_id,
                  agent_public_id, room_session_id, harness_profile_id, model_profile_id,
                  status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                ON CONFLICT(runtime_registration_public_id) DO UPDATE SET
                  runtime_registration_id=excluded.runtime_registration_id,
                  binding_public_id=excluded.binding_public_id,
                  agent_public_id=excluded.agent_public_id,
                  room_session_id=excluded.room_session_id,
                  harness_profile_id=excluded.harness_profile_id,
                  model_profile_id=excluded.model_profile_id,
                  status='active', updated_at=excluded.updated_at
                """,
                (
                    runtime_registration_public_id, runtime_registration_id, binding_public_id,
                    agent_public_id, room_session_id, harness_profile_id, model_profile_id, created, now,
                ),
            )

    @staticmethod
    def _registration_from_row(row: sqlite3.Row) -> RuntimeRegistrationRecord:
        return RuntimeRegistrationRecord(
            runtime_registration_public_id=row["runtime_registration_public_id"],
            runtime_registration_id=row["runtime_registration_id"],
            binding_public_id=row["binding_public_id"],
            agent_public_id=row["agent_public_id"],
            room_session_id=row["room_session_id"],
            harness_profile_id=row["harness_profile_id"],
            model_profile_id=row["model_profile_id"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list_registrations(self, binding_public_id: str | None = None) -> tuple[RuntimeRegistrationRecord, ...]:
        connection = self._connect()
        try:
            if binding_public_id is None:
                rows = connection.execute(
                    "SELECT * FROM runtime_registrations WHERE status='active' ORDER BY created_at"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM runtime_registrations WHERE status='active' AND binding_public_id=? ORDER BY created_at",
                    (str(binding_public_id),),
                ).fetchall()
            return tuple(self._registration_from_row(row) for row in rows)
        finally:
            connection.close()

    def get_sse_cursor(self, runtime_registration_public_id: str) -> str | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT last_event_id FROM sse_cursors WHERE runtime_registration_public_id=?",
                (runtime_registration_public_id,),
            ).fetchone()
            return None if row is None else row["last_event_id"]
        finally:
            connection.close()

    def set_sse_cursor(self, runtime_registration_public_id: str, last_event_id: str | None) -> None:
        now = _now()
        with self._transaction() as connection:
            connection.execute(
                """
                INSERT INTO sse_cursors(runtime_registration_public_id, last_event_id, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(runtime_registration_public_id) DO UPDATE SET
                  last_event_id=excluded.last_event_id, updated_at=excluded.updated_at
                """,
                (runtime_registration_public_id, last_event_id, now),
            )

    def mark_registration_revoked(self, runtime_registration_public_id: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "UPDATE runtime_registrations SET status='revoked', updated_at=? WHERE runtime_registration_public_id=?",
                (_now(), runtime_registration_public_id),
            )

    # ---- scoped cursor + pending inbox ----

    def cursor_floor(self, *, runtime_registration_public_id: str, agent_public_id: str, run_id: str) -> int:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT cursor_floor FROM registration_cursors WHERE "
                "runtime_registration_public_id=? AND agent_public_id=? AND run_id=?",
                (runtime_registration_public_id, agent_public_id, run_id),
            ).fetchone()
            return 0 if row is None else int(row["cursor_floor"])
        finally:
            connection.close()

    def rest_cursor(self, *, runtime_registration_public_id: str, agent_public_id: str, run_id: str) -> tuple[str | None, int]:
        """Return the exact Phase 2 opaque after_cursor UUID and its inbox_sequence."""
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT cursor_message_id, cursor_sequence FROM registration_cursors WHERE "
                "runtime_registration_public_id=? AND agent_public_id=? AND run_id=?",
                (runtime_registration_public_id, agent_public_id, run_id),
            ).fetchone()
            if row is None:
                return None, 0
            return row["cursor_message_id"], int(row["cursor_sequence"])
        finally:
            connection.close()

    def set_rest_cursor(
        self,
        *,
        runtime_registration_public_id: str,
        agent_public_id: str,
        run_id: str,
        cursor_message_id: str | None,
        cursor_sequence: int,
    ) -> None:
        if cursor_sequence < 0:
            raise RestStateError("invalid_cursor", "cursor sequence must be nonnegative")
        if cursor_message_id is not None:
            try:
                uuid.UUID(str(cursor_message_id))
            except (ValueError, TypeError, AttributeError):
                raise RestStateError("invalid_cursor", "cursor message id must be a UUID") from None
        now = _now()
        with self._transaction() as connection:
            connection.execute(
                """
                INSERT INTO registration_cursors(
                  runtime_registration_public_id, agent_public_id, run_id,
                  cursor_floor, cursor_sequence, cursor_message_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(runtime_registration_public_id, agent_public_id, run_id)
                DO UPDATE SET cursor_floor=excluded.cursor_floor,
                  cursor_sequence=excluded.cursor_sequence,
                  cursor_message_id=excluded.cursor_message_id,
                  updated_at=excluded.updated_at
                """,
                (runtime_registration_public_id, agent_public_id, run_id, int(cursor_sequence), int(cursor_sequence), cursor_message_id, now),
            )

    def set_cursor_floor(self, *, runtime_registration_public_id: str, agent_public_id: str, run_id: str, cursor_floor: int) -> None:
        if cursor_floor < 0:
            raise RestStateError("invalid_cursor", "cursor floor must be nonnegative")
        now = _now()
        with self._transaction() as connection:
            connection.execute(
                """
                INSERT INTO registration_cursors(
                  runtime_registration_public_id, agent_public_id, run_id, cursor_floor, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(runtime_registration_public_id, agent_public_id, run_id)
                DO UPDATE SET cursor_floor=excluded.cursor_floor, updated_at=excluded.updated_at
                """,
                (runtime_registration_public_id, agent_public_id, run_id, int(cursor_floor), now),
            )

    def add_pending_message(
        self,
        *,
        runtime_registration_public_id: str,
        agent_public_id: str,
        run_id: str,
        message_id: str,
        inbox_sequence: int,
        content_sha256: str,
        fetch_attempt_id: str,
        fetch_nonce_hash: str,
    ) -> PendingInboxItem:
        now = _now()
        with self._transaction() as connection:
            connection.execute(
                """
                INSERT INTO pending_inbox(
                  runtime_registration_public_id, agent_public_id, run_id, message_id,
                  inbox_sequence, content_sha256, fetch_attempt_id, fetch_nonce_hash,
                  state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'fetched', ?, ?)
                ON CONFLICT(runtime_registration_public_id, agent_public_id, run_id, message_id)
                DO UPDATE SET inbox_sequence=excluded.inbox_sequence,
                  content_sha256=excluded.content_sha256,
                  fetch_attempt_id=excluded.fetch_attempt_id,
                  fetch_nonce_hash=excluded.fetch_nonce_hash,
                  updated_at=excluded.updated_at
                """,
                (
                    runtime_registration_public_id, agent_public_id, run_id, message_id,
                    int(inbox_sequence), content_sha256, fetch_attempt_id, fetch_nonce_hash, now, now,
                ),
            )
        return PendingInboxItem(
            runtime_registration_public_id, agent_public_id, run_id, message_id,
            int(inbox_sequence), content_sha256, fetch_attempt_id, fetch_nonce_hash,
            "fetched", now, now,
        )

    def list_pending_messages(self, *, runtime_registration_public_id: str, agent_public_id: str, run_id: str) -> tuple[PendingInboxItem, ...]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM pending_inbox WHERE runtime_registration_public_id=? "
                "AND agent_public_id=? AND run_id=? ORDER BY inbox_sequence, message_id",
                (runtime_registration_public_id, agent_public_id, run_id),
            ).fetchall()
            return tuple(
                PendingInboxItem(
                    row["runtime_registration_public_id"], row["agent_public_id"], row["run_id"],
                    row["message_id"], int(row["inbox_sequence"]), row["content_sha256"],
                    row["fetch_attempt_id"], row["fetch_nonce_hash"], row["state"],
                    row["created_at"], row["updated_at"],
                )
                for row in rows
            )
        finally:
            connection.close()

    def confirm_pending_message(self, *, runtime_registration_public_id: str, agent_public_id: str, run_id: str, message_id: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "UPDATE pending_inbox SET state='confirmed', updated_at=? WHERE "
                "runtime_registration_public_id=? AND agent_public_id=? AND run_id=? AND message_id=?",
                (_now(), runtime_registration_public_id, agent_public_id, run_id, message_id),
            )

    def advance_cursor_contiguous(self, *, runtime_registration_public_id: str, agent_public_id: str, run_id: str) -> int:
        """Advance the durable floor only over the contiguous confirmed prefix."""
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT cursor_floor FROM registration_cursors WHERE "
                "runtime_registration_public_id=? AND agent_public_id=? AND run_id=?",
                (runtime_registration_public_id, agent_public_id, run_id),
            ).fetchone()
            floor = 0 if row is None else int(row["cursor_floor"])
            pending = connection.execute(
                "SELECT message_id, inbox_sequence, state FROM pending_inbox WHERE "
                "runtime_registration_public_id=? AND agent_public_id=? AND run_id=? "
                "AND inbox_sequence > ? ORDER BY inbox_sequence, message_id",
                (runtime_registration_public_id, agent_public_id, run_id, floor),
            ).fetchall()
            cursor_row = connection.execute(
                "SELECT cursor_message_id, cursor_sequence FROM registration_cursors WHERE "
                "runtime_registration_public_id=? AND agent_public_id=? AND run_id=?",
                (runtime_registration_public_id, agent_public_id, run_id),
            ).fetchone()
            confirmed_id = None if cursor_row is None else cursor_row["cursor_message_id"]
            confirmed_seq = 0 if cursor_row is None else int(cursor_row["cursor_sequence"])
            for item in pending:
                if item["state"] != "confirmed":
                    break
                floor = int(item["inbox_sequence"])
                confirmed_seq = floor
                confirmed_id = item["message_id"]
                connection.execute(
                    "DELETE FROM pending_inbox WHERE runtime_registration_public_id=? AND "
                    "agent_public_id=? AND run_id=? AND message_id=?",
                    (runtime_registration_public_id, agent_public_id, run_id, item["message_id"]),
                )
            now = _now()
            connection.execute(
                """
                INSERT INTO registration_cursors(
                  runtime_registration_public_id, agent_public_id, run_id,
                  cursor_floor, cursor_sequence, cursor_message_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(runtime_registration_public_id, agent_public_id, run_id)
                DO UPDATE SET cursor_floor=MAX(cursor_floor, excluded.cursor_floor),
                  cursor_sequence=excluded.cursor_sequence,
                  cursor_message_id=excluded.cursor_message_id,
                  updated_at=excluded.updated_at
                """,
                (runtime_registration_public_id, agent_public_id, run_id, floor, confirmed_seq, confirmed_id, now),
            )
            return confirmed_seq

    # ---- attempt/lease state ----

    def record_attempt(
        self,
        *,
        runtime_registration_public_id: str,
        attempt_id: str,
        attempt_number: int,
        fence: int,
        run_id: str,
        run_stage_id: str,
        stage_key: str,
        agent_public_id: str,
        context: dict[str, Any],
        lease_expires_at: float,
    ) -> StoredAttempt:
        now = _now()
        with self._transaction() as connection:
            connection.execute(
                """
                INSERT INTO attempt_state(
                  runtime_registration_public_id, attempt_id, attempt_number, fence,
                  run_id, run_stage_id, stage_key, agent_public_id, context_json,
                  lease_expires_at, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                ON CONFLICT(attempt_id) DO UPDATE SET
                  attempt_number=excluded.attempt_number, fence=excluded.fence,
                  lease_expires_at=excluded.lease_expires_at, status='active',
                  context_json=excluded.context_json, updated_at=excluded.updated_at
                """,
                (
                    runtime_registration_public_id, attempt_id, int(attempt_number), int(fence),
                    run_id, run_stage_id, stage_key, agent_public_id,
                    "{}",
                    float(lease_expires_at), now,
                ),
            )
        return StoredAttempt(
            runtime_registration_public_id, attempt_id, int(attempt_number), int(fence),
            run_id, run_stage_id, stage_key, agent_public_id,
            "{}",
            float(lease_expires_at), "active", None, now,
        )

    def get_active_attempt(self, runtime_registration_public_id: str) -> StoredAttempt | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM attempt_state WHERE runtime_registration_public_id=? AND status='active' "
                "ORDER BY updated_at DESC, attempt_id LIMIT 1",
                (runtime_registration_public_id,),
            ).fetchone()
            if row is None:
                return None
            return StoredAttempt(
                row["runtime_registration_public_id"], row["attempt_id"], int(row["attempt_number"]),
                int(row["fence"]), row["run_id"], row["run_stage_id"], row["stage_key"],
                row["agent_public_id"], row["context_json"], float(row["lease_expires_at"]),
                row["status"], row["terminal_outcome"], row["updated_at"],
            )
        finally:
            connection.close()

    _TERMINAL_OUTCOMES = frozenset({"succeeded", "failed", "released", "expired", "cancelled"})

    def mark_attempt_terminal(self, attempt_id: str, outcome: str) -> None:
        """Persist only a cloud-reported terminal outcome; never assume success."""
        if outcome not in self._TERMINAL_OUTCOMES:
            raise RestStateError("invalid_attempt_outcome", "cloud-reported attempt outcome is invalid")
        with self._transaction() as connection:
            updated = connection.execute(
                "UPDATE attempt_state SET status='terminal', terminal_outcome=?, updated_at=? WHERE attempt_id=?",
                (outcome, _now(), attempt_id),
            ).rowcount
            if updated != 1:
                raise RestStateError("attempt_missing", "attempt is not known locally")

    def clear_active_attempt_hint(self, runtime_registration_public_id: str) -> None:
        """Clear local active hint after cloud confirms stale_attempt (no outcome assumed)."""
        with self._transaction() as connection:
            connection.execute(
                "UPDATE attempt_state SET status='terminal', terminal_outcome=NULL, updated_at=? "
                "WHERE runtime_registration_public_id=? AND status='active'",
                (_now(), runtime_registration_public_id),
            )

    def get_attempt(self, attempt_id: str) -> StoredAttempt | None:
        connection = self._connect()
        try:
            row = connection.execute("SELECT * FROM attempt_state WHERE attempt_id=?", (str(attempt_id),)).fetchone()
            if row is None:
                return None
            return StoredAttempt(
                row["runtime_registration_public_id"], row["attempt_id"], int(row["attempt_number"]),
                int(row["fence"]), row["run_id"], row["run_stage_id"], row["stage_key"],
                row["agent_public_id"], row["context_json"], float(row["lease_expires_at"]),
                row["status"], row["terminal_outcome"], row["updated_at"],
            )
        finally:
            connection.close()

    # ---- idempotency spool (no secrets/bodies) ----

    def begin_operation(
        self,
        *,
        scope_kind: str,
        scope_key: str,
        operation: str,
        idempotency_key: str,
        attempt_id: str | None,
        fence: int | None,
        request_sha256: str,
        payload_ref: str | None = None,
    ) -> SpoolOperation:
        """Persist an idempotency key before network send; returns existing record if present."""
        now = _now()
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM spool_operations WHERE scope_kind=? AND scope_key=? AND operation=? AND idempotency_key=?",
                (scope_kind, scope_key, operation, idempotency_key),
            ).fetchone()
            if existing is None:
                connection.execute(
                    """
                    INSERT INTO spool_operations(
                      scope_kind, scope_key, operation, idempotency_key, attempt_id, fence,
                      request_sha256, payload_ref, state, response_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?)
                    """,
                    (scope_kind, scope_key, operation, idempotency_key, attempt_id, fence,
                     request_sha256, payload_ref, now, now),
                )
                existing = connection.execute(
                    "SELECT * FROM spool_operations WHERE scope_kind=? AND scope_key=? AND operation=? AND idempotency_key=?",
                    (scope_kind, scope_key, operation, idempotency_key),
                ).fetchone()
            elif existing["request_sha256"] != request_sha256:
                raise RestStateError("spool_identity", "spool operation identity changed")
            return self._spool_from_row(existing)

    @staticmethod
    def _spool_from_row(row: sqlite3.Row) -> SpoolOperation:
        return SpoolOperation(
            row["scope_kind"], row["scope_key"], row["operation"], row["idempotency_key"],
            row["attempt_id"], row["fence"], row["request_sha256"], row["payload_ref"],
            row["state"], row["response_json"], row["created_at"], row["updated_at"],
        )

    def begin_pairing(self, *, installation_id: str, runtime_base_url: str) -> str:
        """Persist a non-secret pairing operation key for lost-response retry across CLI restart."""
        now = _now()
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT idempotency_key FROM pairing_operations WHERE installation_id=? AND runtime_base_url=?",
                (installation_id, runtime_base_url),
            ).fetchone()
            if existing is not None:
                return str(existing["idempotency_key"])
            key = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO pairing_operations(installation_id, runtime_base_url, idempotency_key, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (installation_id, runtime_base_url, key, now, now),
            )
            return key

    def finish_pairing(self, *, installation_id: str, runtime_base_url: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "DELETE FROM pairing_operations WHERE installation_id=? AND runtime_base_url=?",
                (installation_id, runtime_base_url),
            )

    def complete_operation(self, *, scope_kind: str, scope_key: str, operation: str, idempotency_key: str, response: dict[str, Any]) -> None:
        projected = safe_spool_response(operation, response)
        with self._transaction() as connection:
            connection.execute(
                "UPDATE spool_operations SET state='committed', response_json=?, updated_at=? "
                "WHERE scope_kind=? AND scope_key=? AND operation=? AND idempotency_key=?",
                (json.dumps(projected, sort_keys=True, separators=(",", ":")), _now(),
                 scope_kind, scope_key, operation, idempotency_key),
            )

    def mark_operation_interrupted(self, *, scope_kind: str, scope_key: str, operation: str, idempotency_key: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "UPDATE spool_operations SET state='interrupted_unverified', updated_at=? "
                "WHERE scope_kind=? AND scope_key=? AND operation=? AND idempotency_key=? AND state='pending'",
                (_now(), scope_kind, scope_key, operation, idempotency_key),
            )

    def get_operation(self, *, scope_kind: str, scope_key: str, operation: str, idempotency_key: str) -> SpoolOperation | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM spool_operations WHERE scope_kind=? AND scope_key=? AND operation=? AND idempotency_key=?",
                (scope_kind, scope_key, operation, idempotency_key),
            ).fetchone()
            return None if row is None else self._spool_from_row(row)
        finally:
            connection.close()

    def clear_operations(self, *, scope_kind: str, scope_key: str, operation: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                "DELETE FROM spool_operations WHERE scope_kind=? AND scope_key=? AND operation=?",
                (scope_kind, scope_key, operation),
            )

    def list_operations(self, *, state: str | None = None) -> tuple[SpoolOperation, ...]:
        connection = self._connect()
        try:
            if state is None:
                rows = connection.execute("SELECT * FROM spool_operations ORDER BY created_at").fetchall()
            else:
                if state not in _SPOOL_STATES:
                    raise RestStateError("invalid_spool_state", "spool state is invalid")
                rows = connection.execute(
                    "SELECT * FROM spool_operations WHERE state=? ORDER BY created_at", (state,)
                ).fetchall()
            return tuple(self._spool_from_row(row) for row in rows)
        finally:
            connection.close()
