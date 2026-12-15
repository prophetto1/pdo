from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from pdo_local_runtime.api_client import RestRuntimeApi, RuntimeApiError
from pdo_local_runtime.config import RestBindingConfig
from pdo_local_runtime.credentials import KeyringBindingCredentialStore
from pdo_local_runtime.host_session import RestHostSession
from pdo_local_runtime.rest_state import RestRuntimeState, RestStateError

INSTALL = uuid.UUID("11111111-1111-4111-8111-111111111111")
HOST_CRED = "H" * 43
ROOM = "22222222-2222-4222-8222-222222222222"


class _Backend:
    def __init__(self) -> None:
        self.values = {}

    def set_password(self, service, account, value):
        self.values[(service, account)] = value

    def get_password(self, service, account):
        return self.values.get((service, account))

    def delete_password(self, service, account):
        self.values.pop((service, account), None)


def _setup(tmp_path: Path):
    state = RestRuntimeState(tmp_path / "state.sqlite3")
    backend = _Backend()
    store = KeyringBindingCredentialStore(backend=backend)
    binding = RestBindingConfig(
        binding_public_id="lrb_host_test", host_id="host-1", host_public_id="rth_host_test",
        organization_public_id="org_host", project_public_id="proj_host",
        installation_id=INSTALL, runtime_base_url="https://pdo.example.test",
        allow_insecure_loopback=False, credential_account="binding:lrb_host_test",
    )
    state.add_rest_binding(binding)
    store.set(binding.binding_public_id, HOST_CRED)
    return state, store, binding


def test_register_lost_response_restart_replays_same_key_and_tokens_never_spooled(tmp_path: Path) -> None:
    state, store, binding = _setup(tmp_path)
    calls = []
    lost = {"value": True}

    def transport(method, url, headers, body):
        calls.append((method, url, headers, body))
        if url.endswith("/hosts/runtime-registrations"):
            if lost["value"]:
                lost["value"] = False
                raise RuntimeApiError(0, "network_error", "lost response", retryable=True)
            return 201, json.dumps({
                "runtime_registration_id": "reg-uuid",
                "runtime_registration_public_id": "rtreg_host_test",
                "access_token": "A" * 43,
                "refresh_token": "R" * 43,
                "server_time": "2026-12-15T00:00:00Z",
            }).encode()
        raise AssertionError(url)

    first = RestHostSession(binding=binding, state=state, credential_store=store, api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport))
    with pytest.raises(RuntimeApiError):
        first.ensure_registered(agent_public_id="alpha", room_session_id=ROOM, harness_profile_id="codex")
    restarted_state = RestRuntimeState(tmp_path / "state.sqlite3")
    second = RestHostSession(binding=binding, state=restarted_state, credential_store=store, api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport))
    result = second.ensure_registered(agent_public_id="alpha", room_session_id=ROOM, harness_profile_id="codex")
    assert result["runtime_registration_public_id"] == "rtreg_host_test"
    assert calls[0][2]["Idempotency-Key"] == calls[1][2]["Idempotency-Key"]
    raw = (tmp_path / "state.sqlite3").read_bytes()
    assert ("A" * 43).encode() not in raw
    assert ("R" * 43).encode() not in raw
    assert b"host_credential" not in raw
    assert store.get_registration("rtreg_host_test") == "R" * 43


def test_claim_lost_response_restart_recovers_unexpired_lease_with_original_key(tmp_path: Path) -> None:
    state, store, binding = _setup(tmp_path)
    scope = {"lost": True}
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url, headers, body))
        if url.endswith("/hosts/runtime-registrations"):
            return 201, json.dumps({
                "runtime_registration_id": "reg-uuid", "runtime_registration_public_id": "rtreg_host_test",
                "access_token": "A" * 43, "refresh_token": "R" * 43,
            }).encode()
        if url.endswith("/stage-attempts/claim"):
            if scope["lost"]:
                scope["lost"] = False
                raise RuntimeApiError(0, "network_error", "lost claim response", retryable=True)
            return 200, json.dumps({
                "attempt_id": "att-host-1", "attempt_number": 1, "fence": 1, "status": "leased",
                "run_id": "run-host", "run_stage_id": "stage-host", "stage_key": "research",
                "agent_public_id": "alpha", "context": {"prompt": "SECRET_PROMPT_SENTINEL"},
                "lease_expires_at": 9999999999.0,
            }).encode()
        raise AssertionError(url)

    api = RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport)
    session = RestHostSession(binding=binding, state=state, credential_store=store, api=api)
    session.ensure_registered(agent_public_id="alpha", room_session_id=ROOM, harness_profile_id="codex")
    with pytest.raises(RuntimeApiError):
        session.claim_next(lease_seconds=75)
    restarted = RestHostSession(binding=binding, state=RestRuntimeState(tmp_path / "state.sqlite3"), credential_store=store, api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport))
    restarted.ensure_registered(agent_public_id="alpha", room_session_id=ROOM, harness_profile_id="codex")
    # Restored session recovers with its existing access token path via register replay; simulate restart token.
    restarted.access_token = "A" * 43
    attempt = restarted.claim_next(lease_seconds=120)
    assert attempt is not None and attempt.attempt_id == "att-host-1" and attempt.fence == 1
    claim_calls = [c for c in calls if c[1].endswith("/stage-attempts/claim")]
    assert len(claim_calls) == 2
    assert claim_calls[0][2]["Idempotency-Key"] == claim_calls[1][2]["Idempotency-Key"]
    # Still-valid restart replay reused original request parameters (lease_seconds=75).
    assert json.loads(claim_calls[0][3])["lease_seconds"] == 75
    assert json.loads(claim_calls[1][3])["lease_seconds"] == 75
    # Claim prompt/context never entered the spool/state.
    raw = (tmp_path / "state.sqlite3").read_bytes()
    assert b"SECRET_PROMPT_SENTINEL" not in raw
    assert restarted.state.get_active_attempt("rtreg_host_test").attempt_id == "att-host-1"


def test_stale_attempt_retires_exact_local_claim_and_restart_after_expiry_gets_new_key(tmp_path: Path) -> None:
    state, store, binding = _setup(tmp_path)
    claim_calls = []

    def transport(method, url, headers, body):
        if url.endswith("/hosts/runtime-registrations"):
            return 201, json.dumps({
                "runtime_registration_id": "reg-uuid", "runtime_registration_public_id": "rtreg_host_test",
                "access_token": "A" * 43, "refresh_token": "R" * 43,
            }).encode()
        if url.endswith("/stage-attempts/claim"):
            parsed = json.loads(body)
            claim_calls.append((headers["Idempotency-Key"], parsed["lease_seconds"]))
            if len(claim_calls) == 1:
                return 200, json.dumps({
                    "attempt_id": "att-old", "attempt_number": 1, "fence": 1, "status": "leased",
                    "run_id": "run-host", "run_stage_id": "stage-host", "stage_key": "research",
                    "agent_public_id": "alpha", "context": {}, "lease_expires_at": 1.0,
                }).encode()
            if len(claim_calls) == 2:
                return 409, b'{"error":{"code":"stale_attempt","message":"Attempt lease has expired","retryable":false}}'
            return 200, json.dumps({
                "attempt_id": "att-new", "attempt_number": 2, "fence": 2, "status": "leased",
                "run_id": "run-host", "run_stage_id": "stage-host", "stage_key": "research",
                "agent_public_id": "alpha", "context": {"prompt": "NEW_PROMPT_SENTINEL"}, "lease_expires_at": 9999999999.0,
            }).encode()
        raise AssertionError(url)

    session = RestHostSession(binding=binding, state=state, credential_store=store, api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport))
    session.ensure_registered(agent_public_id="alpha", room_session_id=ROOM, harness_profile_id="codex")
    first = session.claim_next(lease_seconds=60)
    assert first is not None and first.attempt_id == "att-old"
    old_key = claim_calls[0][0]

    # Restart after lease expiry: cloud says stale_attempt on replay, then local claim retires
    # ONLY after that confirmation and a fresh key is used with caller's new parameters.
    restarted = RestHostSession(binding=binding, state=RestRuntimeState(tmp_path / "state.sqlite3"), credential_store=store, api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport))
    restarted.ensure_registered(agent_public_id="alpha", room_session_id=ROOM, harness_profile_id="codex")
    restarted.access_token = "A" * 43
    second = restarted.claim_next(lease_seconds=90)
    assert second is not None and second.attempt_id == "att-new" and second.fence == 2
    assert first.attempt_id != second.attempt_id
    assert claim_calls[0][0] == old_key
    assert claim_calls[1][0] == old_key and claim_calls[1][1] == 60  # replay kept original params
    assert claim_calls[2][0] != old_key and claim_calls[2][1] == 90       # fresh key after cloud stale
    old_row = restarted.state.get_attempt("att-old")
    assert old_row is not None and old_row.status == "terminal" and old_row.terminal_outcome is None
    new_row = restarted.state.get_attempt("att-new")
    assert new_row is not None and new_row.status == "active"


def test_terminalize_stores_cloud_reported_outcome_not_assumed_success(tmp_path: Path) -> None:
    state, store, binding = _setup(tmp_path)
    transport = lambda method, url, headers, body: (
        (201, json.dumps({
            "runtime_registration_id": "reg-uuid", "runtime_registration_public_id": "rtreg_host_test",
            "access_token": "A" * 43, "refresh_token": "R" * 43,
        }).encode()) if url.endswith("/hosts/runtime-registrations") else (
            200, json.dumps({
                "attempt_id": "att-term", "attempt_number": 1, "fence": 1, "status": "leased",
                "run_id": "run-host", "run_stage_id": "stage-host", "stage_key": "research",
                "agent_public_id": "alpha", "context": {}, "lease_expires_at": 9999999999.0,
            }).encode()
        )
    )
    session = RestHostSession(binding=binding, state=state, credential_store=store, api=RestRuntimeApi(base_url=binding.runtime_base_url, transport=transport))
    session.ensure_registered(agent_public_id="alpha", room_session_id=ROOM, harness_profile_id="codex")
    attempt = session.claim_next()
    assert attempt is not None
    session.terminalize_attempt(attempt, cloud_status="failed")
    stored = state.get_attempt(attempt.attempt_id)
    assert stored is not None and stored.status == "terminal" and stored.terminal_outcome == "failed"
    assert state.get_active_attempt("rtreg_host_test") is None
    with pytest.raises(RestStateError):
        session.terminalize_attempt(attempt, cloud_status="not-a-real-outcome")
