from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.local_response_capture import ResponseCaptureError, ResponseCaptureService


FIXED_NOW = datetime(2026, 8, 19, 12, 34, 56, tzinfo=timezone.utc)


def _record(record_type: str, payload: dict, timestamp: str) -> dict:
    return {
        "timestamp": timestamp,
        "ordinal": "1",
        "type": record_type,
        "payload": payload,
    }


def _message(
    *,
    item_id: str,
    phase: str,
    text: str,
    timestamp: str,
) -> dict:
    return _record(
        "response_item",
        {
            "type": "message",
            "id": item_id,
            "role": "assistant",
            "content": [{"type": "output_text", "text": text}],
            "phase": phase,
        },
        timestamp,
    )


def _write_session(
    codex_home: Path,
    records: list[dict],
    *,
    trailing: str | None = None,
) -> Path:
    transcript = codex_home / "sessions" / "2026" / "08" / "19" / "rollout-test.jsonl"
    transcript.parent.mkdir(parents=True)
    encoded = "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        for record in records
    )
    if trailing is not None:
        encoded += trailing
    transcript.write_text(encoded, encoding="utf-8", newline="")
    return transcript


def _session_records(*, qualifying_text: str = "one\ntwo\nthree") -> list[dict]:
    return [
        _record(
            "session_meta",
            {"id": "session-123", "session_id": "session-123"},
            "2026-08-19T10:00:00Z",
        ),
        _record(
            "turn_context",
            {"turn_id": "turn-123", "model": "gpt-test"},
            "2026-08-19T10:01:00Z",
        ),
        _message(
            item_id="msg-commentary",
            phase="commentary",
            text="commentary that must not be captured",
            timestamp="2026-08-19T10:01:01Z",
        ),
        _message(
            item_id="msg-short",
            phase="final_answer",
            text="short\nfinal",
            timestamp="2026-08-19T10:02:00Z",
        ),
        _message(
            item_id="msg-qualified",
            phase="final_answer",
            text=qualifying_text,
            timestamp="2026-08-19T10:03:00Z",
        ),
    ]


def _service(tmp_path: Path) -> tuple[ResponseCaptureService, Path, Path, Path]:
    pdo_home = tmp_path / "pdo-home"
    codex_home = tmp_path / "codex-home"
    destination = tmp_path / "captures"
    service = ResponseCaptureService(
        pdo_home=pdo_home,
        codex_home=codex_home,
        now=lambda: FIXED_NOW,
    )
    return service, pdo_home, codex_home, destination


def _enable(
    service: ResponseCaptureService,
    destination: Path,
    *,
    minimum_final_lines: int = 3,
) -> dict:
    return service.save_settings(
        enabled=True,
        minimum_final_lines=minimum_final_lines,
        destination=str(destination),
    )


def test_default_status_is_read_only_and_reports_local_paths(tmp_path: Path) -> None:
    service, pdo_home, codex_home, destination = _service(tmp_path)

    status = service.status()

    assert status == {
        "schema_version": 1,
        "enabled": False,
        "minimum_final_lines": 200,
        "destination": str(pdo_home / "response-captures"),
        "config_exists": False,
        "destination_exists": False,
        "source_exists": False,
        "paths": {
            "pdo_home": str(pdo_home),
            "config_file": str(
                pdo_home / "local-environment" / "response-capture.json"
            ),
            "codex_sessions": str(codex_home / "sessions"),
        },
    }
    assert not pdo_home.exists()
    assert not codex_home.exists()
    assert not destination.exists()


def test_save_settings_round_trips_without_creating_destination(tmp_path: Path) -> None:
    service, pdo_home, _codex_home, destination = _service(tmp_path)

    saved = _enable(service, destination, minimum_final_lines=275)
    reloaded = ResponseCaptureService(
        pdo_home=pdo_home,
        codex_home=tmp_path / "codex-home",
        now=lambda: FIXED_NOW,
    ).status()

    assert saved["enabled"] is True
    assert saved["minimum_final_lines"] == 275
    assert saved["destination"] == str(destination.resolve())
    assert saved["config_exists"] is True
    assert saved == reloaded
    assert not destination.exists()

    raw = json.loads(
        (pdo_home / "local-environment" / "response-capture.json").read_text(
            encoding="utf-8"
        )
    )
    assert raw == {
        "schema_version": 1,
        "enabled": True,
        "minimum_final_lines": 275,
        "destination": str(destination.resolve()),
    }


@pytest.mark.parametrize(
    ("destination", "code"),
    [
        ("relative/captures", "destination_must_be_absolute"),
        (str(Path.cwd().anchor), "destination_must_not_be_root"),
    ],
)
def test_save_settings_rejects_unsafe_destinations(
    tmp_path: Path,
    destination: str,
    code: str,
) -> None:
    service, _pdo_home, _codex_home, _destination = _service(tmp_path)

    with pytest.raises(ResponseCaptureError) as exc_info:
        service.save_settings(
            enabled=True,
            minimum_final_lines=200,
            destination=destination,
        )

    assert exc_info.value.code == code


def test_save_settings_rejects_destination_inside_transcript_source(
    tmp_path: Path,
) -> None:
    service, _pdo_home, codex_home, _destination = _service(tmp_path)

    with pytest.raises(ResponseCaptureError) as exc_info:
        service.save_settings(
            enabled=True,
            minimum_final_lines=200,
            destination=str(codex_home / "sessions" / "captured-responses"),
        )

    assert exc_info.value.code == "destination_overlaps_source"


@pytest.mark.parametrize("minimum", [True, 0, -1, 10_001])
def test_save_settings_rejects_invalid_line_thresholds(
    tmp_path: Path,
    minimum: int,
) -> None:
    service, _pdo_home, _codex_home, destination = _service(tmp_path)

    with pytest.raises(ResponseCaptureError) as exc_info:
        service.save_settings(
            enabled=True,
            minimum_final_lines=minimum,
            destination=str(destination),
        )

    assert exc_info.value.code == "invalid_minimum_final_lines"


def test_disabled_capture_does_not_scan_or_create_destination(tmp_path: Path) -> None:
    service, _pdo_home, codex_home, destination = _service(tmp_path)
    _write_session(codex_home, _session_records())
    service.save_settings(
        enabled=False,
        minimum_final_lines=3,
        destination=str(destination),
    )

    result = service.capture()

    assert result["enabled"] is False
    assert result["skipped_reason"] == "disabled"
    assert result["files_scanned"] == 0
    assert result["captured"] == 0
    assert not destination.exists()


def test_capture_selects_only_qualifying_finals_and_preserves_exact_bytes(
    tmp_path: Path,
) -> None:
    service, _pdo_home, codex_home, destination = _service(tmp_path)
    exact_text = "First line\nUnicode stays exact: § and café\nNo appended newline"
    _write_session(codex_home, _session_records(qualifying_text=exact_text))
    _enable(service, destination)

    result = service.capture()

    assert result["enabled"] is True
    assert result["skipped_reason"] is None
    assert result["files_scanned"] == 1
    assert result["finals_seen"] == 2
    assert result["qualifying"] == 1
    assert result["captured"] == 1
    assert result["already_captured"] == 0
    assert result["recovered"] == 0
    assert result["below_threshold"] == 1
    assert result["parse_errors"] == 0
    assert result["conflicts"] == 0
    assert len(result["items"]) == 1
    assert result["items"][0]["status"] == "captured"
    assert "text" not in result["items"][0]

    markdown = destination / result["items"][0]["file_name"]
    assert markdown.read_bytes() == exact_text.encode("utf-8")

    index_records = [
        json.loads(line)
        for line in (destination / "captures-index.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
    ]
    assert index_records == [
        {
            "schema_version": 1,
            "captured_at": "2026-08-19T12:34:56Z",
            "source_timestamp": "2026-08-19T10:03:00Z",
            "session_id": "session-123",
            "turn_id": "turn-123",
            "model": "gpt-test",
            "item_id": "msg-qualified",
            "line_count": 3,
            "char_count": len(exact_text),
            "response_sha256": hashlib.sha256(exact_text.encode("utf-8")).hexdigest(),
            "file_name": markdown.name,
            "source_relative_path": "2026/08/19/rollout-test.jsonl",
        }
    ]


def test_second_capture_is_idempotent(tmp_path: Path) -> None:
    service, _pdo_home, codex_home, destination = _service(tmp_path)
    _write_session(codex_home, _session_records())
    _enable(service, destination)

    first = service.capture()
    second = service.capture()

    assert first["captured"] == 1
    assert second["captured"] == 0
    assert second["already_captured"] == 1
    assert second["conflicts"] == 0
    assert len(
        (destination / "captures-index.jsonl").read_text(encoding="utf-8").splitlines()
    ) == 1
    assert len(list(destination.glob("*.md"))) == 1


def test_incomplete_trailing_record_is_tolerated(tmp_path: Path) -> None:
    service, _pdo_home, codex_home, destination = _service(tmp_path)
    _write_session(codex_home, _session_records(), trailing='{"unfinished"')
    _enable(service, destination)

    result = service.capture()

    assert result["captured"] == 1
    assert result["parse_errors"] == 0


def test_malformed_completed_record_is_counted_without_aborting(tmp_path: Path) -> None:
    service, _pdo_home, codex_home, destination = _service(tmp_path)
    _write_session(codex_home, _session_records(), trailing="not-json\n")
    _enable(service, destination)

    result = service.capture()

    assert result["captured"] == 1
    assert result["parse_errors"] == 1


def test_orphaned_exact_file_recovers_index_without_rewriting_markdown(
    tmp_path: Path,
) -> None:
    service, _pdo_home, codex_home, destination = _service(tmp_path)
    _write_session(codex_home, _session_records())
    _enable(service, destination)
    first = service.capture()
    markdown = destination / first["items"][0]["file_name"]
    original_mtime = markdown.stat().st_mtime_ns
    (destination / "captures-index.jsonl").unlink()

    recovered = service.capture()

    assert recovered["captured"] == 0
    assert recovered["recovered"] == 1
    assert recovered["conflicts"] == 0
    assert markdown.stat().st_mtime_ns == original_mtime
    assert recovered["items"][0]["status"] == "recovered"


def test_conflicting_file_is_never_overwritten(tmp_path: Path) -> None:
    service, _pdo_home, codex_home, destination = _service(tmp_path)
    _write_session(codex_home, _session_records())
    _enable(service, destination)
    first = service.capture()
    markdown = destination / first["items"][0]["file_name"]
    (destination / "captures-index.jsonl").unlink()
    markdown.write_bytes(b"pre-existing different bytes")

    conflicted = service.capture()

    assert conflicted["captured"] == 0
    assert conflicted["recovered"] == 0
    assert conflicted["conflicts"] == 1
    assert conflicted["items"][0]["status"] == "conflict"
    assert markdown.read_bytes() == b"pre-existing different bytes"
    assert not (destination / "captures-index.jsonl").exists()


def test_file_created_during_capture_race_is_never_overwritten(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _pdo_home, codex_home, destination = _service(tmp_path)
    _write_session(codex_home, _session_records())
    _enable(service, destination)
    raced_bytes = b"created by another process"

    def lose_create_race(path: Path, _content: bytes) -> bool:
        path.write_bytes(raced_bytes)
        return False

    monkeypatch.setattr(service, "_atomic_create_bytes", lose_create_race)

    result = service.capture()

    assert result["captured"] == 0
    assert result["recovered"] == 0
    assert result["conflicts"] == 1
    assert result["items"][0]["status"] == "conflict"
    assert (destination / result["items"][0]["file_name"]).read_bytes() == raced_bytes
    assert not (destination / "captures-index.jsonl").exists()
