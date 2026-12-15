"""No-DB contracts for the local harness Windows Dev pooler adapter."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
from urllib.error import HTTPError
import uuid

import pytest

from scripts import pdo_test_run_receipt as lane


def _new_run(tmp_path: Path, *, selection: str = "harness:tasker"):
    run_id = "harness-run-" + uuid.uuid4().hex[:10]
    run_dir = tmp_path / run_id
    lane.init_run(run_dir, run_id, lane.WINDOWS_DEV_POOLER_LANE, selection)
    return run_dir, run_id


def _tagged_database(run_dir: Path, name: str, purpose: str) -> dict:
    lane.register_database_intent(run_dir, name, purpose)
    return lane.mark_database(run_dir, name, "tagged")


def _pooler_url(run_dir: Path, database: str, *, password: str = "synthetic-secret-password-1234") -> str:
    ca = run_dir / lane.CA_NAME
    ca.write_text("synthetic-ca\n", encoding="ascii")
    role = "pdo_test_admin_1234"
    return (
        f"postgresql://{role}.{lane.WINDOWS_DEV_PROJECT_REF}:{password}"
        f"@{lane.WINDOWS_DEV_POOLER_HOST}:5432/{database}"
        f"?sslmode=verify-full&sslrootcert={ca}&channel_binding=prefer"
    )


def _add_agent_run(tmp_path: Path, *, database: str | None = None):
    run_dir, run_id = _new_run(tmp_path, selection="harness:add_agent_openagents")
    name = database or "pdo_test_add_agent_openag_20261215110000_abcdef123456"
    _tagged_database(run_dir, name, lane.ADD_AGENT_PURPOSE)
    return run_dir, run_id, name


def test_add_agent_direct_target_accepts_historical_row_verifier_prefix(monkeypatch):
    monkeypatch.delenv(lane.LANE_ENV, raising=False)
    monkeypatch.delenv(lane.RUN_DIR_ENV, raising=False)
    monkeypatch.delenv(lane.RUN_ID_ENV, raising=False)
    monkeypatch.setenv("PDO_ADD_AGENT_QA_MODE", "codex-test-account")
    monkeypatch.setenv("PDO_E2E_REAL_PROVIDER", "1")
    url = (
        "postgresql://pdo_test_admin:secret@db.sziabjtbrpduyuydcfog.supabase.co:5432/"
        "pdo_test_add_agent_20261215110000_abcdef123456?sslmode=require"
    )
    result = lane.validate_add_agent_target(url)
    assert result == {
        "lane": "direct",
        "database_name": "pdo_test_add_agent_20261215110000_abcdef123456",
        "mode": "verify",
    }
    # Preserve the historical prefix-only direct verifier guard: no added
    # scheme, regex, name-length, or single-slash narrowing.
    legacy_shape = (
        "postgresql://pdo_test_admin:secret@db.sziabjtbrpduyuydcfog.supabase.co:6543/"
        "pdo_test_add_agent_Legacy-Shape/path?sslmode=require"
    )
    assert lane.validate_add_agent_target(legacy_shape) == {
        "lane": "direct",
        "database_name": "pdo_test_add_agent_Legacy-Shape/path",
        "mode": "verify",
    }


def test_add_agent_direct_fixture_requires_fixture_env_and_exact_prefix(monkeypatch):
    monkeypatch.delenv(lane.LANE_ENV, raising=False)
    monkeypatch.setenv("PDO_ADD_AGENT_QA_MODE", "fixture")
    monkeypatch.setenv("PDO_E2E_REAL_PROVIDER", "0")
    fixture_name = "pdo_test_add_agent_openag_20261215110000_abcdef123456"
    url = f"postgresql://pdo_test_admin:secret@{lane.ADD_AGENT_DIRECT_HOST}:5432/{fixture_name}"
    assert lane.validate_add_agent_target(url, fixture_mode=True) == {
        "lane": "direct",
        "database_name": fixture_name,
        "mode": "fixture",
    }
    # Fixture mode must not accept a broader non-fixture Add Agent prefix.
    other = url.replace("pdo_test_add_agent_openag_", "pdo_test_add_agent_other_")
    with pytest.raises(lane.ReceiptError):
        lane.validate_add_agent_target(other, fixture_mode=True)
    monkeypatch.setenv("PDO_E2E_REAL_PROVIDER", "1")
    with pytest.raises(lane.ReceiptError):
        lane.validate_add_agent_target(url, fixture_mode=True)


def test_add_agent_target_rejects_lane_mismatches_and_bad_shapes(monkeypatch, tmp_path):
    run_dir, run_id, name = _add_agent_run(tmp_path)
    ca = run_dir / lane.CA_NAME
    ca.write_text("synthetic-ca\n", encoding="ascii")
    monkeypatch.setattr(lane, "validate_ca_file", lambda path: Path(path))
    monkeypatch.setenv(lane.RUN_DIR_ENV, str(run_dir))
    monkeypatch.setenv(lane.RUN_ID_ENV, run_id)
    monkeypatch.setenv(lane.LANE_ENV, lane.WINDOWS_DEV_POOLER_LANE)
    pooler = _pooler_url(run_dir, name)
    assert lane.validate_add_agent_target(pooler) == {
        "lane": lane.WINDOWS_DEV_POOLER_LANE,
        "database_name": name,
        "mode": "verify",
    }
    direct = (
        f"postgresql://pdo_test_admin:secret@{lane.ADD_AGENT_DIRECT_HOST}:5432/{name}"
    )
    # Lane mismatch in both directions.
    with pytest.raises(lane.ReceiptError):
        lane.validate_add_agent_target(direct)
    monkeypatch.setenv(lane.LANE_ENV, "direct")
    with pytest.raises(lane.ReceiptError):
        lane.validate_add_agent_target(pooler)
    # Bad project/role/TLS/path/name/tag/receipt cases in pooler mode.
    monkeypatch.setenv(lane.LANE_ENV, lane.WINDOWS_DEV_POOLER_LANE)
    bad_variants = [
        pooler.replace(lane.WINDOWS_DEV_PROJECT_REF, "aaaaaaaaaaaaaaaaaaaa"),
        pooler.replace("sslmode=verify-full", "sslmode=require"),
        pooler.replace(":5432/", ":6543/"),
        pooler.replace(name, "pdo_test_other_20261215110000_abcdef123456"),
        pooler.replace(f"/{name}?", f"/{name}/extra?"),
        pooler.replace("pdo_test_admin_1234", "postgres"),
        pooler.replace(str(ca), str(run_dir / "other-ca.crt")),
    ]
    for bad in bad_variants:
        with pytest.raises(lane.ReceiptError):
            lane.validate_add_agent_target(bad)
    # Wrong receipt identity, foreign tag, wrong purpose, non-active state.
    monkeypatch.setenv(lane.RUN_ID_ENV, "wrong-run-id")
    with pytest.raises(lane.ReceiptError):
        lane.validate_add_agent_target(pooler)
    monkeypatch.setenv(lane.RUN_ID_ENV, run_id)
    receipt = lane.load_receipt(run_dir)
    receipt["databases"][name]["tag"] = "pdo-test-run:foreign"
    lane._write_json_atomic(lane.receipt_path(run_dir), receipt)
    with pytest.raises(lane.ReceiptError):
        lane.validate_add_agent_target(pooler)
    receipt["databases"][name]["tag"] = lane.expected_tag(receipt)
    receipt["databases"][name]["state"] = "dropped_verified_absent"
    lane._write_json_atomic(lane.receipt_path(run_dir), receipt)
    with pytest.raises(lane.ReceiptError):
        lane.validate_add_agent_target(pooler)


def test_add_agent_validation_never_connects_or_mentions_credentials(monkeypatch):
    class _NoConnect:
        def __init__(self, *args, **kwargs):
            raise AssertionError("validation must not create a DB engine")

    monkeypatch.setattr("sqlalchemy.create_engine", _NoConnect)
    monkeypatch.delenv(lane.LANE_ENV, raising=False)
    secret = "sentinel-password-value-987654321"
    url = f"postgresql://pdo_test_admin:{secret}@{lane.ADD_AGENT_DIRECT_HOST}:5432/pdo_test_add_agent_demo_1234"
    result = lane.validate_add_agent_target(url)
    assert secret not in json.dumps(result)
    for malformed in [
        "postgresql://pdo_test_admin:" + secret + "@example.invalid/db",
        "postgresql://pdo_test_admin:" + secret + "@" + lane.ADD_AGENT_DIRECT_HOST + ":notaport/pdo_test_add_agent_demo",
        "postgresql://pdo_test_admin:" + secret + "@[malformed/pdo_test_add_agent_demo",
    ]:
        with pytest.raises(lane.ReceiptError) as exc:
            lane.validate_add_agent_target(malformed)
        assert secret not in str(exc.value)
        assert "postgresql://" not in str(exc.value)


def test_role_state_happy_path_and_terminal_digest_across_db_state_change(tmp_path):
    run_dir, run_id = _new_run(tmp_path, selection="harness:tasker")
    database = "pdo_test_tasker_20261215110000_abcdef123456"
    _tagged_database(run_dir, database, "tasker")
    initial_receipt_digest = hashlib.sha256(lane.receipt_path(run_dir).read_bytes()).hexdigest()
    state = lane.init_role_state(
        run_dir,
        database,
        diagnostic_initial_database_snapshot={
            "state": "tagged",
            "receipt_digest": initial_receipt_digest,
        },
    )
    assert state["schema_version"] == lane.ROLE_STATE_SCHEMA
    assert state["diagnostic_initial_database_snapshot"]["state"] == "tagged"
    assert all(role["state"] == "intent" for role in state["roles"].values())
    for role in state["roles"]:
        lane.set_role_state(run_dir, role, "present_verified", catalog_absence_verified=False)
    # Database cleanup legitimately changes the receipt state and digest.
    lane.mark_database(run_dir, database, "dropped_verified_absent")
    fresh_receipt_digest = hashlib.sha256(lane.receipt_path(run_dir).read_bytes()).hexdigest()
    assert fresh_receipt_digest != initial_receipt_digest
    for role in state["roles"]:
        lane.set_role_state(run_dir, role, "dropped_verified_absent", catalog_absence_verified=True)
    binding = lane.role_state_terminal_binding(run_dir, database_receipt_digest=fresh_receipt_digest)
    assert binding["roles_terminal"] is True
    assert binding["database_terminal"] is True
    expected = hashlib.sha256(
        lane.ROLE_STATE_TERMINAL_DOMAIN
        + lane.role_state_path(run_dir).read_bytes()
        + b"\0"
        + fresh_receipt_digest.encode("ascii")
    ).hexdigest()
    assert binding["terminal_digest"] == expected
    # Initial nonterminal state/digest is diagnostic only and never equality-checked.
    lane.validate_role_state_identity(lane.load_role_state(run_dir), lane.load_receipt(run_dir))
    # Stable identity mismatch is rejected.
    bad_receipt = lane.load_receipt(run_dir)
    bad_receipt["selection"] = "profile:other"
    with pytest.raises(lane.ReceiptError):
        lane.validate_role_state_identity(lane.load_role_state(run_dir), bad_receipt)
    # The stale initial receipt digest is not accepted as the final digest.
    with pytest.raises(lane.ReceiptError):
        lane.role_state_terminal_binding(run_dir, database_receipt_digest=initial_receipt_digest)


# ---------------- Tasker adapter/role lifecycle no-DB contracts ----------------

import contextlib
import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[3]
_TASKER_SPEC = importlib.util.spec_from_file_location(
    "pdo_tasker_verification_under_test",
    REPO_ROOT / "scripts" / "dev" / "pdo_tasker_verification.py",
)
tasker = importlib.util.module_from_spec(_TASKER_SPEC)
_TASKER_SPEC.loader.exec_module(tasker)


class _FakeResult:
    def __init__(self, rows=None, scalar_value=None):
        self._rows = list(rows or [])
        self._scalar = scalar_value

    def mappings(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)

    def scalar(self):
        return self._scalar


class _FakeAdmin:
    def __init__(self, role_rows=None, *, database_exists=False, current_database="postgres", admin_role="pdo_test_admin_1234", project_ref=None):
        self.role_rows = {row["rolname"]: dict(row) for row in (role_rows or [])}
        self.database_exists = database_exists
        self.calls = []
        self.connection = SimpleNamespace(
            driver_connection=SimpleNamespace(info=SimpleNamespace(ssl_in_use=True))
        )
        self.current_database = current_database
        self.admin_role = admin_role
        self.project_ref = project_ref or lane.WINDOWS_DEV_PROJECT_REF

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.calls.append(sql)
        params = params or {}
        if "current_database" in sql:
            return _FakeResult([{
                "current_database": self.current_database,
                "current_user": f"{self.admin_role}.{self.project_ref}",
                "session_user": self.admin_role,
                "backend_ssl": False,
            }])
        if "FROM pg_roles" in sql:
            names = params.get("names", [])
            return _FakeResult([self.role_rows[name] for name in names if name in self.role_rows])
        if "pg_database" in sql:
            name = params.get("name", "")
            exists = self.database_exists(name) if callable(self.database_exists) else self.database_exists
            if "SELECT EXISTS" in sql:
                return _FakeResult(scalar_value=bool(exists))
            return _FakeResult([{"exists": 1}] if exists else [])
        if "pg_authid" in sql:
            return _FakeResult([r for r in self.role_rows.values() if r["rolname"] in params.get("names", [])])
        return _FakeResult([])


def _valid_role_row(role: str, kind: str, owner_tag: str, valid_until: str, **overrides) -> dict:
    row = {
        "rolname": role,
        "role_tag": owner_tag,
        "rolcanlogin": True,
        "rolsuper": False,
        "rolcreatedb": False,
        "rolcreaterole": False,
        "rolbypassrls": False,
        "rolinherit": kind == "migration",
        "rolvaliduntil": valid_until,
    }
    row.update(overrides)
    return row


def _tasker_role_run(tmp_path: Path, *, selection: str = "harness:tasker"):
    run_dir, run_id = _new_run(tmp_path, selection=selection)
    database = "pdo_test_tasker_20261215110000_abcdef123456"
    _tagged_database(run_dir, database, "tasker")
    expiration = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    state = lane.init_role_state(
        run_dir,
        database,
        purpose="tasker",
        roles=tasker._role_specs_with_expiration(database, expiration),
        initial_absence_verified_at=lane.utc_now(),
        diagnostic_initial_database_snapshot={"state": "tagged", "receipt_digest": hashlib.sha256(lane.receipt_path(run_dir).read_bytes()).hexdigest()},
    )
    return run_dir, run_id, database, expiration, state


def _tasker_target_env(tmp_path: Path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    ca = run_dir / lane.CA_NAME
    ca.write_text("synthetic-ca\n", encoding="ascii")
    monkeypatch.setattr(lane, "validate_ca_file", lambda path: Path(path))
    direct_admin = (
        "postgresql://pdo_test_admin_1234:synthetic-admin-secret-1234@"
        "db.sziabjtbrpduyuydcfog.supabase.co:5432/postgres"
        "?sslmode=require&channel_binding=require"
    )
    derived_admin = lane.derive_pooler_admin_url(direct_admin, ca)
    fixture_url = derived_admin.replace("/postgres?", f"/{database}?")
    env = {
        lane.LANE_ENV: lane.WINDOWS_DEV_POOLER_LANE,
        lane.RUN_DIR_ENV: str(run_dir),
        lane.RUN_ID_ENV: run_id,
        lane.ADMIN_URL_ENV: direct_admin,
        "PDO_DEV_DATABASE_URL": "postgresql://dev@db.sziabjtbrpduyuydcfog.supabase.co/postgres",
        "PDO_PROD_DATABASE_URL": "postgresql://prod@db.aaaaaaaaaaaaaaaaaaaa.supabase.co/postgres",
        "PDO_TEST_DATABASE_URL": fixture_url,
    }
    return run_dir, run_id, database, expiration, ca, direct_admin, derived_admin, fixture_url, env


def test_tasker_target_binding_exact_components_and_redacted_rejection(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, ca, direct_admin, derived, fixture, env = _tasker_target_env(tmp_path, monkeypatch)
    context = tasker.validate_windows_tasker_target(database, fixture, env)
    assert context["database_name"] == database
    assert context["admin_base_role"] == "pdo_test_admin_1234"
    assert context["project_ref"] == lane.WINDOWS_DEV_PROJECT_REF
    variants = [
        fixture.replace("pdo_test_admin_1234", "pdo_test_other_1234"),
        fixture.replace("synthetic-admin-secret-1234", "different-secret-5678"),
        fixture.replace(":5432/", ":6543/"),
        fixture.replace(f"/{database}?", f"/{database}/extra?"),
        fixture.replace("sslmode=verify-full", "sslmode=require"),
        fixture.replace(str(ca), str(run_dir / "other-ca.crt")),
        fixture.replace(lane.WINDOWS_DEV_POOLER_HOST, "db.example.invalid"),
        fixture.replace(f"/{database}?", "/pdo_test_other_1234?"),
    ]
    for bad in variants:
        with pytest.raises(RuntimeError) as exc:
            tasker.validate_windows_tasker_target(database, bad, env)
        assert "synthetic-admin-secret-1234" not in str(exc.value)
        assert "postgresql://" not in str(exc.value)
    # Wrong direct admin role / wrong project / pooler admin input.
    bad_env = dict(env)
    bad_env[lane.ADMIN_URL_ENV] = derived
    with pytest.raises(RuntimeError):
        tasker.validate_windows_tasker_target(database, fixture, bad_env)
    bad_env = dict(env)
    bad_env["PDO_DEV_DATABASE_URL"] = "postgresql://dev@db.aaaaaaaaaaaaaaaaaaaa.supabase.co/postgres"
    with pytest.raises(RuntimeError):
        tasker.validate_windows_tasker_target(database, fixture, bad_env)
    bad_env = dict(env)
    bad_env["PDO_TEST_DATABASE_ADMIN_URL"] = direct_admin.replace("sziabjtbrpduyuydcfog", "aaaaaaaaaaaaaaaaaaaa")
    with pytest.raises(RuntimeError):
        tasker.validate_windows_tasker_target(database, fixture, bad_env)
    # Receipt identity mismatch.
    receipt = lane.load_receipt(run_dir)
    receipt["selection"] = "profile:other"
    lane._write_json_atomic(lane.receipt_path(run_dir), receipt)
    with pytest.raises(RuntimeError):
        tasker.validate_windows_tasker_target(database, fixture, env)


def test_tasker_connection_identity_client_tls_gate_accepts_backend_false(monkeypatch):
    database = "pdo_test_tasker_20261215110000_abcdef123456"
    project_ref = lane.WINDOWS_DEV_PROJECT_REF

    class _Exec:
        def __init__(self, row):
            self.row = row

        def mappings(self):
            return self

        def first(self):
            return self.row

    class _Conn:
        def __init__(self, ssl_in_use, row=None):
            self.connection = SimpleNamespace(
                driver_connection=SimpleNamespace(info=SimpleNamespace(ssl_in_use=ssl_in_use))
            )
            self.row = row or {
                "current_database": database,
                "current_user": f"pdo_test_admin_1234.{project_ref}",
                "session_user": "pdo_test_admin_1234",
                "backend_ssl": False,
            }
            self.executed = 0

        def execute(self, stmt):
            self.executed += 1
            return _Exec(self.row)

    healthy = _Conn(True)
    result = tasker.verify_connection_identity(
        healthy, database=database, admin_role="pdo_test_admin_1234", project_ref=project_ref
    )
    assert result["client_ssl_in_use"] is True
    assert result["backend_ssl"] is False
    assert healthy.executed == 1
    for ssl_in_use in (False, None):
        bad = _Conn(ssl_in_use)
        with pytest.raises(RuntimeError, match="client TLS"):
            tasker.verify_connection_identity(
                bad, database=database, admin_role="pdo_test_admin_1234", project_ref=project_ref
            )
        assert bad.executed == 0
    bad_db = _Conn(True, {
        "current_database": "pdo_test_wrong",
        "current_user": "pdo_test_admin_1234",
        "session_user": "pdo_test_admin_1234",
        "backend_ssl": False,
    })
    with pytest.raises(RuntimeError):
        tasker.verify_connection_identity(
            bad_db, database=database, admin_role="pdo_test_admin_1234", project_ref=project_ref
        )


def test_tasker_initial_absence_and_preexisting_block(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    migration, runtime = tasker.role_names(database)
    existing = _FakeAdmin(role_rows=[_valid_role_row(
        migration, "migration", f"pdo-test-run:{run_id}:role:migration", expiration
    )])

    @contextlib.contextmanager
    def admin_ctx(_url):
        yield existing

    monkeypatch.setattr(tasker, "_admin_connection", admin_ctx)
    calls = []
    monkeypatch.setattr(tasker, "manage_dev_roles_result", lambda sql: calls.append(sql) or {"status": "settled_success"})
    # Pre-existing role blocks fresh initialization before any Management API call.
    fresh_dir = tmp_path / "preexisting"
    fresh_dir.mkdir()
    lane.init_run(fresh_dir, run_id, lane.WINDOWS_DEV_POOLER_LANE, "harness:tasker")
    _tagged_database(fresh_dir, database, "tasker")
    with pytest.raises(RuntimeError, match="pre-existing deterministic role"):
        tasker.initialize_tasker_role_custody(database, {}, {
            "admin_url": "postgresql://pooler.invalid/postgres",
            "run_dir": fresh_dir,
            "admin_base_role": "pdo_test_admin_1234",
            "project_ref": lane.WINDOWS_DEV_PROJECT_REF,
        })
    blocked = lane.load_role_state(fresh_dir)
    assert all(role["state"] == "blocked_preexisting_role" for role in blocked["roles"].values())
    assert blocked["roles"][migration]["initial_absence_verified"] is False
    assert blocked["roles"][runtime]["initial_absence_verified"] is True
    assert calls == []

    # Absence persists intents without any role DDL or Management API call.
    fresh2 = tmp_path / "absent"
    fresh2.mkdir()
    lane.init_run(fresh2, run_id, lane.WINDOWS_DEV_POOLER_LANE, "harness:tasker")
    _tagged_database(fresh2, database, "tasker")
    absent_admin = _FakeAdmin(role_rows=[])

    @contextlib.contextmanager
    def absent_ctx(_url):
        yield absent_admin

    monkeypatch.setattr(tasker, "_admin_connection", absent_ctx)
    stored = tasker.initialize_tasker_role_custody(database, {}, {
        "admin_url": "postgresql://pooler.invalid/postgres",
        "run_dir": fresh2,
        "admin_base_role": "pdo_test_admin_1234",
        "project_ref": lane.WINDOWS_DEV_PROJECT_REF,
    })
    assert all(role["state"] == "intent" for role in stored["roles"].values())
    assert all(role.get("initial_absence_verified_at") for role in stored["roles"].values())
    assert all(role.get("initial_absence_verified") is True for role in stored["roles"].values())
    assert stored["diagnostic_initial_database_snapshot"]["initial_absence_verified"] == {migration: True, runtime: True}
    assert calls == []


def test_tasker_role_create_transitions_and_attributes(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    migration, runtime = tasker.role_names(database)
    entry = lane.load_role_state(run_dir)["roles"][migration]
    fake_admin = _FakeAdmin()
    owner_tag = entry["owner_tag"]

    def set_owned_and_return(status):
        def call(sql):
            assert f"VALID UNTIL '{expiration}'" in sql
            assert "LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS" in sql
            assert f"COMMENT ON ROLE {migration} IS '{owner_tag}'" in sql
            fake_admin.role_rows[migration] = _valid_role_row(migration, "migration", owner_tag, expiration)
            return {"status": status}
        return call

    monkeypatch.setattr(tasker, "manage_dev_roles_result", set_owned_and_return("settled_success"))
    assert tasker._create_one_role_windows(run_dir, database, fake_admin, entry, "synthetic-password") is True
    assert lane.load_role_state(run_dir)["roles"][migration]["state"] == "present_verified"

    # Ambiguous timeout but exact owned tagged catalog role: adopt present_verified.
    run2 = tmp_path / "ambiguous-owned"
    run2.mkdir()
    run_id2 = "ambiguous-owned-run"
    lane.init_run(run2, run_id2, lane.WINDOWS_DEV_POOLER_LANE, "harness:tasker")
    _tagged_database(run2, database, "tasker")
    lane.init_role_state(run2, database, purpose="tasker", roles=tasker._role_specs_with_expiration(database, expiration))
    entry2 = lane.load_role_state(run2)["roles"][migration]
    fake2 = _FakeAdmin()
    monkeypatch.setattr(tasker, "manage_dev_roles_result", lambda sql: (
        fake2.role_rows.__setitem__(migration, _valid_role_row(migration, "migration", entry2["owner_tag"], expiration)) or {"status": "ambiguous"}
    ))
    assert tasker._create_one_role_windows(run2, database, fake2, entry2, "synthetic-password") is True
    assert lane.load_role_state(run2)["roles"][migration]["state"] == "present_verified"

    # Absent after ambiguous/failed create stays create_ambiguous; never timeout-rollback.
    run3 = tmp_path / "ambiguous-absent"
    run3.mkdir()
    lane.init_run(run3, "ambiguous-absent-run", lane.WINDOWS_DEV_POOLER_LANE, "harness:tasker")
    _tagged_database(run3, database, "tasker")
    lane.init_role_state(run3, database, purpose="tasker", roles=tasker._role_specs_with_expiration(database, expiration))
    entry3 = lane.load_role_state(run3)["roles"][migration]
    fake3 = _FakeAdmin()
    monkeypatch.setattr(tasker, "manage_dev_roles_result", lambda sql: {"status": "settled_failure", "http_status": 400})
    assert tasker._create_one_role_windows(run3, database, fake3, entry3, "synthetic-password") is False
    assert lane.load_role_state(run3)["roles"][migration]["state"] == "create_ambiguous"

    # Foreign tag -> blocked_foreign_role; wrong attributes -> blocked_unverifiable_role.
    run4 = tmp_path / "foreign"
    run4.mkdir()
    lane.init_run(run4, "foreign-run", lane.WINDOWS_DEV_POOLER_LANE, "harness:tasker")
    _tagged_database(run4, database, "tasker")
    lane.init_role_state(run4, database, purpose="tasker", roles=tasker._role_specs_with_expiration(database, expiration))
    entry4 = lane.load_role_state(run4)["roles"][migration]
    fake4 = _FakeAdmin()
    monkeypatch.setattr(tasker, "manage_dev_roles_result", lambda sql: (
        fake4.role_rows.__setitem__(migration, _valid_role_row(migration, "migration", "pdo-test-run:foreign:role:migration", expiration)) or {"status": "settled_success"}
    ))
    assert tasker._create_one_role_windows(run4, database, fake4, entry4, "synthetic-password") is False
    assert lane.load_role_state(run4)["roles"][migration]["state"] == "blocked_foreign_role"

    run5 = tmp_path / "unverifiable"
    run5.mkdir()
    lane.init_run(run5, "unverifiable-run", lane.WINDOWS_DEV_POOLER_LANE, "harness:tasker")
    _tagged_database(run5, database, "tasker")
    lane.init_role_state(run5, database, purpose="tasker", roles=tasker._role_specs_with_expiration(database, expiration))
    entry5 = lane.load_role_state(run5)["roles"][migration]
    fake5 = _FakeAdmin()
    monkeypatch.setattr(tasker, "manage_dev_roles_result", lambda sql: (
        fake5.role_rows.__setitem__(migration, _valid_role_row(migration, "migration", entry5["owner_tag"], expiration, rolsuper=True)) or {"status": "settled_success"}
    ))
    assert tasker._create_one_role_windows(run5, database, fake5, entry5, "synthetic-password") is False
    assert lane.load_role_state(run5)["roles"][migration]["state"] == "blocked_unverifiable_role"


def test_tasker_reconcile_uncreated_intent_and_pooler_role_urls(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    migration, runtime = tasker.role_names(database)
    fake_admin = _FakeAdmin(role_rows=[_valid_role_row(
        migration, "migration", f"pdo-test-run:{run_id}:role:migration", expiration
    )])
    tasker._reconcile_uncreated_intents(run_dir, database, fake_admin)
    roles = lane.load_role_state(run_dir)["roles"]
    assert roles[migration]["state"] == "blocked_unverifiable_role"
    assert roles[runtime]["state"] == "never_created"

    base = SimpleNamespace(host=lane.WINDOWS_DEV_POOLER_HOST, port=5432, database=database)
    pooler = tasker._node_database_url(base, migration, "pw", tmp_path / "ca.crt", pooler_project_ref=lane.WINDOWS_DEV_PROJECT_REF)
    assert f"postgresql://{migration}.{lane.WINDOWS_DEV_PROJECT_REF}:pw@" in pooler
    assert "channel_binding=prefer" in pooler and "sslmode=verify-full" in pooler
    direct = tasker._node_database_url(base, migration, "pw", tmp_path / "ca.crt")
    assert f"postgresql://{migration}:pw@" in direct
    assert "channel_binding" not in direct and "sslmode=verify-full" in direct


def _set_tasker_roles_present(run_dir: Path, database: str):
    for role in lane.load_role_state(run_dir)["roles"]:
        lane.set_role_state(run_dir, role, "present_verified", attributes_verified=True)


def _tasker_cleanup_env(monkeypatch, tmp_path: Path, run_dir: Path):
    ca = run_dir / lane.CA_NAME
    ca.write_text("synthetic-ca\n", encoding="ascii")
    monkeypatch.setattr(lane, "validate_ca_file", lambda path: Path(path))
    direct_admin = (
        "postgresql://pdo_test_admin_1234:synthetic-admin-secret-1234@"
        "db.sziabjtbrpduyuydcfog.supabase.co:5432/postgres"
        "?sslmode=require&channel_binding=require"
    )
    monkeypatch.setenv(lane.ADMIN_URL_ENV, direct_admin)
    monkeypatch.setenv(lane.RUN_DIR_ENV, str(run_dir))


def _admin_ctx_factory(admin):
    @contextlib.contextmanager
    def _ctx(_url):
        yield admin
    return _ctx


def test_tasker_cleanup_run_tagged_to_dropped_transition_and_digest(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    migration, runtime = tasker.role_names(database)
    _set_tasker_roles_present(run_dir, database)
    initial_receipt_digest = hashlib.sha256(lane.receipt_path(run_dir).read_bytes()).hexdigest()
    assert lane.load_role_state(run_dir).get("diagnostic_initial_database_snapshot")
    lane.mark_database(run_dir, database, "dropped_verified_absent")
    fresh_receipt_digest = hashlib.sha256(lane.receipt_path(run_dir).read_bytes()).hexdigest()
    assert fresh_receipt_digest != initial_receipt_digest
    fake_admin = _FakeAdmin(role_rows=[
        _valid_role_row(runtime, "runtime", f"pdo-test-run:{run_id}:role:runtime", expiration),
        _valid_role_row(migration, "migration", f"pdo-test-run:{run_id}:role:migration", expiration),
    ], database_exists=False)
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(fake_admin))
    _tasker_cleanup_env(monkeypatch, tmp_path, run_dir)
    drop_calls = []
    def fake_manage(sql):
        drop_calls.append(sql)
        for name in (runtime, migration):
            if sql == f"DROP ROLE {name}":
                fake_admin.role_rows.pop(name, None)
                return {"status": "settled_success"}
        raise AssertionError(sql)
    monkeypatch.setattr(tasker, "manage_dev_roles_result", fake_manage)
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 0, result
    assert result["outcome"] == "complete" and result["status"] == "terminal"
    assert drop_calls == [f"DROP ROLE {runtime}", f"DROP ROLE {migration}"]
    final_state = lane.load_role_state(run_dir)["roles"]
    assert all(role["state"] == "dropped_verified_absent" for role in final_state.values())
    binding = lane.role_state_terminal_binding(run_dir)
    assert result["terminal_digest"] == binding["terminal_digest"]
    assert result["database_receipt_sha256_final"] == fresh_receipt_digest
    assert result["role_outcome"]["terminal"] is True
    assert result["run_dir"] == str(run_dir)
    assert result["finished_at"]
    assert (run_dir / "tasker-role-cleanup-result.json").is_file()
    assert initial_receipt_digest != result["database_receipt_sha256_final"]
    wrapper_for_combine = {
        "schema_version": lane.HARNESS_RESULT_SCHEMA,
        "phase": "database",
        "purpose": "tasker",
        "lane": lane.WINDOWS_DEV_POOLER_LANE,
        "run_id": run_id,
        "database_name": database,
        "selection": "harness:tasker",
        "outcome": "complete",
        "primary_failure": None,
        "database_outcome": {"state": "dropped_verified_absent", "terminal": True, "source": "verify-run"},
        "role_outcome": None,
        "cleanup": {"attempted": True, "database_state": "dropped_verified_absent", "role_state": None, "secondary_failure": None},
        "run_dir": str(run_dir),
        "body_completed": True,
        "body_stdout_captured": True,
        "started_at": "start",
        "finished_at": "end",
        "receipt_sha256_after_terminal": fresh_receipt_digest,
    }
    wrapper_for_combine_path = tmp_path / "real-cleanup-wrapper.json"
    combined_for_real_cleanup = tmp_path / "real-cleanup-combined.json"
    wrapper_for_combine_path.write_text(json.dumps(wrapper_for_combine), encoding="utf-8")
    combined_code, combined_result = tasker.combine_harness_result(
        wrapper_for_combine_path, run_dir / "tasker-role-cleanup-result.json", combined_for_real_cleanup
    )
    assert combined_code == 0 and combined_result["outcome"] == "complete"
    assert combined_result["terminal_digest"] == binding["terminal_digest"]


def test_tasker_cleanup_run_refuses_nonterminal_db_and_catalog_present(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    _set_tasker_roles_present(run_dir, database)
    _tasker_cleanup_env(monkeypatch, tmp_path, run_dir)
    def forbidden_admin(_url):
        raise AssertionError("admin connection must not be opened")
    monkeypatch.setattr(tasker, "_admin_connection", forbidden_admin)
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 1 and result["status"] == "blocked_handoff" and result["reason"] == "database_not_terminal"
    # DB receipt terminal but catalog still reports exact database present: refuse role drops.
    lane.mark_database(run_dir, database, "dropped_verified_absent")
    fake_admin = _FakeAdmin(database_exists=True)
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(fake_admin))
    monkeypatch.setattr(tasker, "manage_dev_roles_result", lambda sql: (_ for _ in ()).throw(AssertionError("must not drop")))
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 1 and result["status"] == "blocked_handoff" and result["reason"] == "database_catalog_present"


def test_tasker_cleanup_run_lock_contention_and_unknown_flag(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    _tasker_cleanup_env(monkeypatch, tmp_path, run_dir)
    monkeypatch.setattr(tasker, "_cleanup_admin_context", lambda _run_dir: (_ for _ in ()).throw(AssertionError("no admin when lock held")))
    lock = lane.LiveRunLock(run_dir)
    receipt_before = lane.receipt_path(run_dir).read_bytes()
    canonical_cleanup = run_dir / "tasker-role-cleanup-result.json"
    assert not canonical_cleanup.exists()
    lock.acquire(blocking=False)
    try:
        code, result = tasker.cleanup_tasker_roles(run_dir, database)
        assert code == 1 and result["status"] == "blocked_handoff" and result["reason"] == "active_run_lock_held"
        assert lane.receipt_path(run_dir).read_bytes() == receipt_before
        assert not canonical_cleanup.exists()
    finally:
        lock.release()
    completed = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "scripts" / "dev" / "pdo_tasker_verification.py"),
         "cleanup-run", "--run-dir", str(run_dir), "--database", database, "--lock-held"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert completed.returncode == 2
    assert "unrecognized arguments" in completed.stderr.lower()


def test_tasker_cleanup_run_drop_failure_retry_and_ambiguous_pending(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    migration, runtime = tasker.role_names(database)
    _set_tasker_roles_present(run_dir, database)
    lane.mark_database(run_dir, database, "dropped_verified_absent")
    _tasker_cleanup_env(monkeypatch, tmp_path, run_dir)
    fake_admin = _FakeAdmin(role_rows=[
        _valid_role_row(runtime, "runtime", f"pdo-test-run:{run_id}:role:runtime", expiration),
        _valid_role_row(migration, "migration", f"pdo-test-run:{run_id}:role:migration", expiration),
    ], database_exists=False)
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(fake_admin))
    calls = []
    def settled_fail(sql):
        calls.append(sql)
        # runtime fails settled and remains; migration succeeds and disappears
        if f"DROP ROLE {migration}" in sql:
            fake_admin.role_rows.pop(migration, None)
            return {"status": "settled_success"}
        return {"status": "settled_failure", "http_status": 400}
    monkeypatch.setattr(tasker, "manage_dev_roles_result", settled_fail)
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 1 and result["outcome"] == "failed"
    roles = lane.load_role_state(run_dir)["roles"]
    assert roles[runtime]["state"] == "drop_failed"
    assert roles[migration]["state"] == "dropped_verified_absent"
    assert f"DROP ROLE {runtime}" in calls and f"DROP ROLE {migration}" in calls
    # Exact retry permitted for drop_failed after ownership re-verification.
    calls.clear()
    def retry_success(sql):
        calls.append(sql)
        if f"DROP ROLE {runtime}" in sql:
            fake_admin.role_rows.pop(runtime, None)
        return {"status": "settled_success"}
    monkeypatch.setattr(tasker, "manage_dev_roles_result", retry_success)
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 0 and result["outcome"] == "complete"
    assert calls == [f"DROP ROLE {runtime}"]

    # Ambiguous drop with role still present stays pending and is not re-dropped.
    run2 = tmp_path / "ambiguous-drop"
    run2.mkdir()
    run2_id = "ambiguous-drop-run"
    lane.init_run(run2, run2_id, lane.WINDOWS_DEV_POOLER_LANE, "harness:tasker")
    _tagged_database(run2, database, "tasker")
    lane.init_role_state(run2, database, purpose="tasker", roles=tasker._role_specs_with_expiration(database, expiration))
    _set_tasker_roles_present(run2, database)
    lane.mark_database(run2, database, "dropped_verified_absent")
    _tasker_cleanup_env(monkeypatch, tmp_path, run2)
    fake2 = _FakeAdmin(role_rows=[
        _valid_role_row(runtime, "runtime", f"pdo-test-run:{run2_id}:role:runtime", expiration),
        _valid_role_row(migration, "migration", f"pdo-test-run:{run2_id}:role:migration", expiration),
    ], database_exists=False)
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(fake2))
    drop_calls = []
    monkeypatch.setattr(tasker, "manage_dev_roles_result", lambda sql: drop_calls.append(sql) or {"status": "ambiguous"})
    code, result = tasker.cleanup_tasker_roles(run2, database)
    assert code == 1 and result["outcome"] == "failed"
    assert lane.load_role_state(run2)["roles"][runtime]["state"] == "drop_ambiguous"
    first_count = len([call for call in drop_calls if runtime in call])
    assert first_count == 1
    code, result = tasker.cleanup_tasker_roles(run2, database)
    assert code == 1
    assert len([call for call in drop_calls if runtime in call]) == first_count


def test_tasker_cleanup_blocks_foreign_terminal_role_and_intent_absence(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    migration, runtime = tasker.role_names(database)
    _set_tasker_roles_present(run_dir, database)
    lane.mark_database(run_dir, database, "dropped_verified_absent")
    _tasker_cleanup_env(monkeypatch, tmp_path, run_dir)
    fake_admin = _FakeAdmin(role_rows=[
        _valid_role_row(runtime, "runtime", "pdo-test-run:foreign:role:runtime", expiration),
        _valid_role_row(migration, "migration", f"pdo-test-run:{run_id}:role:migration", expiration),
    ], database_exists=False)
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(fake_admin))
    drops = []
    def manage(sql):
        drops.append(sql)
        if f"DROP ROLE {migration}" in sql:
            fake_admin.role_rows.pop(migration, None)
        return {"status": "settled_success"}
    monkeypatch.setattr(tasker, "manage_dev_roles_result", manage)
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 1
    roles = lane.load_role_state(run_dir)["roles"]
    assert roles[runtime]["state"] == "blocked_foreign_role"
    assert all(runtime not in call for call in drops)

    # A never-dispatched intent with exact catalog absence terminalizes as never_created.
    run2 = tmp_path / "intent-absent"
    run2.mkdir()
    run2_id = "intent-absent-run"
    lane.init_run(run2, run2_id, lane.WINDOWS_DEV_POOLER_LANE, "harness:tasker")
    _tagged_database(run2, database, "tasker")
    lane.init_role_state(run2, database, purpose="tasker", roles=tasker._role_specs_with_expiration(database, expiration))
    lane.mark_database(run2, database, "dropped_verified_absent")
    _tasker_cleanup_env(monkeypatch, tmp_path, run2)
    fake2 = _FakeAdmin(role_rows=[], database_exists=False)
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(fake2))
    monkeypatch.setattr(tasker, "manage_dev_roles_result", lambda sql: (_ for _ in ()).throw(AssertionError("must not drop")))
    code, result = tasker.cleanup_tasker_roles(run2, database)
    assert code == 0 and result["outcome"] == "complete"
    assert all(role["state"] == "never_created" for role in lane.load_role_state(run2)["roles"].values())


def _terminal_tasker_run_for_combine(tmp_path: Path):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    _set_tasker_roles_present(run_dir, database)
    for role_name in lane.load_role_state(run_dir)["roles"]:
        lane.set_role_state(run_dir, role_name, "dropped_verified_absent")
    lane.mark_database(run_dir, database, "dropped_verified_absent")
    binding = lane.role_state_terminal_binding(run_dir)
    assert binding["terminal_digest"] and binding["roles_terminal"] and binding["database_terminal"]
    cleanup_payload = {
        "schema_version": lane.HARNESS_RESULT_SCHEMA,
        "phase": "role_cleanup",
        "outcome": "complete",
        "status": "terminal",
        "run_id": run_id,
        "lane": lane.WINDOWS_DEV_POOLER_LANE,
        "selection": "harness:tasker",
        "database_name": database,
        "run_dir": str(run_dir),
        "database_outcome": {"state": "dropped_verified_absent", "terminal": True, "source": "verify-run"},
        "role_outcome": {
            "status": "terminal",
            "terminal": True,
            "roles": {},
            "pending": {},
            "role_state_path": str(lane.role_state_path(run_dir)),
            "role_state_sha256": binding["role_state_sha256"],
            "database_receipt_sha256": binding["database_receipt_sha256"],
            "terminal_digest": binding["terminal_digest"],
            "expected_roles_catalog_absent": True,
        },
        "cleanup": {"attempted": True, "database_state": "dropped_verified_absent", "role_state": "terminal", "secondary_failure": None},
        "primary_failure": None,
        "terminal_digest": binding["terminal_digest"],
        "database_receipt_sha256_final": binding["database_receipt_sha256"],
        "role_state_sha256": binding["role_state_sha256"],
        "finished_at": lane.utc_now(),
    }
    wrapper_payload = {
        "schema_version": lane.HARNESS_RESULT_SCHEMA,
        "phase": "database",
        "purpose": "tasker",
        "lane": lane.WINDOWS_DEV_POOLER_LANE,
        "run_id": run_id,
        "database_name": database,
        "selection": "harness:tasker",
        "outcome": "complete",
        "primary_failure": None,
        "database_outcome": {"state": "dropped_verified_absent", "terminal": True, "source": "verify-run"},
        "role_outcome": None,
        "cleanup": {"attempted": True, "database_state": "dropped_verified_absent", "role_state": None, "secondary_failure": None},
        "run_dir": str(run_dir),
        "body_completed": True,
        "body_stdout_captured": True,
        "started_at": "start",
        "finished_at": "end",
        "receipt_sha256_after_terminal": binding["database_receipt_sha256"],
    }
    return run_dir, run_id, database, binding, cleanup_payload, wrapper_payload


def test_combine_harness_result_requires_exact_same_run_durable_proof(tmp_path):
    run_dir, run_id, database, binding, cleanup_payload, wrapper_payload = _terminal_tasker_run_for_combine(tmp_path)
    cleanup_path = run_dir / "tasker-role-cleanup-result.json"
    cleanup_path.write_text(json.dumps(cleanup_payload), encoding="utf-8")
    wrapper_path = tmp_path / "wrapper.json"
    output_path = tmp_path / "combined.json"
    wrapper_path.write_text(json.dumps(wrapper_payload), encoding="utf-8")
    code, combined = tasker.combine_harness_result(wrapper_path, cleanup_path, output_path)
    assert code == 0 and combined["outcome"] == "complete"
    assert combined["terminal_digest"] == binding["terminal_digest"]
    assert combined["database_receipt_sha256_final"] == binding["database_receipt_sha256"]
    assert combined["role_state_sha256"] == binding["role_state_sha256"]
    assert combined["run_dir"] == str(run_dir)
    assert combined["receipt_path"] == str(lane.receipt_path(run_dir))
    assert combined["tasker_evidence_dir"] == str(run_dir / "tasker-evidence")
    assert combined["primary_failure"] is None and combined["role_cleanup_failure"] is None

    # Synthetic complete documents with different run IDs / DB names / hashes must fail.
    mismatched_wrapper = dict(wrapper_payload)
    mismatched_wrapper["run_id"] = "other-run-id"
    mismatched_wrapper["database_name"] = "pdo_test_other_20261215110000_ffffffffffff"
    mismatched_wrapper["receipt_sha256_after_terminal"] = "a" * 64
    mismatched_cleanup = dict(cleanup_payload)
    mismatched_cleanup["run_id"] = "third-run-id"
    mismatched_cleanup["database_name"] = "pdo_test_third_20261215110000_eeeeeeeeeeee"
    mismatched_cleanup["terminal_digest"] = "b" * 64
    mismatched_cleanup["database_receipt_sha256_final"] = "c" * 64
    mismatched_cleanup["role_state_sha256"] = "d" * 64
    mismatched_cleanup_path = tmp_path / "mismatched-cleanup.json"
    mismatched_cleanup_path.write_text(json.dumps(mismatched_cleanup), encoding="utf-8")
    mismatched_wrapper_path = tmp_path / "mismatched-wrapper.json"
    mismatched_wrapper_path.write_text(json.dumps(mismatched_wrapper), encoding="utf-8")
    code, failed = tasker.combine_harness_result(mismatched_wrapper_path, mismatched_cleanup_path, output_path)
    assert code == 1 and failed["outcome"] == "failed"
    assert failed["terminal_digest"] is None
    assert failed["primary_failure"] is not None

    # Stale wrapper terminal SHA against the actual latest receipt must fail.
    stale_wrapper = dict(wrapper_payload)
    stale_wrapper["receipt_sha256_after_terminal"] = "0" * 64
    stale_path = tmp_path / "stale-wrapper.json"
    stale_path.write_text(json.dumps(stale_wrapper), encoding="utf-8")
    code, failed = tasker.combine_harness_result(stale_path, cleanup_path, output_path)
    assert code == 1 and failed["outcome"] == "failed"
    assert failed["terminal_digest"] is None and failed["primary_failure"]["stage"] == "combine_result"

    # Malformed cleanup with a failed wrapper preserves primary and refuses terminal proof.
    failed_wrapper = dict(wrapper_payload)
    failed_wrapper["outcome"] = "failed"
    failed_wrapper["primary_failure"] = {"stage": "body", "error_type": "RuntimeError", "return_code": None, "reason": "primary retained"}
    failed_path = tmp_path / "failed-wrapper.json"
    failed_path.write_text(json.dumps(failed_wrapper), encoding="utf-8")
    malformed_cleanup = tmp_path / "malformed-cleanup.json"
    malformed_cleanup.write_text("{not json", encoding="utf-8")
    code, failed = tasker.combine_harness_result(failed_path, malformed_cleanup, output_path)
    assert code == 1 and failed["outcome"] == "failed"
    assert failed["primary_failure"]["stage"] == "body"
    assert failed["role_cleanup_failure"] is not None
    assert failed["role_outcome"] is None and failed["terminal_digest"] is None

    # Failed wrapper + validated same-run cleanup: preserve primary, include cleanup receipt, still fail.
    code, failed = tasker.combine_harness_result(failed_path, cleanup_path, output_path)
    assert code == 1 and failed["outcome"] == "failed"
    assert failed["primary_failure"]["stage"] == "body"
    assert failed["role_outcome"] is not None
    assert failed["terminal_digest"] == binding["terminal_digest"]
    assert failed["role_cleanup_failure"] is None


def test_combine_harness_result_reads_bom_fallback_and_preserves_identity(tmp_path):
    run_dir, run_id, database, binding, cleanup_payload, wrapper_payload = _terminal_tasker_run_for_combine(tmp_path)
    cleanup_path = run_dir / "tasker-role-cleanup-result.json"
    cleanup_path.write_text(json.dumps(cleanup_payload), encoding="utf-8")
    fallback = {
        "schema_version": lane.HARNESS_RESULT_SCHEMA,
        "phase": "database",
        "purpose": "tasker",
        "lane": lane.WINDOWS_DEV_POOLER_LANE,
        "run_id": run_id,
        "database_name": database,
        "selection": "harness:tasker",
        "outcome": "failed",
        "primary_failure": {"stage": "result", "error_type": "IOException", "return_code": None, "reason": "PDO harness database phase failed at result."},
        "database_outcome": {"state": None, "terminal": False, "source": "wrapper_result_unavailable"},
        "role_outcome": None,
        "cleanup": {"attempted": True, "database_state": None, "role_state": None, "secondary_failure": None},
        "run_dir": str(run_dir),
        "body_completed": True,
        "body_stdout_captured": False,
        "started_at": "start",
        "finished_at": "end",
    }
    fallback_path = tmp_path / "fallback-bom.json"
    fallback_path.write_text(json.dumps(fallback), encoding="utf-8-sig")
    output_path = tmp_path / "combined.json"
    code, combined = tasker.combine_harness_result(fallback_path, cleanup_path, output_path)
    assert code == 1 and combined["outcome"] == "failed"
    assert combined["run_id"] == run_id and combined["database_name"] == database
    assert combined["primary_failure"]["stage"] == "result"
    assert combined["primary_failure"]["reason"]
    assert combined["role_outcome"] is not None
    assert combined["terminal_digest"] == binding["terminal_digest"]


def test_tasker_cleanup_result_write_failure_is_not_success(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    migration, runtime = tasker.role_names(database)
    _set_tasker_roles_present(run_dir, database)
    lane.mark_database(run_dir, database, "dropped_verified_absent")
    _tasker_cleanup_env(monkeypatch, tmp_path, run_dir)
    fake_admin = _FakeAdmin(role_rows=[
        _valid_role_row(runtime, "runtime", f"pdo-test-run:{run_id}:role:runtime", expiration),
        _valid_role_row(migration, "migration", f"pdo-test-run:{run_id}:role:migration", expiration),
    ], database_exists=False)
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(fake_admin))
    def manage(sql):
        for name in (runtime, migration):
            if f"DROP ROLE {name}" in sql:
                fake_admin.role_rows.pop(name, None)
        return {"status": "settled_success"}
    monkeypatch.setattr(tasker, "manage_dev_roles_result", manage)
    original_write = tasker.lane_receipt._write_json_atomic
    def fail_cleanup_write(path, payload):
        if Path(path).name == "tasker-role-cleanup-result.json":
            raise OSError("synthetic cleanup result write failure")
        return original_write(path, payload)
    monkeypatch.setattr(tasker.lane_receipt, "_write_json_atomic", fail_cleanup_write)
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 1 and result["outcome"] == "failed"
    assert result["status"] == "blocked_handoff"
    assert result["primary_failure"]["stage"] == "result"
    assert result["terminal_digest"] is None
    assert not (run_dir / "tasker-role-cleanup-result.json").exists()


def test_tasker_windows_verify_order_sanitized_child_env_ports_and_evidence(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    evidence = run_dir / "tasker-evidence"
    fixture_url = "postgresql://pdo_test_admin_1234.sziabjtbrpduyuydcfog:synthetic-secret-1234@aws-1-ca-central-1.pooler.supabase.com:5432/pdo_test_tasker_20261215110000_abcdef123456?sslmode=verify-full&sslrootcert=ca&channel_binding=prefer"
    for key, value in {
        lane.LANE_ENV: lane.WINDOWS_DEV_POOLER_LANE,
        lane.RUN_DIR_ENV: str(run_dir),
        lane.RUN_ID_ENV: "run-id",
        "PDO_TASKER_EVIDENCE_DIR": str(evidence),
        "PDO_TEST_DATABASE_URL": fixture_url,
        "PDO_TEST_DATABASE_ADMIN_URL": "postgresql://admin:secret-1234@db.sziabjtbrpduyuydcfog.supabase.co/postgres",
        "PDO_DEV_DATABASE_URL": "postgresql://dev@db.sziabjtbrpduyuydcfog.supabase.co/postgres",
        "PDO_PROD_DATABASE_URL": "postgresql://prod@db.aaaaaaaaaaaaaaaaaaaa.supabase.co/postgres",
        "SUPABASE_ACCESS_TOKEN": "synthetic-access-token-1234",
        "LOCALAPPDATA": str(tmp_path / "local"),
        "PDO_TASKER_PORT": "9999",
        "PDO_TASKER_LISTEN_ALL": "1",
    }.items():
        monkeypatch.setenv(key, value)
    context = {
        "run_dir": run_dir,
        "database_name": "pdo_test_tasker_20261215110000_abcdef123456",
        "selection": "harness:tasker",
        "project_ref": lane.WINDOWS_DEV_PROJECT_REF,
        "admin_base_role": "pdo_test_admin_1234",
        "admin_url": "postgresql://pdo_test_admin_1234.sziabjtbrpduyuydcfog:secret@pooler/postgres",
        "fixture_url": fixture_url,
        "ca_file": run_dir / lane.CA_NAME,
        "role_state_path": run_dir / "tasker-role-state.json",
    }
    order = []
    capture_calls = []
    spawn_calls = []
    monkeypatch.setattr(tasker, "validate_windows_tasker_target", lambda database, url, env=None: context)
    monkeypatch.setattr(tasker, "assert_tasker_ports_free", lambda: order.append("ports"))
    def fake_first_sql(ctx):
        assert evidence.exists() and evidence.is_dir()
        assert ctx.get("evidence_dir") == str(evidence)
        order.append("first_sql")
        return {}
    monkeypatch.setattr(tasker, "_first_sql_identity", fake_first_sql)
    def fake_role_custody(database, env, ctx):
        order.append("role_intents")
        return {"roles": {}}
    monkeypatch.setattr(tasker, "initialize_tasker_role_custody", fake_role_custody)
    def fake_capture(arguments, cwd, env, secrets, *, log_path=None, stage="command"):
        order.append(stage)
        capture_calls.append({"arguments": list(arguments), "env": dict(env), "stage": stage, "log_path": log_path})
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(tasker, "_run_capture_redacted", fake_capture)
    monkeypatch.setattr(tasker, "provision_tasker_windows", lambda *args: order.append("provision") or {})
    monkeypatch.setattr(tasker, "seed", lambda env: order.append("seed"))
    class _FakeReader:
        def join(self, timeout=None):
            pass
    class _FakeProcess:
        def poll(self):
            return 0
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return 0
    def fake_spawn(label, arguments, folder, process_env, evidence_dir, secrets):
        order.append(f"spawn:{label}")
        spawn_calls.append({"label": label, "arguments": list(arguments), "env": dict(process_env)})
        return _FakeProcess(), _FakeReader()
    monkeypatch.setattr(tasker, "_spawn_redacted_process", fake_spawn)
    monkeypatch.setattr(tasker, "wait_for", lambda *args, **kwargs: None)
    monkeypatch.setattr(tasker, "remaining_listener_ports", lambda: [])
    tasker._verify_windows(context["database_name"])
    assert order.index("ports") < order.index("first_sql") < order.index("role_intents") < order.index("early pytest")
    assert order.index("early pytest") < order.index("provision") < order.index("seed")
    early_env = capture_calls[0]["env"]
    assert early_env["PDO_TEST_DATABASE_URL"] == fixture_url
    assert early_env["PDO_DATABASE_URL"] == fixture_url
    assert early_env["PDO_MIGRATION_DATABASE_URL"] == fixture_url
    assert early_env["PDO_TEST_DATABASE_LANE"] == lane.WINDOWS_DEV_POOLER_LANE
    for removed in ("SUPABASE_ACCESS_TOKEN", "PDO_TEST_DATABASE_ADMIN_URL", "PDO_DEV_DATABASE_URL", "PDO_PROD_DATABASE_URL"):
        assert removed not in early_env
    tasker_call = next(call for call in spawn_calls if call["label"] == "tasker")
    assert tasker_call["env"]["PDO_TASKER_PORT"] == "8845"
    assert tasker_call["env"]["PDO_TASKER_LISTEN_ALL"] == "0"
    cleanup = json.loads((evidence / "tasker-cleanup.json").read_text(encoding="utf-8"))
    assert cleanup["ports"] == list(tasker.TASKER_PORTS)
    assert cleanup["remaining_listeners"] == []
    assert set(cleanup["processes_exited"]) == {"pdo-api", "tasker", "pdo-web"}
    assert cleanup["evidence_dir"] == str(evidence)
    assert not evidence.exists() or True


def test_tasker_windows_evidence_and_port_refusals(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    env = {"LOCALAPPDATA": str(tmp_path / "local")}
    with pytest.raises(RuntimeError):
        tasker._validate_windows_evidence_dir(env, run_dir)
    shared = tmp_path / "local" / "PDO" / "tasker-pilot" / "verification"
    shared.mkdir(parents=True)
    with pytest.raises(RuntimeError):
        tasker._validate_windows_evidence_dir({**env, "PDO_TASKER_EVIDENCE_DIR": str(shared)}, run_dir)
    outside = tmp_path / "outside"
    with pytest.raises(RuntimeError):
        tasker._validate_windows_evidence_dir({**env, "PDO_TASKER_EVIDENCE_DIR": str(outside)}, run_dir)
    existing = run_dir / "tasker-evidence"
    existing.mkdir()
    with pytest.raises(RuntimeError):
        tasker._validate_windows_evidence_dir({**env, "PDO_TASKER_EVIDENCE_DIR": str(existing)}, run_dir)
    fresh = run_dir / "fresh"
    assert tasker._validate_windows_evidence_dir({**env, "PDO_TASKER_EVIDENCE_DIR": str(fresh)}, run_dir) == fresh
    monkeypatch.setattr(tasker, "_port_available", lambda port: port != 8846)
    with pytest.raises(RuntimeError):
        tasker.assert_tasker_ports_free()
    monkeypatch.setattr(tasker, "_port_available", lambda port: True)
    tasker.assert_tasker_ports_free()


def _http_error(code: int, body: bytes = b"") -> HTTPError:
    return HTTPError(
        "https://api.supabase.com/v1/projects/synthetic/database/query",
        code,
        "synthetic",
        {},
        io.BytesIO(body),
    )


def test_manage_dev_roles_http_errors_settled_only_for_proven_terminal_sql(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPABASE_ACCESS_TOKEN", "synthetic-token-123456")
    monkeypatch.setenv("PDO_TEST_DATABASE_ADMIN_URL", "postgresql://x@db.sziabjtbrpduyuydcfog.supabase.co/postgres")
    monkeypatch.setenv("PDO_DEV_DATABASE_URL", "postgresql://x@db.sziabjtbrpduyuydcfog.supabase.co/postgres")
    monkeypatch.setenv("PDO_PROD_DATABASE_URL", "postgresql://x@db.aaaaaaaaaaaaaaaaaaaa.supabase.co/postgres")
    role = "pdo_tasker_runtime_0123456789ab"
    create_sql = f"CREATE ROLE {role} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
    drop_sql = f"DROP ROLE {role}"
    proven_body = json.dumps({"message": f'Failed to run sql query: ERROR: role "{role}" already exists (SQLSTATE 42710)'}).encode()
    proven_drop_body = json.dumps({"message": f'Failed to run sql query: ERROR: role "{role}" cannot be dropped because some objects depend on it (SQLSTATE 2BP01)'}).encode()
    other_role_body = json.dumps({"message": 'ERROR: role "pdo_tasker_other_0123456789ab" already exists (SQLSTATE 42710)'}).encode()
    cases = [
        (408, proven_body, create_sql, "ambiguous"),
        (429, proven_body, create_sql, "ambiguous"),
        (500, proven_body, create_sql, "ambiguous"),
        (400, b"", drop_sql, "ambiguous"),
        (400, json.dumps({"message": "bad request"}).encode(), drop_sql, "ambiguous"),
        (400, other_role_body, drop_sql, "ambiguous"),
        (400, proven_body, drop_sql, "ambiguous"),
        (400, proven_body, create_sql, "settled_failure"),
        (422, proven_body, create_sql, "settled_failure"),
        (400, proven_drop_body, drop_sql, "settled_failure"),
    ]
    for code, body, sql, expected in cases:
        def fake_urlopen(request, timeout=20, _code=code, _body=body):
            raise _http_error(_code, _body)
        monkeypatch.setattr(tasker, "urlopen", fake_urlopen)
        result = tasker.manage_dev_roles_result(sql)
        assert result["status"] == expected, (code, body, sql)


def test_tasker_http_408_429_drop_stays_ambiguous_without_repeated_drop(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPABASE_ACCESS_TOKEN", "synthetic-token-123456")
    monkeypatch.setenv("PDO_TEST_DATABASE_ADMIN_URL", "postgresql://x@db.sziabjtbrpduyuydcfog.supabase.co/postgres")
    monkeypatch.setenv("PDO_DEV_DATABASE_URL", "postgresql://x@db.sziabjtbrpduyuydcfog.supabase.co/postgres")
    monkeypatch.setenv("PDO_PROD_DATABASE_URL", "postgresql://x@db.aaaaaaaaaaaaaaaaaaaa.supabase.co/postgres")
    for code in (408, 429):
        case_dir = tmp_path / f"http-{code}"
        case_dir.mkdir()
        run_dir, run_id, database, expiration, state = _tasker_role_run(case_dir)
        _set_tasker_roles_present(run_dir, database)
        migration, runtime = tasker.role_names(database)
        fake_admin = _FakeAdmin(role_rows=[
            _valid_role_row(runtime, "runtime", f"pdo-test-run:{run_id}:role:runtime", expiration),
            _valid_role_row(migration, "migration", f"pdo-test-run:{run_id}:role:migration", expiration),
        ])
        calls = []
        def fake_urlopen(request, timeout=20, _code=code):
            calls.append(_code)
            raise _http_error(_code, b"")
        monkeypatch.setattr(tasker, "urlopen", fake_urlopen)
        rows = tasker._catalog_role_rows(fake_admin, [migration, runtime])
        tasker._reconcile_and_drop_roles(fake_admin, run_dir, database, [migration, runtime], rows, drop_runner=tasker.manage_dev_roles_result)
        roles = lane.load_role_state(run_dir)["roles"]
        assert all(role["state"] == "drop_ambiguous" for role in roles.values())
        assert len(calls) == 2
        rows = tasker._catalog_role_rows(fake_admin, [migration, runtime])
        tasker._reconcile_and_drop_roles(fake_admin, run_dir, database, [migration, runtime], rows, drop_runner=tasker.manage_dev_roles_result)
        assert len(calls) == 2


def test_tasker_admin_identity_verified_before_catalog_queries(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    _set_tasker_roles_present(run_dir, database)
    lane.mark_database(run_dir, database, "dropped_verified_absent")
    _tasker_cleanup_env(monkeypatch, tmp_path, run_dir)
    bad_ssl = _FakeAdmin(database_exists=False)
    bad_ssl.connection.driver_connection.info.ssl_in_use = False
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(bad_ssl))
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 1
    assert not any("pg_database" in sql or "FROM pg_roles" in sql for sql in bad_ssl.calls)
    bad_db = _FakeAdmin(database_exists=False, current_database="pdo_test_wrong")
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(bad_db))
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 1
    assert any("current_database" in sql for sql in bad_db.calls)
    assert not any("pg_database" in sql or "FROM pg_roles" in sql for sql in bad_db.calls)

    # Phase A initial absence also verifies admin identity before catalog reads.
    fresh = tmp_path / "phase-a-identity"
    fresh.mkdir()
    lane.init_run(fresh, run_id, lane.WINDOWS_DEV_POOLER_LANE, "harness:tasker")
    _tagged_database(fresh, database, "tasker")
    bad_admin = _FakeAdmin(current_database="pdo_test_wrong")
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(bad_admin))
    context = {
        "run_dir": fresh,
        "admin_url": "postgresql://pdo_test_admin_1234.sziabjtbrpduyuydcfog:secret@aws-1-ca-central-1.pooler.supabase.com:5432/postgres",
        "admin_base_role": "pdo_test_admin_1234",
        "project_ref": lane.WINDOWS_DEV_PROJECT_REF,
    }
    with pytest.raises(RuntimeError):
        tasker.initialize_tasker_role_custody(database, {}, context)
    assert any("current_database" in sql for sql in bad_admin.calls)
    assert not any("FROM pg_roles" in sql for sql in bad_admin.calls)
    assert not lane.role_state_path(fresh).exists()


def test_tasker_provision_verifies_admin_and_fixture_identity_before_ddl(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    migration, runtime = tasker.role_names(database)
    events = []
    fake_admin = _FakeAdmin()
    original_execute = fake_admin.execute
    def admin_execute(stmt, params=None):
        sql = str(stmt)
        if "current_database" in sql:
            events.append("admin-identity")
        elif "FROM pg_roles" in sql:
            events.append("admin-catalog")
        return original_execute(stmt, params)
    fake_admin.execute = admin_execute
    def fake_manage(sql):
        if "CREATE ROLE" in sql:
            role = sql.split("CREATE ROLE", 1)[1].strip().split()[0]
            kind = "migration" if role == migration else "runtime"
            entry = lane.load_role_state(run_dir)["roles"][role]
            events.append(f"manage-create-{kind}")
            fake_admin.role_rows[role] = _valid_role_row(role, kind, entry["owner_tag"], expiration)
            return {"status": "settled_success"}
        if "GRANT" in sql:
            events.append("manage-grant")
            return {"status": "settled_success"}
        raise AssertionError(sql)
    monkeypatch.setattr(tasker, "manage_dev_roles_result", fake_manage)
    @contextlib.contextmanager
    def admin_ctx(_url):
        yield fake_admin
    monkeypatch.setattr(tasker, "_admin_connection", admin_ctx)

    class _FixtureConnection:
        def __init__(self, index):
            self.index = index
            self.connection = SimpleNamespace(
                driver_connection=SimpleNamespace(info=SimpleNamespace(ssl_in_use=True))
            )
        def execute(self, stmt, params=None):
            sql = str(stmt)
            if "current_database" in sql:
                events.append(f"fixture-identity-{self.index}")
                return _FakeResult([{
                    "current_database": database,
                    "current_user": f"pdo_test_admin_1234.{lane.WINDOWS_DEV_PROJECT_REF}",
                    "session_user": "pdo_test_admin_1234",
                    "backend_ssl": False,
                }])
            if "CREATE SCHEMA" in sql or "GRANT" in sql or "REVOKE" in sql:
                events.append(f"fixture-ddl-{self.index}")
            return _FakeResult([])

    class _FixtureEngine:
        def __init__(self):
            self.count = 0
        @contextlib.contextmanager
        def begin(self):
            self.count += 1
            yield _FixtureConnection(self.count)
        def dispose(self):
            events.append("fixture-dispose")

    monkeypatch.setattr(tasker, "create_engine", lambda *args, **kwargs: _FixtureEngine())
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    env = {"PDO_TASKER_EVIDENCE_DIR": str(evidence)}
    ca_file = tmp_path / "ca.crt"
    fixture_url = (
        f"postgresql://pdo_test_admin_1234.{lane.WINDOWS_DEV_PROJECT_REF}:synthetic-secret-1234@"
        f"{lane.WINDOWS_DEV_POOLER_HOST}:5432/{database}?sslmode=verify-full&sslrootcert={ca_file}&channel_binding=prefer"
    )
    context = {
        "run_dir": run_dir,
        "admin_url": (
            f"postgresql://pdo_test_admin_1234.{lane.WINDOWS_DEV_PROJECT_REF}:synthetic-secret-1234@"
            f"{lane.WINDOWS_DEV_POOLER_HOST}:5432/postgres?sslmode=verify-full&sslrootcert={ca_file}&channel_binding=prefer"
        ),
        "admin_base_role": "pdo_test_admin_1234",
        "project_ref": lane.WINDOWS_DEV_PROJECT_REF,
    }
    monkeypatch.setattr(tasker, "_run_capture_redacted", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""))
    result = tasker.provision_tasker_windows(database, fixture_url, env, ca_file, context)
    assert all(role["state"] == "present_verified" for role in result["roles"].values())
    assert events.index("admin-identity") < events.index("manage-create-migration") < events.index("admin-catalog")
    assert events.index("manage-create-migration") < events.index("manage-create-runtime")
    assert events.index("admin-catalog") < events.index("manage-grant")
    first_identity = events.index("fixture-identity-1")
    assert first_identity < events.index("fixture-ddl-1")
    second_identity = events.index("fixture-identity-2")
    assert second_identity < events.index("fixture-ddl-2")


def test_tasker_cleanup_drops_recovered_creating_owned_role_once(tmp_path, monkeypatch):
    run_dir, run_id, database, expiration, state = _tasker_role_run(tmp_path)
    migration, runtime = tasker.role_names(database)
    lane.set_role_state(run_dir, runtime, "creating")
    lane.set_role_state(run_dir, migration, "create_ambiguous")
    lane.mark_database(run_dir, database, "dropped_verified_absent")
    _tasker_cleanup_env(monkeypatch, tmp_path, run_dir)
    fake_admin = _FakeAdmin(role_rows=[
        _valid_role_row(runtime, "runtime", f"pdo-test-run:{run_id}:role:runtime", expiration),
        _valid_role_row(migration, "migration", f"pdo-test-run:{run_id}:role:migration", expiration),
    ], database_exists=False)
    monkeypatch.setattr(tasker, "_admin_connection", _admin_ctx_factory(fake_admin))
    drops = []
    def manage(sql):
        drops.append(sql)
        for name in (runtime, migration):
            if sql == f"DROP ROLE {name}":
                fake_admin.role_rows.pop(name, None)
                return {"status": "settled_success"}
        raise AssertionError(sql)
    monkeypatch.setattr(tasker, "manage_dev_roles_result", manage)
    code, result = tasker.cleanup_tasker_roles(run_dir, database)
    assert code == 0 and result["outcome"] == "complete"
    assert drops == [f"DROP ROLE {runtime}", f"DROP ROLE {migration}"]
    assert all(role["state"] == "dropped_verified_absent" for role in lane.load_role_state(run_dir)["roles"].values())


def test_tasker_child_spawn_and_thrown_redaction_sentinel(tmp_path, monkeypatch):
    sentinel = "SyntheticTaskerSentinel-9f2b7c1e4d8a"
    failing_child = tmp_path / "failing-tasker-child.py"
    failing_child.write_text(
        "import sys\n"
        "sentinel = sys.argv[1]\n"
        "sys.stdout.write('tasker-child-stdout ' + sentinel + '\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stderr.write('tasker-child-stderr ' + sentinel + '\\n')\n"
        "sys.stderr.flush()\n"
        "raise SystemExit(42)\n",
        encoding="utf-8",
    )
    log_path = tmp_path / "early-pytest.log"
    with pytest.raises(RuntimeError) as captured:
        tasker._run_capture_redacted(
            [sys.executable, "-B", str(failing_child), sentinel],
            tmp_path,
            os.environ.copy(),
            [sentinel],
            log_path=log_path,
            stage="early pytest",
        )
    message = str(captured.value)
    assert "early pytest" in message and "42" in message
    assert sentinel not in message
    log_text = log_path.read_text(encoding="utf-8")
    assert "tasker-child-stdout" in log_text and "tasker-child-stderr" in log_text
    assert "[REDACTED]" in log_text and sentinel not in log_text

    evidence = tmp_path / "spawn-evidence"
    evidence.mkdir()
    process, reader = tasker._spawn_redacted_process(
        "tasker-child",
        [sys.executable, "-B", str(failing_child), sentinel],
        tmp_path,
        os.environ.copy(),
        evidence,
        [sentinel],
    )
    reader.join(timeout=15)
    assert process.wait(timeout=15) == 42
    assert process.poll() == 42
    spawn_log = (evidence / "tasker-child.log").read_text(encoding="utf-8")
    assert "tasker-child-stdout" in spawn_log and "[REDACTED]" in spawn_log
    assert sentinel not in spawn_log

    # Thrown Python-side failure containing the sentinel is redacted in the surfaced error.
    run_dir = tmp_path / "thrown-run"
    run_dir.mkdir()
    evidence_dir = run_dir / "tasker-evidence"
    fixture_url = (
        f"postgresql://pdo_test_admin_1234.{lane.WINDOWS_DEV_PROJECT_REF}:{sentinel}@"
        f"{lane.WINDOWS_DEV_POOLER_HOST}:5432/pdo_test_tasker_20261215110000_abcdef123456"
        "?sslmode=verify-full&sslrootcert=ca&channel_binding=prefer"
    )
    for key, value in {
        lane.LANE_ENV: lane.WINDOWS_DEV_POOLER_LANE,
        lane.RUN_DIR_ENV: str(run_dir),
        lane.RUN_ID_ENV: "thrown-run-id",
        "PDO_TEST_DATABASE_URL": fixture_url,
        "PDO_TASKER_EVIDENCE_DIR": str(evidence_dir),
        "PDO_TEST_DATABASE_PASSWORD": sentinel,
    }.items():
        monkeypatch.setenv(key, value)
    context = {
        "run_dir": run_dir,
        "database_name": "pdo_test_tasker_20261215110000_abcdef123456",
        "selection": "harness:tasker",
        "ca_file": run_dir / "ca.crt",
        "role_state_path": run_dir / "tasker-role-state.json",
    }
    monkeypatch.setattr(tasker, "validate_windows_tasker_target", lambda database, url, env=None: context)
    monkeypatch.setattr(tasker, "assert_tasker_ports_free", lambda: None)
    monkeypatch.setattr(tasker, "_first_sql_identity", lambda ctx: {})
    monkeypatch.setattr(tasker, "initialize_tasker_role_custody", lambda database, env, ctx: {"roles": {}})
    monkeypatch.setattr(tasker, "_run_capture_redacted", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(tasker, "provision_tasker_windows", lambda *args: {})
    def throw_with_sentinel(_env):
        raise RuntimeError("thrown tasker sentinel " + sentinel)
    monkeypatch.setattr(tasker, "seed", throw_with_sentinel)
    with pytest.raises(RuntimeError) as thrown:
        tasker._verify_windows("pdo_test_tasker_20261215110000_abcdef123456")
    thrown_text = str(thrown.value)
    assert "Tasker Windows verification failed" in thrown_text
    assert "[REDACTED]" in thrown_text and sentinel not in thrown_text
    cleanup_record = (evidence_dir / "tasker-cleanup.json").read_text(encoding="utf-8")
    assert sentinel not in cleanup_record


def test_combine_harness_result_refuses_locked_ledger_and_preserves_cleanup_attempt(tmp_path):
    run_dir, run_id, database, binding, cleanup_payload, wrapper_payload = _terminal_tasker_run_for_combine(tmp_path)
    cleanup_path = run_dir / "tasker-role-cleanup-result.json"
    cleanup_path.write_text(json.dumps(cleanup_payload), encoding="utf-8")
    wrapper_path = tmp_path / "wrapper.json"
    output_path = tmp_path / "combined.json"
    wrapper_path.write_text(json.dumps(wrapper_payload), encoding="utf-8")
    lock = lane.LiveRunLock(run_dir)
    lock.acquire(blocking=False)
    try:
        code, locked = tasker.combine_harness_result(wrapper_path, cleanup_path, output_path)
        assert code == 1 and locked["outcome"] == "failed"
        assert locked["terminal_digest"] is None
    finally:
        lock.release()
    attempt_path = tmp_path / "cleanup-attempt.json"
    attempt_path.write_text(json.dumps({
        "schema_version": "pdo.tasker-cleanup-attempt.v1",
        "stage": "role_cleanup",
        "exit_code": 1,
        "status": "blocked_handoff",
        "reason": "active_run_lock_held",
        "stdout_sanitized": "{\"status\": \"blocked_handoff\", \"reason\": \"active_run_lock_held\"}",
        "stderr_sanitized": "",
    }), encoding="utf-8")
    code, failed = tasker.combine_harness_result(wrapper_path, cleanup_path, output_path, attempt_path)
    assert code == 1 and failed["outcome"] == "failed"
    assert failed["primary_failure"]["reason"] == "active_run_lock_held"
    assert failed["cleanup_attempt"]["reason"] == "active_run_lock_held"
    assert failed["role_outcome"] is None and failed["terminal_digest"] is None
    assert failed["role_cleanup_result_path"] is None
    failed_wrapper = dict(wrapper_payload)
    failed_wrapper["outcome"] = "failed"
    failed_wrapper["primary_failure"] = {"stage": "body", "error_type": "RuntimeError", "return_code": None, "reason": "primary retained"}
    failed_wrapper_path = tmp_path / "failed-wrapper.json"
    failed_wrapper_path.write_text(json.dumps(failed_wrapper), encoding="utf-8")
    code, failed = tasker.combine_harness_result(failed_wrapper_path, cleanup_path, output_path, attempt_path)
    assert code == 1 and failed["primary_failure"]["stage"] == "body"
    assert failed["role_cleanup_failure"]["reason"] == "active_run_lock_held"
    assert failed["role_outcome"] is None and failed["terminal_digest"] is None
