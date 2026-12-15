"""Tests for the in-memory terminal snapshot API."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402
from tests.postgres_support import require_test_database_url  # noqa: E402

from app.events import validate_payload  # noqa: E402
from app import main as app  # noqa: E402
from app.runtime.registry import RuntimeRegistry  # noqa: E402


# MCP heartbeats outlive individual test classes and are keyed by runtime name.
SNAPSHOT_AGENT_BASE = f"terminal-snapshot-{uuid4().hex}"


def test_snapshot_fixture_singleton_preserves_an_existing_provider():
    registry = RuntimeRegistry()
    registry.seed({"codex": {}, SNAPSHOT_AGENT_BASE: {}})
    provider = registry.register("codex", singleton=True)
    snapshot_agent = registry.register(SNAPSHOT_AGENT_BASE, singleton=True)

    assert registry.resolve_token(provider["token"]) is not None
    assert registry.resolve_token(snapshot_agent["token"]) is not None
    assert provider["name"] != snapshot_agent["name"]


class TerminalSnapshotApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cfg = {
            "server": {
                "port": 8840,
                "data_dir": cls.tmp.name,
            },
            "database": {"mode": "postgres", "url": require_test_database_url()},
            "agents": {
                SNAPSHOT_AGENT_BASE: {
                    "command": "codex",
                    "cwd": ".",
                    "color": "#10a37f",
                    "label": "Codex",
                }
            },
            "routing": {"default": "none", "max_agent_hops": 4},
            "images": {"upload_dir": str(Path(cls.tmp.name) / "uploads"), "max_size_mb": 10},
            "mcp": {"http_port": 8841, "sse_port": 8842},
            "platform_operator": {"allowed_emails": [conftest.LOCAL_OWNER_EMAIL]},
        }
        app.configure(cfg, session_token="ui-test-token")
        cls.client = TestClient(app.app)

    def setUp(self):
        import conftest

        conftest.mint_test_session(app)
        with app.terminal_snapshots_lock:
            app.terminal_snapshots.clear()
        runtime_events_path = Path(self.tmp.name) / "runtime_diagnostics.ndjson"
        if runtime_events_path.exists():
            runtime_events_path.unlink()

    def test_terminal_routes_remain_in_openapi(self):
        schema = self.client.get(
            "/openapi.json",
            headers=conftest.session_headers(),
        )
        self.assertEqual(schema.status_code, 200)
        paths = schema.json()["paths"]
        self.assertIn("/api/terminal/{agent_name}", paths)
        self.assertIn("get", paths["/api/terminal/{agent_name}"])
        self.assertIn("post", paths["/api/terminal/{agent_name}"])

    def test_registered_agent_can_post_and_ui_can_read_snapshot(self):
        registration = app.registry.register(SNAPSHOT_AGENT_BASE, singleton=True)
        self.assertIsNotNone(registration)
        name = registration["name"]
        try:
            posted = self.client.post(
                f"/api/terminal/{name}",
                json={"text": "line 1\nline 2", "captured_at": 123.0},
                headers={"Authorization": f"Bearer {registration['token']}"},
            )
            self.assertEqual(posted.status_code, 200)

            fetched = self.client.get(
                f"/api/terminal/{name}",
                headers=conftest.session_headers(),
            )
            self.assertEqual(fetched.status_code, 200)
            snapshot = fetched.json()["snapshot"]
            self.assertEqual(snapshot["name"], name)
            self.assertEqual(snapshot["text"], "line 1\nline 2")
            self.assertEqual(snapshot["captured_at"], 123.0)

            runtime_events = [
                json.loads(line)
                for line in (Path(self.tmp.name) / "runtime_diagnostics.ndjson").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            event_types = [event["event_type"] for event in runtime_events]
            self.assertIn("terminal.snapshot.write", event_types)
            self.assertIn("terminal.snapshot.read", event_types)
            write_event = next(event for event in runtime_events if event["event_type"] == "terminal.snapshot.write")
            self.assertEqual(write_event["actor"], name)
            self.assertEqual(write_event["details"]["agent_name"], name)
            self.assertEqual(write_event["details"]["line_count"], 2)
            self.assertGreater(write_event["details"]["byte_count"], 0)
            self.assertNotIn("text", write_event["details"])

            validate_payload(write_event["event_type"], write_event["details"])
            read_event = next(event for event in runtime_events if event["event_type"] == "terminal.snapshot.read")
            validate_payload(read_event["event_type"], read_event["details"])
        finally:
            app.registry.deregister(name)

    def test_wrong_agent_token_cannot_post_for_other_instance(self):
        reg1 = app.registry.register(SNAPSHOT_AGENT_BASE)
        reg2 = app.registry.register(SNAPSHOT_AGENT_BASE)
        self.assertIsNotNone(reg1)
        self.assertIsNotNone(reg2)
        try:
            posted = self.client.post(
                f"/api/terminal/{reg2['name']}",
                json={"text": "wrong owner"},
                headers={"Authorization": f"Bearer {reg1['token']}"},
            )
            self.assertEqual(posted.status_code, 403)
        finally:
            app.registry.deregister(reg2["name"])
            app.registry.deregister(reg1["name"])


if __name__ == "__main__":
    unittest.main()
