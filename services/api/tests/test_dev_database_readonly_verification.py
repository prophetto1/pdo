"""Focused synthetic tests for the PDO Dev read-only verification path.

No live database, vault, credential, listener, daemon, or normal API startup is
exercised here. The TLS fixture tests use only temporary local certificates and
a loopback TLS listener with a dummy credential.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import ssl
import struct
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlencode

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import database as database_module  # noqa: E402
from app import dev_database_readonly_verification as verification  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402


DUMMY_PASSWORD = "not-a-real-password-fixture"
PRODUCTION_CA_FINGERPRINT = verification.PINNED_SUPABASE_CA_FINGERPRINT256


@pytest.fixture(scope="module")
def generated_verifier_ca(tmp_path_factory):
    from cryptography.hazmat.primitives import hashes

    local_app_data = tmp_path_factory.mktemp("verifier-ca")
    _, certificate, pem = _make_ca()
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("LOCALAPPDATA", str(local_app_data))
        certificate_path = verification.pinned_supabase_ca_path()
    certificate_path.parent.mkdir(parents=True)
    certificate_path.write_bytes(pem)
    return local_app_data, hashlib.sha256(pem).hexdigest(), certificate.fingerprint(hashes.SHA256()).hex()


@pytest.fixture(autouse=True)
def use_generated_verifier_ca(monkeypatch, generated_verifier_ca):
    local_app_data, file_sha256, fingerprint = generated_verifier_ca
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.setattr(verification, "PINNED_SUPABASE_CA_FILE_SHA256", file_sha256)
    monkeypatch.setattr(verification, "PINNED_SUPABASE_CA_FINGERPRINT256", fingerprint)


def _canonical_url(ca_path: Path | None = None, *, password: str = DUMMY_PASSWORD) -> str:
    ca = ca_path or verification.pinned_supabase_ca_path()
    query = urlencode(
        {
            "sslmode": "verify-full",
            "sslrootcert": str(ca),
            "channel_binding": "prefer",
        },
        quote_via=quote,
    )
    return (
        f"postgresql://{verification.EXPECTED_QUALIFIED_ROLE}:{quote(password, safe='')}"
        f"@{verification.EXPECTED_POOLER_HOST}:5432/postgres?{query}"
    )


def _valid_env(tmp_path: Path, **overrides):
    env = {
        verification.ENV_VAR: str(tmp_path / "readonly-receipt.json"),
        "PDO_DATABASE_MODE": "postgres",
        "PDO_DATABASE_URL": _canonical_url(),
    }
    env.update(overrides)
    return env


def _write_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class _FakeResult:
    def __init__(self, *, scalar_value=None, mapping_row=None, scalar_list=None):
        self._scalar = scalar_value
        self._mapping_row = mapping_row
        self._scalar_list = scalar_list

    def scalar(self):
        return self._scalar

    def mappings(self):
        return self

    def first(self):
        return self._mapping_row

    def scalars(self):
        return self

    def all(self):
        return list(self._scalar_list or [])


class _FakeConnection:
    def __init__(
        self,
        *,
        ssl_in_use=True,
        readonly="on",
        database="postgres",
        current_user=f"{verification.EXPECTED_ROLE}.{verification.PROJECT_REF}",
        session_user=verification.EXPECTED_ROLE,
        count=4,
        code_heads=None,
        fail_query_containing=None,
    ):
        self.connection = SimpleNamespace(
            driver_connection=SimpleNamespace(info=SimpleNamespace(ssl_in_use=ssl_in_use))
        )
        self.readonly = readonly
        self.database = database
        self.current_user = current_user
        self.session_user = session_user
        self.count = count
        self.code_heads = code_heads or []
        self.fail_query_containing = fail_query_containing
        self.executed: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, statement):
        sql = str(statement)
        self.executed.append(sql)
        if self.fail_query_containing and self.fail_query_containing in sql:
            raise RuntimeError(f"raw driver detail {DUMMY_PASSWORD}")
        if "SHOW transaction_read_only" in sql:
            return _FakeResult(scalar_value=self.readonly)
        if "SELECT current_database(), current_user, session_user" in sql:
            if self.database is None:
                return _FakeResult(mapping_row=None)
            return _FakeResult(
                mapping_row={
                    "current_database": self.database,
                    "current_user": self.current_user,
                    "session_user": self.session_user,
                }
            )
        if "SELECT count(*) FROM organizations" in sql:
            return _FakeResult(scalar_value=self.count)
        if "pdo_alembic_version" in sql:
            return _FakeResult(scalar_list=self.code_heads)
        raise AssertionError(f"unexpected SQL: {sql}")


class _FakeCursor:
    def __init__(self, row=("on",), *, raise_on_execute: Exception | None = None):
        self.row = row
        self.raise_on_execute = raise_on_execute
        self.statements: list[str] = []
        self.closed = False

    def execute(self, statement):
        self.statements.append(statement)
        if self.raise_on_execute is not None:
            raise self.raise_on_execute

    def fetchone(self):
        return self.row

    def close(self):
        self.closed = True


class _FakeDbapiConnection:
    def __init__(self, readonly_value=False, row=("on",), *, set_session_error=None, cursor_error=None):
        self.readonly = readonly_value
        self.row = row
        self.set_session_error = set_session_error
        self.cursor_error = cursor_error
        self.calls: list[tuple] = []
        self.cursors: list[_FakeCursor] = []

    def set_session(self, **kwargs):
        self.calls.append(("set_session", kwargs))
        if self.set_session_error is not None:
            raise self.set_session_error
        self.readonly = kwargs.get("readonly")

    def cursor(self):
        self.calls.append(("cursor",))
        if self.cursor_error is not None:
            raise self.cursor_error
        cursor = _FakeCursor(self.row, raise_on_execute=self.cursor_error)
        self.cursors.append(cursor)
        return cursor

    def rollback(self):
        self.calls.append(("rollback",))


# --- Request and target validation -------------------------------------------------


def test_pinned_supabase_ca_matches_exact_file_hash_and_fingerprint():
    result = verification.verify_pinned_supabase_ca(verification.pinned_supabase_ca_path())
    assert result["file_sha256"] == verification.PINNED_SUPABASE_CA_FILE_SHA256
    assert result["fingerprint256"] == verification.PINNED_SUPABASE_CA_FINGERPRINT256


def test_fixed_env_receipt_and_failure_contract_constants():
    assert verification.ENV_VAR == "PDO_DEV_DATABASE_READONLY_VERIFY_FILE"
    assert verification.FAILURE_CLASSES == (
        "invalid_request",
        "target_rejected",
        "tls_rejected",
        "database_unavailable",
        "read_only_guard_failed",
        "identity_mismatch",
        "query_failed",
        "readiness_failed",
        "unexpected_failure",
    )
    assert verification.SUCCESS_RECEIPT_KEYS == frozenset(
        {
            "ok",
            "failure_class",
            "client_ssl_in_use",
            "current_user",
            "session_user",
            "database",
            "transaction_read_only",
            "application_query",
            "health",
        }
    )
    assert verification.FAILURE_RECEIPT_KEYS == frozenset({"ok", "failure_class"})
    assert verification.HEALTH_FIELDS == (
        "status",
        "ok",
        "service",
        "database_ready",
        "database_mode",
    )


def test_validate_readonly_request_accepts_exact_canonical_env(tmp_path):
    env = _valid_env(tmp_path)
    request = verification.validate_readonly_request(env)
    assert request.receipt_path == tmp_path / "readonly-receipt.json"
    assert request.database_mode == "postgres"
    assert request.database_url == env["PDO_DATABASE_URL"]
    assert request.ca_path == verification.pinned_supabase_ca_path()


@pytest.mark.parametrize(
    "env_update",
    [
        {"PDO_DATABASE_MODE": "unsupported"},
        {"PDO_DATABASE_MODE": ""},
        {"PDO_DATABASE_URL": ""},
        {"PDO_DATABASE_URL": None},
        {"PDO_DEV_DATABASE_URL": _canonical_url},
        {"PDO_DEV_DATABASE_SOURCE": "infisical"},
        {"PDO_DEV_DATABASE_IDENTITY_VERIFY_FILE": "old-verification"},
        {"PDO_MIGRATION_DATABASE_URL": _canonical_url},
        {"PDO_TEST_DATABASE_URL": _canonical_url},
        {"SUPABASE_ACCESS_TOKEN": "fixture-token"},
        {"PGPASSWORD": DUMMY_PASSWORD},
        {"PGSSLROOTCERT": "fixture-ca"},
        {"INFISICAL_TOKEN": "fixture-token"},
        {"PDO_DEV_INFISICAL_CLIENT_SECRET": "fixture-secret"},
        {"SOPS_AGE_KEY": "fixture-age-key"},
    ],
)
def test_validate_readonly_request_rejects_extra_environment_or_mode(tmp_path, env_update):
    env = _valid_env(tmp_path)
    env.update({key: value() if callable(value) else value for key, value in env_update.items()})
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.validate_readonly_request(env)
    assert error.value.failure_class == "invalid_request"


@pytest.mark.parametrize(
    "bad_receipt",
    [
        "",
        "relative-receipt.json",
        "../outside.json",
        "C:/definitely/missing/dir/receipt.json",
        "C:/Windows/system32/receipt.json\n",
        str(ROOT.parents[1] / "receipt.json"),
    ],
)
def test_validate_receipt_path_rejects_unsafe_paths(tmp_path, bad_receipt):
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.validate_receipt_path(bad_receipt)
    assert error.value.failure_class == "invalid_request"


def test_validate_receipt_path_rejects_existing_path_and_directory(tmp_path):
    receipt = tmp_path / "existing.json"
    receipt.write_text("{}", encoding="utf-8")
    for path in (receipt, tmp_path):
        with pytest.raises(verification.ReadonlyVerificationError) as error:
            verification.validate_receipt_path(str(path))
        assert error.value.failure_class == "invalid_request"


@pytest.mark.parametrize(
    "bad_url",
    [
        "postgresql://pdo_dev_app:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&channel_binding=prefer",
        "postgresql://pdo_dev_app:" + DUMMY_PASSWORD + "@wrong.example:5432/postgres?sslmode=verify-full&sslrootcert={ca}&channel_binding=prefer",
        "postgresql://pdo_dev_app:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5433/postgres?sslmode=verify-full&sslrootcert={ca}&channel_binding=prefer",
        "postgresql://pdo_dev_app:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5432/other?sslmode=verify-full&sslrootcert={ca}&channel_binding=prefer",
        "postgresql://wrong_role:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert={ca}&channel_binding=prefer",
        "postgresql://pdo_dev_app.sziabjtbrpduyuydcfog:@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert={ca}&channel_binding=prefer",
        "postgresql://pdo_dev_app.sziabjtbrpduyuydcfog:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=require&sslrootcert={ca}&channel_binding=prefer",
        "postgresql://pdo_dev_app.sziabjtbrpduyuydcfog:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert={ca}&channel_binding=require",
        "postgresql://pdo_dev_app.sziabjtbrpduyuydcfog:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert={ca}&channel_binding=prefer&options=extra",
        "postgresql://pdo_dev_app.sziabjtbrpduyuydcfog:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslmode=verify-full&sslrootcert={ca}&channel_binding=prefer",
        "postgresql://pdo_dev_app.sziabjtbrpduyuydcfog:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert={ca}&channel_binding=prefer#fragment",
        "postgresql://pdo_dev_app.sziabjtbrpduyuydcfog:" + DUMMY_PASSWORD + "@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert=C%3A%5Cwrong%5Cca.crt&channel_binding=prefer",
    ],
)
def test_validate_canonical_dev_url_rejects_noncanonical_target(bad_url):
    bad_url = bad_url.format(ca=quote(str(verification.pinned_supabase_ca_path()), safe=""))
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.validate_canonical_dev_url(bad_url)
    assert error.value.failure_class == "target_rejected"


def test_validate_canonical_dev_url_rejects_wrong_ca_hash_and_fingerprint(monkeypatch):
    url = _canonical_url()
    file_sha256 = verification.PINNED_SUPABASE_CA_FILE_SHA256
    monkeypatch.setattr(verification, "PINNED_SUPABASE_CA_FILE_SHA256", "0" * 64)
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.validate_canonical_dev_url(url)
    assert error.value.failure_class == "target_rejected"
    monkeypatch.setattr(verification, "PINNED_SUPABASE_CA_FILE_SHA256", file_sha256)
    monkeypatch.setattr(verification, "PINNED_SUPABASE_CA_FINGERPRINT256", "0" * 64)
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.validate_canonical_dev_url(url)
    assert error.value.failure_class == "target_rejected"


def test_normalize_fingerprint_and_connection_role():
    assert verification.normalize_fingerprint256(
        "80:70:25:AD:50:D4:ED:21:9D:2C:9C:7D:29:9C:00:4F:"
        "82:4E:B0:0C:F7:F6:5A:FE:F6:07:D0:7B:72:E6:CA:FA"
    ) == PRODUCTION_CA_FINGERPRINT
    assert verification.normalize_connection_role("pdo_dev_app.sziabjtbrpduyuydcfog") == "pdo_dev_app"
    assert verification.normalize_connection_role("pdo_dev_app") == "pdo_dev_app"
    assert verification.normalize_connection_role("pdo_dev_app.other") == "pdo_dev_app.other"


# --- Fake connection verification and failure mapping ------------------------------


def test_verify_connection_readonly_accepts_real_shape_identity_and_read_only_query():
    connection = _FakeConnection(count=7)
    result = verification.verify_connection_readonly(connection)
    assert result == {
        "client_ssl_in_use": True,
        "current_user": "pdo_dev_app",
        "session_user": "pdo_dev_app",
        "database": "postgres",
        "transaction_read_only": "on",
        "application_query": "ok",
    }
    assert len(connection.executed) == 3
    joined = " ".join(connection.executed)
    assert "SHOW transaction_read_only" in joined
    assert "SELECT current_database(), current_user, session_user" in joined
    assert "SELECT count(*) FROM organizations" in joined
    assert not any(token in joined.upper() for token in ("INSERT ", "UPDATE ", "DELETE ", "CREATE ", "ALTER ", "DROP ", "TRUNCATE ", "GRANT ", "REVOKE "))


@pytest.mark.parametrize("ssl_value", [False, None, "true", 1])
def test_verify_connection_readonly_rejects_inactive_client_tls_before_sql(ssl_value):
    connection = _FakeConnection(ssl_in_use=ssl_value)
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.verify_connection_readonly(connection)
    assert error.value.failure_class == "tls_rejected"
    assert connection.executed == []


@pytest.mark.parametrize("readonly_value", ["off", None, False, "garbage"])
def test_verify_connection_readonly_rejects_off_read_only_transaction(readonly_value):
    connection = _FakeConnection(readonly=readonly_value)
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.verify_connection_readonly(connection)
    assert error.value.failure_class == "read_only_guard_failed"


@pytest.mark.parametrize(
    "params",
    [
        {"database": "wrong_db"},
        {"current_user": "wrong_role"},
        {"session_user": "wrong_role"},
        {"current_user": "pdo_dev_app.other_project"},
        {"database": None},
    ],
)
def test_verify_connection_readonly_rejects_identity_mismatch(params):
    connection = _FakeConnection(**params)
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.verify_connection_readonly(connection)
    assert error.value.failure_class == "identity_mismatch"


@pytest.mark.parametrize("bad_count", [True, -1, "4", 1.5, None])
def test_verify_connection_readonly_rejects_bad_application_query(bad_count):
    connection = _FakeConnection(count=bad_count)
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.verify_connection_readonly(connection)
    assert error.value.failure_class == "query_failed"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("SHOW transaction_read_only", "query_failed"),
        ("SELECT current_database(), current_user, session_user", "query_failed"),
        ("SELECT count(*) FROM organizations", "query_failed"),
    ],
)
def test_verify_connection_readonly_maps_query_errors_without_raw_message(query, expected):
    connection = _FakeConnection(fail_query_containing=query)
    with pytest.raises(verification.ReadonlyVerificationError) as error:
        verification.verify_connection_readonly(connection)
    assert error.value.failure_class == expected
    assert DUMMY_PASSWORD not in str(error.value)
    assert "raw driver detail" not in str(error.value)


# --- Layered engine guards ---------------------------------------------------------


def test_install_readonly_guards_registers_connect_checkout_and_begin():
    engine = create_engine("postgresql+psycopg2://fixture:fixture@127.0.0.1:1/postgres")
    try:
        verification.install_readonly_guards(engine)
        handlers = verification.get_readonly_guard_handlers(engine)
        assert handlers is not None
        assert set(handlers) == {"connect", "checkout", "begin"}
        assert verification.is_readonly_guarded(engine)
        verification.install_readonly_guards(engine)  # idempotent
        assert verification.is_readonly_guarded(engine)
    finally:
        engine.dispose()


def test_install_readonly_guards_rejects_non_psycopg2_engine():
    fake_engine = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql", driver="other")
    )
    with pytest.raises(verification.ReadonlyGuardError):
        verification.install_readonly_guards(fake_engine)


def test_connect_guard_sets_session_readonly_and_checks_show_transaction_read_only():
    engine = create_engine("postgresql+psycopg2://fixture:fixture@127.0.0.1:1/postgres")
    try:
        verification.install_readonly_guards(engine)
        handlers = verification.get_readonly_guard_handlers(engine)
        dbapi = _FakeDbapiConnection(readonly_value=False, row=("on",))
        handlers["connect"](dbapi, None)
        assert dbapi.calls[0] == ("set_session", {"readonly": True, "autocommit": False})
        assert dbapi.cursors[0].statements == ["SHOW transaction_read_only"]
        assert dbapi.cursors[0].closed is True
        assert ("rollback",) in dbapi.calls
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "dbapi",
    [
        _FakeDbapiConnection(row=("off",)),
        _FakeDbapiConnection(set_session_error=RuntimeError("raw detail")),
        _FakeDbapiConnection(cursor_error=RuntimeError("raw detail")),
    ],
)
def test_connect_guard_fails_closed_on_off_or_unavailable_guard(dbapi):
    engine = create_engine("postgresql+psycopg2://fixture:fixture@127.0.0.1:1/postgres")
    try:
        verification.install_readonly_guards(engine)
        handlers = verification.get_readonly_guard_handlers(engine)
        with pytest.raises(verification.ReadonlyGuardError):
            handlers["connect"](dbapi, None)
    finally:
        engine.dispose()


def test_checkout_guard_accepts_confirmed_readonly_and_rejects_non_readonly():
    engine = create_engine("postgresql+psycopg2://fixture:fixture@127.0.0.1:1/postgres")
    try:
        verification.install_readonly_guards(engine)
        checkout = verification.get_readonly_guard_handlers(engine)["checkout"]
        checkout(_FakeDbapiConnection(readonly_value=True), None, None)
        with pytest.raises(verification.ReadonlyGuardError):
            checkout(_FakeDbapiConnection(readonly_value=False), None, None)
        with pytest.raises(verification.ReadonlyGuardError):
            checkout(_FakeDbapiConnection(readonly_value=None, row=("off",)), None, None)
        fallback = _FakeDbapiConnection(readonly_value=None, row=("on",))
        checkout(fallback, None, None)
        assert fallback.cursors[0].statements == ["SHOW transaction_read_only"]
        assert fallback.cursors[0].closed is True
        assert ("rollback",) in fallback.calls
    finally:
        engine.dispose()


def test_begin_guard_sets_transaction_read_only_and_fails_closed():
    engine = create_engine("postgresql+psycopg2://fixture:fixture@127.0.0.1:1/postgres")
    try:
        verification.install_readonly_guards(engine)
        begin = verification.get_readonly_guard_handlers(engine)["begin"]
        statements = []
        connection = SimpleNamespace(exec_driver_sql=statements.append)
        begin(connection)
        assert statements == ["SET TRANSACTION READ ONLY"]
        with pytest.raises(verification.ReadonlyGuardError):
            begin(SimpleNamespace(exec_driver_sql=lambda _sql: (_ for _ in ()).throw(RuntimeError("raw detail"))))
        with pytest.raises(verification.ReadonlyGuardError):
            begin(SimpleNamespace())
    finally:
        engine.dispose()


# --- Entry flow, real healthz handler, receipts, CLI branch ------------------------


def test_run_success_uses_guarded_cached_engine_and_real_healthz_without_configure(
    tmp_path, monkeypatch, capsys
):
    from app import cli as cli_module
    from app import main as main_module

    del cli_module
    code_head = database_module._code_alembic_heads()[0]
    fake_connection = _FakeConnection(
        code_heads=[code_head],
        count=3,
    )
    real_engine = create_engine("postgresql+psycopg2://fixture:fixture@127.0.0.1:1/postgres")
    verification.install_readonly_guards(real_engine)
    monkeypatch.setattr(real_engine, "connect", lambda: fake_connection)
    monkeypatch.setattr(database_module, "create_database_engine", lambda _config: real_engine)
    monkeypatch.setattr(main_module, "create_database_engine", lambda _url: real_engine)
    monkeypatch.setattr(database_module, "dispose_cached_database_engines", lambda _url=None: None)

    def forbidden(*args, **kwargs):
        raise AssertionError("configure must not be called by the verification branch")

    monkeypatch.setattr(main_module, "configure", forbidden)
    from app.stores.voice_sessions_db import SqlAlchemyVoiceSessionStore

    monkeypatch.setattr(
        SqlAlchemyVoiceSessionStore,
        "terminalize_orphaned_sessions",
        lambda _self: (_ for _ in ()).throw(AssertionError("voice recovery must not run")),
    )
    monkeypatch.setattr(
        main_module,
        "_start_background_workers",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("workers must not start")),
    )
    previous_config = main_module.config
    env = _valid_env(tmp_path)
    try:
        exit_code = verification.run_readonly_verification(env)
        assert exit_code == 0
        receipt = _write_json(tmp_path / "readonly-receipt.json")
        assert set(receipt) == verification.SUCCESS_RECEIPT_KEYS
        assert receipt == {
            "ok": True,
            "failure_class": None,
            "client_ssl_in_use": True,
            "current_user": "pdo_dev_app",
            "session_user": "pdo_dev_app",
            "database": "postgres",
            "transaction_read_only": "on",
            "application_query": "ok",
            "health": {
                "status": 200,
                "ok": True,
                "service": "pdo-api",
                "database_ready": True,
                "database_mode": "postgres",
            },
        }
        assert main_module.config is previous_config
        assert fake_connection.executed
        joined = " ".join(fake_connection.executed).upper()
        assert "INSERT " not in joined and "UPDATE " not in joined and "DELETE " not in joined
        captured = capsys.readouterr()
        assert captured.out == ""
        assert DUMMY_PASSWORD not in captured.err
        assert "postgresql://" not in captured.err
        assert "raw driver detail" not in captured.err
    finally:
        real_engine.dispose()


def test_run_invalid_target_writes_scrubbed_failure_receipt_and_emits_only_class(
    tmp_path, capsys
):
    env = _valid_env(tmp_path)
    env["PDO_DATABASE_URL"] = env["PDO_DATABASE_URL"].replace("aws-1-ca-central-1", "wrong-host")
    exit_code = verification.run_readonly_verification(env)
    assert exit_code == 2
    receipt = _write_json(tmp_path / "readonly-receipt.json")
    assert set(receipt) == verification.FAILURE_RECEIPT_KEYS
    assert receipt == {"ok": False, "failure_class": "target_rejected"}
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "target_rejected"
    assert DUMMY_PASSWORD not in captured.err
    assert "postgresql://" not in captured.err


def test_run_invalid_receipt_path_writes_nothing_and_emits_only_invalid_request(tmp_path, capsys):
    env = _valid_env(tmp_path)
    env[verification.ENV_VAR] = "relative-receipt.json"
    exit_code = verification.run_readonly_verification(env)
    assert exit_code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "invalid_request"
    assert not (tmp_path / "readonly-receipt.json").exists()


def test_run_probe_failure_scrubs_raw_driver_exception_and_password(tmp_path, monkeypatch, capsys):
    class _BoomEngine:
        dialect = SimpleNamespace(name="postgresql", driver="psycopg2")

        def connect(self):
            raise RuntimeError(
                f"postgresql://pdo_dev_app:{DUMMY_PASSWORD}@aws-1-ca-central-1.pooler.supabase.com:5432/postgres "
                "raw driver detail certificate verify failed"
            )

    monkeypatch.setattr(
        database_module,
        "create_database_engine",
        lambda _config: (_ for _ in ()).throw(
            RuntimeError(f"postgresql://pdo_dev_app:{DUMMY_PASSWORD}@host raw detail")
        ),
    )
    env = _valid_env(tmp_path)
    exit_code = verification.run_readonly_verification(env)
    assert exit_code == 2
    receipt = _write_json(tmp_path / "readonly-receipt.json")
    assert set(receipt) == verification.FAILURE_RECEIPT_KEYS
    assert receipt["ok"] is False
    assert receipt["failure_class"] in verification.FAILURE_CLASSES
    raw = (tmp_path / "readonly-receipt.json").read_text(encoding="utf-8")
    assert DUMMY_PASSWORD not in raw
    assert "postgresql://" not in raw
    assert "raw detail" not in raw
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == receipt["failure_class"]
    assert DUMMY_PASSWORD not in captured.err
    assert "postgresql://" not in captured.err


def test_write_receipt_atomic_creates_only_receipt_without_temp_files(tmp_path):
    path = tmp_path / "receipt.json"
    verification.write_receipt_atomic(path, verification.build_failure_receipt("invalid_request"))
    assert _write_json(path) == {"ok": False, "failure_class": "invalid_request"}
    assert sorted(item.name for item in tmp_path.iterdir()) == ["receipt.json"]


def test_write_receipt_atomic_rejects_non_contract_keys(tmp_path):
    path = tmp_path / "secret.json"
    with pytest.raises(ValueError):
        verification.write_receipt_atomic(
            path,
            {"ok": True, "failure_class": None, "password": DUMMY_PASSWORD},
        )
    assert not path.exists()
    assert list(tmp_path.iterdir()) == []


def test_cli_main_dispatches_verification_before_normal_args_or_config(monkeypatch):
    from app import cli as cli_module
    from app import main as main_module

    receipt = "C:/owned-temp/readonly-receipt.json"
    monkeypatch.setenv("PDO_DEV_DATABASE_READONLY_VERIFY_FILE", receipt)
    monkeypatch.setattr(
        cli_module,
        "_parse_args",
        lambda: (_ for _ in ()).throw(AssertionError("normal argparse must not run")),
    )
    monkeypatch.setattr(
        main_module,
        "configure",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("configure must not run")),
    )
    called = []
    monkeypatch.setattr(
        verification,
        "run_readonly_verification_cli",
        lambda: called.append(True) or 0,
    )
    with pytest.raises(SystemExit) as exited:
        cli_module.main()
    assert exited.value.code == 0
    assert called == [True]


def test_cli_main_keeps_normal_path_when_verification_env_is_unset(monkeypatch):
    from app import cli as cli_module

    monkeypatch.delenv("PDO_DEV_DATABASE_READONLY_VERIFY_FILE", raising=False)
    sentinel = RuntimeError("normal path reached")
    monkeypatch.setattr(cli_module, "_parse_args", lambda: (_ for _ in ()).throw(sentinel))
    with pytest.raises(RuntimeError) as error:
        cli_module.main()
    assert error.value is sentinel


def test_cli_main_scrubs_unexpected_verification_dispatch_exception(monkeypatch, capsys):
    from app import cli as cli_module

    monkeypatch.setenv("PDO_DEV_DATABASE_READONLY_VERIFY_FILE", "C:/owned-temp/receipt.json")
    monkeypatch.setattr(
        verification,
        "run_readonly_verification_cli",
        lambda: (_ for _ in ()).throw(
            RuntimeError(f"postgresql://pdo_dev_app:{DUMMY_PASSWORD}@host traceback detail")
        ),
    )
    with pytest.raises(SystemExit) as exited:
        cli_module.main()
    assert exited.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "unexpected_failure"
    assert DUMMY_PASSWORD not in captured.err
    assert "postgresql://" not in captured.err
    assert "traceback" not in captured.err.lower()


# --- Same app SQLAlchemy/psycopg2 factory against local TLS fixtures ----------------


def _write_pem(path: Path, data: bytes) -> None:
    path.write_bytes(data)


def _make_ca():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PDO DB Test CA")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    return key, cert, cert.public_bytes(serialization.Encoding.PEM)


def _make_server_cert(ca_key, ca_cert, *, dns_name=None, ip_name=None):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, dns_name or "PDO DB Test Server")]
    )
    now = datetime.now(timezone.utc)
    san_entries = []
    if dns_name:
        san_entries.append(x509.DNSName(dns_name))
    if ip_name:
        san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_name)))
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
    )
    cert = builder.sign(ca_key, hashes.SHA256())
    return key, cert, cert.public_bytes(serialization.Encoding.PEM)


class _LocalTlsFixture:
    def __init__(self, cert_pem: bytes, key_bytes: bytes):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        # cryptography keys are written to temporary files by the tests.
        self.received_application_bytes = bytearray()
        self.handshake_error: BaseException | None = None
        self._cert_pem = cert_pem
        self._key_bytes = key_bytes
        self._socket = None
        self.port = None
        self._thread = None

    def start(self, directory: Path) -> None:
        cert_path = directory / "server.crt"
        key_path = directory / "server.key"
        _write_pem(cert_path, self._cert_pem)
        _write_pem(key_path, self._key_bytes)
        self.context.load_cert_chain(str(cert_path), str(key_path))
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(1)
        self._socket.settimeout(5)
        self.port = self._socket.getsockname()[1]
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _recv_exact(self, conn, count: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < count:
            chunk = conn.recv(count - len(chunks))
            if not chunk:
                break
            chunks.extend(chunk)
        return bytes(chunks)

    def _run(self) -> None:
        conn = None
        try:
            conn, _ = self._socket.accept()
            conn.settimeout(3)
            preamble = self._recv_exact(conn, 8)
            if preamble != struct.pack("!II", 8, 80877103):  # PostgreSQL SSLRequest
                self.handshake_error = ValueError("expected PostgreSQL SSLRequest")
                return
            conn.sendall(b"S")
            try:
                tls = self.context.wrap_socket(conn, server_side=True)
            except Exception as error:  # handshake rejected by either side
                self.handshake_error = error
                return
            try:
                data = tls.recv(4096)
                if data:
                    self.received_application_bytes.extend(data)
            except (ssl.SSLError, OSError):
                pass
            finally:
                try:
                    tls.close()
                except OSError:
                    pass
        except Exception as error:
            self.handshake_error = error
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
            if self._socket is not None:
                try:
                    self._socket.close()
                except OSError:
                    pass

    def stop(self) -> None:
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=5)
        assert not (self._thread is not None and self._thread.is_alive())


@pytest.mark.parametrize("failure_mode", ["wrong_ca", "hostname_mismatch"])
def test_same_app_factory_rejects_wrong_ca_and_hostname_before_postgres_app_bytes(
    tmp_path, monkeypatch, failure_mode
):
    from cryptography.hazmat.primitives import serialization

    trusted_key, trusted_cert, trusted_pem = _make_ca()
    trusted_ca_path = tmp_path / "trusted-ca.crt"
    trusted_ca_path.write_bytes(trusted_pem)

    if failure_mode == "wrong_ca":
        server_key, server_cert, server_pem = _make_server_cert(
            trusted_key, trusted_cert, ip_name="127.0.0.1"
        )
        untrusted_key, untrusted_cert, untrusted_pem = _make_ca()
        client_ca_path = tmp_path / "untrusted-client-ca.crt"
        client_ca_path.write_bytes(untrusted_pem)
    else:
        server_key, server_cert, server_pem = _make_server_cert(
            trusted_key, trusted_cert, dns_name="wrong-host.invalid"
        )
        client_ca_path = trusted_ca_path
    server_key_bytes = server_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    fixture = _LocalTlsFixture(server_pem, server_key_bytes)
    fixture.start(tmp_path)
    url = None
    engine = None
    monkeypatch.setenv("PDO_DATABASE_CONNECT_TIMEOUT_SECONDS", "3")
    try:
        query = urlencode(
            {
                "sslmode": "verify-full",
                "sslrootcert": str(client_ca_path),
                "channel_binding": "prefer",
            },
            quote_via=quote,
        )
        url = (
            f"postgresql://{verification.EXPECTED_QUALIFIED_ROLE}:{quote(DUMMY_PASSWORD, safe='')}"
            f"@127.0.0.1:{fixture.port}/postgres?{query}"
        )
        engine = database_module.create_database_engine(url)
        verification.install_readonly_guards(engine)
        with pytest.raises(verification.ReadonlyVerificationError) as error:
            verification.verify_engine_readonly(engine)
        assert error.value.failure_class == "tls_rejected"
        assert DUMMY_PASSWORD not in str(error.value)
        time.sleep(0.05)
        assert bytes(fixture.received_application_bytes) == b""
        assert "postgresql://" not in " ".join(sys.argv)
        assert DUMMY_PASSWORD not in " ".join(sys.argv)
    finally:
        if url is not None:
            database_module.dispose_cached_database_engines(url)
        fixture.stop()
