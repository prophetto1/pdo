from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from pdo_local_runtime.api_client import RestRuntimeApi
from pdo_local_runtime.config import RuntimePaths
from pdo_local_runtime.host_pipe import HostPipeError, HostPipeServer, call_host_pipe
from pdo_local_runtime.host_tools import HostToolBackend, NativeTurnEvidence, verify_receipt_proofs
from pdo_local_runtime.rest_state import RestRuntimeState

ROOM = "11111111-1111-4111-8111-111111111111"


def test_receipt_proof_is_per_message_same_turn_and_rejects_discard_wrong_turn() -> None:
    pending = [
        {"message_id": "m1", "content": "payload-one", "content_sha256": __import__("hashlib").sha256(b"payload-one").hexdigest(), "fetch_attempt_id": "f1", "fetch_nonce": "N1", "tool_call_id": "tc1", "turn_id": "turn1"},
        {"message_id": "m2", "content": "payload-two", "content_sha256": __import__("hashlib").sha256(b"payload-two").hexdigest(), "fetch_attempt_id": "f2", "fetch_nonce": "N2", "tool_call_id": "tc2", "turn_id": "turn1"},
    ]
    # Complete native result carrying payload-one + same-turn nonce N2 once; per-message mapping means
    # N2 confirms only m2, payload-one confirms m1. Discarded/wrong-turn nonce never confirms.
    evidence = [
        NativeTurnEvidence("sess", "turn1", "tc1", "completed", "tool result payload-one", "routine_peer_read"),
        NativeTurnEvidence("sess", "turn1", "tc2", "completed", "complete N2"),
        NativeTurnEvidence("other", "turn1", "tc2", "completed", "N2"),
        NativeTurnEvidence("sess", "turn2", "tc2", "completed", "N2"),
    ]
    confirmed, _ = verify_receipt_proofs(pending, evidence, expected_session_id="sess")
    assert {item["message_id"] for item in confirmed} == {"m1", "m2"}
    wrong_session_c, wrong_session_r = verify_receipt_proofs(pending[:1], [NativeTurnEvidence("other", "turn1", "tc1", "completed", "payload-one N1")], expected_session_id="sess")
    assert wrong_session_c == [] and any(item["reason"] == "wrong_session" for item in wrong_session_r)
    wrong_turn_c, wrong_turn_r = verify_receipt_proofs(pending[:1], [NativeTurnEvidence("sess", "turn2", "tc1", "completed", "payload-one N1")], expected_session_id="sess")
    assert wrong_turn_c == [] and any(item["reason"] == "wrong_turn" for item in wrong_turn_r)

    # Discard after fetch (no native result) and wrong tool call stay unconfirmed.
    none_confirmed, none_rejected = verify_receipt_proofs(pending, [], expected_session_id="sess")
    assert none_confirmed == [] and len(none_rejected) == 2
    wrong = [NativeTurnEvidence("sess", "turn1", "tc-other", "completed", "payload-one N1 N2")]
    confirmed_wrong, rejected_wrong = verify_receipt_proofs(pending, wrong, expected_session_id="sess")
    assert confirmed_wrong == [] and all(item["reason"] == "wrong_tool_call" for item in rejected_wrong)


def _backend(tmp_path: Path):
    state = RestRuntimeState(tmp_path / "state.sqlite3")
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url, json.loads(body) if body else None))
        if url.endswith("/inbox/read"):
            return 200, json.dumps({
                "cursor": "33333333-3333-4333-8333-333333333333",
                "messages": [{"message_id": "44444444-4444-4444-8444-444444444444", "content": "hello beta", "inbox_sequence": 1}],
            }).encode()
        if url.endswith("/messages"):
            return 201, json.dumps({"message_id": "m-sent", "status": "delivered"}).encode()
        if url.endswith("/receipts"):
            return 200, json.dumps({"receipt_id": "r1", "status": "confirmed"}).encode()
        if url.endswith("/actions"):
            return 200, json.dumps({"action_id": "a1", "outcome": "succeeded"}).encode()
        raise AssertionError(url)

    api = RestRuntimeApi(base_url="https://pdo.example.test", transport=transport)
    backend = HostToolBackend(
        api=api, state=state, access_token="A" * 43,
        runtime_registration_public_id="rtreg_tools", runtime_registration_id="reg-uuid",
        agent_public_id="alpha", run_id="run1", attempt_id="att1", fence=1, stage_key="research", run_stage_id="stage-uuid-1",
    )
    return backend, state, calls


def test_host_tools_fetch_persists_pending_proof_and_receipt_confirms_only_native_evidence(tmp_path: Path) -> None:
    backend, state, calls = _backend(tmp_path)
    fetched = backend.handle("routine_peer_read", {"limit": 10})
    message = fetched["messages"][0]
    assert message["content"] == "hello beta"
    assert message["proof"]["fetch_attempt_id"] and message["proof"]["fetch_nonce"]
    assert state.list_pending_messages(runtime_registration_public_id="rtreg_tools", agent_public_id="alpha", run_id="run1")[0].message_id == "44444444-4444-4444-8444-444444444444"
    assert calls[0][2].get("after_cursor") is None and calls[0][2]["fence"] == 1

    backend.bind_tool_call(session_id="sess", turn_id="turn1", tool_call_id="tc1")
    # Discard after fetch: nothing confirmed, no cloud receipt call, pending remains.
    result = backend.confirm_receipts([], session_id="sess")
    assert result["confirmed"] == []
    assert not any(url.endswith("/receipts") for _, url, _ in calls)
    assert state.rest_cursor(runtime_registration_public_id="rtreg_tools", agent_public_id="alpha", run_id="run1") == (None, 0)

    # Same-turn nonce in native completion confirms and advances exact cursor UUID.
    result = backend.confirm_receipts([
        NativeTurnEvidence("sess", "turn1", "tc1", "completed", f"completed payload {message['proof']['fetch_nonce']}"),
    ], session_id="sess")
    assert result["confirmed"] == [message["message_id"]]
    receipt_calls = [body for _, url, body in calls if url.endswith("/receipts")]
    assert len(receipt_calls) == 1 and receipt_calls[0]["basis"] == "turn_evidence"
    assert state.rest_cursor(runtime_registration_public_id="rtreg_tools", agent_public_id="alpha", run_id="run1") == ("44444444-4444-4444-8444-444444444444", 1)
    # Nonce/body never entered SQLite.
    raw = (tmp_path / "state.sqlite3").read_bytes()
    assert message["proof"]["fetch_nonce"].encode() not in raw
    assert b"hello beta" not in raw


def test_host_tools_force_reported_agent_and_pipe_requires_scoped_session_token(tmp_path: Path) -> None:
    backend, _, calls = _backend(tmp_path)
    sent = backend.handle("routine_peer_send", {"recipient_agent_public_id": "beta", "content": "value-42"})
    assert sent["message_id"] == "m-sent"
    action = backend.handle("routine_report_action", {"action_id": "a1", "kind": "file_write", "outcome": "succeeded", "provenance": "verified_host_product"})
    assert action["action_id"] == "a1"
    action_call = next(body for _, url, body in calls if url.endswith("/actions"))
    assert action_call["provenance"] == "reported_agent"

    async def scenario():
        paths = RuntimePaths(tmp_path / "home")
        paths.home.mkdir(parents=True, exist_ok=True)
        received = []

        async def handler(request):
            received.append(request)
            return {"ok": True, "messages": []}

        server = HostPipeServer(
            paths=paths, binding_public_id="lrb_pipe", agent_public_id="alpha",
            attempt_id="att1", fence=1, handler=handler,
        )
        descriptor = await server.start()
        try:
            result = await asyncio.to_thread(call_host_pipe, descriptor, "pdo_inbox", {"limit": 5})
            assert result == {"ok": True, "messages": []}
            assert received == [{"name": "pdo_inbox", "arguments": {"limit": 5}}]
            # Tampered token in a fresh descriptor is rejected; token never in argv/env.
            document = json.loads(descriptor.read_text(encoding="utf-8"))
            document["session_token"] = "wrong-token"
            bad = descriptor.with_name("bad.session.json")
            bad.write_text(json.dumps(document), encoding="utf-8")
            identity = server.session_token
            assert identity not in str(server.descriptor_path)
            with pytest.raises(HostPipeError):
                await asyncio.to_thread(call_host_pipe, bad, "pdo_inbox", {})
        finally:
            await server.close()
        assert not descriptor.exists()

    asyncio.run(scenario())


def test_host_tools_refresh_access_token_on_401_and_replay_pending_send_same_key(tmp_path: Path) -> None:
    from pdo_local_runtime.api_client import RuntimeApiError
    from pdo_local_runtime.host_tools import HostToolBackend
    state = RestRuntimeState(tmp_path / "state.sqlite3")
    tokens_seen = []
    sends = []
    mode = {"deny_once": True, "lose_send": True}

    def transport(method, url, headers, body):
        parsed = json.loads(body) if body else None
        if url.endswith("/inbox/read"):
            tokens_seen.append(headers["Authorization"])
            if mode["deny_once"]:
                mode["deny_once"] = False
                return 401, b'{"error":{"code":"scope_denied","message":"expired"}}'
            return 200, json.dumps({"cursor": None, "messages": []}).encode()
        if url.endswith("/messages"):
            sends.append((headers["Idempotency-Key"], parsed))
            if mode["lose_send"]:
                mode["lose_send"] = False
                raise RuntimeApiError(0, "network_error", "lost send", retryable=True)
            return 201, json.dumps({"message_id": "m-replay", "status": "sent"}).encode()
        return 200, b"{}"

    refreshed = {"n": 0}
    def refresh():
        refreshed["n"] += 1
        return "B" * 43

    staging = tmp_path / "spool"
    backend = HostToolBackend(
        api=RestRuntimeApi(base_url="https://pdo.example.test", transport=transport),
        state=state, access_token="A" * 43,
        runtime_registration_public_id="rtreg_tools", runtime_registration_id="reg-uuid",
        agent_public_id="alpha", run_id="run1", attempt_id="att1", fence=1,
        stage_key="research", run_stage_id="stage-uuid-1",
        refresh_token=refresh, staging_dir=staging,
    )
    backend.handle("routine_peer_read", {"limit": 5})
    assert refreshed["n"] == 1
    assert tokens_seen == ["Bearer " + "A" * 43, "Bearer " + "B" * 43]

    with pytest.raises(RuntimeApiError):
        backend.handle("routine_peer_send", {"recipient_agent_public_id": "beta", "content": "persisted-value"})
    staged_files = list(staging.glob("*.json"))
    assert len(staged_files) == 1 and staged_files[0].stat().st_mode
    pending = [o for o in state.list_operations(state="pending") if o.operation == "message"]
    assert len(pending) == 1
    # New backend after restart retries same payload; must reuse exact persisted key and staged body.
    backend2 = HostToolBackend(
        api=RestRuntimeApi(base_url="https://pdo.example.test", transport=transport),
        state=RestRuntimeState(tmp_path / "state.sqlite3"), access_token="B" * 43,
        runtime_registration_public_id="rtreg_tools", runtime_registration_id="reg-uuid",
        agent_public_id="alpha", run_id="run1", attempt_id="att1", fence=1,
        stage_key="research", run_stage_id="stage-uuid-1",
        refresh_token=refresh, staging_dir=staging,
    )
    result = backend2.handle("routine_peer_send", {"recipient_agent_public_id": "beta", "content": "persisted-value"})
    assert result["message_id"] == "m-replay"
    assert sends[0][0] == sends[1][0]
    assert sends[0][1] == sends[1][1]
    assert list(staging.glob("*.json")) == []
