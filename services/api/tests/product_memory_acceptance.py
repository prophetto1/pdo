"""Deterministic owning-runner acceptance with real SQLite and shared stdio provider.

The Hindsight HTTP fixture emulates storage admission/recall without model calls.
It deliberately returns every bank's records so isolation is enforced by the
shared provider and product adapter, not by a cooperative fake filter.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.product_memory import ProductMemory, ProductMemoryError, ProductMemoryScope
from app.runtime.provider_chat_runner import ProviderChatRunner
from tests.test_provider_chat_runner import _delivery as _legacy_delivery, _fixture, OWNER
from app.runtime.agents import AgentTrigger
from app.runtime.memory_delivery import original_room_source


def _delivery(delivery_id="delivery-1", text="Current question."):
    """Exercise the owning trigger's actual durable payload contract."""
    original = _legacy_delivery(delivery_id)
    class Queue:
        def enqueue(self, **values):
            return {"id": delivery_id, **values}
    message = {"id": int(delivery_id.rsplit("-", 1)[1]), "sender": OWNER, "text": text, "type": "chat"}
    return AgentTrigger(None, queue_store=Queue()).trigger_sync(
        original["agent_name"], message=f"{OWNER}: {text}", channel="general",
        organization_id=original["organization_id"], chat_session_id=original["chat_session_id"],
        memory_source=original_room_source(message, chat_id=original["chat_session_id"], sender_is_agent=False),
    )


class MemoryWireFixture:
    def __init__(self) -> None:
        self.documents: dict[str, dict] = {}
        self.retains = 0
        self.fail = False
        self.operation_state = "completed"
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:
                if owner.fail:
                    self.send_response(503)
                    self.end_headers()
                    return
                payload = json.dumps({"status": owner.operation_state}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if owner.fail:
                    self.send_response(503)
                    self.end_headers()
                    return
                if self.path.endswith("/memories/recall"):
                    reply = {"results": list(owner.documents.values())}
                elif self.path.endswith("/memories"):
                    owner.retains += 1
                    for item in body["items"]:
                        owner.documents[item["document_id"]] = {
                            "id": item["document_id"], "text": item["content"],
                            "document_id": item["document_id"], "metadata": item["metadata"],
                            "tags": item["tags"],
                        }
                    reply = {"success": True, "operation_id": body["operation_id"]}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                payload = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class ProductMemoryAcceptance(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="pdo-memory-acceptance-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        foundation = Path(os.environ.get("PDO_LIA_MEMORY_FOUNDATION", "C:/Work/lia-pdo-harness-shared-foundation"))
        node = shutil.which("node")
        self.assertIsNotNone(node)
        self.command = [str(node), "--import", (foundation / "node_modules/tsx/dist/esm/index.mjs").as_uri(),
                        str(foundation / "scripts/product-memory-host.ts")]
        self.wire = self.enterContext(MemoryWireFixture())
        self.enterContext(patch.dict(os.environ, {
            "PDO_LIA_MEMORY_COMMAND": json.dumps(self.command),
            "PDO_LIA_MEMORY_ENDPOINT": f"http://127.0.0.1:{self.wire.server.server_port}",
            "TSX_TSCONFIG_PATH": str(foundation / "tsconfig.json"),
        }))
        self.scope = ProductMemoryScope("pdo", "org-1", "project-1", "agent-a")

    def memory(self, scope=None, name="agent-a") -> ProductMemory:
        database = self.root / (name + ".db")
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY,role TEXT,content TEXT,created_at REAL)")
            connection.commit()
        return ProductMemory(scope=scope or self.scope, database=database, command=self.command)

    def capture(self, memory, text="PRIVATE_CANARY", source="source-1", **kwargs):
        return memory.capture(user=text, assistant="Acknowledged.", chat_id="chat-1",
                              source_id=source, run_id="run-1", **kwargs)

    def test_capture_restart_recall_and_idempotent_replay(self):
        memory = self.memory()
        operation = self.capture(memory)
        self.assertEqual(self.wire.retains, 1)
        restarted = ProductMemory(scope=self.scope, database=memory.database, command=self.command)
        self.assertIn("PRIVATE_CANARY", restarted.recall("remember"))
        self.assertEqual(self.capture(restarted), operation)
        self.assertEqual(self.wire.retains, 1)
        with self.assertRaisesRegex(ProductMemoryError, "capture_conflict"):
            self.capture(restarted, "CHANGED_CANARY")
        with closing(sqlite3.connect(memory.database)) as connection:
            row = connection.execute("SELECT state,request_json FROM product_memory_captures").fetchone()
        self.assertEqual(row[0], "completed")
        self.assertEqual(json.loads(row[1])["metadata"]["run_id"], "run-1")

    def test_individual_project_organization_and_product_isolation(self):
        self.capture(self.memory())
        for field, value in (("agent_id", "agent-b"), ("project_id", "project-2"),
                             ("organization_id", "org-2"), ("product", "lia")):
            other = self.memory(replace(self.scope, **{field: value}), field)
            self.assertEqual(other.recall("PRIVATE_CANARY"), "", field)

    def test_collective_requires_explicit_grants_and_preserves_author(self):
        private = self.memory()
        with self.assertRaisesRegex(ProductMemoryError, "collective_publish_denied"):
            self.capture(private, collective=True, promotion_reference="approval-1")
        with self.assertRaisesRegex(ProductMemoryError, "collective_read_denied"):
            private.recall("shared", collective=True)
        publisher = self.memory(replace(self.scope, collective_publish=True))
        self.capture(publisher, "PROJECT_CANARY", collective=True, promotion_reference="approval-1")
        reader = self.memory(replace(self.scope, agent_id="agent-b", collective_read=True), "agent-b")
        self.assertEqual(reader.recall("PROJECT_CANARY"), "")
        recalled = reader.recall("PROJECT_CANARY", collective=True)
        self.assertIn("PROJECT_CANARY", recalled)
        self.assertIn('"agent_id": "agent-a"', recalled)
        self.assertIn("approval-1", recalled)

    def test_provider_failure_keeps_capture_pending_and_restart_retries(self):
        memory = self.memory()
        self.wire.fail = True
        with self.assertRaisesRegex(ProductMemoryError, "provider_unavailable"):
            self.capture(memory)
        with closing(sqlite3.connect(memory.database)) as connection:
            self.assertEqual(connection.execute("SELECT state FROM product_memory_captures").fetchone()[0], "pending")
        self.wire.fail = False
        restarted = ProductMemory(scope=self.scope, database=memory.database, command=self.command)
        self.assertIn("PRIVATE_CANARY", restarted.recall("remember"))
        self.assertEqual(self.wire.retains, 1)

    def test_missing_or_other_schema_is_never_substituted(self):
        absent = self.root / "missing.db"
        memory = ProductMemory(scope=self.scope, database=absent, command=self.command)
        with self.assertRaisesRegex(ProductMemoryError, "private_store_unavailable"):
            memory.recall("hello")
        self.assertFalse(absent.exists())
        wrong = self.root / "decision.db"
        with closing(sqlite3.connect(wrong)) as connection:
            connection.execute("CREATE TABLE memories (content TEXT)")
            connection.commit()
        before = wrong.read_bytes()
        memory = ProductMemory(scope=self.scope, database=wrong, command=self.command)
        with self.assertRaisesRegex(ProductMemoryError, "schema_mismatch"):
            memory.recall("hello")
        self.assertEqual(wrong.read_bytes(), before)

    def test_async_failure_is_reconciled_and_retry_preserves_source(self):
        memory = self.memory()
        original = self.capture(memory)
        self.wire.operation_state = "processing"
        memory.flush()
        self.assertEqual(memory.status()["accepted"], 1)
        self.assertEqual(memory.last_status, "pending")
        self.wire.fail = True
        with self.assertRaisesRegex(ProductMemoryError, "provider_unavailable"):
            memory.flush()
        self.assertEqual(memory.status()["accepted"], 1)
        self.assertEqual(self.wire.retains, 1)
        self.wire.fail = False
        self.wire.operation_state = "failed"
        with self.assertRaisesRegex(ProductMemoryError, "retention_failed"):
            memory.flush()
        self.assertEqual(memory.status()["pending"], 1)
        self.assertEqual(memory.status()["errors"], ["memory.retention_failed"])
        with closing(sqlite3.connect(memory.database)) as connection:
            row = connection.execute("SELECT operation_id,request_json FROM product_memory_captures").fetchone()
        self.assertEqual(row[0], original)
        self.assertNotEqual(json.loads(row[1])["operationId"], original)
        restarted = ProductMemory(scope=self.scope, database=memory.database, command=self.command)
        self.wire.operation_state = "completed"
        self.assertEqual(self.capture(restarted), original)
        restarted.flush()
        self.assertEqual(restarted.status(), {"pending": 0, "accepted": 0, "completed": 1, "unresolved": 0, "errors": []})
        self.assertEqual(self.wire.retains, 2)
        self.assertEqual(len(self.wire.documents), 1)

    def test_actual_provider_runner_captures_and_reconnects_private_memory(self):
        runner, execution, queue, events, replies, invocations = _fixture(self.root)
        delivery = _delivery(text="RUNNER_PRIVATE_CANARY")
        self.assertTrue(asyncio.run(runner.handle_delivery(delivery)))
        self.assertEqual(self.wire.retains, 1)
        self.assertEqual(queue.acked, ["delivery-1"])
        with closing(sqlite3.connect(runner._memory.database)) as connection:
            captured = json.loads(connection.execute("SELECT request_json FROM product_memory_captures").fetchone()[0])
        self.assertEqual(captured["transcript"][0]["content"], "RUNNER_PRIVATE_CANARY")
        self.assertEqual(captured["metadata"]["source_id"], "room-message:" + runner._runtime["chat_session_id"] + ":1")
        # A fresh runner reconnects the same immutable actor and private DB.
        restarted = ProviderChatRunner(
            runtime=runner._runtime, organization_public_id=runner._organization_public_id,
            project_public_id=runner._project_public_id, repository_root=runner._repository_root,
            resolver=runner._resolver, provider_execution=execution,
            repository_store=runner._repository_store, agent_definition_store=runner._agent_definitions,
            message_store=runner._messages, queue_store=queue, emit_event=runner._emit,
            persist_reply=runner._persist_reply, persist_user_turn=runner._persist_user_turn,
            record_invocation=invocations.append,
        )
        restarted._messages.rows = [{"sender": OWNER, "text": "What did I say?", "channel": "general"}]
        self.assertTrue(asyncio.run(restarted.handle_delivery(_delivery("delivery-2"))))
        self.assertTrue(any("RUNNER_PRIVATE_CANARY" in m.content for m in execution.turns[-1].messages))
        with closing(sqlite3.connect(restarted._memory.database)) as connection:
            context = connection.execute(
                "SELECT context_text FROM product_memory_recalls WHERE source_id='delivery-2'"
            ).fetchone()[0]
        self.assertTrue(any(context == m.content for m in execution.turns[-1].messages))
        retained = list(self.wire.documents.values())[-1]["text"]
        self.assertNotIn("Recalled memory", retained)
        self.assertNotIn("RUNNER_PRIVATE_CANARY", retained)
        self.assertEqual(len(self.wire.documents), 2)

    def test_legacy_delivery_without_original_source_does_not_invent_capture(self):
        runner, _execution, *_ = _fixture(self.root)
        self.assertTrue(asyncio.run(runner.handle_delivery(_legacy_delivery())))
        self.assertEqual(self.wire.retains, 0)
        self.assertEqual(runner._memory.status()["unresolved"], 0)

    def test_operator_promotion_reaches_authorized_project_runner_only(self):
        runner, execution, *_ = _fixture(self.root)
        member = replace(runner._memory.scope, agent_id="contributing-agent", collective_read=False)
        author = self.memory(member, "contributing-agent")
        capture_id = self.capture(author, "PROJECT_PROMOTED_CANARY")
        self.capture(author, "OTHER_AGENT_PRIVATE_CANARY", source="private-source")
        approval = self.root / "synthetic-owner-publication.txt"
        approval.write_text("Publish only the synthetic PROJECT_PROMOTED_CANARY capture to this test project.")
        access = self.root / "test-access.json"
        access.write_text(json.dumps({"endpoint": os.environ["PDO_LIA_MEMORY_ENDPOINT"],
                                      "scopes": [{"product": "pdo", "token": "synthetic-token"}]}))
        foundation = Path(self.command[-1]).parents[1]
        result = subprocess.run([
            sys.executable, str(foundation / "scripts/product-memory-runtime.py"), "promote",
            "--product", "pdo", "--access", str(access),
            "--organization-id", member.organization_id, "--project-id", member.project_id,
            "--agent-id", member.agent_id, "--database", str(author.database),
            "--capture-id", capture_id, "--authorization-file", str(approval),
        ], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(asyncio.run(runner.handle_delivery(_delivery())))
        prompt = "\n".join(message.content for message in execution.turns[-1].messages)
        self.assertIn("PROJECT_PROMOTED_CANARY", prompt)
        self.assertIn("operator-approval-sha256:", prompt)
        self.assertIn("contributing-agent", prompt)
        self.assertNotIn("OTHER_AGENT_PRIVATE_CANARY", prompt)
        denied = self.memory(replace(member, project_id="other-project", collective_read=True), "denied-project")
        self.assertEqual(denied.recall("PROJECT_PROMOTED_CANARY", collective=True), "")


if __name__ == "__main__":
    unittest.main()
