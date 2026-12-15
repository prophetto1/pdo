from __future__ import annotations

import json

import pytest

from pdo_local_runtime import api_client
from pdo_local_runtime.api_client import RestRuntimeApi, RuntimeApiError


def test_rest_client_shapes_requests_and_maps_errors() -> None:
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url, headers, json.loads(body) if body else None))
        if url.endswith("/hosts/runtime-registrations"):
            return 201, json.dumps({
                "runtime_registration_id": "rtreg_uuid",
                "runtime_registration_public_id": "rtreg_pub",
                "access_token": "A" * 43,
                "refresh_token": "R" * 43,
                "server_time": "2026-12-15T00:00:00Z",
            }).encode()
        if url.endswith("/stage-attempts/claim"):
            return 200, json.dumps({"attempt_id": "att1", "attempt_number": 1, "fence": 1, "status": "leased"}).encode()
        if "/inbox/read" in url:
            return 200, json.dumps({"cursor": "immutable-message-uuid", "messages": []}).encode()
        if "/complete" in url:
            return 200, json.dumps({"status": "succeeded", "artifact_id": "art1"}).encode()
        return 403, b'{"error":{"code":"scope_denied","message":"denied","retryable":false}}'

    api = RestRuntimeApi(base_url="https://pdo.example.test/", transport=transport)
    reg = api.register_runtime(
        host_credential="H" * 43,
        organization_public_id="org",
        project_public_id="proj",
        agent_public_id="alpha",
        room_session_id="11111111-1111-4111-8111-111111111111",
        harness_profile_id="codex",
        idempotency_key="register-key",
    )
    assert reg["runtime_registration_public_id"] == "rtreg_pub"
    method, url, headers, body = calls[0]
    assert (method, url) == ("POST", "https://pdo.example.test/api/runtime/v1/hosts/runtime-registrations")
    assert headers["Authorization"] == "Bearer " + "H" * 43
    assert headers["Idempotency-Key"] == "register-key"
    assert body["harness_profile_id"] == "codex"

    claim = api.claim(registration_id="rtreg_uuid", access_token="A" * 43, idempotency_key="claim-key")
    assert claim["fence"] == 1
    assert calls[1][2]["Idempotency-Key"] == "claim-key"

    inbox = api.inbox_read(
        attempt_id="att1", fence=1, access_token="A" * 43, idempotency_key="read-key",
        after_cursor="immutable-message-uuid",
    )
    assert inbox["cursor"] == "immutable-message-uuid"
    assert calls[2][3]["after_cursor"] == "immutable-message-uuid"
    assert calls[2][3]["fence"] == 1

    assert api.complete(attempt_id="att1", fence=1, access_token="A" * 43, idempotency_key="complete-key", content="result")["status"] == "succeeded"
    with pytest.raises(RuntimeApiError) as error:
        api._call("POST", "/denied", bearer="A" * 43)
    assert error.value.status == 403 and error.value.code == "scope_denied" and not error.value.retryable


def test_claim_204_returns_none_and_sse_iter_yields_id_event_data(monkeypatch) -> None:
    api = RestRuntimeApi(
        base_url="https://pdo.example.test",
        transport=lambda *_args: (204, b""),
    )
    assert api.claim(registration_id="rtreg_uuid", access_token="A" * 43, idempotency_key="k") is None

    class _Response:
        def __init__(self) -> None:
            self.lines = iter([
                b"id: 7\n", b"event: peer.message\n",
                b'data: {"event":"peer.message","payload_ids":{"message_id":"m1"}}\n',
                b"\n", b"id: 8\n", b"event: attempt.updated\n", b'data: {"event":"attempt.updated"}\n', b"\n",
            ])

        def readline(self):
            return next(self.lines, b"")

        def close(self) -> None:
            pass

    monkeypatch.setattr(api_client.urllib.request, "urlopen", lambda request, timeout=30.0: _Response())
    events = list(api.iter_events(registration_id="rtreg_uuid", access_token="A" * 43, last_event_id="6"))
    assert events == [
        {"id": "7", "event": "peer.message", "data": {"event": "peer.message", "payload_ids": {"message_id": "m1"}}},
        {"id": "8", "event": "attempt.updated", "data": {"event": "attempt.updated"}},
    ]
