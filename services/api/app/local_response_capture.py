"""Machine-local capture of completed Codex responses.

The capture boundary is intentionally narrow: Codex session JSONL files are a
fixed, read-only source, while settings and captured Markdown remain under
explicit local filesystem custody. No response text is returned to callers.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.director.pdo_constants import get_pdo_home


SCHEMA_VERSION = 1
DEFAULT_MINIMUM_FINAL_LINES = 200
MAXIMUM_FINAL_LINES = 10_000
INDEX_FILE_NAME = "captures-index.jsonl"


class ResponseCaptureError(RuntimeError):
    """A safe, structured error at the local response-capture boundary."""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class ResponseCaptureService:
    """Read completed Codex responses and preserve qualifying text locally."""

    _capture_lock = threading.Lock()

    def __init__(
        self,
        *,
        pdo_home: str | Path | None = None,
        codex_home: str | Path | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        resolved_pdo_home = Path(pdo_home) if pdo_home is not None else get_pdo_home()
        if codex_home is None:
            configured_codex_home = os.environ.get("CODEX_HOME", "").strip()
            resolved_codex_home = (
                Path(configured_codex_home)
                if configured_codex_home
                else Path.home() / ".codex"
            )
        else:
            resolved_codex_home = Path(codex_home)

        self.pdo_home = resolved_pdo_home.expanduser().resolve(strict=False)
        self.codex_home = resolved_codex_home.expanduser().resolve(strict=False)
        self.codex_sessions = self.codex_home / "sessions"
        self.config_file = (
            self.pdo_home / "local-environment" / "response-capture.json"
        )
        self._now = now or (lambda: datetime.now(timezone.utc))

    def status(self) -> dict[str, Any]:
        """Return settings and local paths without creating filesystem state."""
        settings = self._load_settings()
        destination = Path(settings["destination"])
        return {
            **settings,
            "config_exists": self.config_file.is_file(),
            "destination_exists": destination.is_dir(),
            "source_exists": self.codex_sessions.is_dir(),
            "paths": {
                "pdo_home": str(self.pdo_home),
                "config_file": str(self.config_file),
                "codex_sessions": str(self.codex_sessions),
            },
        }

    def save_settings(
        self,
        *,
        enabled: bool,
        minimum_final_lines: int,
        destination: str,
    ) -> dict[str, Any]:
        """Validate and atomically save the machine-local capture settings."""
        if not isinstance(enabled, bool):
            raise ResponseCaptureError(
                "invalid_enabled",
                "Enabled must be true or false.",
            )
        minimum = self._validate_minimum_final_lines(minimum_final_lines)
        destination_path = self._validate_destination(destination)
        settings = {
            "schema_version": SCHEMA_VERSION,
            "enabled": enabled,
            "minimum_final_lines": minimum,
            "destination": str(destination_path),
        }
        encoded = (
            json.dumps(settings, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        try:
            self._atomic_write_bytes(self.config_file, encoded)
        except OSError as exc:
            raise ResponseCaptureError(
                "settings_write_failed",
                "PDO could not save the local response-capture settings.",
                status_code=500,
            ) from exc
        return self.status()

    def capture(self) -> dict[str, Any]:
        """Run one bounded capture pass over the fixed Codex session root."""
        if not self._capture_lock.acquire(blocking=False):
            raise ResponseCaptureError(
                "capture_in_progress",
                "A response-capture run is already in progress.",
                status_code=409,
            )
        try:
            return self._capture_locked()
        finally:
            self._capture_lock.release()

    def _capture_locked(self) -> dict[str, Any]:
        settings = self._load_settings()
        result = self._empty_result(settings)
        if not settings["enabled"]:
            result["skipped_reason"] = "disabled"
            return result
        if not self.codex_sessions.is_dir():
            result["skipped_reason"] = "source_missing"
            return result

        destination = self._validate_destination(settings["destination"])
        if destination.exists() and not destination.is_dir():
            raise ResponseCaptureError(
                "destination_not_directory",
                "The configured response-capture destination is not a directory.",
                status_code=409,
            )
        try:
            destination.mkdir(parents=True, exist_ok=True)
            transcripts = sorted(
                path
                for path in self.codex_sessions.rglob("*.jsonl")
                if path.is_file()
            )
        except OSError as exc:
            raise ResponseCaptureError(
                "capture_source_unreadable",
                "PDO could not enumerate the local Codex session directory.",
                status_code=500,
            ) from exc

        index_file = destination / INDEX_FILE_NAME
        index_records, indexed_item_ids = self._load_index(index_file)
        index_changed = False

        for transcript in transcripts:
            result["files_scanned"] += 1
            try:
                session_id: str | None = None
                turn_id: str | None = None
                model: str | None = None
                for record, malformed_completed_line in self._iter_transcript(transcript):
                    if malformed_completed_line:
                        result["parse_errors"] += 1
                    if record is None:
                        continue

                    record_type = record.get("type")
                    payload = record.get("payload")
                    if not isinstance(payload, dict):
                        continue

                    if record_type == "session_meta":
                        session_id = self._optional_text(
                            payload.get("session_id") or payload.get("id")
                        )
                        continue

                    if record_type == "turn_context":
                        turn_id = self._optional_text(payload.get("turn_id"))
                        model = self._optional_text(payload.get("model"))
                        continue

                    if not self._is_completed_assistant_message(record_type, payload):
                        continue

                    result["finals_seen"] += 1
                    text = self._output_text(payload)
                    line_count = self._line_count(text)
                    if line_count < settings["minimum_final_lines"]:
                        result["below_threshold"] += 1
                        continue

                    item_id = self._optional_text(payload.get("id"))
                    if item_id is None:
                        result["parse_errors"] += 1
                        continue

                    result["qualifying"] += 1
                    source_timestamp = self._optional_text(record.get("timestamp"))
                    file_name = self._capture_file_name(source_timestamp, item_id)
                    output_file = destination / file_name
                    item_summary = {
                        "source_timestamp": source_timestamp,
                        "item_id": item_id,
                        "line_count": line_count,
                        "file_name": file_name,
                    }

                    if item_id in indexed_item_ids:
                        result["already_captured"] += 1
                        result["items"].append(
                            {**item_summary, "status": "already_captured"}
                        )
                        continue

                    response_bytes = text.encode("utf-8")
                    response_sha256 = hashlib.sha256(response_bytes).hexdigest()
                    index_record = {
                        "schema_version": SCHEMA_VERSION,
                        "captured_at": self._utc_timestamp(self._now()),
                        "source_timestamp": source_timestamp,
                        "session_id": session_id,
                        "turn_id": turn_id,
                        "model": model,
                        "item_id": item_id,
                        "line_count": line_count,
                        "char_count": len(text),
                        "response_sha256": response_sha256,
                        "file_name": file_name,
                        "source_relative_path": transcript.relative_to(
                            self.codex_sessions
                        ).as_posix(),
                    }

                    created = False
                    if not output_file.exists():
                        try:
                            created = self._atomic_create_bytes(
                                output_file,
                                response_bytes,
                            )
                        except OSError as exc:
                            raise ResponseCaptureError(
                                "capture_write_failed",
                                "PDO could not write a captured response to the destination.",
                                status_code=500,
                            ) from exc
                    if created:
                        index_records.append(index_record)
                        indexed_item_ids.add(item_id)
                        index_changed = True
                        result["captured"] += 1
                        result["items"].append(
                            {**item_summary, "status": "captured"}
                        )
                        continue

                    try:
                        existing_sha256 = hashlib.sha256(
                            output_file.read_bytes()
                        ).hexdigest()
                    except OSError:
                        existing_sha256 = None
                    if existing_sha256 != response_sha256:
                        result["conflicts"] += 1
                        result["items"].append(
                            {**item_summary, "status": "conflict"}
                        )
                        continue
                    index_records.append(index_record)
                    indexed_item_ids.add(item_id)
                    index_changed = True
                    result["recovered"] += 1
                    result["items"].append(
                        {**item_summary, "status": "recovered"}
                    )
            except OSError:
                result["parse_errors"] += 1
                continue

        if index_changed:
            try:
                self._write_index(index_file, index_records)
            except OSError as exc:
                raise ResponseCaptureError(
                    "capture_index_write_failed",
                    "PDO captured response files but could not update the capture index.",
                    status_code=500,
                ) from exc
        result["completed_at"] = self._utc_timestamp(self._now())
        return result

    def _load_settings(self) -> dict[str, Any]:
        if not self.config_file.exists():
            return {
                "schema_version": SCHEMA_VERSION,
                "enabled": False,
                "minimum_final_lines": DEFAULT_MINIMUM_FINAL_LINES,
                "destination": str(self.pdo_home / "response-captures"),
            }
        try:
            raw = json.loads(self.config_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ResponseCaptureError(
                "settings_invalid",
                "The local response-capture settings file is unreadable or invalid.",
                status_code=500,
            ) from exc
        if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
            raise ResponseCaptureError(
                "settings_schema_unsupported",
                "The local response-capture settings schema is unsupported.",
                status_code=500,
            )
        enabled = raw.get("enabled")
        if not isinstance(enabled, bool):
            raise ResponseCaptureError(
                "settings_invalid",
                "The local response-capture Enabled setting is invalid.",
                status_code=500,
            )
        try:
            minimum = self._validate_minimum_final_lines(raw.get("minimum_final_lines"))
            destination = self._validate_destination(raw.get("destination"))
        except ResponseCaptureError as exc:
            raise ResponseCaptureError(
                "settings_invalid",
                "The local response-capture settings contain an invalid value.",
                status_code=500,
            ) from exc
        return {
            "schema_version": SCHEMA_VERSION,
            "enabled": enabled,
            "minimum_final_lines": minimum,
            "destination": str(destination),
        }

    @staticmethod
    def _validate_minimum_final_lines(value: Any) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < 1
            or value > MAXIMUM_FINAL_LINES
        ):
            raise ResponseCaptureError(
                "invalid_minimum_final_lines",
                f"Minimum final lines must be an integer from 1 to {MAXIMUM_FINAL_LINES}.",
            )
        return value

    def _validate_destination(self, value: Any) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise ResponseCaptureError(
                "destination_required",
                "An absolute response-capture destination is required.",
            )
        destination = Path(value.strip()).expanduser()
        if not destination.is_absolute():
            raise ResponseCaptureError(
                "destination_must_be_absolute",
                "The response-capture destination must be an absolute path.",
            )
        destination = destination.resolve(strict=False)
        if destination.parent == destination:
            raise ResponseCaptureError(
                "destination_must_not_be_root",
                "The response-capture destination cannot be a filesystem root.",
            )
        if destination.exists() and not destination.is_dir():
            raise ResponseCaptureError(
                "destination_not_directory",
                "The response-capture destination must be a directory.",
                status_code=409,
            )
        try:
            destination.relative_to(self.codex_sessions)
        except ValueError:
            pass
        else:
            raise ResponseCaptureError(
                "destination_overlaps_source",
                "The response-capture destination cannot be inside the transcript source.",
            )
        return destination

    @staticmethod
    def _iter_transcript(
        path: Path,
    ) -> Iterator[tuple[dict[str, Any] | None, bool]]:
        """Yield JSON records incrementally so large sessions stay bounded in memory."""
        with path.open("r", encoding="utf-8", newline="") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    yield None, line.endswith(("\n", "\r"))
                    continue
                if isinstance(record, dict):
                    yield record, False
                else:
                    yield None, True

    @staticmethod
    def _is_completed_assistant_message(
        record_type: Any,
        payload: dict[str, Any],
    ) -> bool:
        return (
            record_type == "response_item"
            and payload.get("type") == "message"
            and payload.get("role") == "assistant"
            and payload.get("phase") == "final_answer"
        )

    @staticmethod
    def _output_text(payload: dict[str, Any]) -> str:
        content = payload.get("content")
        if not isinstance(content, list):
            return ""
        return "".join(
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "output_text"
            and isinstance(part.get("text"), str)
        )

    @staticmethod
    def _line_count(text: str) -> int:
        return 0 if not text else text.count("\n") + 1

    @staticmethod
    def _optional_text(value: Any) -> str | None:
        return value if isinstance(value, str) and value else None

    @staticmethod
    def _capture_file_name(source_timestamp: str | None, item_id: str) -> str:
        safe_timestamp = re.sub(
            r"[^0-9A-Za-z]+",
            "-",
            source_timestamp or "unknown-time",
        ).strip("-")
        safe_item_id = re.sub(r"[^0-9A-Za-z._-]+", "-", item_id).strip("-")
        if not safe_item_id:
            safe_item_id = hashlib.sha256(item_id.encode("utf-8")).hexdigest()
        if len(safe_timestamp) > 64:
            safe_timestamp = safe_timestamp[:64].rstrip("-")
        if len(safe_item_id) > 128:
            item_hash = hashlib.sha256(item_id.encode("utf-8")).hexdigest()[:16]
            safe_item_id = f"{safe_item_id[:96].rstrip('-')}-{item_hash}"
        return f"{safe_timestamp}--{safe_item_id}.md"

    @staticmethod
    def _utc_timestamp(value: datetime) -> str:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    def _empty_result(self, settings: dict[str, Any]) -> dict[str, Any]:
        return {
            "enabled": settings["enabled"],
            "minimum_final_lines": settings["minimum_final_lines"],
            "destination": settings["destination"],
            "source": str(self.codex_sessions),
            "skipped_reason": None,
            "files_scanned": 0,
            "finals_seen": 0,
            "qualifying": 0,
            "captured": 0,
            "already_captured": 0,
            "recovered": 0,
            "below_threshold": 0,
            "parse_errors": 0,
            "conflicts": 0,
            "completed_at": self._utc_timestamp(self._now()),
            "items": [],
        }

    @staticmethod
    def _load_index(path: Path) -> tuple[list[dict[str, Any]], set[str]]:
        if not path.exists():
            return [], set()
        if not path.is_file():
            raise ResponseCaptureError(
                "capture_index_invalid",
                "The response-capture index path is not a file.",
                status_code=409,
            )
        records: list[dict[str, Any]] = []
        item_ids: set[str] = set()
        try:
            with path.open("r", encoding="utf-8", newline="") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    record = json.loads(line)
                    item_id = record.get("item_id") if isinstance(record, dict) else None
                    if not isinstance(item_id, str) or not item_id:
                        raise ValueError("capture index item_id is missing")
                    records.append(record)
                    item_ids.add(item_id)
        except (json.JSONDecodeError, OSError, ValueError) as exc:
            raise ResponseCaptureError(
                "capture_index_invalid",
                "The response-capture index is unreadable or invalid.",
                status_code=409,
            ) from exc
        return records, item_ids

    def _write_index(self, path: Path, records: list[dict[str, Any]]) -> None:
        encoded = "".join(
            json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            for record in records
        ).encode("utf-8")
        self._atomic_write_bytes(path, encoded)

    @staticmethod
    def _atomic_write_bytes(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(file_descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, path)
        except BaseException:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    @staticmethod
    def _atomic_create_bytes(path: Path, content: bytes) -> bool:
        """Create *path* without ever replacing a concurrently created file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(file_descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary_path, path)
                return True
            except FileExistsError:
                return False
            except OSError:
                # Some local filesystems do not support hard links. O_EXCL
                # keeps the fallback no-clobber even though the final write is
                # no longer link-atomic on that filesystem.
                try:
                    exclusive_descriptor = os.open(
                        path,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                        0o600,
                    )
                except FileExistsError:
                    return False
                try:
                    with os.fdopen(exclusive_descriptor, "wb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                except BaseException:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
                return True
        finally:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
