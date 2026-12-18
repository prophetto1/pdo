"""Database-free checks of request latency and local JSONL trace delivery."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from app.observability import runtime
from app.settings import Settings


class NonblockingJsonlTests(TestCase):
    def test_http_responses_do_not_wait_for_a_stalled_jsonl_writer(self) -> None:
        writer_started = Event()
        release_writer = Event()
        export = runtime._JsonlSpanExporter.export

        def stalled_export(exporter, spans):
            writer_started.set()
            if not release_writer.wait(timeout=20):
                raise TimeoutError("test did not release the JSONL writer")
            return export(exporter, spans)

        # Leave the real writer stalled with one batch in flight, then fill a
        # deliberately small SDK queue. The HTTP path must not wait for either.
        with TemporaryDirectory() as directory:
            traces = Path(directory) / "otel_traces.jsonl"
            with (
                patch.dict(
                    os.environ,
                    {"OTEL_BSP_MAX_QUEUE_SIZE": "4", "OTEL_BSP_MAX_EXPORT_BATCH_SIZE": "1"},
                ),
                patch.object(runtime, "_get_traces_path", return_value=traces),
                # Stall the exporter itself, independent of its file-writer implementation.
                patch.object(runtime._JsonlSpanExporter, "export", stalled_export),
            ):
                provider = TracerProvider(sampler=ALWAYS_ON, shutdown_on_exit=False)
                try:
                    provider.add_span_processor(
                        runtime._build_span_processor(
                            Settings(
                                OTEL_TRACES_EXPORTER="jsonl",
                                PDO_OTEL_JSONL_BATCH_ENABLED=True,
                            )
                        )
                    )
                    tracer = provider.get_tracer("pdo.test.nonblocking-jsonl")
                    app = FastAPI()

                    @app.get("/probe/{sequence}")
                    def probe(sequence: int) -> dict[str, int]:
                        with tracer.start_as_current_span(f"request-{sequence}"):
                            return {"sequence": sequence}

                    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as worker:
                        try:
                            first = worker.submit(client.get, "/probe/0")
                            self.assertTrue(writer_started.wait(timeout=5), "export never started")
                            self.assertEqual(first.result(timeout=3).json(), {"sequence": 0})
                            for sequence in range(1, 9):
                                later = worker.submit(client.get, f"/probe/{sequence}")
                                self.assertEqual(
                                    later.result(timeout=3).json(), {"sequence": sequence}
                                )
                            self.assertFalse(traces.exists(), "writer ran through the barrier")
                        except TimeoutError as exc:
                            raise AssertionError("HTTP response waited for the stalled trace writer") from exc
                        finally:
                            release_writer.set()
                    self.assertTrue(provider.force_flush(timeout_millis=5_000))
                    spans = [json.loads(line) for line in traces.read_text().splitlines()]
                    # One span was being exported and at most four more were queued.
                    self.assertEqual(len(spans), 5)
                    self.assertEqual(spans[0]["name"], "request-0")
                    self.assertEqual(len({span["span_id"] for span in spans}), 5)
                finally:
                    release_writer.set()
                    provider.shutdown()
