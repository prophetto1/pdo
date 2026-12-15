"""Isolated selected-chat contract tests; never import the application fixture."""
import copy
from contextlib import ExitStack
from types import SimpleNamespace
import threading
import unittest
import uuid
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.routes import home_start as routes
from app.schemas.runtime_invocations import RoomInvocationRequest, RoomInvocationStopRequest
from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.runtime_invocations_db import AgentRuntimeSession
from app.stores.session_chats_db import SessionChatError

from app.runtime.chat_scope import RuntimeChatScopeError, RuntimeRoomScope, delivery_chat_session_id


ORG, PROJECT, USER, PARENT, CHILD, CATALOG = [str(uuid.UUID(int=i)) for i in range(1, 7)]
ORIGIN = {"organization_public_id": "org-fixture", "project_public_id": "project-fixture", "session_hash": "parent-hash", "chat_hash": "main-hash"}
MAIN = RuntimeRoomScope(PARENT, CATALOG, PARENT, "parent-hash", "main-hash", True)
CHILD_SCOPE = RuntimeRoomScope(PARENT, CATALOG, CHILD, "parent-hash", "child-hash", False)


class Identity:
    member = True

    def validate_session(self, token):
        return {"user_id": USER} if token == "synthetic" else None

    def get_user(self, user_id):
        return {"id": USER, "status": "active", "email_normalized": "synthetic@example.invalid"}

    def get_organization_by_public_id(self, public_id):
        return {"id": ORG, "public_id": public_id, "status": "active"} if public_id == "org-fixture" else None

    def active_organization_for_session(self, session, **kwargs):
        return self.get_organization_by_public_id("org-fixture")

    def get_membership(self, **kwargs):
        return {"id": "membership", "role": "owner", "status": "active"}

    def get_project_by_public_id(self, **kwargs):
        return {"id": PROJECT, "project_public_id": "project-fixture", "status": "active"} if kwargs["project_public_id"] == "project-fixture" else None

    def get_project_membership(self, **kwargs):
        return {"id": "project-member", "role": "editor", "status": "active"} if self.member else None

    def get_chat_session_by_hash(self, **kwargs):
        return {"id": PARENT, "project_id": PROJECT, "session_hash": "parent-hash", "status": "active", "archived_at": None} if kwargs["session_hash"] == "parent-hash" else None

    def update_chat_session_metadata_for_member(self, **kwargs):
        raise SessionChatError("chat.runtime_active", "Synthetic active runtime")


class ChatCatalog:
    child_open = True

    def read_runtime_chat_scope(self, **kwargs):
        if kwargs["parent_chat_session_id"] != PARENT:
            return None
        if kwargs["chat_hash"] in (None, "main-hash"):
            return MAIN
        if kwargs["chat_hash"] == "child-hash" and (self.child_open or not kwargs.get("require_open", True)):
            return CHILD_SCOPE
        return None

    def read_persisted_runtime_scope(self, row):
        return CHILD_SCOPE if delivery_chat_session_id(row) == CHILD else MAIN

    def update_chat_session_metadata(self, **kwargs):
        return None


class RuntimeStore:
    def __init__(self):
        self.rows, self.created, self.lifecycle = [], [], []

    def list_for_room(self, **kwargs):
        return copy.deepcopy(self.rows)

    def create_resolving(self, **kwargs):
        self.created.append(kwargs)
        row = {**kwargs, "public_id": "rt_fixture", "status": "resolving", "_connection_token": "synthetic-runtime-token"}
        self.rows.append(row)
        return copy.deepcopy(row)

    def get_owned(self, public_id, **kwargs):
        return next((copy.deepcopy(r) for r in self.rows if r["public_id"] == public_id), None)

    def mark_launching(self, public_id, **kwargs):
        self.rows[0].update(kwargs, status="launching")
        return copy.deepcopy(self.rows[0])

    def record_wrapper_pid(self, public_id, pid):
        return copy.deepcopy(self.rows[0])

    def mark_stopping(self, public_id):
        self.lifecycle.append(("stopping", public_id))
        self.rows[0]["status"] = "stopping"

    def mark_stopped(self, public_id):
        self.lifecycle.append(("stopped", public_id))
        self.rows[0]["status"] = "stopped"
        return copy.deepcopy(self.rows[0])


class SelectedChatRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(routes.router)
        self.app.state.identity_store = Identity()
        self.app.state.session_chat_store = ChatCatalog()
        self.runtime = RuntimeStore()
        self.app.state.runtime_invocation_store = self.runtime
        self.app.state.repository_catalog_store = SimpleNamespace(resolve_attached_repository=lambda **_: {
            "repository_id": "repository", "repository_attachment_id": "attachment", "repository_public_id": "repo-fixture", "repository_name": "Synthetic", "repository_root": "C:/synthetic",
        })
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        options = {"continuity_status": "ready", "actors": [{"actor_id": "fixture-agent", "harnesses": [{"harness_profile_id": "codex", "available": True, "models": [{"model_profile_id": "native-default"}]}]}]}
        async def load(*args, **kwargs): return copy.deepcopy(options)
        self.loader = self.stack.enter_context(patch.object(routes, "_load_room_invocation_options", side_effect=load))
        for target in ("subprocess.Popen", "subprocess.run", "socket.create_connection", "pathlib.Path.write_text", "pathlib.Path.write_bytes", "pathlib.Path.mkdir", "app.database.create_database_engine", "app.private_memory_mcp.issue_binding"):
            self.stack.enter_context(patch(target, side_effect=AssertionError("forbidden real side effect")))
        self.client = self.stack.enter_context(TestClient(self.app, client=("127.0.0.1", 40000)))
        self.client.cookies.set("pdo_session", "synthetic")
        self.client.cookies.set("pdo_csrf", "synthetic-csrf")
        self.client.headers["X-CSRF-Token"] = "synthetic-csrf"

    def body(self, chat_hash="main-hash"):
        return {**ORIGIN, "chat_hash": chat_hash, "actor_id": "fixture-agent", "harness_profile_id": "codex", "model_profile_id": "native-default"}

    def test_options_are_honest_and_main_availability_is_retained(self):
        response = self.client.get("/api/local-runtime/room-invocation-options", params=ORIGIN)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["origin"], ORIGIN)
        self.assertEqual(data["scope_kind"], "main")
        self.assertEqual(data["capabilities"], {"runtime_room_scope_version": 2, "stable_live_ids_version": 0})
        harness = data["actors"][0]["harnesses"][0]
        self.assertTrue(harness["available"])
        self.assertFalse(harness["selected_chat"]["supported"])
        self.assertEqual(self.runtime.created, [])

    def test_child_denied_before_persistence_planning_or_launch(self):
        with patch("app.runtime_invocation.resolve_adapter_launch_plan", side_effect=AssertionError("planner forbidden")), patch("app.launch.visible_agent_launcher.start_governed_agent", side_effect=AssertionError("launch forbidden")):
            response = self.client.post("/api/local-runtime/room-invocations", json=self.body("child-hash"))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"]["code"], "runtime.selected_chat_unsupported")
        self.assertEqual(self.runtime.created, [])
        self.loader.assert_not_called()

    def test_explicit_main_retains_parent_launch_contract(self):
        plan = SimpleNamespace(actor_slot=None, actor_role=None, actor_id="fixture-agent", harness_profile_id="codex", model_profile_id="native-default", provider_base="codex", provider_executable="synthetic", provider_args=[], project_dir="C:/synthetic", environment={})
        with patch("app.runtime_invocation.resolve_adapter_launch_plan", return_value=plan) as planner, patch("app.launch.visible_agent_launcher.start_governed_agent", return_value={"pid": 4242, "registration_deadline_ms": 1000}) as launch:
            response = self.client.post("/api/local-runtime/room-invocations", json=self.body())
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(self.runtime.created[0]["chat_session_id"], PARENT)
        self.assertEqual(self.runtime.created[0]["selected_chat_session_id"], PARENT)
        self.assertEqual(planner.call_args.kwargs["memory_chat_id"], PARENT)
        self.assertEqual(launch.call_args.kwargs["session_hash"], "parent-hash")
        self.assertEqual(response.json()["scope_kind"], "main")
        self.assertIsNone(response.json()["agent_public_id"])

    def test_unknown_closed_foreign_and_unauthorized_scope_denied(self):
        self.app.state.session_chat_store.child_open = False
        for chat_hash in ("unknown", "foreign-child", "child-hash"):
            self.assertEqual(self.client.post("/api/local-runtime/room-invocations", json=self.body(chat_hash)).status_code, 404)
        self.app.state.identity_store.member = False
        self.assertEqual(self.client.get("/api/local-runtime/room-invocation-options", params=ORIGIN).status_code, 404)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/local-runtime/room-invocation-options", params=ORIGIN).status_code, 401)
        self.assertEqual(self.runtime.created, [])

    def test_remote_runtime_control_denied(self):
        with TestClient(self.app, client=("203.0.113.1", 40000)) as remote:
            remote.cookies.set("pdo_session", "synthetic")
            self.assertEqual(remote.get("/api/local-runtime/room-invocation-options", params=ORIGIN).status_code, 403)
        self.loader.assert_not_called()

    def test_stop_matches_persisted_child_even_closed_without_capability(self):
        self.runtime.rows = [{"public_id": "rt_fixture", "actor_id": "fixture-agent", "harness_profile_id": "codex", "status": "stopped", "chat_session_id": PARENT, "project_session_id": CATALOG, "selected_chat_session_id": CHILD}]
        self.app.state.session_chat_store.child_open = False
        url = "/api/local-runtime/room-invocations/rt_fixture/stop"
        self.assertEqual(self.client.post(url, json=ORIGIN).status_code, 404)
        response = self.client.post(url, json={**ORIGIN, "chat_hash": "child-hash"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["origin"]["chat_hash"], "child-hash")
        self.assertEqual(self.client.post(url, json={k: v for k, v in ORIGIN.items() if k != "chat_hash"}).status_code, 200)

    def test_active_stop_uses_exact_owned_runtime_after_child_close(self):
        self.runtime.rows = [{"public_id": "rt_fixture", "actor_id": "fixture-agent", "harness_profile_id": "codex", "status": "online", "chat_session_id": PARENT, "project_session_id": CATALOG, "selected_chat_session_id": CHILD}]
        self.app.state.session_chat_store.child_open = False
        url = "/api/local-runtime/room-invocations/rt_fixture/stop"
        def stop(public_id):
            self.assertEqual(self.runtime.lifecycle, [("stopping", "rt_fixture")])
            self.runtime.lifecycle.append(("stop_seam", public_id))
        with patch("app.launch.visible_agent_launcher.stop_governed_agent", side_effect=stop) as stop_seam:
            for origin in (ORIGIN, {**ORIGIN, "project_public_id": "other-project", "chat_hash": "child-hash"}, {**ORIGIN, "chat_hash": "sibling-hash"}):
                self.assertEqual(self.client.post(url, json=origin).status_code, 404)
            self.assertEqual(self.runtime.lifecycle, [])
            stop_seam.assert_not_called()
            response = self.client.post(url, json={**ORIGIN, "chat_hash": "child-hash"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.runtime.lifecycle, [("stopping", "rt_fixture"), ("stop_seam", "rt_fixture"), ("stopped", "rt_fixture")])
        stop_seam.assert_called_once_with("rt_fixture")

    def _archive(self):
        for url in ("/api/conversations/parent-hash", "/api/o/org-fixture/projects/project-fixture/conversations/parent-hash"):
            response = self.client.patch(url, json={"archived": True})
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()["detail"]["code"], "chat.runtime_active")

    def test_archive_with_session_store_absent_rejects_active_legacy(self):
        del self.app.state.session_chat_store
        self._archive()

    def test_archive_with_session_store_none_result_rejects_active_legacy(self):
        self._archive()

    def test_identity_fallback_still_denies_catalog_owned_chat(self):
        store = object.__new__(SqlAlchemyIdentityStore)
        store._lock = threading.RLock()
        db = Mock()
        db.__enter__ = Mock(return_value=db)
        db.__exit__ = Mock(return_value=False)
        db.scalar.side_effect = [SimpleNamespace(id=uuid.UUID(PARENT)), uuid.UUID(CATALOG)]
        db.commit.side_effect = AssertionError("catalog fallback must not commit")
        store._sessions = lambda: db
        self.assertIsNone(store.update_chat_session_metadata_for_member(organization_id=ORG, project_id=PROJECT, user_id=USER, session_hash="parent-hash", archived=True))
        db.commit.assert_not_called()


class RuntimeSelectedChatContractTests(unittest.TestCase):
    def test_parent_attachment_and_delivery_are_distinct(self):
        row = {"chat_session_id": "parent", "project_session_id": "catalog", "selected_chat_session_id": "child"}
        self.assertEqual(delivery_chat_session_id(row), "child")
        self.assertEqual(row["chat_session_id"], "parent")

    def test_legacy_fallback_and_partial_mapping_denial(self):
        self.assertEqual(delivery_chat_session_id({"chat_session_id": "parent"}), "parent")
        for catalog, child in [("catalog", None), (None, "child")]:
            with self.assertRaises(RuntimeChatScopeError):
                delivery_chat_session_id({"chat_session_id": "parent", "project_session_id": catalog, "selected_chat_session_id": child})

    def test_honest_scope_kind(self):
        for is_main, expected in [(None, "legacy_unknown"), (True, "main"), (False, "child")]:
            self.assertEqual(RuntimeRoomScope("parent", None, "parent", "s", None, is_main).scope_kind, expected)

    def test_input_contract_rejects_blank_and_extra_fields(self):
        for cls, body in [(RoomInvocationStopRequest, ORIGIN), (RoomInvocationRequest, {**ORIGIN, "actor_id": "fixture-agent", "harness_profile_id": "codex"})]:
            with self.assertRaises(ValidationError):
                cls(**{**body, "chat_hash": " "})
            with self.assertRaises(ValidationError):
                cls(**body, selected_chat_session_id=CHILD)
            self.assertIsNone(cls(**{k: v for k, v in body.items() if k != "chat_hash"}).chat_hash)

    def test_model_ddl_has_paired_scoped_constraints(self):
        ddl = str(CreateTable(AgentRuntimeSession.__table__).compile(dialect=postgresql.dialect()))
        for name in ("ck_runtime_selected_chat_pair", "fk_runtime_scope_catalog", "fk_runtime_parent_membership", "fk_runtime_selected_membership", "fk_runtime_selected_project", "fk_agent_runtime_sessions_attachment_scope"):
            self.assertIn(name, ddl)
        self.assertIn("DEFERRABLE INITIALLY DEFERRED", ddl)

    def test_disposable_guards_reject_product_remote_and_existing_names(self):
        from scripts import supabase_test_database as manager
        from tests.postgres_support import validate_disposable_supabase_test_database_url
        with patch.object(manager, "create_engine", side_effect=AssertionError("guard must deny before connection")):
            for url in ("postgresql://x:y@vm.invalid/pdo_dev", "postgresql://x:y@ep-pooler.supabase.co/postgres", "postgresql://x:y@ep.supabase.co/pdo_prod"):
                with self.assertRaises(RuntimeError):
                    manager.create_test_database(url, "pdo_test_synthetic")
            for name in ("pdo_prod", "pdo_dev", "pdo_test", "postgres", "postgres", "unsafe;drop"):
                with self.assertRaises(RuntimeError):
                    manager.validate_test_database_name(name)
        for url in ("postgresql://x:y@vm.invalid/pdo_test_x", "postgresql://x:y@ep.supabase.co/postgres"):
            with self.assertRaises(RuntimeError):
                validate_disposable_supabase_test_database_url(url)


if __name__ == "__main__":
    unittest.main()
