from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from pdo_local_runtime.config import BindingConfig
from pdo_local_runtime.credentials import (
    KEYRING_SERVICE_NAME,
    BindingCredentialError,
    KeyringBindingCredentialStore,
    credential_account,
)
from pdo_local_runtime.state import RuntimeState

BINDING_ID = "lrb_credential_test"
CREDENTIAL = "A" * 43


class _Backend:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[str, str, str | None]] = []
        self.failure: Exception | None = None

    def set_password(self, service: str, account: str, value: str) -> None:
        if self.failure is not None:
            raise self.failure
        self.calls.append((service, account, value))
        self.values[(service, account)] = value

    def get_password(self, service: str, account: str) -> str | None:
        if self.failure is not None:
            raise self.failure
        self.calls.append((service, account, None))
        return self.values.get((service, account))

    def delete_password(self, service: str, account: str) -> None:
        if self.failure is not None:
            raise self.failure
        self.calls.append((service, account, None))
        self.values.pop((service, account), None)


def test_keyring_uses_exact_service_and_deterministic_account() -> None:
    backend = _Backend()
    store = KeyringBindingCredentialStore(backend=backend)

    account = store.set(BINDING_ID, CREDENTIAL)

    assert KEYRING_SERVICE_NAME == "PDO Local Runtime"
    assert account == credential_account(BINDING_ID) == f"binding:{BINDING_ID}"
    assert backend.calls == [(KEYRING_SERVICE_NAME, account, CREDENTIAL)]
    assert store.get(BINDING_ID) == CREDENTIAL
    store.delete(BINDING_ID)
    assert store.get(BINDING_ID) is None
    assert CREDENTIAL not in repr(store)


def test_backend_failure_is_safe_and_never_contains_backend_payload() -> None:
    sentinel = "RAW-CREDENTIAL-SENTINEL"
    backend = _Backend()
    backend.failure = RuntimeError(f"backend leaked {sentinel}")
    store = KeyringBindingCredentialStore(backend=backend)

    with pytest.raises(BindingCredentialError) as error:
        store.set(BINDING_ID, CREDENTIAL)

    assert BINDING_ID in str(error.value)
    assert sentinel not in str(error.value)
    assert CREDENTIAL not in str(error.value)
    assert sentinel not in repr(error.value)


def test_raw_credential_traverses_keyring_reference_boundary_without_entering_sqlite(
    tmp_path: Path,
) -> None:
    raw_credential = "RAW_CREDENTIAL_BOUNDARY_SENTINEL_" + ("Z" * 16)
    backend = _Backend()
    credential_store = KeyringBindingCredentialStore(backend=backend)
    account = credential_store.set(BINDING_ID, raw_credential)
    config = BindingConfig(
        binding_public_id=BINDING_ID,
        organization_public_id="organizationcredential",
        project_public_id="projectcredential",
        installation_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
        grpc_target="runtime.example.test:443",
        protocol_version=1,
        allow_insecure_loopback=False,
        credential_account=account,
    )
    state = RuntimeState(tmp_path / "state.sqlite3")
    state.add_binding(config)

    assert backend.values[(KEYRING_SERVICE_NAME, account)] == raw_credential
    assert credential_store.get(BINDING_ID) == raw_credential
    assert state.list_active_bindings() == (config,)
    assert raw_credential.encode() not in state.database_path.read_bytes()
    assert raw_credential not in repr(config)
    assert raw_credential not in repr(state.list_bindings())


@pytest.mark.parametrize("credential", ("short", "contains+plus" + "A" * 40, "A" * 129))
def test_credentials_are_validated_before_backend_storage(credential: str) -> None:
    backend = _Backend()
    store = KeyringBindingCredentialStore(backend=backend)
    with pytest.raises(BindingCredentialError):
        store.set(BINDING_ID, credential)
    assert backend.calls == []
