"""Scoped profile contracts against actual auth/router and temporary PDO bundles.

The read-only identity fixture is explicit; signed-in PostgreSQL/browser proof is
recorded separately. No app.configure, provider invocation or product database.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.endpoint_contract_registry import contract_for
from app.pdo_repository import (
    agent_manifest_sha256, provision_agent_bundle, update_agent_bundle_runtime_binding,
)
from app.routes.agent_definitions import router
from tests.test_native_agent_capabilities import IdentityFixture

BASE = "/api/o/org-fixture/projects/project-fixture/agent-definitions"


class Identity(IdentityFixture):
    role = "editor"

    def get_project_membership(self, **kwargs):
        value = super().get_project_membership(**kwargs)
        return dict(value, role=self.role) if value else None


class AgentProfileReadbackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="pdo-profile-contract-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.identity = Identity()
        self.agents = []
        for agent_id, name, role, instruction in (
            ("agent-researcher", "researcher", "worker", "Research primary sources.\n"),
            ("agent-reviewer", "reviewer", "manager", "Check claims independently.\n"),
        ):
            self.agents.append(provision_agent_bundle(
                self.root, organization_public_id="org-fixture", project_public_id="project-fixture",
                agent_id=agent_id, name=name, label=name.title(), description="Readback fixture",
                role=role, provider="openai", model="native-default",
                connection_id="openai-subscription", connection_kind="subscription", harness_id="codex-native",
                cli_base="codex", launch_profile_id="agent.codex", transport="console",
                lifecycle_state="published", instruction_text=instruction,
            ))
        self.app = FastAPI()
        self.app.include_router(router)
        self.app.state.identity_store = self.identity
        self.app.state.repository_catalog_store = SimpleNamespace(
            list_project_repository_paths=lambda organization_id: (
                {"project-internal": str(self.root)} if organization_id == "org-internal" else {}
            ),
        )
        # A GET must never need the writable definitions index.
        self.app.state.agent_definition_store = None
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.client.cookies.set("pdo_session", "synthetic-session")

    def profile(self, agent_id="agent-researcher"):
        return self.client.get(f"{BASE}/{agent_id}/profile")

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.root.rglob("*") if p.is_file()}

    def test_reopen_reads_saved_role_instruction_and_same_stable_id(self):
        first = self.profile()
        self.assertEqual(first.status_code, 200, first.text)
        actual = first.json()
        self.assertEqual(actual["public_id"], "agent-researcher")
        self.assertEqual(actual["id"], actual["public_id"])
        self.assertEqual(actual["role"], "worker")
        self.assertEqual(actual["instruction"], self.agents[0].instructions_path.read_text(encoding="utf-8"))
        self.assertEqual(actual["access"], {"can_read_instructions": True, "can_update_runtime": True})
        self.assertEqual(self.profile().json(), actual)

    def test_same_model_teammates_keep_separate_role_and_instructions(self):
        a, b = self.profile(), self.profile("agent-reviewer")
        self.assertEqual((a.status_code, b.status_code), (200, 200))
        a, b = a.json(), b.json()
        self.assertEqual(a["model"], b["model"])
        self.assertEqual(a["connection_id"], b["connection_id"])
        self.assertNotEqual(a["public_id"], b["public_id"])
        self.assertNotEqual(a["instruction"], b["instruction"])
        self.assertEqual(b["role"], "manager")

    def test_read_changes_no_bundle_or_memory_bytes_and_uses_no_index_repair(self):
        before = self.snapshot()
        with patch("app.pdo_repository.ensure_pdo_repository", side_effect=AssertionError("GET initialized state")):
            self.assertEqual(self.profile().status_code, 200)
        self.assertEqual(before, self.snapshot())

    def test_public_projection_has_no_paths_or_memory_contents(self):
        response = self.profile()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(str(self.root), response.text)
        self.assertNotIn("memory.db", response.text)
        for key in ("instruction_path", "personal_db_path", "personal_memory_ref", "instruction_object_key"):
            self.assertNotIn(key, response.json())

    def test_list_retains_metadata_only(self):
        response = self.client.get(BASE)
        self.assertEqual(response.status_code, 200)
        for row in response.json()["items"]:
            self.assertNotIn("instruction", row)
            self.assertNotIn("instructions", row)
        self.assertNotIn("Research primary sources", response.text)
        self.assertNotIn("Check claims independently", response.text)

    def test_viewer_gets_metadata_but_never_instruction_body_or_edit_access(self):
        self.identity.role = "viewer"
        self.agents[0].instructions_path.write_bytes(b"\xff unreadable secret")
        response = self.profile()
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["role"], "worker")
        self.assertIsNone(body["instruction"])
        self.assertEqual(body["access"], {"can_read_instructions": False, "can_update_runtime": False})
        self.assertNotIn("secret", response.text)

    def test_owner_gets_instruction_access(self):
        self.identity.role = "owner"
        response = self.profile()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["access"]["can_read_instructions"])

    def test_no_session_and_nonmembers_fail_before_repository_read(self):
        self.client.cookies.clear()
        self.assertEqual(self.profile().status_code, 401)
        self.client.cookies.set("pdo_session", "synthetic-session")
        for flag in ("organization_member", "project_member"):
            with self.subTest(flag=flag):
                setattr(self.identity, flag, False)
                self.assertEqual(self.profile().status_code, 404)
                setattr(self.identity, flag, True)

    def test_foreign_project_and_name_alias_do_not_resolve_the_agent(self):
        for url in (BASE.replace("project-fixture", "another-project") + "/agent-researcher/profile",
                    BASE.replace("org-fixture", "another-org") + "/agent-researcher/profile",
                    BASE + "/researcher/profile", BASE + "/absent-agent/profile"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_nonloopback_cannot_read_instructions(self):
        with TestClient(self.app, client=("203.0.113.20", 40000)) as client:
            client.cookies.set("pdo_session", "synthetic-session")
            self.assertEqual(client.get(BASE + "/agent-researcher/profile").status_code, 403)

    def test_repository_scope_mismatch_is_not_relabeled_as_authorized_scope(self):
        manifest = self.root / ".pdo/manifest.json"
        value = json.loads(manifest.read_bytes())
        value["project_public_id"] = "other-project"
        manifest.write_text(json.dumps(value), encoding="utf-8")
        self.assertEqual(self.profile().status_code, 409)

    def test_missing_or_invalid_instruction_is_a_failure_not_empty_success(self):
        path = self.agents[0].instructions_path
        path.write_bytes(b"\xff")
        self.assertEqual(self.profile().status_code, 409)
        path.unlink()
        self.assertEqual(self.profile().status_code, 409)

    def test_instruction_limits_and_empty_body_are_distinct(self):
        path = self.agents[0].instructions_path
        path.write_bytes(b"")
        response = self.profile()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["instruction"], "")
        for body in (b"x" * 400002, ("x" * 100002).encode()):
            path.write_bytes(body)
            self.assertEqual(self.profile().status_code, 409)

    def test_instruction_manifest_cannot_redirect_to_another_file(self):
        path = self.agents[0].manifest_path
        value = json.loads(path.read_bytes())
        value["paths"]["instructions"] = "../agent-reviewer/instructions.md"
        path.write_text(json.dumps(value), encoding="utf-8")
        self.assertEqual(self.profile().status_code, 409)

    def test_rebind_uses_same_identity_and_instruction(self):
        old = self.agents[1]
        before = old.instructions_path.read_bytes()
        update_agent_bundle_runtime_binding(
            self.root, organization_public_id="org-fixture", project_public_id="project-fixture",
            agent_id=old.agent_id, expected_manifest_sha256=agent_manifest_sha256(old),
            provider="openai", connection_id="pc_" + "1" * 32, connection_kind="api",
            model="isolated-review-model", variant_id=None, harness_id="direct",
        )
        response = self.profile(old.agent_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["public_id"], old.agent_id)
        self.assertEqual(response.json()["model"], "isolated-review-model")
        self.assertEqual(response.json()["instruction"].encode(), before)
        self.assertEqual(self.profile().json()["model"], "native-default")

    def test_exact_endpoint_has_project_authenticated_contract(self):
        contract = contract_for("GET", "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/{agent_public_id}/profile")
        self.assertIsNotNone(contract)
        self.assertEqual((contract.auth, contract.scope, contract.response_model),
                         ("user-session", "project", "AgentProfileResponse"))


if __name__ == "__main__":
    unittest.main()
