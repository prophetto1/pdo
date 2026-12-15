"""Scoped Add Agent pilot checks on actual routes, synthetic providers and temporary bundles."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.codex_account_setup import CodexAccountSetup, CodexAccountView, CodexSignInBusy, _device_code_from_output
from app.pdo_repository import ensure_pdo_repository, provision_agent_bundle
from app.routes import agent_definitions as routes
from tests.test_agent_execution_options import BASE, Catalog, Connections, Resolver
from tests.test_agent_profile_readback import Identity


GLM_CONNECTION = "pc_" + "2" * 32


class SetupPresetTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="pdo-add-agent-pilot-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        ensure_pdo_repository(self.root, organization_public_id="org-fixture", project_public_id="project-fixture")
        self.identity = Identity()
        self.catalog = Catalog()
        for provider, model in (("zai", "glm-5.3"), ("zai", "glm-5.3-flash"), ("zai-coding-plan", "glm-5.3")):
            self.catalog.llm_models.append(SimpleNamespace(
                provider_id=provider, model_id=model, display_name=model,
                variants=tuple(SimpleNamespace(variant_id=level) for level in ("low", "high", "max")),
            ))
        self.connections = Connections()
        self.connections.items.extend([SimpleNamespace(
            organization_id="org-internal", public_id=GLM_CONNECTION, provider_id="zai",
            connection_kind="api", auth_method_id="zai.api-key", endpoint_profile_id="zai.official",
            runtime_profile_id=None, label="Standard fixture", version=1, capabilities=("llm",), enabled=True,
            status="connected",
        ), SimpleNamespace(
            organization_id="other-org", public_id="pc_" + "3" * 32, provider_id="zai",
            connection_kind="api", auth_method_id="zai.api-key", endpoint_profile_id="zai.official",
            runtime_profile_id=None, label="Foreign fixture", version=1, capabilities=("llm",), enabled=True,
            status="connected",
        )])
        self.resolver = Resolver(self.catalog, self.connections)
        self.create = Mock(side_effect=self.create_bundle)
        app = FastAPI()
        app.include_router(routes.router)
        app.state.identity_store = self.identity
        app.state.repository_catalog_store = SimpleNamespace(
            list_project_repository_paths=lambda _org: {"project-internal": str(self.root)},
        )
        app.state.agent_definition_store = SimpleNamespace(create=self.create)
        app.state.provider_catalog_service = self.catalog
        app.state.provider_connection_store = self.connections
        app.state.provider_connection_resolver = self.resolver
        app.state.provider_catalog_enabled = True
        app.state.provider_chat_runtime_available = True
        self.codex_setup = SimpleNamespace(
            status=AsyncMock(return_value=CodexAccountView(state="authenticated")),
            start=AsyncMock(return_value=CodexAccountView(state="sign_in_required")),
            cancel=AsyncMock(return_value=None),
        )
        app.state.codex_account_setup = self.codex_setup
        self.account_probe = patch.object(routes, "probe_codex_account", return_value="authenticated").start()
        self.addCleanup(patch.stopall) if False else None
        values = patch.dict(os.environ, {
            "PDO_ADD_AGENT_PRESETS": "codex,glm,opencode",
            "PDO_PROVIDER_API_RUNTIME_ENABLED": "true",
            "PDO_PROVIDER_CHAT_HARNESS_ENABLED": "true",
        })
        values.start()
        self.addCleanup(values.stop)
        self.installed = patch("app.agent_execution_options.shutil.which", return_value="C:/fixture/codex.exe")
        self.installed.start()
        self.addCleanup(self.installed.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.client.cookies.set("pdo_session", "synthetic-session")
        self.client.cookies.set("pdo_csrf", "synthetic-csrf")
        self.client.headers["X-CSRF-Token"] = "synthetic-csrf"

    def create_bundle(self, **kwargs):
        fields = ("organization_public_id", "project_public_id", "name", "label", "description",
                  "role", "provider", "model", "connection_id", "connection_kind", "harness_id",
                  "cli_base", "launch_profile_id", "transport", "lifecycle_state", "instruction_text")
        bundle = provision_agent_bundle(
            self.root, agent_id="pilot-fixture",
            **{field: kwargs[field] for field in fields},
        )
        return routes._read_only_repository_item(bundle)

    def options(self, **filters):
        return self.client.get(f"{BASE}/execution-options", params={"purpose": "create", **filters})

    def create_body(self, preset):
        response = self.options(setup_preset_id=preset)
        self.assertEqual(response.status_code, 200, response.text)
        option, = response.json()["execution_options"]
        binding = {key: value for key, value in option["binding"].items() if key != "connection_kind"}
        return dict(binding, name="pilot", label="Pilot", description="Pilot fixture", role="worker",
                    instruction="Apply the fixture instructions.", setup_preset_id=preset,
                    execution_option_id=option["option_id"], expected_execution_revision=option["execution_revision"])

    def test_gallery_is_scoped_and_does_not_resolve_or_launch(self):
        response = self.client.get(f"{BASE}/setup-presets")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(response.headers["vary"], "Cookie")
        body = response.json()
        cards = {item["id"]: item for item in body["items"]}
        self.assertGreater(len(cards), 9)
        self.assertIn("hermes", cards)
        self.assertNotIn("cursor", cards)
        self.assertEqual(cards["claude"]["marketplace"]["label"], "Claude Code CLI")
        self.assertEqual(cards["codex"]["marketplace"]["icon"], "codex")
        self.assertIn("terminal", cards["codex"]["marketplace"]["description"])
        self.assertEqual(cards["grok"]["marketplace"]["label"], "Grok Build CLI")
        self.assertIsNone(cards["grok"]["marketplace"]["binary"])
        self.assertNotEqual(cards["grok"]["marketplace"]["icon"], "cursor")
        self.assertEqual(body["host"]["attachment"], "attached")
        choices = [item["id"] for item in body["items"] if item["state"] != "support_pending"]
        self.assertEqual(choices, ["codex", "glm"])
        self.assertEqual(self.resolver.calls, [])
        self.assertNotIn(GLM_CONNECTION, response.text)
        self.create.assert_not_called()

    def test_viewer_wrong_project_and_foreign_clients_are_denied(self):
        self.identity.role = "viewer"
        self.assertEqual(self.client.get(f"{BASE}/setup-presets").status_code, 403)
        self.assertEqual(self.options(setup_preset_id="codex").status_code, 403)
        self.identity.role = "editor"
        self.assertEqual(self.client.get(f"{BASE.replace('project-fixture', 'unknown')}/setup-presets").status_code, 404)
        self.identity.organization_member = False
        self.assertEqual(self.client.get(f"{BASE}/setup-presets").status_code, 404)
        self.identity.organization_member = True
        with TestClient(self.client.app, client=("203.0.113.1", 50000)) as remote:
            remote.cookies.set("pdo_session", "synthetic-session")
            self.assertEqual(remote.get(f"{BASE}/setup-presets").status_code, 403)

    def test_unattached_project_can_browse_but_cannot_connect_or_create(self):
        payload = self.create_body("codex")
        self.client.app.state.repository_catalog_store.list_project_repository_paths = lambda _: {}
        response = self.client.get(f"{BASE}/setup-presets")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["host"]["attachment"], "required")
        cards = {item["id"]: item for item in response.json()["items"]}
        self.assertEqual(cards["codex"]["reason_code"], "project_attachment_required")
        self.assertEqual(cards["codex"]["state"], "support_pending")
        self.assertEqual(self.client.get(f"{BASE}/setup-presets/codex/account").status_code, 409)
        self.assertEqual(self.client.post(f"{BASE}/setup-presets/codex/sign-in", json={"method": "browser"}).status_code, 409)
        self.assertEqual(self.client.post(BASE, json=payload).status_code, 409)
        self.codex_setup.start.assert_not_awaited()
        self.create.assert_not_called()

    def test_scoped_daemon_contact_reports_observation_without_claiming_readiness(self):
        now = datetime.now(UTC)
        connected = now - timedelta(minutes=4)
        rows = [SimpleNamespace(
            status="active", last_connected_at=connected, last_seen_at=connected, last_disconnected_at=None,
        )]
        list_bindings = Mock(return_value=rows)
        self.client.app.state.local_runtime_binding_store = SimpleNamespace(list_bindings=list_bindings)
        self.assertEqual(self.client.get(f"{BASE}/setup-presets").json()["host"]["enrollment"], "stale")
        list_bindings.assert_called_once_with(organization_id="org-internal", project_id="project-internal")
        rows[0].last_disconnected_at = now
        self.assertEqual(self.client.get(f"{BASE}/setup-presets").json()["host"]["enrollment"], "offline")
        rows[0].last_disconnected_at = None
        rows[0].last_seen_at = now
        self.assertEqual(self.client.get(f"{BASE}/setup-presets").json()["host"]["enrollment"], "connected")
        self.codex_setup.status.assert_not_awaited()

    def test_exact_scope_excludes_pending_flash_and_legacy_glm(self):
        response = self.options(setup_preset_id="glm", connection_id=GLM_CONNECTION)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([row["binding"]["model"] for row in response.json()["execution_options"]], ["glm-5.3"])
        self.assertEqual([row["binding"]["variant_id"] for row in response.json()["execution_options"]], ["low"])
        self.assertEqual(self.options(setup_preset_id="glm", connection_id="pc_" + "3" * 32).status_code, 404)
        self.assertEqual(self.options(setup_preset_id="codex", harness_id="codex").status_code, 422)
        self.assertEqual(self.options(setup_preset_id="opencode").status_code, 422)
        self.assertEqual(self.options(connection_id=GLM_CONNECTION).status_code, 422)
        self.assertEqual(self.options(provider="zai").json()["execution_options"], [])
        payload = self.create_body("glm")
        del payload["setup_preset_id"]
        self.assertEqual(self.client.post(BASE, json=payload).status_code, 422)
        self.create.assert_not_called()

    def test_blank_create_and_changed_readiness_fail_before_writes(self):
        for preset in ("codex", "glm"):
            with self.subTest(preset=preset):
                payload = self.create_body(preset)
                self.assertEqual(self.client.post(BASE, json={**payload, "instruction": " \n "}).json()["detail"]["field"], "instruction")
        payload = self.create_body("glm")
        self.connections.items[1].version += 1
        self.connections.items[1].status = "disconnected"
        changed = self.client.post(BASE, json=payload)
        self.assertEqual(changed.status_code, 409, changed.text)
        self.assertEqual(changed.json()["detail"]["code"], "execution_options.selection_stale")
        self.create.assert_not_called()

    def test_preset_is_request_only_and_agent_profile_keeps_description(self):
        payload = self.create_body("codex")
        response = self.client.post(BASE, json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        self.create.assert_called_once()
        self.assertNotIn("setup_preset_id", self.create.call_args.kwargs)
        profile = self.client.get(f"{BASE}/pilot-fixture/profile").json()
        self.assertEqual(profile["description"], "Pilot fixture")
        self.assertEqual(profile["instruction"].strip(), payload["instruction"])
        self.assertTrue((self.root / ".pdo/agents/pilot-fixture/memory.db").is_file())

    def test_rollout_disabled_keeps_existing_options(self):
        with patch.dict(os.environ, {"PDO_ADD_AGENT_PRESETS": ""}):
            gallery = self.client.get(f"{BASE}/setup-presets").json()
            self.assertFalse(gallery["enabled"])
            self.assertEqual(gallery["items"], [])
            self.assertEqual(self.options(setup_preset_id="codex").status_code, 422)
            self.assertTrue(any(row["kind"] == "native" for row in self.options().json()["execution_options"]))

    def test_native_setup_routes_require_local_editor_and_active_preset(self):
        prefix = f"{BASE}/setup-presets/codex"
        self.identity.role = "viewer"
        self.assertEqual(self.client.get(f"{prefix}/account").status_code, 403)
        self.codex_setup.status.assert_not_awaited()
        self.assertEqual(self.client.post(f"{prefix}/sign-in", json={}).status_code, 403)
        self.identity.role = "editor"
        self.assertEqual(self.client.post(f"{prefix.replace('project-fixture', 'missing')}/sign-in", json={}).status_code, 404)
        with TestClient(self.client.app, client=("203.0.113.1", 65500)) as remote:
            remote.cookies.set("pdo_session", "synthetic-session")
            self.assertEqual(remote.post(f"{prefix}/sign-in", json={}).status_code, 403)
        with patch.dict(os.environ, {"PDO_ADD_AGENT_PRESETS": "glm"}):
            self.assertEqual(self.client.post(f"{prefix}/sign-in", json={}).status_code, 404)
        self.codex_setup.start.assert_not_awaited()
        response = self.client.get(f"{prefix}/account")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(response.json()["state"], "authenticated")
        self.codex_setup.status.assert_awaited_once()
        self.assertEqual(self.client.post(f"{prefix}/sign-in", json={}).status_code, 200)
        self.assertEqual(self.client.delete(f"{prefix}/sign-in/stale-attempt").status_code, 404)

    def test_native_preset_create_rechecks_account_without_altering_legacy_create(self):
        payload = self.create_body("codex")
        self.account_probe.return_value = "sign_in_required"
        response = self.client.post(BASE, json=payload)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"]["code"], "agent_setup.codex_account_required")
        self.create.assert_not_called()
        payload.pop("setup_preset_id")
        self.assertEqual(self.client.post(BASE, json=payload).status_code, 201)


class CodexAccountSetupTests(unittest.IsolatedAsyncioTestCase):
    def test_device_code_requires_the_exact_provider_link(self):
        self.assertIsNone(_device_code_from_output(b"https://auth.openai.com.bad.example/codex/device ABCD-12345"))
        self.assertIsNone(_device_code_from_output(b"https://auth.openai.com/codex/device/fake ABCD-12345"))
        self.assertEqual(
            _device_code_from_output(b"https://auth.openai.com/codex/device\n\x1b[34mABCD-12345\x1b[0m"),
            "ABCD-12345",
        )

    async def test_cancel_and_verify_login_through_the_original_scope(self):
        setup = CodexAccountSetup()
        scope = ("org", "project", "actor")
        other = ("org", "project", "other")
        self.addAsyncCleanup(setup.shutdown)
        account = "sign_in_required"

        def make_process():
            stream = asyncio.StreamReader()
            stream.feed_data(b"https://auth.openai.com/codex/device\nABCD-12345")
            process = Mock(returncode=None, stdout=stream)
            finished = asyncio.Event()

            async def wait():
                await finished.wait()
                return process.returncode

            def finish(code=0):
                process.returncode = code
                stream.feed_eof()
                finished.set()

            process.wait = AsyncMock(side_effect=wait)
            process.kill = Mock(side_effect=lambda: finish(1))
            return process, finish

        first, _ = make_process()
        second, complete = make_process()
        with (
            patch("app.codex_account_setup._local_cli", return_value="codex.exe"),
            patch("app.codex_account_setup.probe_codex_account", side_effect=lambda: account),
            patch("app.codex_account_setup.asyncio.create_subprocess_exec", side_effect=[first, second]) as spawn,
        ):
            attempt = (await setup.start(scope, "device_code")).sign_in
            await asyncio.sleep(0)
            self.assertEqual((await setup.status(scope)).sign_in.user_code, "ABCD-12345")
            self.assertIsNone((await setup.status(other)).sign_in)
            self.assertIsNone(await setup.cancel(other, attempt.id))
            with self.assertRaises(CodexSignInBusy):
                await setup.start(other)
            self.assertEqual((await setup.start(scope)).sign_in.id, attempt.id)
            cancelled = await setup.cancel(scope, attempt.id)
            self.assertEqual(cancelled.sign_in.state, "cancelled")
            self.assertIsNone(cancelled.sign_in.user_code)
            first.kill.assert_called_once()
            retry = (await setup.start(scope, "device_code")).sign_in
            self.assertNotEqual(retry.id, attempt.id)
            await asyncio.sleep(0)
            complete()
            self.assertEqual((await setup.status(scope)).state, "sign_in_required")
            # Even a zero process exit does not authorize Continue.
            await setup._task
            self.assertEqual((await setup.status(scope)).sign_in.state, "failed")
            self.assertIsNone((await setup.status(scope)).sign_in.user_code)
            self.assertEqual(spawn.await_count, 2)
