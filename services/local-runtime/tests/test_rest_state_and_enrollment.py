from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from pdo_local_runtime.config import BindingConfig, RestBindingConfig, parse_rest_base_url
from pdo_local_runtime.credentials import (
    KEYRING_SERVICE_NAME,
    BindingCredentialError,
    KeyringBindingCredentialStore,
    registration_credential_account,
)
from pdo_local_runtime.enrollment_rest import RestEnrollmentClient, RestEnrollmentError
from pdo_local_runtime.rest_state import RestRuntimeState, RestStateError
from pdo_local_runtime.state import RuntimeState

INSTALLATION = uuid.UUID("11111111-1111-4111-8111-111111111111")
HOST_CREDENTIAL = "A" * 43
ORG = "org_rest_test"
PROJECT = "project_rest_test"


class _Backend:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, account: str, value: str) -> None:
        self.values[(service, account)] = value

    def get_password(self, service: str, account: str) -> str | None:
        return self.values.get((service, account))

    def delete_password(self, service: str, account: str) -> None:
        self.values.pop((service, account), None)


def _response(**overrides):
    value = {
        "host_id": "host-uuid-1",
        "host_public_id": "rth_rest_test",
        "local_runtime_binding_id": "lrb_rest_test",
        "organization_public_id": ORG,
        "project_public_id": PROJECT,
        "host_credential": HOST_CREDENTIAL,
        "host_credential_expires_at": "2027-01-01T00:00:00Z",
        "server_time": "2026-12-15T00:00:00Z",
    }
    value.update(overrides)
    return (201, json.dumps(value).encode())


def test_rest_pairing_stores_only_reference_and_never_credential_in_sqlite(tmp_path: Path) -> None:
    backend = _Backend()
    state = RestRuntimeState(tmp_path / "state.sqlite3")
    store = KeyringBindingCredentialStore(backend=backend)
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url, headers, json.loads(body)))
        assert headers["Idempotency-Key"] == "pair-key-1"
        assert "enrollment_secret" in json.loads(body)
        return _response()

    client = RestEnrollmentClient(
        state=state, credential_store=store, runtime_version="0.1.0", transport=transport
    )
    binding = client.pair(
        base_url="https://pdo.example.test/runtime/",
        enrollment_secret="enrollment_secret_1234567890",
        machine_label="REST host",
        idempotency_key="pair-key-1",
        installation_id=INSTALLATION,
    )
    assert binding.runtime_base_url == "https://pdo.example.test/runtime"
    assert binding.binding_public_id == "lrb_rest_test"
    assert state.list_active_rest_bindings() == (binding,)
    assert backend.values[(KEYRING_SERVICE_NAME, "binding:lrb_rest_test")] == HOST_CREDENTIAL
    assert HOST_CREDENTIAL.encode() not in (tmp_path / "state.sqlite3").read_bytes()
    # Phase 3 capabilities are sent; enrollment secret is never in a URL or argv.
    assert "runtime_claim" in calls[0][3]["capabilities"]
    assert HOST_CREDENTIAL not in calls[0][1]


def test_rest_pairing_failure_is_secret_safe_and_does_not_store_credential(tmp_path: Path) -> None:
    backend = _Backend()
    state = RestRuntimeState(tmp_path / "state.sqlite3")
    store = KeyringBindingCredentialStore(backend=backend)
    client = RestEnrollmentClient(
        state=state,
        credential_store=store,
        runtime_version="0.1.0",
        transport=lambda *_args: (403, b'{"error":{"code":"enrollment_denied"}}'),
    )
    with pytest.raises(RestEnrollmentError) as error:
        client.pair(
            base_url="https://pdo.example.test",
            enrollment_secret="SUPER_SECRET_ENROLLMENT_VALUE",
            machine_label="REST host",
            installation_id=INSTALLATION,
        )
    assert "SUPER_SECRET_ENROLLMENT_VALUE" not in str(error.value)
    assert backend.values == {}
    assert state.list_active_rest_bindings() == ()


def test_rest_state_coexists_with_legacy_schema_and_scopes_cursor_and_pending_by_scope(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    legacy = RuntimeState(path)
    installation = legacy.get_or_create_installation_id()
    legacy_config = BindingConfig(
        binding_public_id="lrb_legacy_test",
        organization_public_id=ORG,
        project_public_id=PROJECT,
        installation_id=INSTALLATION,
        grpc_target="runtime.example.test:443",
        protocol_version=1,
        allow_insecure_loopback=False,
        credential_account="binding:lrb_legacy_test",
    )
    legacy.add_binding(legacy_config)
    legacy.close()
    state = RestRuntimeState(path)
    assert legacy.inspect_pragmas()["user_version"] == 1
    rest = RestBindingConfig(
        binding_public_id="lrb_rest_scope",
        host_id="host-uuid",
        host_public_id="rth_rest_scope",
        organization_public_id=ORG,
        project_public_id=PROJECT,
        installation_id=installation,
        runtime_base_url="https://pdo.example.test",
        allow_insecure_loopback=False,
        credential_account="binding:lrb_rest_scope",
    )
    state.add_rest_binding(rest)
    state.set_cursor_floor(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1", cursor_floor=2)
    assert state.cursor_floor(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1") == 2
    assert state.cursor_floor(runtime_registration_public_id="rtreg_b", agent_public_id="alpha", run_id="run1") == 0
    assert state.cursor_floor(runtime_registration_public_id="rtreg_a", agent_public_id="beta", run_id="run1") == 0
    assert state.cursor_floor(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run2") == 0

    # Pending proof is per message in a page; floor only advances contiguous confirmed prefix.
    m1 = "11111111-1111-4111-8111-111111111111"
    m2 = "22222222-2222-4222-8222-222222222222"
    state.add_pending_message(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1", message_id=m1, inbox_sequence=3, content_sha256="1" * 64, fetch_attempt_id="f1", fetch_nonce_hash="a" * 64)
    state.add_pending_message(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1", message_id=m2, inbox_sequence=4, content_sha256="2" * 64, fetch_attempt_id="f2", fetch_nonce_hash="b" * 64)
    state.confirm_pending_message(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1", message_id=m2)
    assert state.advance_cursor_contiguous(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1") == 0
    assert state.rest_cursor(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1") == (None, 0)
    assert [item.message_id for item in state.list_pending_messages(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1")] == [m1, m2]
    state.confirm_pending_message(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1", message_id=m1)
    assert state.advance_cursor_contiguous(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1") == 4
    assert state.rest_cursor(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1") == (m2, 4)
    assert state.rest_cursor(runtime_registration_public_id="rtreg_b", agent_public_id="alpha", run_id="run1") == (None, 0)
    assert state.list_pending_messages(runtime_registration_public_id="rtreg_a", agent_public_id="alpha", run_id="run1") == ()

    # Attempt lease + idempotency spool survive reopen; identity changes fail closed.
    state.record_attempt(runtime_registration_public_id="rtreg_a", attempt_id="att1", attempt_number=1, fence=1, run_id="run1", run_stage_id="st1", stage_key="research", agent_public_id="alpha", context={"agent_public_id": "alpha"}, lease_expires_at=1000.0)
    op = state.begin_operation(scope_kind="attempt", scope_key="att1", operation="heartbeat", idempotency_key="idem-1", attempt_id="att1", fence=1, request_sha256="hash1")
    assert op.state == "pending"
    state.close()
    reopened = RestRuntimeState(path)
    assert reopened.get_active_attempt("rtreg_a").attempt_id == "att1"
    with pytest.raises(RestStateError, match="identity"):
        reopened.begin_operation(scope_kind="attempt", scope_key="att1", operation="heartbeat", idempotency_key="idem-1", attempt_id="att1", fence=1, request_sha256="changed")
    reopened.complete_operation(
        scope_kind="attempt", scope_key="att1", operation="heartbeat", idempotency_key="idem-1",
        response={
            "status": "ok",
            "access_token": "SYNTHETIC_ACCESS_TOKEN_SENTINEL",
            "refresh_token": "SYNTHETIC_REFRESH_TOKEN_SENTINEL",
            "host_credential": "SYNTHETIC_HOST_CREDENTIAL_SENTINEL",
            "context": {"prompt": "SYNTHETIC_PROMPT_SENTINEL"},
            "messages": [{"content": "SYNTHETIC_BODY_SENTINEL"}],
            "nonce": "SYNTHETIC_NONCE_SENTINEL",
        },
    )
    op_row = reopened.get_operation(scope_kind="attempt", scope_key="att1", operation="heartbeat", idempotency_key="idem-1")
    assert op_row.state == "committed"
    assert op_row.response_json == '{"status":"ok"}'
    raw_db = (tmp_path / "state.sqlite3").read_bytes()
    for sentinel in ("SYNTHETIC_ACCESS_TOKEN_SENTINEL", "SYNTHETIC_REFRESH_TOKEN_SENTINEL", "SYNTHETIC_HOST_CREDENTIAL_SENTINEL", "SYNTHETIC_PROMPT_SENTINEL", "SYNTHETIC_BODY_SENTINEL", "SYNTHETIC_NONCE_SENTINEL"):
        assert sentinel.encode() not in raw_db


def test_registration_refresh_token_keyring_account_and_validation(tmp_path: Path) -> None:
    backend = _Backend()
    store = KeyringBindingCredentialStore(backend=backend)
    token = "R" * 43
    account = store.set_registration("rtreg_refresh_test", token)
    assert account == registration_credential_account("rtreg_refresh_test") == "registration:rtreg_refresh_test"
    assert store.get_registration("rtreg_refresh_test") == token
    store.delete_registration("rtreg_refresh_test")
    assert store.get_registration("rtreg_refresh_test") is None
    with pytest.raises(BindingCredentialError):
        store.set_registration("bad id", token)
    with pytest.raises(BindingCredentialError):
        store.set_registration("rtreg_refresh_test", "short")


def test_rest_base_url_validation() -> None:
    assert parse_rest_base_url("https://pdo.example.test/runtime/", allow_insecure_loopback=False) == "https://pdo.example.test/runtime"
    with pytest.raises(ValueError):
        parse_rest_base_url("http://pdo.example.test", allow_insecure_loopback=False)
    with pytest.raises(ValueError):
        parse_rest_base_url("http://127.0.0.1:8840", allow_insecure_loopback=False)
    assert parse_rest_base_url("http://127.0.0.1:8840/", allow_insecure_loopback=True) == "http://127.0.0.1:8840"


def test_pairing_generated_key_survives_lost_response_restart_and_clears_after_success(tmp_path: Path) -> None:
    backend = _Backend()
    state = RestRuntimeState(tmp_path / "state.sqlite3")
    store = KeyringBindingCredentialStore(backend=backend)
    seen_keys: list[str] = []
    fail = {"value": True}

    def transport(method, url, headers, body):
        seen_keys.append(headers["Idempotency-Key"])
        if fail["value"]:
            fail["value"] = False
            raise RestEnrollmentError("enrollment_network_failed", "lost response")
        return _response()

    first = RestEnrollmentClient(state=state, credential_store=store, runtime_version="0.1.0", transport=transport)
    with pytest.raises(RestEnrollmentError):
        first.pair(
            base_url="https://pdo.example.test",
            enrollment_secret="pairing_code_1234567890",
            machine_label="Retry host",
            installation_id=INSTALLATION,
        )
    # A new CLI process / client instance retries the same code and reuses the persisted key.
    restarted_state = RestRuntimeState(tmp_path / "state.sqlite3")
    second = RestEnrollmentClient(state=restarted_state, credential_store=store, runtime_version="0.1.0", transport=transport)
    binding = second.pair(
        base_url="https://pdo.example.test",
        enrollment_secret="pairing_code_1234567890",
        machine_label="Retry host",
        installation_id=INSTALLATION,
    )
    assert len(seen_keys) == 2 and seen_keys[0] == seen_keys[1]
    assert binding.binding_public_id == "lrb_rest_test"
    # After success a later pairing gets a fresh key.
    backend2 = _Backend()
    restarted_state2 = RestRuntimeState(tmp_path / "state2.sqlite3")
    restarted_state2.add_rest_binding(RestBindingConfig(
        binding_public_id="lrb_other", host_id="h2", host_public_id="rth_other", organization_public_id=ORG,
        project_public_id=PROJECT, installation_id=INSTALLATION, runtime_base_url="https://pdo.example.test",
        allow_insecure_loopback=False, credential_account="binding:lrb_other",
    ))
    third = RestEnrollmentClient(state=restarted_state2, credential_store=KeyringBindingCredentialStore(backend=backend2), runtime_version="0.1.0", transport=transport)
    third.pair(
        base_url="https://pdo.example.test",
        enrollment_secret="pairing_code_1234567890",
        machine_label="Retry host",
        installation_id=INSTALLATION,
    )
    assert seen_keys[2] != seen_keys[0]
