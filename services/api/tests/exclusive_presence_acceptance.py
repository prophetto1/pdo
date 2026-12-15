"""Real PostgreSQL and registry acceptance for immutable individual presence.

Uses the existing disposable-database guard. Owned child processes host idle
ProviderChatRunner instances; no paid provider turns or external agents start.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import asyncio
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.runtime.registry import RuntimeRegistry
from app.runtime.agent_room_socket import AgentRoomSocketHub
from app.runtime.provider_chat_runner import ProviderChatRunner
from app.pdo_repository import agent_manifest_sha256, provision_agent_bundle
from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.repository_catalog_db import SqlAlchemyRepositoryCatalogStore
from app.stores.runtime_invocations_db import (
    ACTIVE_STATUSES,
    ActorRuntimeActiveError,
    SqlAlchemyRuntimeInvocationStore,
)
from tests.postgres_support import (
    acquire_process_test_database_lock,
    create_test_engine,
    ensure_migrated,
    release_process_test_database_lock,
    require_test_database_url,
    reset_shared_test_database,
    truncate_application_tables,
)

SERVICE = Path(__file__).resolve().parents[1]
OLD_INDEX = "uq_agent_runtime_sessions_active_org_project_actor"
NEW_INDEX = "uq_agent_runtime_sessions_active_org_actor"


def migrate(revision: str, *, down: bool = False) -> None:
    url = require_test_database_url()
    config = Config(str(SERVICE / "alembic.ini"))
    config.set_main_option("script_location", str(SERVICE / "migrations"))
    previous = {key: os.environ.get(key) for key in ("PDO_DATABASE_URL", "PDO_MIGRATION_DATABASE_URL")}
    try:
        for key in previous:
            os.environ[key] = url
        (command.downgrade if down else command.upgrade)(config, revision)
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class PostgreSQLPresence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The pre-fix baseline deliberately leaves competing synthetic leases.
        # Reset only the guarded disposable test DB before migrating the suite;
        # the separate migration-refusal test covers dirty real-schema input.
        acquire_process_test_database_lock()
        engine = create_test_engine()
        try:
            truncate_application_tables(engine)
            ensure_migrated(engine)
        finally:
            engine.dispose()

    def setUp(self):
        self.engine = reset_shared_test_database()
        self.temp = tempfile.TemporaryDirectory(prefix="pdo-presence-")
        self.identity = SqlAlchemyIdentityStore(self.engine)
        self.catalog = SqlAlchemyRepositoryCatalogStore(self.engine)
        self.store = SqlAlchemyRuntimeInvocationStore(self.engine)
        self.user = self.identity.create_user(
            email="presence-proof@example.invalid", display_name="Synthetic presence proof", account_kind="test"
        )
        self.org = self.identity.create_organization(name="Presence proof", created_by_user_id=self.user["id"])
        self.identity.add_membership(organization_id=self.org["id"], user_id=self.user["id"], role="owner")
        self.a = self.room("a", self.org)
        self.b = self.room("b", self.org)

    def tearDown(self):
        self.engine.dispose()
        self.temp.cleanup()

    @classmethod
    def tearDownClass(cls):
        release_process_test_database_lock()

    def room(self, name, org):
        folder = Path(self.temp.name) / name
        folder.mkdir()
        project = self.identity.create_project(organization_id=org["id"], created_by_user_id=self.user["id"], name=name)
        repository = self.catalog.register_local_repository(org["id"], self.user["id"], str(folder))
        conversation = self.catalog.create_repository_conversation(
            identity_store=self.identity, organization_id=org["id"], organization_public_id=org["public_id"],
            user_id=self.user["id"], repository_public_id=repository["id"],
            project_id=project["id"], project_public_id=project["project_public_id"],
        )
        chat = self.identity.get_chat_session_by_hash(organization_id=org["id"], session_hash=conversation["id"])
        attachment = self.catalog.resolve_attached_repository(organization_id=org["id"], project_id=project["id"], chat_session_id=chat["id"])
        return {key: attachment[key] for key in ("organization_id", "project_id", "repository_id", "repository_attachment_id", "chat_session_id")}

    def arguments(self, room, actor="agent-immutable-a"):
        return dict(room, actor_id=actor, harness_profile_id="codex", model_profile_id=None, provider_base="codex", created_by_user_id=self.user["id"])

    def test_every_active_state_reserves_identity_across_projects(self):
        for state in sorted(ACTIVE_STATUSES):
            with self.subTest(state=state):
                actor = "agent-" + state
                first = self.store.create_resolving(**self.arguments(self.a, actor))
                with self.engine.begin() as connection:
                    connection.execute(text("UPDATE agent_runtime_sessions SET status=:status WHERE public_id=:id"), {"status": state, "id": first["public_id"]})
                with self.assertRaises(ActorRuntimeActiveError):
                    self.store.create_resolving(**self.arguments(self.b, actor))
                self.assertEqual(self.store.get_by_public_id(first["public_id"])["status"], state)
        index = next(i for i in inspect(self.engine).get_indexes("agent_runtime_sessions") if i["name"] == NEW_INDEX)
        self.assertEqual(index["column_names"], ["organization_id", "actor_id"])
        self.assertTrue(index["unique"])

    def test_distinct_individuals_and_tenant_namespaces_remain_independent(self):
        first = self.store.create_resolving(**self.arguments(self.a, "agent-a"))
        distinct = self.store.create_resolving(**self.arguments(self.b, "agent-b"))
        other_org = self.identity.create_organization(name="Other namespace", created_by_user_id=self.user["id"])
        self.identity.add_membership(organization_id=other_org["id"], user_id=self.user["id"], role="owner")
        other = self.room("other", other_org)
        separate_principal = self.store.create_resolving(**self.arguments(other, "agent-a"))
        self.assertEqual(len({first["public_id"], distinct["public_id"], separate_principal["public_id"]}), 3)

    def test_scope_checks_and_attachment_foreign_keys_are_unchanged(self):
        first = self.store.create_resolving(**self.arguments(self.a))
        self.assertIsNone(self.store.get_owned(first["public_id"], **self.b))
        self.assertIsNotNone(self.store.get_owned(first["public_id"], **self.a))
        listed = self.store.list_for_room(**{key: self.b[key] for key in ("organization_id", "project_id", "chat_session_id", "repository_attachment_id")})
        self.assertEqual(listed, [])
        wrong_room = self.arguments(self.b, "agent-c")
        wrong_room["chat_session_id"] = self.a["chat_session_id"]
        with self.assertRaises(LookupError):
            self.store.create_resolving(**wrong_room)
        wrong_attachment = self.arguments(self.b, "agent-d")
        wrong_attachment["repository_attachment_id"] = self.a["repository_attachment_id"]
        with self.assertRaisesRegex(LookupError, "runtime room attachment scope is unavailable"):
            self.store.create_resolving(**wrong_attachment)
        with self.assertRaises(IntegrityError) as violation:
            with self.engine.begin() as connection:
                connection.execute(
                    text("UPDATE agent_runtime_sessions SET repository_attachment_id=:attachment WHERE public_id=:id"),
                    {"attachment": self.b["repository_attachment_id"], "id": first["public_id"]},
                )
        self.assertEqual(violation.exception.orig.diag.constraint_name, "fk_agent_runtime_sessions_attachment_scope")
        self.assertIsNotNone(self.store.get_owned(first["public_id"], **self.a))

    def test_concurrent_cross_project_starts_have_one_winner(self):
        for attempt in range(8):
            barrier = threading.Barrier(2)
            actor = f"agent-race-{attempt}"

            def claim(room):
                store = SqlAlchemyRuntimeInvocationStore(require_test_database_url())
                try:
                    barrier.wait(timeout=10)
                    try:
                        row = store.create_resolving(**self.arguments(room, actor))
                        return "created", row["public_id"]
                    except ActorRuntimeActiveError:
                        return "blocked", None
                finally:
                    store._engine.dispose()

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(claim, (self.a, self.b)))
            self.assertEqual(sorted(r[0] for r in results), ["blocked", "created"])
            with self.engine.connect() as connection:
                count = connection.scalar(text("SELECT count(*) FROM agent_runtime_sessions WHERE actor_id=:actor AND status='resolving'"), {"actor": actor})
            self.assertEqual(count, 1)

    def child_claim(self, room):
        result = subprocess.run(
            [sys.executable, "-m", "tests.exclusive_presence_acceptance", "--child-claim"],
            input=json.dumps(self.arguments(room)), capture_output=True, text=True, cwd=SERVICE, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_new_process_and_restart_reconciliation_retain_claim_until_exit(self):
        first = self.store.create_resolving(**self.arguments(self.a))
        self.store.mark_launching(first["public_id"], actor_slot=None, actor_role="worker", provider_base="codex", wrapper_pid=None)
        self.store.mark_socket_connected(first["public_id"], connection_token=first["_connection_token"], runtime_instance_name="runtime-a")
        self.assertEqual(self.child_claim(self.b)["status"], "blocked")
        restarted = SqlAlchemyRuntimeInvocationStore(require_test_database_url())
        try:
            self.assertEqual(restarted.reconcile_unowned_active(set()), [first["public_id"]])
            held = restarted.get_by_public_id(first["public_id"])
            self.assertEqual(held["status"], "stop_failed")
            self.assertEqual(held["failure_code"], "api_restarted")
            self.assertIsNone(held["stopped_at"])
            self.assertEqual(self.child_claim(self.b)["status"], "blocked")
            restarted.mark_process_unowned(first["public_id"])
            self.assertEqual(self.child_claim(self.b)["status"], "blocked")
            restarted.mark_process_exited(first["public_id"], 0)
            self.assertEqual(self.child_claim(self.b)["status"], "created")
            # A delayed old-runtime exit cannot release the new runtime's lease.
            restarted.mark_process_exited(first["public_id"], 0)
            with self.assertRaises(ActorRuntimeActiveError):
                restarted.create_resolving(**self.arguments(self.a))
        finally:
            restarted._engine.dispose()

    def test_owned_runtime_survives_reconciliation_and_release_allows_move(self):
        first = self.store.create_resolving(**self.arguments(self.a))
        self.store.mark_launching(first["public_id"], actor_slot=None, actor_role="worker", provider_base="codex", wrapper_pid=None)
        self.assertEqual(self.store.reconcile_unowned_active({first["public_id"]}), [])
        self.assertEqual(self.store.get_by_public_id(first["public_id"])["status"], "launching")
        self.store.mark_stopping(first["public_id"])
        self.store.mark_stopped(first["public_id"])
        second = self.store.create_resolving(**self.arguments(self.b))
        self.assertNotEqual(first["public_id"], second["public_id"])

    def test_registration_timeout_failed_or_unowned_stop_retains_claim(self):
        from app.launch.visible_agent_launcher import RuntimeProcessUnownedError, RuntimeStopError
        from app.routes.home_start import _expire_unregistered_runtime

        for number, error in enumerate((RuntimeProcessUnownedError("unowned"), RuntimeStopError("not stopped"))):
            actor = f"agent-timeout-{number}"
            first = self.store.create_resolving(**self.arguments(self.a, actor))
            self.store.mark_launching(first["public_id"], actor_slot=None, actor_role="worker", provider_base="codex", wrapper_pid=None)
            with patch("app.launch.visible_agent_launcher.stop_governed_agent", side_effect=error):
                self.assertTrue(_expire_unregistered_runtime(self.store, first["public_id"]))
            held = self.store.get_by_public_id(first["public_id"])
            self.assertEqual(held["status"], "stop_failed")
            self.assertIsNone(held["stopped_at"])
            with self.assertRaises(ActorRuntimeActiveError):
                self.store.create_resolving(**self.arguments(self.b, actor))
            # A stale deadline cannot turn an established runtime into stopping.
        online = self.store.create_resolving(**self.arguments(self.a, "agent-online"))
        self.store.mark_launching(online["public_id"], actor_slot=None, actor_role="worker", provider_base="codex", wrapper_pid=None)
        self.store.mark_socket_connected(online["public_id"], connection_token=online["_connection_token"], runtime_instance_name="online")
        with patch("app.launch.visible_agent_launcher.stop_governed_agent") as stop:
            self.assertFalse(_expire_unregistered_runtime(self.store, online["public_id"]))
            stop.assert_not_called()

    def test_real_provider_runner_owner_exit_allows_scoped_recovery(self):
        for abrupt in (False, True):
            with self.subTest(abrupt=abrupt):
                actor = "agent-owner-abrupt" if abrupt else "agent-owner-graceful"
                arguments = dict(self.arguments(self.a, actor), harness_profile_id="provider-chat", provider_base="provider-runtime")
                first = self.store.create_resolving(**arguments)
                self.store.mark_launching(first["public_id"], actor_slot=None, actor_role="worker", provider_base="provider-runtime", wrapper_pid=None)
                self.store.mark_server_owned_online(first["public_id"], runtime_instance_name=actor)
                project = self.identity.get_project(organization_id=self.org["id"], project_id=self.a["project_id"])
                owner = subprocess.Popen(
                    # Windows venv python.exe can be a launcher with a second
                    # PID. Use its actual base interpreter so Popen owns the
                    # exact runner process whose exit this test confirms.
                    [getattr(sys, "_base_executable", sys.executable), "-m", "tests.exclusive_presence_acceptance", "--child-owner"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, cwd=SERVICE, env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)),
                )
                try:
                    request = {"runtime_id": first["public_id"], "organization_public_id": self.org["public_id"], "project_public_id": project["project_public_id"]}
                    owner.stdin.write(json.dumps(request) + "\n")
                    owner.stdin.flush()
                    ready_lines = queue.Queue()
                    threading.Thread(target=lambda: ready_lines.put(owner.stdout.readline()), daemon=True).start()
                    ready = json.loads(ready_lines.get(timeout=30))
                    self.assertEqual(ready, {"ready": first["public_id"], "owner_pid": owner.pid})
                    restarted = SqlAlchemyRuntimeInvocationStore(require_test_database_url())
                    try:
                        self.assertIn(first["public_id"], restarted.reconcile_unowned_active(set()))
                        fresh_hub = AgentRoomSocketHub(queue_store=None, runtime_store=restarted, registry=RuntimeRegistry())
                        self.assertFalse(asyncio.run(fresh_hub.stop_server_runtime(first["public_id"])))
                        self.assertIsNone(owner.poll())
                        with self.assertRaises(ActorRuntimeActiveError):
                            restarted.create_resolving(**self.arguments(self.b, actor))
                        if abrupt:
                            # Only the exact child handle created by this test.
                            owner.terminate()
                            owner.wait(timeout=20)
                        else:
                            output, error = owner.communicate("stop\n", timeout=20)
                            self.assertEqual(owner.returncode, 0, error)
                            self.assertEqual(json.loads(output), {"stopped": True, "delivery_after_shutdown": False})
                        self.assertIsNotNone(owner.returncode)
                        self.assertIsNone(restarted.get_owned(first["public_id"], **self.b))
                        held = restarted.get_owned(first["public_id"], **self.a)
                        self.assertEqual(held["status"], "stop_failed")
                        self.assertEqual(held["actor_id"], actor)
                        # Existing lifecycle is invoked only after the owned OS
                        # process has exited, never on the missing-hub result.
                        released = restarted.mark_process_exited(first["public_id"], owner.returncode)
                        self.assertEqual(released["status"], "stopped")
                        second = restarted.create_resolving(**self.arguments(self.b, actor))
                        self.assertNotEqual(second["public_id"], first["public_id"])
                    finally:
                        restarted._engine.dispose()
                finally:
                    if owner.poll() is None:
                        owner.terminate()
                        owner.wait(timeout=20)
                    for stream in (owner.stdin, owner.stdout, owner.stderr):
                        if stream is not None:
                            stream.close()

    def test_migration_refuses_duplicate_active_leases_without_mutation(self):
        first = self.store.create_resolving(**self.arguments(self.a))
        second = self.store.create_resolving(**self.arguments(self.b, actor="agent-legacy-peer"))
        try:
            migrate("20260825_0053", down=True)
            # The current ORM expects columns introduced after 0053.
            with self.engine.begin() as connection:
                connection.execute(
                    text("UPDATE agent_runtime_sessions SET actor_id=:actor WHERE public_id=:id"),
                    {"actor": first["actor_id"], "id": second["public_id"]},
                )
            before = self.rows()
            with self.assertRaisesRegex(RuntimeError, "duplicate active"):
                migrate("head")
            self.assertEqual(self.rows(), before)
            with self.engine.connect() as connection:
                revision = connection.scalar(text("SELECT version_num FROM pdo_alembic_version"))
            self.assertEqual(revision, "20260825_0053")
            names = {i["name"] for i in inspect(self.engine).get_indexes("agent_runtime_sessions")}
            self.assertIn(OLD_INDEX, names)
            self.assertNotIn(NEW_INDEX, names)
            with self.engine.begin() as connection:
                connection.execute(
                    text("UPDATE agent_runtime_sessions SET status='failed', failure_code=:code, failure_detail=:detail WHERE public_id=:id"),
                    {"id": second["public_id"], "code": "fixture_cancelled_before_launch",
                     "detail": "Synthetic resolving fixture was never launched."},
                )
            migrate("head")
            self.assertEqual(self.store.get_by_public_id(first["public_id"])["status"], "resolving")
            with self.assertRaises(ActorRuntimeActiveError):
                self.store.create_resolving(**self.arguments(self.b))
        finally:
            # Only this guarded disposable database and these synthetic rows.
            with self.engine.begin() as connection:
                connection.execute(text("UPDATE agent_runtime_sessions SET status='stopped' WHERE public_id IN (:a,:b)"), {"a": first["public_id"], "b": second["public_id"]})
            migrate("head")

    def rows(self):
        with self.engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text("SELECT public_id,organization_id,project_id,actor_id,status,created_at,updated_at FROM agent_runtime_sessions ORDER BY public_id"))]


class RegistryPresence(unittest.TestCase):
    def setUp(self):
        self.registry = RuntimeRegistry()
        self.registry.seed({"codex": {"label": "Same display name"}, "grok": {"label": "Same display name"}}, governed=True)

    def args(self, project="project-a", runtime="rt-a", actor="immutable-a", org="org-a"):
        return dict(singleton=True, kind="cli", organization_id=org, project_id=project, chat_session_id="chat-" + project, actor_id=actor, harness_profile_id="codex", runtime_session_id=runtime, repository_public_id="repo-" + project, provider_base="codex")

    def test_conflict_preserves_original_token_and_uses_actor_not_base_or_label(self):
        first = self.registry.register("codex", **self.args())
        for base in ("codex", "grok"):
            with self.assertRaisesRegex(ValueError, "active runtime"):
                self.registry.register(base, **self.args("project-b", "rt-b"))
        self.assertEqual(self.registry.resolve_token(first["token"])["runtime_session_id"], "rt-a")
        second = self.registry.register("codex", **self.args("project-b", "rt-b", actor="immutable-b"))
        self.assertEqual(first["label"], second["label"])
        self.assertNotEqual(first["actor_id"], second["actor_id"])
        other_tenant = self.registry.register("codex", **self.args("project-c", "rt-c", org="org-b"))
        self.assertIsNotNone(self.registry.resolve_token(other_tenant["token"]))

    def test_exact_reconnect_rotates_only_its_token(self):
        first = self.registry.register("codex", **self.args())
        reconnected = self.registry.register("codex", **self.args())
        self.assertIsNone(self.registry.resolve_token(first["token"]))
        self.assertEqual(self.registry.resolve_token(reconnected["token"])["runtime_session_id"], "rt-a")
        tampered = self.args()
        tampered["chat_session_id"] = "chat-elsewhere"
        with self.assertRaises(ValueError):
            self.registry.register("codex", **tampered)
        self.assertIsNotNone(self.registry.resolve_token(reconnected["token"]))
        nonsingleton = self.args()
        nonsingleton["singleton"] = False
        with self.assertRaises(ValueError):
            self.registry.register("codex", **nonsingleton)

    def test_registry_race_admits_one_presence(self):
        barrier = threading.Barrier(2)

        def claim(number):
            barrier.wait(timeout=10)
            try:
                self.registry.register("codex", **self.args("project-" + str(number), "rt-" + str(number)))
                return "created"
            except ValueError:
                return "blocked"

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(claim, (1, 2))), ["blocked", "created"])


async def child_owner(request):
    """Host the real idle runner on its actual persisted repository scope."""
    store = SqlAlchemyRuntimeInvocationStore(require_test_database_url())
    catalog = SqlAlchemyRepositoryCatalogStore(store._engine)
    try:
        runtime = store.get_by_public_id(request["runtime_id"])
        attachment = catalog.resolve_attached_repository(**{key: runtime[key] for key in ("organization_id", "project_id", "chat_session_id")})
        bundle = provision_agent_bundle(
            Path(attachment["repository_root"]), organization_public_id=request["organization_public_id"],
            project_public_id=request["project_public_id"], agent_id=runtime["actor_id"],
            name=runtime["actor_id"], label="Synthetic idle owner", description="No provider turns",
            provider="openai", model="gpt-5", connection_id="pc_0123456789abcdef0123456789abcdef",
            connection_kind="api", harness_id="provider-chat", cli_base="provider-runtime",
            launch_profile_id="agent.provider-runtime", transport="console", lifecycle_state="published",
            instruction_text="Synthetic no-call presence acceptance fixture.",
        )

        class NoProviderCalls:
            def __getattr__(self, name):
                raise AssertionError(f"Unexpected provider call: {name}")

        async def no_events(*args):
            raise AssertionError("An idle runner must not emit or persist a turn")

        queue = SimpleNamespace(pending_or_active=lambda *args, **kwargs: [])
        runner = ProviderChatRunner(
            runtime=runtime, organization_public_id=request["organization_public_id"],
            project_public_id=request["project_public_id"], repository_root=attachment["repository_root"],
            resolver=NoProviderCalls(), provider_execution=NoProviderCalls(), repository_store=catalog,
            agent_definition_store=SimpleNamespace(get_by_public_id=lambda **scope: {"public_id": runtime["actor_id"], "manifest_sha256": agent_manifest_sha256(bundle)}),
            message_store=NoProviderCalls(), queue_store=queue, emit_event=no_events,
            persist_reply=no_events, persist_user_turn=no_events,
        )
        hub = AgentRoomSocketHub(queue_store=queue, runtime_store=store, registry=RuntimeRegistry())
        await hub.register_server_runtime(runtime, runner)
        print(json.dumps({"ready": runtime["public_id"], "owner_pid": os.getpid()}), flush=True)
        if (await asyncio.to_thread(sys.stdin.readline)).strip() == "stop":
            stopped = await hub.stop_server_runtime(runtime["public_id"])
            print(json.dumps({"stopped": stopped, "delivery_after_shutdown": await runner.handle_delivery({})}), flush=True)
    finally:
        store._engine.dispose()


if __name__ == "__main__":
    if "--child-claim" in sys.argv:
        store = SqlAlchemyRuntimeInvocationStore(require_test_database_url())
        try:
            try:
                result = store.create_resolving(**json.load(sys.stdin))
                print(json.dumps({"status": "created", "runtime_id": result["public_id"]}))
            except ActorRuntimeActiveError:
                print(json.dumps({"status": "blocked"}))
        finally:
            store._engine.dispose()
    elif "--child-owner" in sys.argv:
        asyncio.run(child_owner(json.loads(sys.stdin.readline())))
    else:
        unittest.main(verbosity=2)
