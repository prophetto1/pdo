"""Tests for the retained backend runtime observability helpers."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conftest import pdo_test_configure  # noqa: E402
from app.events import JsonlEventStream, RUNTIME_EVENT_SCHEMA_VERSION  # noqa: E402
from app.observability import (  # noqa: E402
    ForbiddenAttributeError,
    events_dropped_counter,
    events_ingest_counter,
    events_ingest_duration_ms,
    events_rejected_counter,
    force_flush,
    provider_catalog_compose_ms,
    provider_credential_operations_counter,
    provider_resolution_counter,
    provider_resolution_duration_ms,
    provider_runtime_cancel_ack_ms,
    provider_runtime_invocations_counter,
    provider_runtime_protocol_errors_counter,
    provider_runtime_total_ms,
    provider_runtime_ttft_ms,
    provider_service_role_resolution_counter,
    provider_verifications_counter,
    validate_attrs,
)
from app.provider_observability import (  # noqa: E402
    PROVIDER_COUNTER_NAMES,
    PROVIDER_HISTOGRAM_NAMES,
    PROVIDER_RECORD_NAMES,
    PROVIDER_SPAN_NAMES,
)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").strip().splitlines()
        if line.strip()
    ]


class RuntimeObservabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        pdo_test_configure(cls.tmp.name)

    def setUp(self):
        force_flush()
        for fname in (
            "runtime_events.jsonl",
            "otel_traces.jsonl",
            "otel_metrics.jsonl",
        ):
            p = Path(self.tmp.name) / fname
            if p.exists():
                p.unlink()

    def test_jsonl_event_append_emits_persist_span(self):
        stream = JsonlEventStream(
            Path(self.tmp.name) / "runtime_events.jsonl",
            schema_version=RUNTIME_EVENT_SCHEMA_VERSION,
        )
        stream.append({"event_type": "runtime.test", "details": {"ok": True}})

        force_flush()

        events = _read_jsonl(Path(self.tmp.name) / "runtime_events.jsonl")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["schema_version"], RUNTIME_EVENT_SCHEMA_VERSION)
        self.assertEqual(events[0]["event_type"], "runtime.test")

        traces = _read_jsonl(Path(self.tmp.name) / "otel_traces.jsonl")
        names = {record["name"] for record in traces}
        self.assertIn("runtime.events.persist", names)

    def test_runtime_metric_instruments_are_initialized(self):
        self.assertIsNotNone(events_ingest_counter())
        self.assertIsNotNone(events_rejected_counter())
        self.assertIsNotNone(events_dropped_counter())
        self.assertIsNotNone(events_ingest_duration_ms())
        self.assertIsNotNone(provider_runtime_invocations_counter())
        self.assertIsNotNone(provider_runtime_ttft_ms())
        self.assertIsNotNone(provider_runtime_total_ms())
        self.assertIsNotNone(provider_runtime_cancel_ack_ms())
        self.assertIsNotNone(provider_runtime_protocol_errors_counter())
        self.assertIsNotNone(provider_resolution_counter())
        self.assertIsNotNone(provider_service_role_resolution_counter())
        self.assertIsNotNone(provider_verifications_counter())
        self.assertIsNotNone(provider_credential_operations_counter())
        self.assertIsNotNone(provider_resolution_duration_ms())
        self.assertIsNotNone(provider_catalog_compose_ms())

    def test_provider_runtime_metric_names_are_finite_and_content_free(self):
        names = (
            PROVIDER_COUNTER_NAMES
            | PROVIDER_HISTOGRAM_NAMES
            | PROVIDER_RECORD_NAMES
            | PROVIDER_SPAN_NAMES
        )
        for name in (
            "pdo.provider.runtime.invocations",
            "pdo.provider.runtime.ttft_ms",
            "pdo.provider.runtime.total_ms",
            "pdo.provider.runtime.cancel_ack_ms",
            "pdo.provider.runtime.protocol_errors",
        ):
            self.assertIn(name, names)
        for forbidden in ("prompt", "completion", "tool.arguments", "auth.header"):
            self.assertTrue(all(forbidden not in name for name in names))

    def test_validate_attrs_rejects_forbidden_keys(self):
        for forbidden in ("command_text", "cwd", "env", "secret", "token", "username"):
            with self.assertRaises(ForbiddenAttributeError):
                validate_attrs({forbidden: "anything"})

    def test_validate_attrs_passes_allowed_keys(self):
        allowed = {
            "event.type": "runtime.test",
            "host_id": "host-1",
            "terminal_id": "term-1",
            "result": "ok",
            "reason": "auth",
            "http.status_code": 200,
        }
        self.assertEqual(validate_attrs(allowed), allowed)

    def test_validate_attrs_rejects_nested_and_case_variant_forbidden_keys(self):
        unsafe_values = (
            {"safe": {"ApiKey": "anything"}},
            {"safe": [{"providerBody": "anything"}]},
            {"safe": {"nested": {"AuTh_ToKeN": "anything"}}},
            {"safe": {"nested": [{"NDJSON": "anything"}]}},
        )
        for unsafe in unsafe_values:
            with self.subTest(unsafe=unsafe), self.assertRaises(ForbiddenAttributeError):
                validate_attrs(unsafe)


if __name__ == "__main__":
    unittest.main()
