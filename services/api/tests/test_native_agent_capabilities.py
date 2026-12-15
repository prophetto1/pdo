"""Isolated capability/route contracts; run with unittest, without product stores.

Uses the actual FastAPI router, browser-session and tenancy dependencies against
synthetic read-only stores. No app.configure(), pytest DB fixture or CLI launch.
"""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent_capabilities import (
    composed_agent_capability_catalog,
    public_agent_capability_catalog,
    resolve_agent_runtime,
)
from app.native_runtime_readiness import native_codex_option
from app.routes.agent_definitions import AgentCapabilityCatalogResponse, router


NATIVE_BINDING = {
    "provider": "openai",
    "connection_id": "openai-subscription",
    "connection_kind": "subscription",
    "model": "native-default",
    "variant_id": None,
    "harness_id": "codex-native",
}
URL = "/api/o/org-fixture/projects/project-fixture/agent-definitions/capabilities"


class IdentityFixture:
    """Only read methods used by the real auth/tenancy dependencies exist."""

    organization_member = True
    project_member = True

    def validate_session(self, token):
        return {"user_id": "user-fixture"} if token == "synthetic-session" else None

    def get_organization_by_public_id(self, public_id):
        if public_id == "org-fixture":
            return {"id": "org-internal", "public_id": public_id, "status": "active"}
        return None

    def get_membership(self, *, organization_id, user_id):
        if self.organization_member and organization_id == "org-internal" and user_id == "user-fixture":
            return {"id": "org-membership", "status": "active", "role": "member"}
        return None

    def get_project_by_public_id(self, *, organization_id, project_public_id):
        if organization_id == "org-internal" and project_public_id == "project-fixture":
            return {"id": "project-internal", "project_public_id": project_public_id}
        return None

    def get_project_membership(self, *, organization_id, project_id, user_id):
        if self.project_member and (organization_id, project_id, user_id) == (
            "org-internal", "project-internal", "user-fixture"
        ):
            return {"id": "project-membership", "status": "active", "role": "viewer"}
        return None


class CatalogFixture:
    target = SimpleNamespace(
        provider_id="provider-fixture", model_id="model-fixture", variant_id=None, capability="llm"
    )

    def get_target(self, target):
        if target is not self.target:
            raise LookupError("unknown fixture target")
        return SimpleNamespace(target=target, descriptor={"display_name": "Fixture model"})

    def provider(self, provider_id):
        return SimpleNamespace(provider_id=provider_id, display_name="Fixture provider")

    def composition_revision(self):
        return "fixture-composition"


def composed_arguments(*, verified=False):
    catalog = CatalogFixture()
    connection = SimpleNamespace(
        organization_id="org-internal", capabilities=("llm",), provider_id="provider-fixture",
        public_id="pc_fixture", label="Fixture connection", connection_kind="api",
    )
    policy = SimpleNamespace(organization_id="org-internal", enabled=True, target=catalog.target)
    return {
        "catalog": catalog,
        "organization_id": "org-internal",
        "connections": [connection],
        "target_policies": [policy],
        "readiness": lambda _connection, _target: SimpleNamespace(
            runtime_verified=verified,
            reason_codes=() if verified else ("provider.verification_missing",),
        ),
    }


def fixture_app(*, composed=False):
    app = FastAPI()
    app.include_router(router)
    app.state.identity_store = IdentityFixture()
    if composed:
        args = composed_arguments()
        app.state.provider_catalog_enabled = True
        app.state.provider_catalog_service = args["catalog"]
        app.state.provider_connection_store = SimpleNamespace(list=lambda _org: args["connections"])
        app.state.provider_target_policy_store = SimpleNamespace(list=lambda _org: args["target_policies"])
        app.state.provider_readiness_projection = args["readiness"]
    return app


class NativeOptionTests(unittest.TestCase):
    def test_installed_is_not_login_runtime_or_tool_verification(self):
        option = native_codex_option(executable_present=True)
        self.assertEqual(option["binding"], NATIVE_BINDING)
        self.assertTrue(option["selectable"])
        self.assertEqual(option["readiness"], {
            "installed": True, "authentication": "unknown", "runnable": "unknown",
            "tools": "unverified",
            "reason_codes": ["native.authentication_unverified", "native.tools_unverified"],
        })
        self.assertEqual(option["model_discovery"], {
            "source": "builtin", "status": "default_only", "reason_code": None,
            "observed_at": None, "revision": "pdo.native-codex-compat.v1",
        })

    def test_missing_executable_keeps_the_exact_unavailable_selection(self):
        option = native_codex_option(executable_present=False)
        self.assertEqual(option["binding"], NATIVE_BINDING)
        self.assertFalse(option["selectable"])
        self.assertFalse(option["readiness"]["installed"])
        self.assertEqual(option["readiness"]["runnable"], "unavailable")
        self.assertEqual(option["readiness"]["authentication"], "unknown")
        self.assertEqual(option["readiness"]["tools"], "unverified")
        self.assertEqual(option["readiness"]["reason_codes"], ["harness.cli_not_found"])

    def test_each_projection_is_fresh(self):
        option = native_codex_option(executable_present=True)
        option["binding"]["model"] = "forged-model"
        option["readiness"]["reason_codes"].clear()
        other = native_codex_option(executable_present=True)
        self.assertEqual(other["binding"], NATIVE_BINDING)
        self.assertIn("native.tools_unverified", other["readiness"]["reason_codes"])

    def test_binding_uses_the_existing_finite_native_resolver(self):
        binding = native_codex_option(executable_present=True)["binding"]
        runtime = resolve_agent_runtime(
            provider_id=binding["provider"], connection_id=binding["connection_id"],
            model_id=binding["model"], harness_id=binding["harness_id"],
        )
        self.assertEqual((runtime.cli_base, runtime.launch_profile_id, runtime.transport),
                         ("codex", "agent.codex", "console"))
        self.assertEqual(runtime.connection_kind, "subscription")

    def test_both_catalog_modes_expose_one_native_option(self):
        for installed in (True, False):

            def lookup(_name):
                return "C:/fixture/codex.cmd" if installed else None

            for composed in (True, False):
                with self.subTest(installed=installed, composed=composed):
                    value = (composed_agent_capability_catalog(**composed_arguments(), executable_lookup=lookup)
                             if composed else public_agent_capability_catalog(executable_lookup=lookup))
                    response = AgentCapabilityCatalogResponse.model_validate(value).model_dump()
                    self.assertEqual(response["execution_options_version"], 1)
                    self.assertEqual(len(response["execution_options"]), 1)
                    self.assertEqual(response["execution_options"][0]["binding"], NATIVE_BINDING)
                    self.assertEqual(response["execution_options"][0]["selectable"], installed)
                    self.assertEqual(len(response["harnesses"]), 5)

    def test_provider_readiness_and_deprecation_stay_owned_by_existing_projection(self):
        for verified in (False, True):
            value = composed_agent_capability_catalog(
                **composed_arguments(verified=verified), executable_lookup=lambda _name: None,
            )
            self.assertEqual(value["catalog_composition_revision"], "fixture-composition")
            self.assertEqual(value["connections"][0]["id"], "pc_fixture")
            self.assertEqual(value["models"][0]["id"], "model-fixture")
            self.assertEqual(value["connections"][0]["available"], verified)
            self.assertEqual(value["connections"][0]["reason_codes"],
                             [] if verified else ["provider.verification_missing"])
            self.assertTrue(value["deprecation"]["deprecated"])
            self.assertIn("/api/organizations/{organization_public_id}/provider-catalog/targets",
                          value["deprecation"]["replacement_paths"])
            self.assertFalse(value["execution_options"][0]["selectable"])
            self.assertEqual(value["execution_options"][0]["readiness"]["authentication"], "unknown")


class NativeCapabilityRouteTests(unittest.TestCase):
    def test_get_is_nonexecuting_and_does_not_expose_host_details(self):
        for composed in (False, True):
            for installed in (False, True):
                with self.subTest(composed=composed, installed=installed):
                    app = fixture_app(composed=composed)
                    with TestClient(app) as client:
                        client.cookies.set("pdo_session", "synthetic-session")
                        with (
                            patch("app.agent_capabilities.shutil.which", return_value=(
                                "C:/private-fixture/codex.cmd" if installed else None
                            )) as lookup,
                            patch("subprocess.Popen", side_effect=AssertionError("no child process")),
                            patch("subprocess.run", side_effect=AssertionError("no CLI probe")),
                            patch("socket.create_connection", side_effect=AssertionError("no network probe")),
                            patch("httpx.HTTPTransport.handle_request", side_effect=AssertionError("no HTTP probe")),
                        ):
                            response = client.get(URL + "?executable=untrusted&model=untrusted")
                    self.assertEqual(response.status_code, 200, response.text)
                    body = response.json()
                    option = body["execution_options"][0]
                    self.assertEqual(option["binding"], NATIVE_BINDING)
                    self.assertEqual(option["selectable"], installed)
                    self.assertIn(unittest.mock.call("codex"), lookup.call_args_list)
                    self.assertNotIn("private-fixture", response.text)
                    self.assertNotIn("untrusted", response.text)
                    keys = set()
                    def collect_keys(value):
                        if isinstance(value, dict):
                            keys.update(value)
                            for child in value.values():
                                collect_keys(child)
                        elif isinstance(value, list):
                            for child in value:
                                collect_keys(child)
                    collect_keys(body)
                    self.assertFalse(keys & {"executable", "argv", "environment", "credentials", "token"})

    def test_auth_scope_and_loopback_denials_precede_detection(self):
        cases = (
            (None, True, True, "testclient", URL, 401),
            ("invalid", True, True, "testclient", URL, 401),
            ("synthetic-session", False, True, "testclient", URL, 404),
            ("synthetic-session", True, False, "testclient", URL, 404),
            ("synthetic-session", True, True, "testclient", URL.replace("org-fixture", "foreign-org"), 404),
            ("synthetic-session", True, True, "testclient", URL.replace("project-fixture", "foreign-project"), 404),
            ("synthetic-session", True, True, "198.51.100.9", URL, 403),
        )
        for token, org_member, project_member, host, url, expected in cases:
            with self.subTest(token=token, org=org_member, project=project_member, host=host, url=url):
                app = fixture_app()
                app.state.identity_store.organization_member = org_member
                app.state.identity_store.project_member = project_member
                with TestClient(app, client=(host, 12345)) as client:
                    if token:
                        client.cookies.set("pdo_session", token)
                    with patch("app.agent_capabilities.shutil.which", side_effect=AssertionError("denied")):
                        response = client.get(url)
                self.assertEqual(response.status_code, expected, response.text)


if __name__ == "__main__":
    unittest.main()
