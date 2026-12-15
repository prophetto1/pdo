"""Scoped Codex lifecycle acceptance on disposable stores; no model calls.

Uses the real platform launch template, bridge subprocess/MCP protocol, private
SQLite journal and shared TypeScript Hindsight adapter. HTTP extraction is a
deliberately over-broad synthetic fixture, not the normal model provider.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from unittest.mock import AsyncMock
from types import SimpleNamespace

from app.pdo_repository import provision_agent_bundle
from app.private_memory_mcp import PrivateMemoryBridge, issue_binding
from app.product_memory import ProductMemory, ProductMemoryError, ProductMemoryScope
from app.runtime.agents import AgentTrigger
from app.runtime.memory_delivery import original_room_source
from app.runtime_invocation import InvocationContractError, load_invocation_options, resolve_adapter_launch_plan
from app.wrappers import acpx_backend
from tests.product_memory_acceptance import MemoryWireFixture

ORG = "00000000-0000-4000-8000-000000000001"
PROJECT = "00000000-0000-4000-8000-000000000002"
CHAT = "00000000-0000-4000-8000-000000000003"


def acp_output(*, stop="end_turn", text="Completed answer."):
    def chunk(text, phase, session="native-session"):
        return {"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": session, "update": {"sessionUpdate": "agent_message_chunk",
            "messageId": "answer-id", "content": {"type": "text", "text": text},
            "_meta": {"codex": {"phase": phase}}}}}
    frames = [chunk("Old replayed answer.", "final_answer"),
              {"jsonrpc": "2.0", "id": 7, "method": "session/prompt",
               "params": {"sessionId": "native-session", "prompt": []}},
              chunk("Private reasoning is excluded.", "commentary"),
              chunk(text, "final_answer"),
              {"jsonrpc": "2.0", "id": 7, "result": {"stopReason": stop}}]
    return "\n".join(json.dumps(frame) for frame in frames)


class CodexMemoryAcceptance(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pdo-codex-memory-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repository = self.root / "repository"
        self.repository.mkdir()
        self.wire = self.enterContext(MemoryWireFixture())
        foundation = Path(os.environ.get("PDO_LIA_MEMORY_FOUNDATION", "C:/Work/lia-pdo-harness-shared-foundation"))
        self.command = [shutil.which("node"), "--import", (foundation / "node_modules/tsx/dist/esm/index.mjs").as_uri(),
                        str(foundation / "scripts/product-memory-host.ts")]
        for actor in ("alpha", "bravo"):
            provision_agent_bundle(self.repository, organization_public_id="org_test", project_public_id="project_test",
                                   agent_id=actor, name=actor, label=actor, description="", provider="openai",
                                   model="native-default", connection_id="openai-subscription", connection_kind="subscription",
                                   harness_id="codex-native", cli_base="codex", launch_profile_id="agent.codex",
                                   transport="console", lifecycle_state="published", instruction_text="Answer the room message.")
        self.scope = ProductMemoryScope("pdo", ORG, PROJECT, "alpha", collective_read=True)
        self.access = self.root / "private-access.json"
        self.secret = "fixture-only-do-not-output-provider-token"
        self.access.write_text(json.dumps({"endpoint": f"http://127.0.0.1:{self.wire.server.server_port}",
                                          "owner_token": "unused-fixture-owner-token", "scopes": [
                                          {"product": "pdo", "token": self.secret,
                                           "banks": [self.scope.binding()["providerReference"]]}]}), encoding="utf-8")
        codex_home = self.root / "codex-home"
        codex_home.mkdir()
        (codex_home / "agent-general.config.toml").write_text('approval_policy="on-request"\n', encoding="utf-8")
        self.environment = {**os.environ, "CODEX_HOME": str(codex_home),
                            "PDO_LIA_MEMORY_COMMAND": json.dumps(self.command),
                            "PDO_LIA_MEMORY_ACCESS_FILE": str(self.access),
                            "PDO_LIA_MEMORY_ENDPOINT": f"http://127.0.0.1:{self.wire.server.server_port}",
                            "TSX_TSCONFIG_PATH": str(foundation / "tsconfig.json"),
                            "PDO_LIA_MEMORY_TOKEN": self.secret}
        self.enterContext(patch.dict(os.environ, self.environment))
        self.plan = resolve_adapter_launch_plan(self.repository, repository_public_id="prep_test", actor_id="alpha",
                                               harness_profile_id="codex", model_profile_id=None, runtime_session_id="rt_test",
                                               organization_public_id="org_test", project_public_id="project_test",
                                               session_hash="room_public", memory_organization_id=ORG,
                                               memory_project_id=PROJECT, memory_chat_id=CHAT)
        self.environment.update(self.plan.environment)
        self.enterContext(patch.dict(os.environ, self.plan.environment))

    def delivery(self, message_id=0, text="Original room fact: the project canary is JUNIPER.", chat=CHAT):
        class Queue:
            def enqueue(_self, **values):
                return {"id": "queue-" + str(message_id), **values}
        message = {"id": message_id, "sender": "Synthetic member", "text": text, "type": "chat"}
        delivery = AgentTrigger(None, queue_store=Queue()).trigger_sync(
            "alpha", message="Synthetic member: " + text, organization_id=ORG, chat_session_id=chat,
            memory_source=original_room_source(message, chat_id=chat, sender_is_agent=False))
        return {**delivery["payload"], "queue_id": delivery["id"]}

    def bridge_call(self, request):
        return acpx_backend._memory_call(self.environment, request)

    def session(self, output):
        calls = []
        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            return "" if "sessions" in argv else output
        self.enterContext(patch.object(acpx_backend, "_run_acpx", side_effect=run))
        turn = acpx_backend.start_acpx_session(node_executable=Path(self.command[0]), acpx_entrypoint=self.root / "cli.js",
                                              provider_base="codex", provider_executable=self.plan.provider_executable,
                                              provider_args=self.plan.provider_args, project_dir=self.repository,
                                              session_name="fixture", environment=self.environment)
        return turn, calls

    def test_actual_template_launch_injects_scope_without_credentials(self):
        self.assertIn(self.plan.provider_executable.name.lower(), {"codex.exe", "codex.cmd"})
        self.assertNotIn(self.secret, json.dumps(self.plan.environment))
        self.assertNotIn("MCP_MEMORY_STORAGE_BACKEND", self.plan.environment)
        config = acpx_backend.build_codex_acp_environment(provider_executable=self.plan.provider_executable,
                                                         provider_args=self.plan.provider_args, environment=self.environment)
        self.assertNotIn(self.secret, config["CODEX_CONFIG"])
        server = json.loads(config["CODEX_CONFIG"])["mcp_servers"]["agent-private-memory"]
        self.assertEqual(server["command"], str(Path(sys.executable).resolve()))
        self.assertTrue(server["args"][0].endswith("private_memory_mcp.py"))
        self.assertNotIn("PDO_LIA_MEMORY_TOKEN", server["env_vars"])
        with self.assertRaises(InvocationContractError):
            resolve_adapter_launch_plan(self.repository, repository_public_id="prep_test", actor_id="alpha",
                                        harness_profile_id="codex", model_profile_id=None, runtime_session_id="rt_other",
                                        organization_public_id="org_test", project_public_id="project_test", session_hash="room")

    def test_options_with_memory_configured_validate_without_issuing_memory_authority(self):
        private_paths = [self.repository / ".pdo/agents" / actor / "memory.db" for actor in ("alpha", "bravo")]
        before = {path: path.read_bytes() for path in [*private_paths, self.access]}
        with patch("app.private_memory_mcp.issue_binding", side_effect=AssertionError("probe must not issue authority")) as issuer, \
             patch("app.private_memory_mcp._access", side_effect=AssertionError("probe must not read credentials")) as access:
            options = load_invocation_options(self.repository)
        issuer.assert_not_called()
        access.assert_not_called()
        self.assertEqual({actor["actor_id"] for actor in options["actors"]}, {"alpha", "bravo"})
        for actor in options["actors"]:
            native = next(harness for harness in actor["harnesses"] if harness["harness_profile_id"] == "codex")
            self.assertTrue(native["available"])
        serialized = json.dumps(options)
        self.assertNotIn("PDO_PRIVATE_MEMORY_BINDING", serialized)
        self.assertNotIn(self.secret, serialized)
        self.assertNotIn(str(self.access), serialized)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertEqual(self.wire.retains, 0)

    def test_real_launch_still_requires_internal_scope_and_exact_bank_after_discovery(self):
        load_invocation_options(self.repository)
        kwargs = dict(repository_public_id="prep_test", actor_id="alpha", harness_profile_id="codex",
                      model_profile_id=None, runtime_session_id="rt_actual", organization_public_id="org_test",
                      project_public_id="project_test", session_hash="room_public",
                      memory_organization_id=ORG, memory_project_id=PROJECT, memory_chat_id=CHAT)
        for change in ({"memory_chat_id": None}, {"memory_organization_id": "options-probe"},
                       {"organization_public_id": "options-probe"},
                       {"memory_project_id": "00000000-0000-4000-8000-000000000099"}):
            with self.subTest(change=change), self.assertRaises(InvocationContractError) as error:
                resolve_adapter_launch_plan(self.repository, **{**kwargs, **change})
            self.assertEqual(error.exception.code, "continuity_adapter_unproven")
        actual = resolve_adapter_launch_plan(self.repository, **kwargs)
        with patch.dict(os.environ, actual.environment):
            bound = PrivateMemoryBridge()
        self.assertEqual(bound.binding["runtime_id"], "rt_actual")
        self.assertEqual(bound.scope.organization_id, ORG)
        self.assertEqual(bound.scope.project_id, PROJECT)
        self.assertEqual(bound.binding["chat_id"], CHAT)

    def test_missing_role_uses_safe_native_defaults_and_exact_full_access_tuple(self):
        codex_home = Path(self.environment["CODEX_HOME"])
        (codex_home / "agent-general.config.toml").unlink()
        for approval, sandbox, full in (("never", "danger-full-access", True),
                                         ("never", "workspace-write", False),
                                         ("on-request", "danger-full-access", False)):
            with self.subTest(approval=approval, sandbox=sandbox):
                (codex_home / "config.toml").write_text(
                    f'model="native-model"\nmodel_reasoning_effort="max"\napproval_policy="{approval}"\n'
                    f'sandbox_mode="{sandbox}"\n[mcp_servers.private]\ncommand="hidden"\n'
                    '[mcp_servers.private.env]\nTOKEN="must-not-enter-codex-config"\n', encoding="utf-8")
                plan = resolve_adapter_launch_plan(self.repository, repository_public_id="prep_test", actor_id="alpha",
                    harness_profile_id="codex", model_profile_id=None, runtime_session_id="rt_test",
                    organization_public_id="org_test", project_public_id="project_test", session_hash="room_public",
                    memory_organization_id=ORG, memory_project_id=PROJECT, memory_chat_id=CHAT)
                self.assertEqual(plan.provider_args[plan.provider_args.index("-a") + 1], approval)
                calls = []
                def run(argv, **kwargs):
                    calls.append((argv, kwargs))
                    return "" if "sessions" in argv else acp_output()
                with patch.object(acpx_backend, "_run_acpx", side_effect=run):
                    turn = acpx_backend.start_acpx_session(node_executable=Path(self.command[0]),
                        acpx_entrypoint=self.root / "cli.js", provider_base="codex",
                        provider_executable=plan.provider_executable, provider_args=plan.provider_args,
                        project_dir=self.repository, session_name="native-defaults", environment=self.environment)
                    turn("Unattributed prompt; no memory capture.")
                for argv, kwargs in calls:
                    self.assertEqual("--approve-all" in argv, full)
                    self.assertEqual("--approve-reads" in argv, not full)
                    effective = json.loads(kwargs["environment"]["CODEX_CONFIG"])
                    self.assertEqual(effective["approval_policy"], approval)
                    self.assertEqual(effective["sandbox_mode"], sandbox)
                    self.assertEqual(effective["model"], "native-model")
                    self.assertNotIn("must-not-enter-codex-config", json.dumps(effective))
                    self.assertNotIn("private", effective["mcp_servers"])

    def test_original_source_accepts_zero_and_rejects_non_ids(self):
        message = {"id": 0, "sender": "Synthetic member", "text": "Exact original.", "type": "chat"}
        self.assertEqual(original_room_source(message, chat_id=CHAT, sender_is_agent=False)["message_id"], "0")
        for invalid in (None, False, True, -1, "0", "", 0.5):
            self.assertIsNone(original_room_source({**message, "id": invalid}, chat_id=CHAT, sender_is_agent=False))
        self.assertIsNone(original_room_source(message, chat_id=CHAT, sender_is_agent=True))
        self.assertIsNone(original_room_source({**message, "type": "system"}, chat_id=CHAT, sender_is_agent=False))

    def test_persisted_message_callback_builds_original_source_before_queue_decoration(self):
        from app import main
        queued = []
        class Queue:
            def enqueue(_self, **values):
                queued.append(values)
                return {"id": "authenticated-delivery", **values}
        registry = SimpleNamespace(get_all_names=lambda: ["alpha"], is_registered=lambda *_args: True,
                                   resolve_to_instances=lambda target: [target],
                                   get_instance=lambda _target: {"runtime_session_id": "rt_test"},
                                   is_instance_online=lambda *_args, **_kwargs: True)
        routing = SimpleNamespace(get_targets=lambda *_args: ["alpha"], is_paused=lambda *_args: False)
        message = {"id": 0, "chat_session_id": CHAT, "sender": "Synthetic member", "type": "chat",
                   "text": "@alpha Keep the exact newlines.\n  Original spacing stays.",
                   "memory_source": {"text": "caller-supplied metadata must be ignored"}}
        with patch.multiple(main, registry=registry, router=routing, session_engine=None,
                            config={"agents": {"alpha": {}}}, agents=AgentTrigger(registry, queue_store=Queue()),
                            broadcast=AsyncMock(), _organization_id_for_chat_session=lambda _chat: ORG,
                            routing_chat_session_id=lambda: CHAT):
            asyncio.run(main._handle_new_message(message))
        self.assertEqual(len(queued), 1)
        payload = queued[0]["payload"]
        self.assertEqual(payload["text"], "Synthetic member: " + message["text"])
        self.assertEqual(payload["memory_source"]["text"], message["text"])
        self.assertEqual(payload["memory_source"]["sender"], message["sender"])
        self.assertEqual(payload["memory_source"]["message_id"], "0")
        self.assertEqual(payload["memory_source"]["chat_id"], CHAT)

    def test_completed_turn_retains_original_only_and_restart_replays_once(self):
        delivery = self.delivery()
        turn, calls = self.session(acp_output())
        self.assertEqual(turn("DECORATED ROLE RULES prompt", delivery=delivery), "Completed answer.")
        self.assertEqual(self.wire.retains, 1)
        self.assertIn("--json-strict", calls[-1][0])
        self.assertNotIn("PDO_LIA_MEMORY_TOKEN", calls[-1][1]["environment"])
        self.assertNotIn(self.secret, json.dumps(calls[-1][1]["environment"]))
        with closing(sqlite3.connect(self.repository / ".pdo/agents/alpha/memory.db")) as connection:
            request = json.loads(connection.execute("SELECT request_json FROM product_memory_captures").fetchone()[0])
            provenance = json.loads(connection.execute("SELECT source_json FROM pdo_codex_sources").fetchone()[0])
        self.assertEqual(request["transcript"], [{"role": "user", "content": delivery["memory_source"]["text"]},
                                               {"role": "assistant", "content": "Completed answer."}])
        self.assertEqual(provenance, delivery["memory_source"])
        self.assertEqual(request["metadata"]["run_id"], "rt_test:native-session:7")
        replay = self.bridge_call({"operation": "prepare", "delivery": delivery})
        self.assertEqual(replay["cached_response"], "Completed answer.")
        self.assertEqual(self.wire.retains, 1)
        recalled = self.bridge_call({"operation": "prepare", "delivery": self.delivery(2, "Recall JUNIPER")})
        self.assertIn("JUNIPER", recalled["context"])
        self.assertNotIn("DECORATED", recalled["context"])

    def test_failed_cancelled_unphased_or_direct_prompts_never_capture(self):
        for output in (acp_output(stop="cancelled"), acp_output(stop="max_tokens"),
                       acp_output().rsplit("\n", 1)[0], acp_output().replace("final_answer", "commentary")):
            with self.subTest(output=output[-60:]):
                with self.assertRaises(acpx_backend.AcpxExecutionError):
                    acpx_backend.completed_acp_turn(output)
        turn, _ = self.session(acp_output())
        self.assertEqual(turn("Unattributed direct prompt"), "Completed answer.")
        self.assertEqual(self.wire.retains, 0)
        self.assertEqual(self.bridge_call({"operation": "complete", "delivery": {"text": "invented", "queue_id": "x"},
                                          "assistant": "reply", "run_id": "run", "stop_reason": "end_turn"}),
                         {"errors": ["memory.original_source_missing"]})

    def test_binding_tampering_and_unissued_bank_fail_closed(self):
        envelope = json.loads(self.environment["PDO_PRIVATE_MEMORY_BINDING"])
        for key, value in (("actor_id", "bravo"), ("project_id", "00000000-0000-4000-8000-000000000004"),
                           ("database", str(self.root / "wrong.db"))):
            altered = json.loads(json.dumps(envelope))
            altered["binding"][key] = value
            with patch.dict(os.environ, {"PDO_PRIVATE_MEMORY_BINDING": json.dumps(altered)}):
                with self.assertRaises(ProductMemoryError):
                    PrivateMemoryBridge()
        access = json.loads(self.access.read_text())
        access["scopes"][0]["banks"] = []
        self.access.write_text(json.dumps(access))
        with self.assertRaisesRegex(ProductMemoryError, "scope_access_denied"):
            PrivateMemoryBridge()

    def test_private_scope_denial_and_explicit_project_publication(self):
        self.bridge_call({"operation": "complete", "delivery": self.delivery(), "assistant": "Accepted.",
                          "run_id": "run", "stop_reason": "end_turn"})
        envelope = json.loads(self.environment["PDO_PRIVATE_MEMORY_BINDING"])
        binding = {**envelope["binding"], "actor_id": "bravo", "database": str(self.repository / ".pdo/agents/bravo/memory.db")}
        with patch.dict(os.environ, {"PDO_PRIVATE_MEMORY_BINDING": issue_binding(binding, access_file=str(self.access))}):
            bravo = PrivateMemoryBridge()
            self.assertEqual(bravo.recall("JUNIPER"), "")
            self.assertEqual(bravo.recall("JUNIPER", collective=True), "")
            with self.assertRaisesRegex(ProductMemoryError, "collective_publish_denied"):
                bravo.memory.capture(user="bad", assistant="bad", chat_id=CHAT, source_id="bad", run_id="bad",
                                     collective=True, promotion_reference="model-claimed")
        publisher = ProductMemory(scope=replace(self.scope, collective_publish=True),
                                  database=self.repository / ".pdo/agents/alpha/memory.db", command=self.command)
        publisher.capture(user="Explicitly approved project fact is WILLOW.", assistant="Accepted.",
                          chat_id=CHAT, source_id="publication", run_id="operator", collective=True,
                          promotion_reference="synthetic-operator-approval")
        with patch.dict(os.environ, {"PDO_PRIVATE_MEMORY_BINDING": issue_binding(binding, access_file=str(self.access))}):
            bravo = PrivateMemoryBridge()
            self.assertIn("WILLOW", bravo.recall("WILLOW", collective=True))
            self.assertEqual(bravo.recall("WILLOW"), "")

    def test_same_message_number_in_new_chat_preserves_distinct_sources(self):
        self.bridge_call({"operation": "complete", "delivery": self.delivery(), "assistant": "First.",
                          "run_id": "run-1", "stop_reason": "end_turn"})
        new_chat = "00000000-0000-4000-8000-000000000004"
        binding = json.loads(self.environment["PDO_PRIVATE_MEMORY_BINDING"])["binding"]
        binding["chat_id"] = new_chat
        self.environment["PDO_PRIVATE_MEMORY_BINDING"] = issue_binding(binding, access_file=str(self.access))
        result = self.bridge_call({"operation": "complete", "delivery": self.delivery(text="Second conversation.", chat=new_chat),
                                  "assistant": "Second.", "run_id": "run-2", "stop_reason": "end_turn"})
        self.assertNotIn("errors", result)
        with closing(sqlite3.connect(self.repository / ".pdo/agents/alpha/memory.db")) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM pdo_codex_sources").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM product_memory_captures").fetchone()[0], 2)

    def test_capture_failure_is_durable_pending_and_next_process_recovers(self):
        self.wire.fail = True
        result = self.bridge_call({"operation": "complete", "delivery": self.delivery(), "assistant": "Accepted.",
                                   "run_id": "run", "stop_reason": "end_turn"})
        self.assertEqual(result["errors"], ["memory.provider_unavailable"])
        self.assertEqual(self.bridge_call({"operation": "status"})["pending"], 1)
        self.wire.fail = False
        result = self.bridge_call({"operation": "prepare", "delivery": self.delivery(2, "JUNIPER")})
        self.assertIn("JUNIPER", result["context"])
        self.assertEqual(self.bridge_call({"operation": "status"})["completed"], 1)

    def test_real_stdio_mcp_exposes_only_bound_read_and_status(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        async def check():
            parameters = StdioServerParameters(command=sys.executable,
                args=[str(Path(__file__).resolve().parents[1] / "app/private_memory_mcp.py")],
                env={key: value for key, value in self.environment.items() if key != "PDO_LIA_MEMORY_TOKEN"})
            async with stdio_client(parameters) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertEqual({tool.name for tool in tools.tools}, {"recall", "status"})
                    self.assertNotIn("scope", json.dumps([tool.inputSchema for tool in tools.tools]))
                    result = await session.call_tool("status", {})
                    self.assertNotIn(self.secret, result.model_dump_json())
                    self.assertIn('"completed": 0', result.content[0].text)
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
