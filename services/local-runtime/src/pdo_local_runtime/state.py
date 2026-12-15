"""Durable, non-secret SQLite authority for the PDO local runtime."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from google.protobuf.message import DecodeError

from pdo.local_runtime.v1 import control_pb2
from pdo_local_runtime.config import BindingConfig

MAX_CONTROL_FRAME_BYTES = 1_048_576
SCHEMA_VERSION = 1
_FRAME_KINDS = frozenset(
    {
        "heartbeat",
        "acknowledgement",
        "capability_snapshot",
        "diagnostic_result",
        "runtime_event",
    }
)


class StateError(RuntimeError):
    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        super().__init__(safe_message)


@dataclass(frozen=True, slots=True)
class OutboxFrame:
    binding_public_id: str
    sequence: int
    message_id: str
    frame_kind: str
    serialized_frame: bytes
    created_at: datetime


_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE runtime_metadata (
      key TEXT PRIMARY KEY,
      value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE bindings (
      binding_public_id TEXT PRIMARY KEY,
      organization_public_id TEXT NOT NULL,
      project_public_id TEXT NOT NULL,
      installation_id TEXT NOT NULL,
      grpc_target TEXT NOT NULL,
      protocol_version INTEGER NOT NULL CHECK (protocol_version = 1),
      allow_insecure_loopback INTEGER NOT NULL CHECK (allow_insecure_loopback IN (0, 1)),
      credential_account TEXT NOT NULL UNIQUE,
      next_client_sequence INTEGER NOT NULL DEFAULT 1 CHECK (next_client_sequence > 0),
      last_acknowledged_client_sequence INTEGER NOT NULL DEFAULT 0
        CHECK (last_acknowledged_client_sequence >= 0),
      last_acknowledged_server_sequence INTEGER NOT NULL DEFAULT 0
        CHECK (last_acknowledged_server_sequence >= 0),
      status TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE client_outbox (
      binding_public_id TEXT NOT NULL REFERENCES bindings(binding_public_id) ON DELETE CASCADE,
      sequence INTEGER NOT NULL CHECK (sequence > 0),
      message_id TEXT NOT NULL,
      frame_kind TEXT NOT NULL,
      serialized_frame BLOB NOT NULL,
      created_at TEXT NOT NULL,
      PRIMARY KEY (binding_public_id, sequence),
      UNIQUE (binding_public_id, message_id)
    )
    """,
    """
    CREATE TABLE processed_server_frames (
      binding_public_id TEXT NOT NULL REFERENCES bindings(binding_public_id) ON DELETE CASCADE,
      sequence INTEGER NOT NULL CHECK (sequence > 0),
      message_id TEXT NOT NULL,
      processed_at TEXT NOT NULL,
      PRIMARY KEY (binding_public_id, sequence),
      UNIQUE (binding_public_id, message_id)
    )
    """,
)


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _uuid(value: str, field: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise StateError("invalid_uuid", f"{field} is invalid") from None


class RuntimeState:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            self._migrate(connection)
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            timeout=5.0,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _migrate(self, connection: sqlite3.Connection) -> None:
        connection.execute("BEGIN IMMEDIATE")
        try:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise StateError("schema_too_new", "local runtime state schema is unsupported")
            if version == 0:
                for statement in _SCHEMA_STATEMENTS:
                    connection.execute(statement)
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            connection.commit()
        except Exception:
            connection.rollback()
            raise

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
        """Connections are operation-scoped; this exists for daemon lifecycle symmetry."""

    def inspect_pragmas(self) -> dict[str, int | str]:
        connection = self._connect()
        try:
            return {
                "journal_mode": str(connection.execute("PRAGMA journal_mode").fetchone()[0]),
                "foreign_keys": int(connection.execute("PRAGMA foreign_keys").fetchone()[0]),
                "busy_timeout": int(connection.execute("PRAGMA busy_timeout").fetchone()[0]),
                "synchronous": int(connection.execute("PRAGMA synchronous").fetchone()[0]),
                "user_version": int(connection.execute("PRAGMA user_version").fetchone()[0]),
            }
        finally:
            connection.close()

    def get_or_create_installation_id(self) -> uuid.UUID:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT value FROM runtime_metadata WHERE key = 'installation_id'"
            ).fetchone()
            if row is None:
                installation_id = uuid.uuid4()
                connection.execute(
                    "INSERT INTO runtime_metadata(key, value) VALUES ('installation_id', ?)",
                    (str(installation_id),),
                )
                return installation_id
            try:
                return uuid.UUID(row["value"])
            except ValueError:
                raise StateError(
                    "invalid_installation_id",
                    "stored installation identity is invalid",
                ) from None

    def add_binding(self, config: BindingConfig) -> None:
        now = _now().isoformat()
        try:
            with self._transaction() as connection:
                connection.execute(
                    """
                    INSERT INTO bindings(
                      binding_public_id, organization_public_id, project_public_id,
                      installation_id, grpc_target, protocol_version,
                      allow_insecure_loopback, credential_account, status,
                      created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                    """,
                    (
                        config.binding_public_id,
                        config.organization_public_id,
                        config.project_public_id,
                        str(config.installation_id),
                        config.grpc_target,
                        config.protocol_version,
                        int(config.allow_insecure_loopback),
                        config.credential_account,
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError:
            raise StateError("binding_conflict", "local binding configuration conflicts") from None

    @staticmethod
    def _binding_from_row(row: sqlite3.Row) -> BindingConfig:
        return BindingConfig(
            binding_public_id=row["binding_public_id"],
            organization_public_id=row["organization_public_id"],
            project_public_id=row["project_public_id"],
            installation_id=uuid.UUID(row["installation_id"]),
            grpc_target=row["grpc_target"],
            protocol_version=int(row["protocol_version"]),
            allow_insecure_loopback=bool(row["allow_insecure_loopback"]),
            credential_account=row["credential_account"],
        )

    def list_active_bindings(self) -> tuple[BindingConfig, ...]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM bindings WHERE status = 'active' ORDER BY created_at, binding_public_id"
            ).fetchall()
            return tuple(self._binding_from_row(row) for row in rows)
        finally:
            connection.close()

    def list_bindings(self) -> tuple[tuple[BindingConfig, str], ...]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM bindings ORDER BY created_at, binding_public_id"
            ).fetchall()
            return tuple((self._binding_from_row(row), row["status"]) for row in rows)
        finally:
            connection.close()

    def get_binding(self, binding_id: str) -> BindingConfig | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM bindings WHERE binding_public_id = ?",
                (str(binding_id),),
            ).fetchone()
            return None if row is None else self._binding_from_row(row)
        finally:
            connection.close()

    @staticmethod
    def _parse_frame(
        binding_id: str,
        frame_kind: str,
        serialized_frame: bytes,
    ) -> tuple[str, control_pb2.ClientFrame]:
        payload = bytes(serialized_frame)
        if not payload or len(payload) > MAX_CONTROL_FRAME_BYTES:
            raise StateError("frame_size", "client frame size is invalid")
        if frame_kind not in _FRAME_KINDS:
            raise StateError("frame_kind", "client frame kind is unsupported")
        frame = control_pb2.ClientFrame()
        try:
            frame.ParseFromString(payload)
        except DecodeError:
            raise StateError("invalid_frame", "client frame serialization is invalid") from None
        if frame.WhichOneof("payload") != frame_kind or not frame.HasField("metadata"):
            raise StateError("invalid_frame", "client frame shape is invalid")
        if frame.metadata.binding_id != binding_id:
            raise StateError("scope_mismatch", "client frame binding scope does not match")
        message_id = _uuid(frame.metadata.message_id, "message_id")
        return message_id, frame

    @staticmethod
    def _serialize_frame_at_sequence(
        frame: control_pb2.ClientFrame,
        sequence: int,
    ) -> bytes:
        if frame.metadata.sequence not in {0, sequence}:
            raise StateError("sequence_mismatch", "client frame sequence is invalid")
        frame.metadata.sequence = sequence
        committed = frame.SerializeToString()
        if len(committed) > MAX_CONTROL_FRAME_BYTES:
            raise StateError("frame_size", "client frame size is invalid")
        return committed

    def _enqueue_in_transaction(
        self,
        connection: sqlite3.Connection,
        binding_id: str,
        frame_kind: str,
        frame: bytes,
    ) -> OutboxFrame:
        binding = connection.execute(
            "SELECT next_client_sequence, status FROM bindings WHERE binding_public_id = ?",
            (binding_id,),
        ).fetchone()
        if binding is None:
            raise StateError("binding_not_found", "local binding is unavailable")
        sequence = int(binding["next_client_sequence"])
        message_id, parsed = self._parse_frame(binding_id, frame_kind, frame)
        existing = connection.execute(
            """
            SELECT binding_public_id, sequence, message_id, frame_kind, serialized_frame, created_at
            FROM client_outbox WHERE binding_public_id = ? AND message_id = ?
            """,
            (binding_id, message_id),
        ).fetchone()
        if existing is not None:
            committed = self._serialize_frame_at_sequence(
                parsed,
                int(existing["sequence"]),
            )
            if (
                existing["frame_kind"] != frame_kind
                or bytes(existing["serialized_frame"]) != committed
            ):
                raise StateError(
                    "outbox_identity",
                    "client outbox frame identity changed",
                )
            return self._outbox_from_row(existing)
        if binding["status"] != "active":
            raise StateError("binding_revoked", "local binding is revoked")
        committed = self._serialize_frame_at_sequence(parsed, sequence)
        now = _now()
        connection.execute(
            """
            INSERT INTO client_outbox(
              binding_public_id, sequence, message_id, frame_kind, serialized_frame, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (binding_id, sequence, message_id, frame_kind, committed, now.isoformat()),
        )
        connection.execute(
            """
            UPDATE bindings SET next_client_sequence = ?, updated_at = ?
            WHERE binding_public_id = ?
            """,
            (sequence + 1, now.isoformat(), binding_id),
        )
        return OutboxFrame(binding_id, sequence, message_id, frame_kind, committed, now)

    def enqueue_client_frame(
        self,
        binding_id: str,
        frame_kind: str,
        frame: bytes,
    ) -> OutboxFrame:
        if not frame or len(frame) > MAX_CONTROL_FRAME_BYTES:
            raise StateError("frame_size", "client frame size is invalid")
        with self._transaction() as connection:
            return self._enqueue_in_transaction(
                connection,
                str(binding_id),
                str(frame_kind),
                bytes(frame),
            )

    @staticmethod
    def _outbox_from_row(row: sqlite3.Row) -> OutboxFrame:
        return OutboxFrame(
            binding_public_id=row["binding_public_id"],
            sequence=int(row["sequence"]),
            message_id=row["message_id"],
            frame_kind=row["frame_kind"],
            serialized_frame=bytes(row["serialized_frame"]),
            created_at=_parse_time(row["created_at"]),
        )

    def list_client_outbox(
        self,
        binding_id: str,
        after_sequence: int,
    ) -> tuple[OutboxFrame, ...]:
        if after_sequence < 0:
            raise StateError("invalid_cursor", "client outbox cursor is invalid")
        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT binding_public_id, sequence, message_id, frame_kind,
                       serialized_frame, created_at
                FROM client_outbox
                WHERE binding_public_id = ? AND sequence > ?
                ORDER BY sequence
                """,
                (str(binding_id), int(after_sequence)),
            ).fetchall()
            return tuple(self._outbox_from_row(row) for row in rows)
        finally:
            connection.close()

    def acknowledge_client_sequence(self, binding_id: str, sequence: int) -> None:
        if sequence < 0:
            raise StateError("invalid_cursor", "client acknowledgement is invalid")
        with self._transaction() as connection:
            self._acknowledge_client_in_transaction(
                connection,
                str(binding_id),
                int(sequence),
                now=_now(),
            )

    @staticmethod
    def _acknowledge_client_in_transaction(
        connection: sqlite3.Connection,
        binding_id: str,
        sequence: int,
        *,
        now: datetime,
    ) -> None:
        binding = connection.execute(
            """
            SELECT next_client_sequence, last_acknowledged_client_sequence
            FROM bindings WHERE binding_public_id = ?
            """,
            (binding_id,),
        ).fetchone()
        if binding is None:
            raise StateError("binding_not_found", "local binding is unavailable")
        current = int(binding["last_acknowledged_client_sequence"])
        if sequence <= current:
            return
        if sequence >= int(binding["next_client_sequence"]):
            raise StateError("non_contiguous_ack", "client acknowledgement is not contiguous")
        rows = connection.execute(
            """
            SELECT sequence FROM client_outbox
            WHERE binding_public_id = ? AND sequence > ? AND sequence <= ?
            ORDER BY sequence
            """,
            (binding_id, current, sequence),
        ).fetchall()
        if [int(row["sequence"]) for row in rows] != list(range(current + 1, sequence + 1)):
            raise StateError("non_contiguous_ack", "client acknowledgement is not contiguous")
        connection.execute(
            "DELETE FROM client_outbox WHERE binding_public_id = ? AND sequence <= ?",
            (binding_id, sequence),
        )
        connection.execute(
            """
            UPDATE bindings SET last_acknowledged_client_sequence = ?, updated_at = ?
            WHERE binding_public_id = ?
            """,
            (sequence, now.isoformat(), binding_id),
        )

    def server_frame_processed(
        self,
        binding_id: str,
        sequence: int,
        message_id: str,
    ) -> bool:
        normalized_message_id = _uuid(message_id, "message_id")
        connection = self._connect()
        try:
            row = connection.execute(
                """
                SELECT sequence, message_id FROM processed_server_frames
                WHERE binding_public_id = ? AND (sequence = ? OR message_id = ?)
                """,
                (str(binding_id), int(sequence), normalized_message_id),
            ).fetchone()
            if row is None:
                return False
            if int(row["sequence"]) != sequence or row["message_id"] != normalized_message_id:
                raise StateError("server_frame_identity", "server frame identity changed")
            return True
        finally:
            connection.close()

    def record_processed_server_frame(
        self,
        binding_id: str,
        sequence: int,
        message_id: str,
        *,
        resulting_frames: tuple[tuple[str, bytes], ...] = (),
        acknowledged_client_sequence: int | None = None,
        mark_binding_revoked: bool = False,
    ) -> tuple[OutboxFrame, ...]:
        if sequence <= 0:
            raise StateError("invalid_cursor", "server frame cursor is invalid")
        if acknowledged_client_sequence is not None and acknowledged_client_sequence < 0:
            raise StateError("invalid_cursor", "client acknowledgement is invalid")
        if not isinstance(mark_binding_revoked, bool):
            raise StateError("invalid_revocation", "binding revocation flag is invalid")
        normalized_message_id = _uuid(message_id, "message_id")
        with self._transaction() as connection:
            existing = connection.execute(
                """
                SELECT sequence, message_id FROM processed_server_frames
                WHERE binding_public_id = ? AND (sequence = ? OR message_id = ?)
                """,
                (str(binding_id), int(sequence), normalized_message_id),
            ).fetchone()
            if existing is not None:
                if (
                    int(existing["sequence"]) == sequence
                    and existing["message_id"] == normalized_message_id
                ):
                    return tuple(
                        self._enqueue_in_transaction(
                            connection,
                            str(binding_id),
                            frame_kind,
                            serialized_frame,
                        )
                        for frame_kind, serialized_frame in resulting_frames
                        if frame_kind == "acknowledgement"
                    )
                raise StateError("server_frame_identity", "server frame identity changed")
            binding = connection.execute(
                """
                SELECT last_acknowledged_server_sequence, status FROM bindings
                WHERE binding_public_id = ?
                """,
                (str(binding_id),),
            ).fetchone()
            if binding is None:
                raise StateError("binding_not_found", "local binding is unavailable")
            if binding["status"] != "active":
                raise StateError("binding_revoked", "local binding is revoked")
            if sequence != int(binding["last_acknowledged_server_sequence"]) + 1:
                raise StateError("server_cursor_gap", "server frame cursor is not contiguous")
            now = _now().isoformat()
            connection.execute(
                """
                INSERT INTO processed_server_frames(
                  binding_public_id, sequence, message_id, processed_at
                ) VALUES (?, ?, ?, ?)
                """,
                (str(binding_id), int(sequence), normalized_message_id, now),
            )
            connection.execute(
                """
                UPDATE bindings SET last_acknowledged_server_sequence = ?, updated_at = ?
                WHERE binding_public_id = ?
                """,
                (int(sequence), now, str(binding_id)),
            )
            if acknowledged_client_sequence is not None:
                self._acknowledge_client_in_transaction(
                    connection,
                    str(binding_id),
                    int(acknowledged_client_sequence),
                    now=_parse_time(now),
                )
            outbox = tuple(
                self._enqueue_in_transaction(
                    connection,
                    str(binding_id),
                    frame_kind,
                    serialized_frame,
                )
                for frame_kind, serialized_frame in resulting_frames
            )
            if mark_binding_revoked:
                connection.execute(
                    """
                    UPDATE bindings SET status = 'revoked', updated_at = ?
                    WHERE binding_public_id = ?
                    """,
                    (now, str(binding_id)),
                )
            return outbox

    def binding_cursors(self, binding_id: str) -> tuple[int, int, int]:
        connection = self._connect()
        try:
            row = connection.execute(
                """
                SELECT next_client_sequence, last_acknowledged_client_sequence,
                       last_acknowledged_server_sequence
                FROM bindings WHERE binding_public_id = ?
                """,
                (str(binding_id),),
            ).fetchone()
            if row is None:
                raise StateError("binding_not_found", "local binding is unavailable")
            return (
                int(row["next_client_sequence"]),
                int(row["last_acknowledged_client_sequence"]),
                int(row["last_acknowledged_server_sequence"]),
            )
        finally:
            connection.close()

    def mark_revoked(self, binding_id: str) -> None:
        with self._transaction() as connection:
            result = connection.execute(
                """
                UPDATE bindings SET status = 'revoked', updated_at = ?
                WHERE binding_public_id = ?
                """,
                (_now().isoformat(), str(binding_id)),
            )
            if result.rowcount != 1:
                raise StateError("binding_not_found", "local binding is unavailable")

    def remove_binding(self, binding_id: str) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                "DELETE FROM bindings WHERE binding_public_id = ?",
                (str(binding_id),),
            )
            return result.rowcount == 1
