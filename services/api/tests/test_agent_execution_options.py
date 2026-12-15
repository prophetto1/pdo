"""Isolated execution-option contracts; no product configure/pytest DB fixtures."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
import json
import re
import statistics
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException, Response
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agent_execution_options import (
    Binding, ExecutionOptionsDiagnostics, ExecutionOptionsError, OptionOwners, enumerate_execution_options,
    evaluate_execution_binding, resolve_provider_runtime,
)
from app.native_runtime_readiness import native_codex_option
from app.provider_resolution import ProviderResolutionError, ResolvedLlmExecutionPlan
from app.routes import agent_definitions as routes
from tests.test_native_agent_capabilities import IdentityFixture, NATIVE_BINDING


CONNECTION = "pc_" + "1" * 32
FOREIGN_CONNECTION = "pc_" + "f" * 32
BASE = "/api/o/org-fixture/projects/project-fixture/agent-definitions"
CONTEXT = SimpleNamespace(
    organization_id="org-internal", organization_public_id="org-fixture",
    project_id="project-internal", project_public_id="project-fixture",
    user_id="user-fixture", project_membership_role="editor",
)


class OpaqueAuthorization:
    def __str__(self):
        raise AssertionError("credential authorization must not be rendered")

    __repr__ = __str__

    def __deepcopy__(self, memo):
        raise AssertionError("credential authorization must not be copied")


class Connections:
    def __init__(self):
        self.items = [SimpleNamespace(
            organization_id="org-internal", public_id=CONNECTION,
            provider_id="openai", connection_kind="api", label="Fixture connection",
            enabled=True, status="connected", capabilities=("llm",), version=3,
            endpoint_profile_id="openai.official", runtime_profile_id=None,
        )]

    def list(self, organization_id):
        return [row for row in self.items if row.organization_id == organization_id]

    def get(self, organization_id, public_id):
        return next((row for row in self.list(organization_id) if row.public_id == public_id), None)

    def create(self, *args, **kwargs):
        raise AssertionError("no connection mutation")


class Catalog:
    def __init__(self):
        self.revision = "catalog-1"
        self.llm_models = [SimpleNamespace(
            provider_id="openai", model_id="fixture-model", display_name="Fixture model", variants=(),
        )]
        self._indexed_models = None

    def composition_revision(self):
        return self.revision

    def provider(self, provider_id):
        return SimpleNamespace(display_name="Fixture provider") if provider_id == "openai" else None

    def get_target(self, target):
        if self._indexed_models is not self.llm_models:
            self._model_keys = {(row.provider_id, row.model_id) for row in self.llm_models}
            self._indexed_models = self.llm_models
        if (target.provider_id, target.model_id) not in self._model_keys:
            raise LookupError("missing fixture model")
        return SimpleNamespace(component_revision="descriptor-1", target_fingerprint="target:" + target.model_id)


class Resolver:
    def __init__(self, catalog, connections):
        self.catalog, self.connections = catalog, connections
        self.calls = []
        self.denied = None
        self.only_model = None

    def resolve_llm(self, context, request):
        self.calls.append(context)
        connection = self.connections.get(context.organization_id, request.connection_public_id)
        if connection is None:
            raise ProviderResolutionError("provider.connection_not_found")
        if not connection.enabled or connection.status != "connected":
            raise ProviderResolutionError("provider.connection_not_connected", retryable=True)
        if self.denied:
            raise ProviderResolutionError(self.denied)
        if self.only_model and request.target.model_id != self.only_model:
            raise ProviderResolutionError("provider.target_disabled")
        try:
            descriptor = self.catalog.get_target(request.target)
        except LookupError as error:
            raise ProviderResolutionError("provider.target_not_cataloged") from error
        return ResolvedLlmExecutionPlan(
            organization_id=context.organization_id, connection_public_id=connection.public_id,
            connection_version=connection.version, target=request.target,
            target_fingerprint=descriptor.target_fingerprint,
            catalog_composition_revision=self.catalog.revision, descriptor_revision="descriptor-1",
            adapter_id="fixture-adapter", adapter_hash="a" * 64, runtime_revision="runtime-1",
            runtime_profile_id=None, endpoint_profile_id=connection.endpoint_profile_id,
            auth_kind=connection.connection_kind, readiness_verification_public_id="verify-1",
            purpose=context.purpose, harness_id=context.harness_id,
            credential_authorization=OpaqueAuthorization(),
        )


class ExecutionOptionsTests(unittest.TestCase):
    def diagnostic_exporter(self):
        # Local in-memory SDK only: do not configure the product/global provider.
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

        provider = TracerProvider(shutdown_on_exit=False)
        exporter = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        tracer_patch = patch.object(routes, "get_tracer", return_value=provider.get_tracer("isolated-options"))
        tracer_patch.start()
        self.addCleanup(tracer_patch.stop)
        self.addCleanup(provider.shutdown)
        return exporter

    def setUp(self):
        self.catalog = Catalog()
        self.connections = Connections()
        self.resolver = Resolver(self.catalog, self.connections)
        self.owners = OptionOwners(
            catalog=self.catalog, connection_store=self.connections, resolver=self.resolver,
            executable_lookup=lambda _name: "C:/synthetic/codex.cmd",
        )
        self.app = FastAPI()
        self.app.include_router(routes.router)
        self.app.state.identity_store = IdentityFixture()
        self.app.state.provider_catalog_enabled = True
        self.app.state.provider_catalog_service = self.catalog
        self.app.state.provider_connection_store = self.connections
        self.app.state.provider_connection_resolver = self.resolver
        self.client = TestClient(self.app)
        self.client.cookies.set("pdo_session", "synthetic-session")
        self.client.cookies.set("pdo_csrf", "synthetic-csrf")
        self.client.headers["X-CSRF-Token"] = "synthetic-csrf"
        self.addCleanup(self.client.close)
        self.lookup = patch("shutil.which", return_value="C:/synthetic/codex.cmd")
        self.lookup.start()
        self.addCleanup(self.lookup.stop)

    def options(self, **kwargs):
        return enumerate_execution_options(CONTEXT, "create", self.owners, **kwargs)

    def binding(self, harness="direct"):
        return Binding("openai", CONNECTION, "fixture-model", None, harness)

    def request(self):
        return SimpleNamespace(app=self.app)

    def create_body(self, binding=None, **extra):
        value = binding or self.binding()
        return routes.AgentDefinitionCreateRequest(
            name="fixture-agent", provider=value.provider, connection_id=value.connection_id,
            model=value.model, variant_id=value.variant_id, harness_id=value.harness_id, **extra,
        )

    def rebind_body(self, binding=None, **extra):
        value = binding or self.binding()
        return routes.AgentRuntimeBindingUpdateRequest(
            expected_manifest_sha256="b" * 64, provider=value.provider,
            connection_id=value.connection_id, model=value.model, variant_id=value.variant_id,
            harness_id=value.harness_id, **extra,
        )

    def selected_query(self, binding=None):
        value = binding or self.binding()
        result = {"purpose": "create", "selected_provider": value.provider,
                  "selected_connection_id": value.connection_id, "selected_model": value.model,
                  "selected_harness_id": value.harness_id}
        if value.variant_id is not None:
            result["selected_variant_id"] = value.variant_id
        return result

    def test_native_v1_values_are_preserved(self):
        response = self.client.get(BASE + "/execution-options?purpose=create")
        self.assertEqual(response.status_code, 200, response.text)
        native = next(item for item in response.json()["execution_options"] if item["kind"] == "native")
        self.assertEqual(native["binding"], NATIVE_BINDING)
        self.assertEqual(native["readiness"]["authentication"], "unknown")
        self.assertEqual(native["model_discovery"]["source"], "builtin")
        self.assertEqual({key: value for key, value in native.items()
                          if key not in ("kind", "execution_revision")},
                         native_codex_option(executable_present=True))
        self.assertEqual(len(response.json()["execution_options"]), 6)

    def test_api_only_catalog_has_selectable_api_option(self):
        value = self.options(harness_id="direct")
        self.assertEqual(len(value["execution_options"]), 1)
        option = value["execution_options"][0]
        self.assertTrue(option["selectable"])
        self.assertEqual(option["kind"], "provider")
        self.assertEqual(option["readiness"]["tools"], "unsupported")
        self.assertEqual(option["model_discovery"]["source"], "catalog")

    def test_native_only_when_provider_catalog_is_disabled(self):
        self.app.state.provider_catalog_enabled = False
        response = self.client.get(BASE + "/execution-options", params={"purpose": "create"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["kind"] for item in response.json()["execution_options"]], ["native"])
        self.assertEqual(self.resolver.calls, [])
        native_v1 = self.client.get(BASE + "/capabilities").json()
        self.assertEqual(native_v1["execution_options_version"], 1)
        self.assertEqual(native_v1["execution_options"], [native_codex_option(executable_present=True)])

    def test_create_and_rebind_use_exact_resolver_purpose(self):
        for purpose, body in (("create", self.create_body()), ("rebind", self.rebind_body())):
            runtime = routes._resolve_binding_runtime(self.request(), body, CONTEXT, purpose=purpose)
            self.assertEqual(runtime.harness_id, "direct")
            self.assertEqual(self.resolver.calls[-1].purpose,
                             "agent.create" if purpose == "create" else "agent.reconcile")
            self.assertEqual(self.resolver.calls[-1].project_id, CONTEXT.project_id)

    def test_all_visible_harnesses_share_write_compatibility(self):
        values = self.options()["execution_options"]
        providers = [item for item in values if item["kind"] == "provider"]
        self.assertEqual({item["binding"]["harness_id"] for item in providers},
                         {"direct", "codex", "grok-build", "openclaw", "deepseek-harness"})
        for option in providers:
            binding = self.binding(option["binding"]["harness_id"])
            runtime = routes._resolve_create_runtime(self.request(), self.create_body(binding), CONTEXT)
            self.assertEqual(runtime.harness_id, binding.harness_id)
        self.connections.items[0].endpoint_profile_id = "incompatible.official"
        for harness in ("codex", "grok-build", "openclaw", "deepseek-harness"):
            option = self.options(harness_id=harness)["execution_options"][0]
            self.assertFalse(option["selectable"])
            with self.assertRaises(HTTPException) as caught:
                routes._resolve_create_runtime(self.request(), self.create_body(self.binding(harness)), CONTEXT)
            self.assertEqual(caught.exception.detail["code"], "harness.endpoint_incompatible")

    def test_native_create_and_rebind_missing_cli_match(self):
        binding = Binding("openai", "openai-subscription", "native-default", None, "codex-native")
        with patch("shutil.which", return_value=None):
            for purpose, body in (("create", self.create_body(binding)), ("rebind", self.rebind_body(binding))):
                with self.assertRaises(HTTPException) as caught:
                    routes._resolve_binding_runtime(self.request(), body, CONTEXT, purpose=purpose)
                self.assertEqual(caught.exception.status_code, 503)
                self.assertEqual(caught.exception.detail["code"], "harness.cli_not_found")
            response = self.client.get(BASE + "/execution-options", params={"purpose": "create"})
            native = next(item for item in response.json()["execution_options"] if item["kind"] == "native")
            self.assertFalse(native["selectable"])
            self.assertEqual(native["readiness"]["authentication"], "unknown")

    def test_disabled_current_selection_is_retained_off_page(self):
        before = self.options(selected_binding=self.binding())["selected_option"]
        self.connections.items[0].enabled = False
        query = {**self.selected_query(), "harness_id": "codex-native", "limit": 1}
        response = self.client.get(BASE + "/execution-options", params=query)
        self.assertEqual(response.status_code, 200)
        value = response.json()
        self.assertEqual(value["execution_options"][0]["kind"], "native")
        selected = value["selected_option"]
        self.assertEqual(selected["option_id"], before["option_id"])
        self.assertFalse(selected["selectable"])
        self.assertIn("provider.connection_not_connected", selected["readiness"]["reason_codes"])

    def test_removed_connection_retains_selection_id_with_unknown_kind(self):
        before = self.options(selected_binding=self.binding())["selected_option"]
        self.connections.items = []
        selected = self.options(selected_binding=self.binding())["selected_option"]
        self.assertEqual(selected["option_id"], before["option_id"])
        self.assertIsNone(selected["binding"]["connection_kind"])
        self.assertFalse(selected["selectable"])

    def test_foreign_selection_does_not_disclose_labels(self):
        foreign = SimpleNamespace(**vars(self.connections.items[0]))
        foreign.organization_id, foreign.public_id, foreign.label = "other-org", FOREIGN_CONNECTION, "PRIVATE-LABEL"
        self.connections.items.append(foreign)
        response = self.client.get(BASE + "/execution-options", params=self.selected_query(
            replace(self.binding(), connection_id=FOREIGN_CONNECTION)))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("PRIVATE-LABEL", response.text)
        self.assertFalse(response.json()["selected_option"]["selectable"])

    def test_connection_version_changes_revision_not_identity(self):
        before = self.options(harness_id="direct")["execution_options"][0]
        self.connections.items[0].version += 1
        after = self.options(harness_id="direct")["execution_options"][0]
        self.assertEqual(before["option_id"], after["option_id"])
        self.assertNotEqual(before["execution_revision"], after["execution_revision"])
        self.assertEqual(after["evidence"]["connection_version"], 4)
        body = self.create_body(execution_option_id=before["option_id"],
                                expected_execution_revision=before["execution_revision"])
        with self.assertRaises(HTTPException) as caught:
            routes._resolve_create_runtime(self.request(), body, CONTEXT)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.detail["code"], "execution_options.selection_stale")

    def test_readiness_revocation_rejects_write(self):
        option = self.options(harness_id="direct")["execution_options"][0]
        body = self.create_body(execution_option_id=option["option_id"],
                                expected_execution_revision=option["execution_revision"])
        self.resolver.denied = "provider.target_policy_stale"
        with self.assertRaises(HTTPException) as caught:
            routes._resolve_create_runtime(self.request(), body, CONTEXT)
        self.assertEqual(caught.exception.detail["code"], "provider.target_policy_stale")
        self.assertFalse(self.options(harness_id="direct")["execution_options"][0]["selectable"])

    def test_alias_canonicalization_is_explicit_and_rebind_read_is_not_reconciliation(self):
        current = {"public_id": "fixture-agent", "provider": "openai", "connection_id": CONNECTION,
                   "model": "fixture-model", "variant_id": None, "harness_id": "provider-chat"}
        def read_only(_request, _context, *, reconcile=False):
            self.assertFalse(reconcile, "GET must not repair an agent index")
            return "C:/synthetic", [current]
        with patch.object(routes, "_repository_agent_items", side_effect=read_only):
            response = self.client.get(BASE + "/execution-options", params={
                "purpose": "rebind", "agent_public_id": "fixture-agent"})
        self.assertEqual(response.status_code, 200)
        selected = response.json()["selected_option"]
        self.assertEqual(selected["binding"]["harness_id"], "direct")
        self.assertEqual(selected["legacy_harness_id"], "provider-chat")
        self.assertEqual(selected["evidence"]["purpose"], "agent.reconcile")
        runtime = routes._resolve_binding_runtime(self.request(), self.rebind_body(self.binding("provider-chat")),
                                                  CONTEXT, purpose="rebind")
        self.assertEqual(runtime.harness_id, "direct")

    def test_page_cursor_rejects_changed_snapshot_and_scope(self):
        page = self.options(limit=1)
        self.assertFalse(page["page"]["complete"])
        cursor = page["page"]["next_cursor"]
        second = self.options(limit=1, cursor=cursor)
        self.assertNotEqual(page["execution_options"][0]["option_id"], second["execution_options"][0]["option_id"])
        with self.assertRaises(ExecutionOptionsError) as scoped:
            self.options(limit=1, cursor=cursor, provider="openai")
        self.assertEqual(scoped.exception.code, "execution_options.invalid_cursor")
        self.connections.items[0].version += 1
        with self.assertRaises(ExecutionOptionsError) as stale:
            self.options(cursor=cursor)
        self.assertEqual(stale.exception.status_code, 409)
        self.assertEqual(stale.exception.code, "execution_options.snapshot_changed")
        response = self.client.get(BASE + "/execution-options", params={"purpose": "create", "cursor": "%%%"})
        self.assertEqual(response.status_code, 422)

    def test_catalog_change_during_enumeration_retries_once_then_fails(self):
        def changing_revision():
            self.catalog.revision += "x"
            return self.catalog.revision
        with patch.object(self.catalog, "composition_revision", side_effect=changing_revision):
            response = self.client.get(BASE + "/execution-options", params={"purpose": "create"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "execution_options.snapshot_changed")
        self.assertEqual(len(self.resolver.calls), 10)

    def test_legacy_candidate_id_and_limit_are_preserved(self):
        result = routes._eligible_runtime_binding_candidates(self.request(), CONTEXT)
        candidate = result.items[0]
        expected = sha256(f"{CONNECTION}:target:fixture-model:fixture-adapter:direct".encode()).hexdigest()
        self.assertEqual(candidate.candidate_id, expected)
        self.assertEqual(candidate.label, "Fixture provider / Fixture model / Fixture connection")
        self.catalog.llm_models = [SimpleNamespace(provider_id="openai", model_id=f"model-{i}",
                                                 display_name=f"Model {i}", variants=()) for i in range(2001)]
        with self.assertRaises(HTTPException) as caught:
            routes._eligible_runtime_binding_candidates(self.request(), CONTEXT)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.detail["code"], "provider.binding_candidate_set_too_large")

    def test_legacy_accepts_over_10000_raw_tuples_below_eligible_limit(self):
        self.catalog.llm_models = [SimpleNamespace(provider_id="openai", model_id=f"model-{i}",
                                                 display_name=f"Model {i}", variants=()) for i in range(10001)]
        self.resolver.only_model = "model-10000"
        result = routes._eligible_runtime_binding_candidates(self.request(), CONTEXT)
        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].model, "model-10000")
        with self.assertRaises(ExecutionOptionsError) as caught:
            self.options(harness_id="direct")
        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(caught.exception.code, "execution_options.set_too_large")

    def test_legacy_harness_false_positive_is_excluded(self):
        self.connections.items[0].connection_kind = "gateway"
        self.assertEqual(routes._eligible_runtime_binding_candidates(self.request(), CONTEXT).items, [])
        option = self.options(harness_id="direct")["execution_options"][0]
        self.assertEqual(option["readiness"]["reason_codes"], ["harness.connection_kind_incompatible"])

    def test_create_rebind_payload_omits_display_connection_kind_and_requires_pair(self):
        for make_body in (self.create_body, self.rebind_body):
            self.assertNotIn("connection_kind", make_body().model_dump())
            with self.assertRaises(ValidationError):
                make_body(connection_kind="api")
            with self.assertRaises(ValidationError):
                make_body(execution_option_id="provider." + "a" * 64)
            with self.assertRaises(ValidationError):
                make_body(expected_execution_revision="sha256:" + "a" * 64)
        with self.assertRaises(HTTPException) as caught:
            routes._resolve_create_runtime(self.request(), self.create_body(
                execution_option_id="provider." + "a" * 64,
                expected_execution_revision="sha256:" + "b" * 64), CONTEXT)
        self.assertEqual(caught.exception.detail["code"], "execution_options.invalid_selection")

    def test_query_requires_exact_purpose_and_complete_selection(self):
        for params in ({}, {"purpose": "launch"}, {"purpose": "rebind"},
                       {"purpose": "create", "agent_public_id": "agent"},
                       {"purpose": "create", "selected_model": "only-model"},
                       {"purpose": "create", "limit": 201},
                       {"purpose": "create", "limit": 0}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(BASE + "/execution-options", params=params).status_code, 422)

    def test_auth_scope_and_loopback_deny_before_owner_access(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.get(BASE + "/execution-options?purpose=create").status_code, 401)
        self.client.cookies.set("pdo_session", "synthetic-session")
        self.app.state.identity_store.project_member = False
        self.assertEqual(self.client.get(BASE + "/execution-options?purpose=create").status_code, 404)
        self.app.state.identity_store.project_member = True
        with TestClient(self.app, client=("203.0.113.10", 40000)) as remote:
            remote.cookies.set("pdo_session", "synthetic-session")
            self.assertEqual(remote.get(BASE + "/execution-options?purpose=create").status_code, 403)
        self.assertEqual(self.resolver.calls, [])

    def test_catalog_never_redeems_token_or_executes_io(self):
        with (
            patch("subprocess.Popen", side_effect=AssertionError("process forbidden")),
            patch("subprocess.run", side_effect=AssertionError("CLI probe forbidden")),
            patch("socket.create_connection", side_effect=AssertionError("network forbidden")),
            patch("httpx.HTTPTransport.handle_request", side_effect=AssertionError("provider forbidden")),
            patch("app.provider_credentials.ProviderCredentialBroker.with_secret", side_effect=AssertionError("broker forbidden")),
            patch("app.provider_credentials.ProviderCredentialBroker.with_secret_async", side_effect=AssertionError("broker forbidden")),
            patch("app.routes.agent_definitions._store", side_effect=AssertionError("definition store forbidden")),
        ):
            response = self.client.get(BASE + "/execution-options?purpose=create")
            self.assertEqual(response.status_code, 200, response.text)
            runtime = routes._resolve_create_runtime(self.request(), self.create_body(), CONTEXT)
            self.assertEqual(runtime.harness_id, "direct")
        for forbidden in ("credential_authorization", "C:/synthetic", "OpaqueAuthorization"):
            self.assertNotIn(forbidden, response.text)

    def test_unexpected_owner_failure_is_typed_and_does_not_leak(self):
        with patch.object(self.resolver, "resolve_llm", side_effect=RuntimeError("SECRET-SENTINEL")):
            response = self.client.get(BASE + "/execution-options?purpose=create")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("SECRET-SENTINEL", response.text)
        self.assertEqual(response.json()["detail"]["code"], "execution_options.unavailable")

    def test_actual_write_routes_keep_missing_and_foreign_connection_404(self):
        class EditorIdentity(IdentityFixture):
            def get_project_membership(self, **kwargs):
                membership = super().get_project_membership(**kwargs)
                return {**membership, "role": "editor"} if membership else None

        class NoWrites:
            def create(self, **kwargs):
                raise AssertionError("a denied write must not create an agent or memory")

        self.app.state.identity_store = EditorIdentity()
        self.app.state.agent_definition_store = NoWrites()
        self.app.state.repository_catalog_store = SimpleNamespace(
            list_project_repository_paths=lambda _org: {"project-internal": "C:/synthetic"},
        )
        foreign = SimpleNamespace(**vars(self.connections.items[0]))
        foreign.organization_id, foreign.public_id, foreign.label = "other-org", FOREIGN_CONNECTION, "PRIVATE-LABEL"
        self.connections.items.append(foreign)
        current = {"public_id": "fixture-agent"}
        def read_only(_request, _context, *, reconcile=False):
            self.assertFalse(reconcile, "denied rebind must not mutate the repository index")
            return "C:/synthetic", [current]
        for connection_id in ("pc_" + "9" * 32, FOREIGN_CONNECTION):
            binding = replace(self.binding(), connection_id=connection_id)
            with (
                self.subTest(connection_id=connection_id),
                patch.object(routes, "discover_agent_bundles", side_effect=AssertionError("no repository write/read after denial")),
                patch.object(routes, "update_agent_bundle_runtime_binding", side_effect=AssertionError("no manifest mutation")),
            ):
                created = self.client.post(BASE, json=self.create_body(binding).model_dump())
                self.assertEqual(created.status_code, 404, created.text)
                self.assertEqual(created.json()["detail"]["code"], "provider.connection_not_found")
                with patch.object(routes, "_repository_agent_items", side_effect=read_only):
                    rebound = self.client.patch(BASE + "/fixture-agent/runtime-binding",
                                                json=self.rebind_body(binding).model_dump())
                self.assertEqual(rebound.status_code, 404, rebound.text)
                self.assertEqual(rebound.json()["detail"]["code"], "provider.connection_not_found")
                self.assertNotIn("PRIVATE-LABEL", created.text + rebound.text)

    def test_actual_patch_passes_canonical_harness_to_manifest_owner(self):
        class EditorIdentity(IdentityFixture):
            def get_project_membership(self, **kwargs):
                membership = super().get_project_membership(**kwargs)
                return {**membership, "role": "editor"} if membership else None

        self.app.state.identity_store = EditorIdentity()
        current = {"public_id": "fixture-agent"}
        original = SimpleNamespace(agent_id="fixture-agent")
        calls = []

        def read_only(_request, _context, *, reconcile=False):
            self.assertFalse(reconcile)
            return "C:/synthetic", [current]

        def inspect_without_writing(repository_root, **kwargs):
            calls.append((repository_root, kwargs))
            # Stop at the actual manifest-owner seam: no file/index/private store
            # mutation, while exercising authenticated PATCH and shared resolver.
            raise routes.PdoRepositoryError("fixture.no_write", "nonmutating seam reached")

        with (
            patch.object(routes, "_repository_agent_items", side_effect=read_only),
            patch.object(routes, "discover_agent_bundles", return_value=[original]),
            patch.object(routes, "agent_manifest_bytes", return_value=b"synthetic manifest"),
            patch.object(routes, "update_agent_bundle_runtime_binding", side_effect=inspect_without_writing),
        ):
            response = self.client.patch(BASE + "/fixture-agent/runtime-binding",
                                         json=self.rebind_body(self.binding("provider-chat")).model_dump())
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"]["code"], "fixture.no_write")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["harness_id"], "direct")
        self.assertEqual(calls[0][1]["expected_manifest_sha256"], "b" * 64)

    def test_valid_revision_pairs_and_legacy_omission_share_validation(self):
        for purpose in ("create", "rebind"):
            option = evaluate_execution_binding(CONTEXT, self.binding(), purpose, self.owners).public
            make_body = self.create_body if purpose == "create" else self.rebind_body
            legacy = routes._resolve_binding_runtime(self.request(), make_body(), CONTEXT, purpose=purpose)
            paired = routes._resolve_binding_runtime(self.request(), make_body(
                execution_option_id=option["option_id"], expected_execution_revision=option["execution_revision"]),
                CONTEXT, purpose=purpose)
            self.assertEqual(legacy, paired)

    def test_real_canonical_resolver_with_in_memory_existing_fixtures(self):
        # This fixture constructs only InMemory* stores and reads four static
        # catalog JSON fixtures. Importing its module does not run pytest or
        # conftest, configure the product application, or open a database.
        from tests.test_provider_resolution import _resolver_fixture, ORG, ACTOR, LLM_TARGET
        fixture = _resolver_fixture(voice=False)
        context = SimpleNamespace(**{**vars(CONTEXT), "organization_id": ORG, "user_id": ACTOR})
        owners = OptionOwners(catalog=fixture["catalog"], connection_store=fixture["connection_store"],
                              resolver=fixture["resolver"], executable_lookup=lambda _name: None)
        binding = Binding(LLM_TARGET.provider_id, fixture["connection"].public_id,
                          LLM_TARGET.model_id, LLM_TARGET.variant_id, "direct")
        with (
            patch("app.provider_credentials.ProviderCredentialBroker.with_secret", side_effect=AssertionError("no broker")),
            patch("app.provider_credentials.ProviderCredentialBroker.with_secret_async", side_effect=AssertionError("no broker")),
            patch("subprocess.Popen", side_effect=AssertionError("no launch")),
            patch("subprocess.run", side_effect=AssertionError("no probe")),
            patch("socket.create_connection", side_effect=AssertionError("no network")),
        ):
            value = enumerate_execution_options(context, "create", owners, harness_id="direct",
                                                 selected_binding=binding)
            selected = value["selected_option"]
            self.assertTrue(selected["selectable"])
            self.assertEqual(selected["evidence"]["adapter_id"], "opencode.http.openai")
            self.assertEqual(selected["evidence"]["connection_version"], fixture["connection"].version)
            validated = routes.ExecutionOptionsResponseV2.model_validate(value).model_dump_json()
            self.assertNotIn("credential_authorization", validated)
            self.assertNotIn("secret", validated)

    def test_all_pages_are_complete_without_duplicate_options(self):
        cursor, ids = None, []
        for _ in range(10):
            page = self.options(limit=2, cursor=cursor)
            ids.extend(item["option_id"] for item in page["execution_options"])
            cursor = page["page"]["next_cursor"]
            if page["page"]["complete"]:
                self.assertIsNone(cursor)
                break
        self.assertEqual(len(ids), 6)
        self.assertEqual(len(set(ids)), 6)

    def test_configured_but_missing_provider_owner_is_not_native_success(self):
        self.app.state.provider_connection_resolver = None
        response = self.client.get(BASE + "/execution-options?purpose=create")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"]["code"], "provider.resolver_unavailable")

    def test_diagnostic_success_matches_one_summary_without_changing_pages_or_selection(self):
        exporter = self.diagnostic_exporter()
        cursor = None
        markers = set()
        for page_number in range(3):
            expected = self.options(limit=2, cursor=cursor, selected_binding=self.binding())
            query = {**self.selected_query(), "limit": 2}
            if cursor:
                query["cursor"] = cursor
            response = self.client.get(BASE + "/execution-options", params=query)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), routes.ExecutionOptionsResponseV2.model_validate(
                expected).model_dump(mode="json"))
            spans = exporter.get_finished_spans()
            self.assertEqual(len(spans), page_number + 1)
            span = spans[-1]
            self.assertEqual(span.name, "pdo.execution_options.summary")
            matched = re.fullmatch(r'pdo_execution_options;dur=(\d+\.\d{3});desc="([0-9a-f]{32})"',
                                   response.headers["server-timing"])
            self.assertIsNotNone(matched)
            self.assertEqual(matched.group(2), span.attributes["pdo.execution_options.correlation"])
            self.assertEqual(float(matched.group(1)), span.attributes["pdo.execution_options.request_ms"])
            markers.add(matched.group(2))
            self.assertEqual(span.attributes["http.response.status_code"], 200)
            self.assertEqual(span.attributes["pdo.execution_options.cursor_present"], cursor is not None)
            self.assertEqual(span.attributes["pdo.execution_options.selected_evaluations"], 1)
            cursor = response.json()["page"]["next_cursor"]
        self.assertIsNone(cursor)
        self.assertEqual(len(markers), 3)

        current = {"public_id": "fixture-agent", "provider": "openai", "connection_id": CONNECTION,
                   "model": "fixture-model", "variant_id": None, "harness_id": "provider-chat"}
        expected = enumerate_execution_options(CONTEXT, "rebind", self.owners,
                                               selected_binding=self.binding("provider-chat"),
                                               agent_public_id="fixture-agent")
        with patch.object(routes, "_repository_agent_items", return_value=("C:/synthetic", [current])) as read:
            response = self.client.get(BASE + "/execution-options", params={
                "purpose": "rebind", "agent_public_id": "fixture-agent"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(read.call_args.kwargs["reconcile"])
        self.assertEqual(response.json(), routes.ExecutionOptionsResponseV2.model_validate(
            expected).model_dump(mode="json"))
        self.assertEqual(len(exporter.get_finished_spans()), 4)

    def test_diagnostic_size_and_export_count_do_not_grow_with_options(self):
        exporter = self.diagnostic_exporter()
        allowed = {"http.response.status_code", *("pdo.execution_options." + key for key in (
            "request_ms", "enumeration_ms", "evaluation_ms", "before_resolver_ms", "resolver_call_ms",
            "after_resolver_ms", "native_ms", "selected_ms", "enumeration_other_ms", "route_other_ms",
            "evaluations", "native_evaluations", "selected_evaluations", "resolver_calls",
            "raised_evaluations", "rejected_options", "snapshot_attempts", "clamped", "schema_version",
            "correlation", "cursor_present",
        ))}
        for count in (1, 100):
            self.catalog.llm_models = [SimpleNamespace(provider_id="openai", model_id=f"private-model-{i}",
                display_name=f"PRIVATE MODEL {i}", variants=()) for i in range(count)]
            exporter.clear()
            response = self.client.get(BASE + "/execution-options?purpose=create&limit=1")
            self.assertEqual(response.status_code, 200)
            spans = exporter.get_finished_spans()
            self.assertEqual(len(spans), 1)
            attrs = dict(spans[0].attributes)
            self.assertEqual(set(attrs), allowed)
            encoded = json.dumps(attrs, sort_keys=True)
            self.assertLess(len(encoded.encode()), 2048)
            self.assertEqual(attrs["pdo.execution_options.evaluations"], count * 5 + 1)
            self.assertEqual(attrs["pdo.execution_options.resolver_calls"], count * 5)
            for secret in (CONNECTION, "org-fixture", "project-fixture", "user-fixture",
                           "private-model", "PRIVATE MODEL", "credential_authorization", "C:/synthetic"):
                self.assertNotIn(secret, encoded)

    def test_diagnostic_phase_partition_includes_full_resolver_unwind(self):
        clock = SimpleNamespace(ns=0)
        diagnostic = ExecutionOptionsDiagnostics(clock=lambda: clock.ns)
        original_get, original_resolve = self.connections.get, self.resolver.resolve_llm
        def get(*args):
            clock.ns += 11_000_000
            return original_get(*args)
        def resolve(*args):
            try:
                return original_resolve(*args)
            finally:
                clock.ns += 23_000_000
        def runtime(*args, **kwargs):
            clock.ns += 7_000_000
            return resolve_provider_runtime(*args, **kwargs)
        with patch.object(self.connections, "get", side_effect=get), \
             patch.object(self.resolver, "resolve_llm", side_effect=resolve), \
             patch("app.agent_execution_options.resolve_provider_runtime", side_effect=runtime):
            value = evaluate_execution_binding(CONTEXT, self.binding(), "create", self.owners,
                                               diagnostics=diagnostic, selected=True)
        self.assertIsNone(value.failure)
        values = diagnostic.summary()
        self.assertEqual(values["before_resolver_ms"], 11)
        self.assertEqual(values["resolver_call_ms"], 34)
        self.assertEqual(values["after_resolver_ms"], 7)
        self.assertEqual(values["evaluation_ms"], 52)
        self.assertEqual(values["selected_ms"], 52)  # Overlay, not a fourth partition.
        self.assertEqual(values["resolver_calls"], 1)

        failure = RuntimeError("private failure must retain identity")
        diagnostic = ExecutionOptionsDiagnostics(clock=lambda: clock.ns)
        def fail(*_args):
            try:
                raise failure
            finally:
                clock.ns += 19_000_000
        with patch.object(self.resolver, "resolve_llm", side_effect=fail):
            with self.assertRaises(RuntimeError) as caught:
                evaluate_execution_binding(CONTEXT, self.binding(), "create", self.owners,
                                           diagnostics=diagnostic)
        self.assertIs(caught.exception, failure)
        self.assertEqual(diagnostic.summary()["resolver_call_ms"], 19)
        self.assertEqual(diagnostic.summary()["raised_evaluations"], 1)

    def test_diagnostic_admission_denials_emit_nothing_and_keep_owner_access_closed(self):
        exporter = self.diagnostic_exporter()
        self.test_auth_scope_and_loopback_deny_before_owner_access()
        response = self.client.get(BASE + "/execution-options?purpose=launch")
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("server-timing", response.headers)
        self.assertEqual(exporter.get_finished_spans(), ())
        self.assertEqual(self.resolver.calls, [])

    def test_diagnostic_rejections_and_unexpected_errors_keep_original_dispositions(self):
        exporter = self.diagnostic_exporter()
        response = self.client.get(BASE + "/execution-options?purpose=rebind")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(exporter.get_finished_spans()[-1].attributes["http.response.status_code"], 422)
        self.assertNotIn("server-timing", response.headers)
        cursor = self.options(limit=1)["page"]["next_cursor"]
        self.connections.items[0].version += 1
        response = self.client.get(BASE + "/execution-options", params={"purpose": "create", "cursor": cursor})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "execution_options.snapshot_changed")
        self.assertEqual(exporter.get_finished_spans()[-1].attributes["http.response.status_code"], 409)
        with patch.object(routes, "_repository_agent_items", return_value=("C:/synthetic", [])):
            response = self.client.get(BASE + "/execution-options?purpose=rebind&agent_public_id=foreign")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(exporter.get_finished_spans()[-1].attributes["http.response.status_code"], 404)
        with patch.object(self.resolver, "resolve_llm", side_effect=RuntimeError("SECRET-SENTINEL")):
            response = self.client.get(BASE + "/execution-options?purpose=create")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"]["code"], "execution_options.unavailable")
        attrs = dict(exporter.get_finished_spans()[-1].attributes)
        self.assertEqual(attrs["http.response.status_code"], 503)
        self.assertEqual(attrs["pdo.execution_options.raised_evaluations"], 1)
        self.assertNotIn("SECRET-SENTINEL", json.dumps(attrs) + response.text)
        self.assertEqual(len(exporter.get_finished_spans()), 4)

    def test_diagnostic_export_failure_does_not_change_response_or_error(self):
        expected = routes.ExecutionOptionsResponseV2.model_validate(self.options()).model_dump(mode="json")
        with patch.object(routes, "get_tracer", side_effect=RuntimeError("EXPORT-SECRET")):
            response = self.client.get(BASE + "/execution-options?purpose=create")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), expected)
            self.assertNotIn("server-timing", response.headers)
            with patch.object(self.resolver, "resolve_llm", side_effect=RuntimeError("OWNER-SECRET")):
                response = self.client.get(BASE + "/execution-options?purpose=create")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("SECRET", response.text)
            self.assertNotIn("server-timing", response.headers)

    def test_diagnostic_numeric_bounds_and_nonrecording_tracer_are_explicit(self):
        from opentelemetry.trace import NoOpTracerProvider
        diagnostic = ExecutionOptionsDiagnostics(clock=lambda: 0)
        diagnostic.before_ns = 10 ** 100
        diagnostic.evaluations = 10 ** 100
        values = diagnostic.summary()
        self.assertTrue(values["clamped"])
        self.assertEqual(values["before_resolver_ms"], 86_400_000)
        self.assertEqual(values["evaluations"], 2_147_483_647)
        self.assertLess(len(json.dumps(values)), 1024)
        with patch.object(routes, "get_tracer", return_value=NoOpTracerProvider().get_tracer("unconfigured")):
            response = self.client.get(BASE + "/execution-options?purpose=create")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("server-timing", response.headers)

    def test_diagnostic_snapshot_retry_is_one_summary_with_both_attempts(self):
        exporter = self.diagnostic_exporter()
        def changing_revision():
            self.catalog.revision += "x"
            return self.catalog.revision
        with patch.object(self.catalog, "composition_revision", side_effect=changing_revision):
            response = self.client.get(BASE + "/execution-options?purpose=create")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "execution_options.snapshot_changed")
        spans = exporter.get_finished_spans()
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0].attributes["pdo.execution_options.snapshot_attempts"], 2)
        self.assertEqual(spans[0].attributes["pdo.execution_options.evaluations"], 12)
        self.assertEqual(spans[0].attributes["pdo.execution_options.resolver_calls"], 10)

    def test_diagnostic_interruption_propagates_without_claiming_http_success(self):
        # Direct admitted handler call: an interrupted synchronous function is
        # not an HTTP success or a proof of installed disconnect cancellation.
        exporter = self.diagnostic_exporter()
        class Interrupted(BaseException):
            pass
        failure = Interrupted("PRIVATE-INTERRUPTION")
        response = Response()
        request = SimpleNamespace(app=self.app, client=SimpleNamespace(host="127.0.0.1"))
        with patch.object(self.resolver, "resolve_llm", side_effect=failure):
            with self.assertRaises(Interrupted) as caught:
                routes.get_execution_options(
                    request, response, "create", agent_public_id=None, provider=None,
                    harness_id=None, limit=100, cursor=None, selected_provider=None,
                    selected_connection_id=None, selected_model=None, selected_variant_id=None,
                    selected_harness_id=None, ctx=CONTEXT,
                )
        self.assertIs(caught.exception, failure)
        self.assertNotIn("server-timing", response.headers)
        spans = exporter.get_finished_spans()
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0].attributes["http.response.status_code"], 0)
        self.assertEqual(spans[0].attributes["pdo.execution_options.raised_evaluations"], 1)
        self.assertEqual(spans[0].attributes["pdo.execution_options.resolver_calls"], 1)
        self.assertNotIn("PRIVATE-INTERRUPTION", json.dumps(dict(spans[0].attributes)))

        # Appending the diagnostic must preserve other existing timings.
        response = Response(headers={"Server-Timing": "existing;dur=1"})
        routes._record_execution_options_diagnostic(ExecutionOptionsDiagnostics(), response,
                                                    http_status=200, cursor_present=False)
        self.assertTrue(response.headers["server-timing"].startswith("existing;dur=1, pdo_execution_options;"))

    def test_diagnostic_overhead_is_measured_against_identical_untimed_fixture(self):
        exporter = self.diagnostic_exporter()
        self.catalog.llm_models = [SimpleNamespace(provider_id="openai", model_id=f"fixture-{i}",
            display_name="Fixture", variants=()) for i in range(100)]
        samples = {False: [], True: []}
        baseline = self.options(limit=100)
        for iteration in range(9):
            for enabled in ((False, True) if iteration % 2 else (True, False)):
                exporter.clear()
                started = time.perf_counter_ns()
                diagnostic = ExecutionOptionsDiagnostics() if enabled else None
                value = enumerate_execution_options(CONTEXT, "create", self.owners, limit=100,
                                                    diagnostics=diagnostic)
                if enabled:
                    routes._record_execution_options_diagnostic(diagnostic, Response(),
                                                                http_status=200, cursor_present=False)
                elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
                self.assertEqual(value, baseline)
                self.assertEqual(len(exporter.get_finished_spans()), int(enabled))
                if iteration >= 2:
                    samples[enabled].append(elapsed_ms)
        plain, observed = statistics.median(samples[False]), statistics.median(samples[True])
        print("EXECUTION_OPTIONS_DIAGNOSTIC_OVERHEAD " + json.dumps({
            "fixture_models": 100, "evaluations_per_request": 501,
            "samples_per_mode": 7, "warmups_per_mode": 2,
            "untimed_ms": samples[False], "diagnostic_ms": samples[True],
            "untimed_median_ms": plain, "diagnostic_median_ms": observed,
            "median_delta_ms": observed - plain,
            "median_ratio": observed / plain if plain else None,
            "clock_resolution_seconds": time.get_clock_info("perf_counter").resolution,
            "limits": "Same current evaluator; fake read-only dependencies and one real SDK in-memory summary. "
                      "Includes timer/summary/export overhead, excludes installed JSONL/network/database. "
                      "Finite alternating sample, not a production latency claim or threshold.",
        }, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
