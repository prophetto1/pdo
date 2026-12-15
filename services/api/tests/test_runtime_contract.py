"""Runtime architecture contract tests."""

from __future__ import annotations

import inspect
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import conftest
from app import database as database_module
from app import main as app_module
from app.auth.session_transport import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME
from app.factory import create_app
from app.runtime_contract import (
    DEFAULT_API_PORT,
    DEFAULT_FRONTEND_PORT,
    DEFAULT_MCP_HTTP_PORT,
    DEFAULT_MCP_SSE_PORT,
    resolve_session_token_from_env,
)
from conftest import pdo_test_configure


def _authenticated_client(token: str) -> TestClient:
    client = TestClient(app_module.app)
    client.cookies.set(SESSION_COOKIE_NAME, token)
    client.cookies.set(CSRF_COOKIE_NAME, conftest.TEST_CSRF_TOKEN)
    return client


class _FakePool:
    def __init__(self):
        self._checked_out = 0

    def checkedout(self):
        return self._checked_out


class _FakeScalarResult:
    def __init__(self, values):
        self._values = tuple(values)

    def scalars(self):
        return self

    def all(self):
        return list(self._values)


class _FakeConnection:
    def __init__(self, engine):
        self._engine = engine

    def __enter__(self):
        self._engine.pool._checked_out += 1
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self._engine.pool._checked_out -= 1
        return False

    def execute(self, statement):
        del statement
        self._engine.execute_count += 1
        if self._engine.database_error is not None:
            raise self._engine.database_error
        return _FakeScalarResult(self._engine.database_revisions)


class _FakeEngine:
    def __init__(self, database_revisions=("head-revision",), database_error=None):
        self.pool = _FakePool()
        self.database_revisions = tuple(database_revisions)
        self.database_error = database_error
        self.execute_count = 0

    def connect(self):
        return _FakeConnection(self)

    def dispose(self):
        self.pool = _FakePool()


class DatabaseReadinessContractTests(unittest.TestCase):
    def setUp(self):
        self.engine = _FakeEngine()
        self.config = {
            "database": {
                "mode": "postgres",
                "url": "postgresql+psycopg2://pdo_test@database.invalid/pdo_test",
            },
        }
        heads_patch = patch.object(
            database_module,
            "_code_alembic_heads",
            return_value=("head-revision",),
        )
        heads_patch.start()
        self.addCleanup(heads_patch.stop)

    def _readiness(self, engine=None):
        with (
            patch.object(app_module, "config", self.config),
            patch.object(
                app_module,
                "create_database_engine",
                return_value=engine or self.engine,
            ),
        ):
            return app_module._database_readiness()

    def test_repeated_successful_probes_preserve_engine_and_pool_identity(self):
        observed_engines = []
        observed_pools = []
        check_database = app_module.check_database

        def record_check(engine):
            observed_engines.append(engine)
            observed_pools.append(engine.pool)
            return check_database(engine)

        initial_pool = self.engine.pool
        with (
            patch.object(app_module, "config", self.config),
            patch.object(
                app_module,
                "create_database_engine",
                return_value=self.engine,
            ),
            patch.object(app_module, "check_database", side_effect=record_check),
        ):
            for _ in range(2):
                self.assertEqual(app_module._database_readiness(), ("postgres", True))
                self.assertIs(self.engine.pool, initial_pool)
                self.assertEqual(self.engine.pool.checkedout(), 0)

        self.assertEqual(len(observed_engines), 2)
        self.assertIs(observed_engines[0], observed_engines[1])
        self.assertIs(observed_pools[0], observed_pools[1])

    def test_successful_probes_leave_no_checked_out_connections(self):
        with (
            patch.object(app_module, "config", self.config),
            patch.object(
                app_module,
                "create_database_engine",
                return_value=self.engine,
            ),
        ):
            for _ in range(3):
                self.assertEqual(app_module._database_readiness(), ("postgres", True))
                self.assertEqual(self.engine.pool.checkedout(), 0)

    def test_each_probe_reads_the_database_revision_again(self):
        self.assertEqual(self._readiness(), ("postgres", True))
        self.engine.database_revisions = ("stale-revision",)
        self.assertEqual(self._readiness(), ("postgres", False))

        self.assertEqual(self.engine.execute_count, 2)
        self.assertEqual(self.engine.pool.checkedout(), 0)

    def test_noncurrent_database_revisions_are_not_ready(self):
        for revisions in (
            (),
            ("unknown-revision",),
            ("head-revision", "other-revision"),
        ):
            with self.subTest(revisions=revisions):
                engine = _FakeEngine(revisions)
                self.assertEqual(self._readiness(engine), ("postgres", False))
                self.assertEqual(engine.pool.checkedout(), 0)

    def test_missing_version_table_is_not_ready_and_releases_connection(self):
        engine = _FakeEngine(database_error=RuntimeError("missing version table"))
        self.assertEqual(self._readiness(engine), ("postgres", False))
        self.assertEqual(engine.pool.checkedout(), 0)

    def test_multiple_code_heads_are_not_ready(self):
        with (
            patch.object(
                database_module,
                "_code_alembic_heads",
                return_value=("head-revision", "second-head"),
            ),
        ):
            self.assertEqual(self._readiness(), ("postgres", False))

        self.assertEqual(self.engine.execute_count, 1)
        self.assertEqual(self.engine.pool.checkedout(), 0)

    def test_database_readiness_failure_returns_established_503_response(self):
        with (
            patch.object(app_module, "config", self.config),
            patch.object(
                app_module,
                "create_database_engine",
                return_value=self.engine,
            ),
            patch.object(
                app_module,
                "check_database",
                side_effect=RuntimeError("database unavailable"),
            ),
        ):
            client = TestClient(app_module.app)
            try:
                response = client.get("/healthz")
            finally:
                client.close()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {
                "ok": False,
                "service": "pdo-api",
                "database_mode": "postgres",
                "database_ready": False,
            },
        )

    def test_healthz_never_blocks_the_async_request_loop(self):
        self.assertFalse(inspect.iscoroutinefunction(app_module.healthz))


class RuntimeArchitectureContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)

    def setUp(self):
        self.token = pdo_test_configure(self.tmp.name)
        self.client = _authenticated_client(self.token)

    def tearDown(self):
        self.client.close()

    def test_factory_creates_fastapi_app(self):
        created = create_app("contract-test")
        self.assertIsInstance(created, FastAPI)
        self.assertEqual(created.title, "contract-test")

    def test_runtime_default_ports_are_locked(self):
        self.assertEqual(DEFAULT_FRONTEND_PORT, 8800)
        self.assertEqual(DEFAULT_API_PORT, 8840)
        self.assertEqual(DEFAULT_MCP_HTTP_PORT, 8841)
        self.assertEqual(DEFAULT_MCP_SSE_PORT, 8842)

    def test_required_routes_are_registered(self):
        paths = {
            getattr(route, "path", None)
            for route in app_module.app.routes
            if getattr(route, "path", None)
        }
        self.assertIn("/healthz", paths)
        self.assertIn("/schemas/pydantic/status", paths)
        self.assertIn("/observability/status", paths)
        self.assertIn("/api/runtime/ports", paths)
        self.assertIn("/api/status", paths)
        self.assertIn("/api/right-rail/capabilities", paths)
        self.assertIn("/ws", paths)

    def test_forbidden_browser_session_endpoint_is_absent(self):
        response = self.client.get("/api/session")
        self.assertEqual(response.status_code, 404)

    def test_api_does_not_own_frontend_routes(self):
        self.assertEqual(self.client.get("/workbench").status_code, 404)
        self.assertEqual(self.client.get("/static/app.js").status_code, 404)

    def test_healthz_is_public_and_reports_database_mode(self):
        response = self.client.get("/healthz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["ok"], True)
        self.assertIn("database_mode", response.json())
        self.assertEqual(response.json()["database_ready"], True)

    def test_healthz_reports_configured_database_readiness(self):
        from tests.postgres_support import require_test_database_url

        with tempfile.TemporaryDirectory() as data_dir:
            pdo_test_configure(
                data_dir,
                extra_cfg={
                    "database": {
                        "mode": "postgres",
                        "url": require_test_database_url(),
                    },
                },
            )
            client = TestClient(app_module.app)

            try:
                response = client.get("/healthz")
            finally:
                client.close()
                pdo_test_configure(self.tmp.name)

        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["database_mode"], "postgres")
        self.assertEqual(body["database_ready"], True)

    def test_right_rail_capabilities_are_protected_and_available_when_authenticated(self):
        anonymous = TestClient(app_module.app)
        try:
            forbidden = anonymous.get("/api/right-rail/capabilities")
            self.assertEqual(forbidden.status_code, 401)
        finally:
            anonymous.close()

        authed = self.client.get("/api/right-rail/capabilities")
        self.assertEqual(authed.status_code, 200)
        tabs = authed.json()["tabs"]
        tab_ids = [tab["id"] for tab in tabs]
        self.assertEqual(tab_ids, ["rules", "jobs", "decisions", "pins"])
        self.assertEqual(
            {tab["id"]: tab["surface"] for tab in tabs},
            {
                "rules": "board",
                "jobs": "dock",
                "decisions": "board",
                "pins": "board",
            },
        )
        decisions_tab = next(tab for tab in tabs if tab["id"] == "decisions")
        self.assertEqual(decisions_tab["category"], "locked")

    def test_roles_api_requires_browser_session_for_remote_style_requests(self):
        anonymous = TestClient(app_module.app)
        try:
            forbidden = anonymous.get("/api/roles")
            self.assertEqual(forbidden.status_code, 401)
        finally:
            anonymous.close()

        authed = self.client.get("/api/roles")
        self.assertEqual(authed.status_code, 200)
        self.assertIsInstance(authed.json(), dict)

    def test_configured_origin_gets_credentialed_cors_without_legacy_session_header(self):
        with tempfile.TemporaryDirectory() as data_dir:
            token = pdo_test_configure(
                data_dir,
                extra_cfg={
                    "security": {
                        "allowed_origins": ["https://dev.pdo101.pages.dev"],
                    },
                },
            )
            client = _authenticated_client(token)

            try:
                preflight = client.options(
                    "/api/right-rail/capabilities",
                    headers={
                        "Origin": "https://dev.pdo101.pages.dev",
                        "Access-Control-Request-Method": "GET",
                        "Access-Control-Request-Headers": "content-type,x-csrf-token,prefer",
                    },
                )
                self.assertEqual(preflight.status_code, 204)
                self.assertEqual(
                    preflight.headers["access-control-allow-origin"],
                    "https://dev.pdo101.pages.dev",
                )
                self.assertIn(
                    "prefer",
                    preflight.headers["access-control-allow-headers"].lower(),
                )
                self.assertIn(
                    "PUT",
                    preflight.headers["access-control-allow-methods"].split(","),
                )

                authed = client.get(
                    "/api/right-rail/capabilities",
                    headers={"Origin": "https://dev.pdo101.pages.dev"},
                )
                self.assertEqual(authed.status_code, 200)
                self.assertEqual(
                    authed.headers["access-control-allow-origin"],
                    "https://dev.pdo101.pages.dev",
                )
                self.assertEqual(
                    authed.headers["access-control-allow-credentials"], "true"
                )
                self.assertIn(
                    CSRF_HEADER_NAME.lower(),
                    authed.headers["access-control-expose-headers"].lower(),
                )
                self.assertEqual(
                    authed.headers[CSRF_HEADER_NAME], conftest.TEST_CSRF_TOKEN
                )
            finally:
                client.close()
                pdo_test_configure(self.tmp.name)

    def test_hosted_session_token_fails_closed_when_missing(self):
        from pytest import MonkeyPatch

        monkeypatch = MonkeyPatch()
        monkeypatch.delenv("PDO_SESSION_TOKEN", raising=False)
        self.addCleanup(monkeypatch.undo)

        with self.assertRaises(RuntimeError):
            resolve_session_token_from_env(require_configured=True)


if __name__ == "__main__":
    unittest.main()
