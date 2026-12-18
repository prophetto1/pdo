from __future__ import annotations

import json
from pathlib import Path
from typing import BinaryIO

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import SpanContext

from app.observability import runtime as observability_runtime


def _read_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _span(name: str, **attributes: str) -> ReadableSpan:
    return ReadableSpan(
        name=name,
        context=SpanContext(1, 2, is_remote=False),
        attributes=attributes,
        start_time=1_000_000,
        end_time=2_000_000,
    )


def test_bounded_jsonl_append_rotates_without_exceeding_limit(tmp_path: Path) -> None:
    path = tmp_path / "otel_traces.jsonl"
    max_bytes = 128

    for sequence in range(1, 4):
        observability_runtime._append_jsonl_bounded(
            path,
            [{"sequence": sequence, "value": "x" * 20}],
            max_bytes=max_bytes,
            backup_count=1,
        )

    backup = path.with_name(f"{path.name}.1")
    assert path.stat().st_size <= max_bytes
    assert backup.stat().st_size <= max_bytes
    assert [record["sequence"] for record in _read_jsonl(backup)] == [1, 2]
    assert [record["sequence"] for record in _read_jsonl(path)] == [3]
    assert not path.with_name(f"{path.name}.2").exists()


def test_bounded_jsonl_append_discards_legacy_oversized_file(tmp_path: Path) -> None:
    path = tmp_path / "otel_metrics.jsonl"
    backup = path.with_name(f"{path.name}.1")
    path.write_bytes(b"legacy" * 100)
    backup.write_bytes(b"legacy-backup" * 100)

    observability_runtime._append_jsonl_bounded(
        path,
        [{"sequence": 1}],
        max_bytes=128,
        backup_count=1,
    )

    assert _read_jsonl(path) == [{"sequence": 1}]
    assert path.stat().st_size <= 128
    assert not backup.exists()


def test_jsonl_snapshot_replaces_the_previous_metrics_batch(tmp_path: Path) -> None:
    path = tmp_path / "otel_metrics.jsonl"

    observability_runtime._write_jsonl_snapshot(
        path,
        [{"sequence": 1}, {"sequence": 2}],
        max_bytes=128,
    )
    observability_runtime._write_jsonl_snapshot(
        path,
        [{"sequence": 3}],
        max_bytes=128,
    )

    assert _read_jsonl(path) == [{"sequence": 3}]
    assert path.stat().st_size <= 128


def test_set_export_paths_discards_oversized_legacy_files(
    tmp_path: Path,
    monkeypatch,
) -> None:
    metrics_path = tmp_path / "otel_metrics.jsonl"
    traces_path = tmp_path / "otel_traces.jsonl"
    metrics_path.write_bytes(b"metrics" * 100)
    traces_path.write_bytes(b"traces" * 100)
    monkeypatch.setattr(observability_runtime, "_JSONL_MAX_BYTES", 128)

    observability_runtime.set_export_paths(tmp_path)

    assert not metrics_path.exists()
    assert not traces_path.exists()


class _TrackingBinaryReader:
    def __init__(self, stream: BinaryIO) -> None:
        self.stream = stream
        self.bytes_read = 0

    def __enter__(self) -> _TrackingBinaryReader:
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.stream.close()

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(size)
        self.bytes_read += len(data)
        return data

    def seek(self, offset: int, whence: int = 0) -> int:
        return self.stream.seek(offset, whence)

    def tell(self) -> int:
        return self.stream.tell()


def test_jsonl_tail_reads_only_a_bounded_suffix(
    tmp_path: Path,
    monkeypatch,
) -> None:
    path = tmp_path / "otel_metrics.jsonl"
    path.write_bytes(
        b"".join(
            json.dumps({"sequence": sequence}).encode("utf-8") + b"\n"
            for sequence in range(200_000)
        )
    )
    total_bytes = path.stat().st_size
    real_open = Path.open
    tracked: list[_TrackingBinaryReader] = []

    def tracking_open(self: Path, mode: str = "r", *args, **kwargs):
        stream = real_open(self, mode, *args, **kwargs)
        if self == path and mode == "rb":
            reader = _TrackingBinaryReader(stream)
            tracked.append(reader)
            return reader
        return stream

    monkeypatch.setattr(Path, "open", tracking_open)

    records, errors = observability_runtime._read_jsonl_tail(path, limit=3)

    assert [record["sequence"] for record in records] == [199_997, 199_998, 199_999]
    assert errors == []
    assert len(tracked) == 1
    assert tracked[0].bytes_read <= observability_runtime._JSONL_TAIL_BLOCK_BYTES
    assert tracked[0].bytes_read < total_bytes


def test_jsonl_tail_handles_a_final_line_without_newline(tmp_path: Path) -> None:
    path = tmp_path / "otel_traces.jsonl"
    path.write_text(
        "\n".join(json.dumps({"sequence": sequence}) for sequence in range(5)),
        encoding="utf-8",
    )

    records, errors = observability_runtime._read_jsonl_tail(path, limit=2)

    assert [record["sequence"] for record in records] == [3, 4]
    assert errors == []


def test_jsonl_span_exporter_reuses_one_open_handle_across_exports(
    tmp_path: Path,
    monkeypatch,
) -> None:
    observability_runtime.set_export_paths(tmp_path)
    opened: list[Path] = []
    real_open = observability_runtime._open_jsonl_append

    def tracking_open(path: Path):
        opened.append(Path(path))
        return real_open(path)

    monkeypatch.setattr(observability_runtime, "_open_jsonl_append", tracking_open)
    exporter = observability_runtime._JsonlSpanExporter()
    try:
        exporter.export([_span("span-1")])
        exporter.export([_span("span-2")])
        records = _read_jsonl(tmp_path / "otel_traces.jsonl")
    finally:
        exporter.shutdown()

    assert len(opened) == 1
    assert [record["name"] for record in records] == ["span-1", "span-2"]


def test_jsonl_span_exporter_reopens_after_file_removed_while_running(
    tmp_path: Path,
) -> None:
    observability_runtime.set_export_paths(tmp_path)
    path = tmp_path / "otel_traces.jsonl"
    exporter = observability_runtime._JsonlSpanExporter()
    try:
        exporter.export([_span("before-clear")])
        path.unlink()
        exporter.export([_span("after-clear")])
        records = _read_jsonl(path)
    finally:
        exporter.shutdown()

    assert [record["name"] for record in records] == ["after-clear"]


def test_jsonl_span_exporter_rotates_while_holding_an_open_handle(
    tmp_path: Path,
    monkeypatch,
) -> None:
    observability_runtime.set_export_paths(tmp_path)
    path = tmp_path / "otel_traces.jsonl"
    exporter = observability_runtime._JsonlSpanExporter()
    try:
        exporter.export([_span("span-1")])
        first_size = path.stat().st_size
        monkeypatch.setattr(
            observability_runtime,
            "_JSONL_MAX_BYTES",
            first_size + 10,
        )
        exporter.export([_span("span-2")])
        exporter.export([_span("span-3")])
        backup = path.with_name(path.name + ".1")
        backup_names = [record["name"] for record in _read_jsonl(backup)]
        current_names = [record["name"] for record in _read_jsonl(path)]
    finally:
        exporter.shutdown()

    assert backup_names == ["span-2"]
    assert current_names == ["span-3"]
    assert path.stat().st_size <= first_size + 10
