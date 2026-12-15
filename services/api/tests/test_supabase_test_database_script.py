from __future__ import annotations

import importlib.util
from pathlib import Path
from urllib.parse import urlparse

import pytest


_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "supabase_test_database.py"
_SPEC = importlib.util.spec_from_file_location("pdo_supabase_test_database", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_SCRIPT = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_SCRIPT)

_BASE_URL = "postgresql://user:secret@ep-example.us-east-2.aws.supabase.co/postgres?sslmode=require"


def test_build_test_database_url_keeps_supabase_endpoint_and_query() -> None:
    result = _SCRIPT.build_test_database_url(_BASE_URL, "pdo_test_contract_123")
    parsed = urlparse(result)

    assert parsed.hostname == "ep-example.us-east-2.aws.supabase.co"
    assert parsed.path == "/pdo_test_contract_123"
    assert parsed.query == "sslmode=require"


@pytest.mark.parametrize("database_name", ["postgres", "postgres", "unscoped_test"])
def test_database_name_guard_rejects_protected_or_unscoped_names(database_name: str) -> None:
    with pytest.raises(RuntimeError):
        _SCRIPT.validate_test_database_name(database_name)


@pytest.mark.parametrize(
    "base_url",
    [
        "postgresql://user:***@database.invalid:5432/postgres",
        "postgresql://user:***@ep-example-pooler.us-east-2.aws.supabase.co/postgres",
        "postgresql://user:***@ep-example.us-east-2.aws.supabase.co/pdo_prod",
    ],
)
def test_base_url_guard_rejects_local_pooler_and_noncanonical_targets(base_url: str) -> None:
    with pytest.raises(RuntimeError):
        _SCRIPT.build_test_database_url(base_url, "pdo_test_contract_123")


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_explicit_loopback_lane_derives_a_disposable_database(host: str) -> None:
    result = _SCRIPT.build_test_database_url(
        f"postgresql://test_role:secret@{host}:55439/pdo_test",
        "pdo_test_contract_123",
        lane="ci-container",
    )
    parsed = urlparse(result)
    assert parsed.hostname == host
    assert parsed.port == 55439
    assert parsed.username == "test_role"
    assert parsed.path == "/pdo_test_contract_123"


@pytest.mark.parametrize(
    "base_url",
    [
        _BASE_URL,
        "postgresql://user:secret@database.invalid:55439/pdo_test",
        "postgresql://user:secret@127.0.0.1:55439/pdo_local_dev_20261129",
        "postgresql://user:secret@127.0.0.1:55439/postgres",
        "postgresql://user:secret@127.0.0.1:55439/pdo_test?host=remote.invalid",
        "postgresql://user:secret@127.0.0.1:55439/pdo_test?dbname=pdo_prod",
        "postgresql://user:secret@127.0.0.1:55439/pdo_test#ignored",
    ],
)
def test_loopback_lane_rejects_remote_runtime_and_override_targets(base_url: str) -> None:
    with pytest.raises(RuntimeError):
        _SCRIPT.build_test_database_url(base_url, "pdo_test_contract_123", lane="ci-container")


def test_loopback_database_requires_an_explicit_lane() -> None:
    with pytest.raises(RuntimeError):
        _SCRIPT.build_test_database_url(
            "postgresql://user:secret@127.0.0.1:55439/pdo_test", "pdo_test_contract_123"
        )


def test_unknown_lane_is_rejected() -> None:
    with pytest.raises(RuntimeError, match="unsupported test database lane"):
        _SCRIPT.build_test_database_url(_BASE_URL, "pdo_test_contract_123", lane="typo")


@pytest.mark.parametrize("database_name", ["pdo_test", "pdo_prod", "pdo_local_dev_20261129"])
def test_loopback_lane_keeps_protected_database_names(database_name: str) -> None:
    with pytest.raises(RuntimeError):
        _SCRIPT.build_test_database_url(
            "postgresql://user:secret@127.0.0.1:55439/pdo_test",
            database_name,
            lane="ci-container",
        )
