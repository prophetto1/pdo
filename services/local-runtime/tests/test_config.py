from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

from pdo_local_runtime.config import (
    BindingConfig,
    RuntimePaths,
    default_runtime_home,
)


def _binding(**overrides) -> BindingConfig:
    values = {
        "binding_public_id": "lrb_config_test",
        "organization_public_id": "organizationtest",
        "project_public_id": "projecttest",
        "installation_id": uuid.UUID("11111111-1111-4111-8111-111111111111"),
        "grpc_target": "runtime.example.test:443",
        "protocol_version": 1,
        "allow_insecure_loopback": False,
        "credential_account": "binding:lrb_config_test",
    }
    values.update(overrides)
    return BindingConfig(**values)


def test_windows_default_home_and_exact_local_paths(monkeypatch, tmp_path: Path) -> None:
    local_app_data = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.setattr(sys, "platform", "win32")

    home = default_runtime_home()
    paths = RuntimePaths(home)

    assert home == local_app_data / "PDO" / "local-runtime"
    assert paths.database_path == home / "state.sqlite3"
    assert paths.lock_path == home / "daemon.lock"
    assert "platform-operations" not in str(home).casefold()


def test_runtime_home_must_be_absolute(monkeypatch) -> None:
    with pytest.raises(ValueError, match="absolute"):
        RuntimePaths(Path("relative-runtime-home"))

    monkeypatch.setenv("LOCALAPPDATA", "relative-local-app-data")
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(ValueError, match="absolute"):
        default_runtime_home()


@pytest.mark.parametrize(
    "target",
    ("127.22.33.44:7110", "[::1]:7110"),
)
def test_explicit_insecure_mode_is_loopback_only(target: str) -> None:
    config = _binding(grpc_target=target, allow_insecure_loopback=True)
    assert config.allow_insecure_loopback is True


def test_hostname_alias_is_not_plaintext_loopback_authority() -> None:
    with pytest.raises(ValueError, match="loopback"):
        _binding(grpc_target="localhost:7110", allow_insecure_loopback=True)


@pytest.mark.parametrize(
    "target",
    (
        "runtime.example.test:7110",
        "https://runtime.example.test:443",
        "runtime.example.test:443/path",
        "user@runtime.example.test:443",
        "runtime.example.test:0",
        "runtime.example.test:65536",
        "runtime example.test:443",
    ),
)
def test_invalid_or_remote_insecure_targets_fail_closed(target: str) -> None:
    with pytest.raises(ValueError):
        _binding(grpc_target=target, allow_insecure_loopback=True)


@pytest.mark.parametrize(
    "target",
    (
        " runtime.example.test:443",
        "runtime.example.test:443 ",
        "\truntime.example.test:443",
        "runtime.example.test:443\n",
    ),
)
def test_gateway_target_rejects_any_whitespace(target: str) -> None:
    with pytest.raises(ValueError, match="host:port"):
        _binding(grpc_target=target)


def test_binding_config_validates_ids_protocol_uuid_and_credential_reference() -> None:
    assert _binding().protocol_version == 1
    with pytest.raises(ValueError):
        _binding(binding_public_id="forged")
    with pytest.raises(ValueError):
        _binding(organization_public_id="bad/id")
    with pytest.raises(ValueError):
        _binding(project_public_id="")
    with pytest.raises(ValueError):
        _binding(protocol_version=2)
    with pytest.raises((TypeError, ValueError)):
        _binding(installation_id="not-a-uuid")
    with pytest.raises(ValueError):
        _binding(credential_account="binding:lrb_other")
