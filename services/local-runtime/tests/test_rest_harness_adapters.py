from __future__ import annotations

import json
import sys
from pathlib import Path

from pdo_local_runtime.harness import clean_child_env, grounded_action_events, mcp_server_descriptor
from pdo_local_runtime.harness_codex import CodexAcpAdapter
from pdo_local_runtime.harness_hermes import HermesAcpAdapter

FAKE_ACP = r'''
import json, sys
for line in sys.stdin:
    if not line.strip():
        continue
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"protocolVersion":1,"agentInfo":{"name":"fake","version":"1"},"capabilities":{}}}), flush=True)
    elif method == "session/new":
        assert any(server["name"] == "pdo-local-runtime" and "mcp-proxy" in server["args"] for server in msg["params"]["mcpServers"])
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"sessionId":"sess-fake"}}), flush=True)
    elif method == "session/prompt":
        sid = msg["params"]["sessionId"]
        print(json.dumps({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":sid,"update":{"sessionUpdate":"tool_call","toolCallId":"tc-write","kind":"file_write","status":"completed","content":[{"type":"text","text":"wrote artifact N-NONCE-123"}]}}}), flush=True)
        print(json.dumps({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":sid,"update":{"sessionUpdate":"tool_call","toolCallId":"tc-denied","kind":"shell","status":"denied","content":[{"type":"text","text":"denied rm"}]}}}), flush=True)
        print(json.dumps({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":sid,"update":{"sessionUpdate":"agent_message","content":[{"type":"text","text":"done result"}]}}}), flush=True)
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"stopReason":"end_turn"}}), flush=True)
'''


def test_clean_env_removes_cloud_credentials_and_descriptor_has_only_local_path(tmp_path: Path) -> None:
    env = clean_child_env({
        "PATH": "C:/bin", "SYSTEMROOT": "C:/Windows",
        "PDO_HOST_CREDENTIAL": "HOST_SECRET", "PDO_LOCAL_RUNTIME_SESSION_TOKEN": "SESSION_SECRET",
        "PDO_SESSION_TOKEN": "SESSION_SECRET", "AUTHORIZATION": "Bearer x", "ENROLLMENT_SECRET": "E_SECRET",
        "OPENAI_API_KEY": "provider-key",
    })
    assert env["PATH"] == "C:/bin"
    for key in ("PDO_HOST_CREDENTIAL", "PDO_LOCAL_RUNTIME_SESSION_TOKEN", "PDO_SESSION_TOKEN", "AUTHORIZATION", "ENROLLMENT_SECRET"):
        assert key not in env
    descriptor = tmp_path / "session.json"
    descriptor.write_text('{"session_token":"LOCAL_TOKEN"}')
    config = mcp_server_descriptor(descriptor)
    assert config["name"] == "pdo-local-runtime"
    assert "mcp-proxy" in config["args"] and str(descriptor) in config["args"]
    assert "LOCAL_TOKEN" not in json.dumps(config)
    assert config["env"] == []


def test_codex_and_hermes_adapters_capture_native_tool_events_and_actions(tmp_path: Path) -> None:
    script = tmp_path / "fake_acp.py"
    script.write_text(FAKE_ACP, encoding="utf-8")
    descriptor = tmp_path / "session.json"
    descriptor.write_text("{}", encoding="utf-8")
    for adapter_cls in (CodexAcpAdapter, HermesAcpAdapter):
        adapter = adapter_cls.for_command(sys.executable, [str(script)])
        result = adapter.run_stage(descriptor_path=descriptor, prompt="work", cwd=tmp_path)
        assert result.session_id == "sess-fake"
        assert result.final_text == "done result"
        assert len(result.tool_events) == 2
        write, denied = result.tool_events
        assert write["tool_call_id"] == "tc-write" and write["outcome"] == "succeeded"
        assert denied["outcome"] == "denied"
        evidence = result.native_evidence()
        assert any(item.tool_call_id == "tc-write" and "N-NONCE-123" in item.text for item in evidence)

    fetched = [
        {"message_id": "m1", "content": "secret payload", "proof": {"fetch_nonce": "N-NONCE-123"}},
        {"message_id": "m2", "content": "unrelated context", "proof": {"fetch_nonce": "OTHER"}},
    ]
    reports = grounded_action_events(result.tool_events, fetched)
    write_report = next(item for item in reports if item["tool_call_id"] == "tc-write")
    denied_report = next(item for item in reports if item["tool_call_id"] == "tc-denied")
    assert write_report["input_message_ids"] == ["m1"]
    assert write_report["context_message_ids"] == ["m1", "m2"]
    assert write_report["context_provenance"] == "turn_context"
    assert denied_report["outcome"] == "denied" and denied_report["input_message_ids"] == []


def test_acp_prompt_error_and_cancelled_stop_are_not_success(tmp_path: Path) -> None:
    import pytest

    from pdo_local_runtime.harness import HarnessUnavailableError
    error_script = tmp_path / "err_acp.py"
    error_script.write_text("""import json,sys
for line in sys.stdin:
 m=json.loads(line)
 if m.get("method")=="initialize": print(json.dumps({"jsonrpc":"2.0","id":m["id"],"result":{}}),flush=True)
 elif m.get("method")=="session/new": print(json.dumps({"jsonrpc":"2.0","id":m["id"],"result":{"sessionId":"s"}}),flush=True)
 elif m.get("method")=="session/prompt": print(json.dumps({"jsonrpc":"2.0","id":m["id"],"error":{"code":-1,"message":"boom"}}),flush=True)
""", encoding="utf-8")
    descriptor = tmp_path / "s.json"; descriptor.write_text("{}")
    adapter = CodexAcpAdapter.for_command(sys.executable, [str(error_script)])
    with pytest.raises(HarnessUnavailableError):
        adapter.run_stage(descriptor_path=descriptor, prompt="x", cwd=tmp_path)
    cancelled_script = tmp_path / "cancel_acp.py"
    cancelled_script.write_text("""import json,sys
for line in sys.stdin:
 m=json.loads(line)
 if m.get("method")=="initialize": print(json.dumps({"jsonrpc":"2.0","id":m["id"],"result":{}}),flush=True)
 elif m.get("method")=="session/new": print(json.dumps({"jsonrpc":"2.0","id":m["id"],"result":{"sessionId":"s"}}),flush=True)
 elif m.get("method")=="session/prompt": print(json.dumps({"jsonrpc":"2.0","id":m["id"],"result":{"stopReason":"cancelled"}}),flush=True)
""", encoding="utf-8")
    with pytest.raises(HarnessUnavailableError):
        HermesAcpAdapter.for_command(sys.executable, [str(cancelled_script)]).run_stage(descriptor_path=descriptor, prompt="x", cwd=tmp_path)


def test_acp_adapter_repeated_stages_reuses_binding_with_clean_child_channel(tmp_path: Path) -> None:
    script = tmp_path / "fake_acp.py"
    script.write_text(FAKE_ACP, encoding="utf-8")
    descriptor = tmp_path / "session.json"
    descriptor.write_text("{}", encoding="utf-8")
    adapter = CodexAcpAdapter.for_command(sys.executable, [str(script)])
    first = adapter.run_stage(descriptor_path=descriptor, prompt="stage one", cwd=tmp_path)
    second = adapter.run_stage(descriptor_path=descriptor, prompt="stage two", cwd=tmp_path)
    assert first.session_id == "sess-fake" and second.session_id == "sess-fake"
    assert first.final_text == "done result" and second.final_text == "done result"
    assert len(second.tool_events) == 2
    assert adapter._process is None and adapter._reader is None


PERMISSION_ACP = r'''
import json, sys
for line in sys.stdin:
    if not line.strip():
        continue
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"protocolVersion":1}}), flush=True)
    elif method == "session/new":
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"sessionId":"sess-perm"}}), flush=True)
    elif method == "session/prompt":
        sid = msg["params"]["sessionId"]
        print(json.dumps({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":sid,"update":{"sessionUpdate":"tool_call","toolCallId":"tc-read","title":"mcp__pdo__routine_peer_read","kind":"other","status":"completed","content":[{"type":"text","text":"read result"}]}}}), flush=True)
        print(json.dumps({"jsonrpc":"2.0","id":"perm-1","method":"session/request_permission","params":{"sessionId":sid,"toolCall":{"toolCallId":"tc-read"},"options":[{"optionId":"allow-once","name":"Allow once","kind":"allow_once"},{"optionId":"deny-once","name":"Deny","kind":"reject_once"}]}}), flush=True)
        while True:
            reply = json.loads(sys.stdin.readline())
            if reply.get("id") == "perm-1":
                outcome = ((reply.get("result") or {}).get("outcome") or {})
                print(json.dumps({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":sid,"update":{"sessionUpdate":"agent_message","content":[{"type":"text","text":"permission:" + json.dumps(outcome, sort_keys=True)}]}}}), flush=True)
                break
        print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":{"stopReason":"end_turn"}}), flush=True)
'''


def test_acp_inbound_permission_request_gets_bounded_governed_outcome(tmp_path: Path) -> None:
    script = tmp_path / "perm_acp.py"
    script.write_text(PERMISSION_ACP, encoding="utf-8")
    descriptor = tmp_path / "session.json"
    descriptor.write_text("{}", encoding="utf-8")
    routine = CodexAcpAdapter.for_command(sys.executable, [str(script)]).run_stage(
        descriptor_path=descriptor, prompt="x", cwd=tmp_path,
    )
    # Default governed daemon policy allows exact correlated routine MCP capability only.
    assert '"optionId": "allow-once"' in routine.final_text
    assert routine.tool_events[0]["title"] == "mcp__pdo__routine_peer_read"
    assert routine.tool_events[0]["kind"] == "other"
    assert routine.tool_events[0]["tool_name"] == "routine_peer_read"
    shell_script = tmp_path / "shell_perm_acp.py"
    shell_script.write_text(PERMISSION_ACP.replace("mcp__pdo__routine_peer_read", "mcp.pdo-local-runtime.routine_peer_read").replace("routine_peer_read", "shell_command"), encoding="utf-8")
    denied = CodexAcpAdapter.for_command(sys.executable, [str(shell_script)]).run_stage(
        descriptor_path=descriptor, prompt="x", cwd=tmp_path,
    )
    assert '"outcome": "cancelled"' in denied.final_text
    allowed_adapter = CodexAcpAdapter.for_command(sys.executable, [str(shell_script)])
    allowed_adapter._permission_policy = lambda params: "allow-once"
    allowed = allowed_adapter.run_stage(descriptor_path=descriptor, prompt="x", cwd=tmp_path)
    assert '"optionId": "allow-once"' in allowed.final_text
    # Dotted Codex title normalizes to the same routine capability; native title/kind stay separate.
    assert denied.tool_events[0]["title"] == "mcp.pdo-local-runtime.shell_command"
    assert denied.tool_events[0]["kind"] == "other"
    assert denied.tool_events[0]["tool_name"] == ""
    reports = grounded_action_events(routine.tool_events, [])
    assert reports[0]["kind"] == "other"
    assert reports[0]["evidence"]["native_title"] == "mcp__pdo__routine_peer_read"
    dotted = tmp_path / "dotted_acp.py"
    dotted.write_text(PERMISSION_ACP.replace("mcp__pdo__routine_peer_read", "mcp.pdo-local-runtime.routine_peer_read"), encoding="utf-8")
    dotted_result = CodexAcpAdapter.for_command(sys.executable, [str(dotted)]).run_stage(descriptor_path=descriptor, prompt="x", cwd=tmp_path)
    assert dotted_result.tool_events[0]["tool_name"] == "routine_peer_read"
    assert '"optionId": "allow-once"' in dotted_result.final_text


def test_acp_cancel_kills_exact_owned_child_before_post_cancel_write(tmp_path: Path) -> None:
    import asyncio
    import time
    script = tmp_path / "slow_acp.py"
    marker = tmp_path / "post_cancel_marker.txt"
    script.write_text(f'''import json,sys,time,pathlib
for line in sys.stdin:
    if not line.strip(): continue
    m=json.loads(line)
    if m.get("method")=="initialize": print(json.dumps({{"jsonrpc":"2.0","id":m["id"],"result":{{"protocolVersion":1}}}}),flush=True)
    elif m.get("method")=="session/new": print(json.dumps({{"jsonrpc":"2.0","id":m["id"],"result":{{"sessionId":"s"}}}}),flush=True)
    elif m.get("method")=="session/prompt":
        time.sleep(0.8)
        pathlib.Path({str(marker)!r}).write_text("wrote after cancel",encoding="utf-8")
        print(json.dumps({{"jsonrpc":"2.0","id":m["id"],"result":{{"stopReason":"end_turn"}}}}),flush=True)
''', encoding="utf-8")
    descriptor = tmp_path / "session.json"
    descriptor.write_text("{}", encoding="utf-8")
    adapter = CodexAcpAdapter.for_command(sys.executable, [str(script)])
    async def scenario():
        task = asyncio.create_task(asyncio.to_thread(adapter.run_stage, descriptor_path=descriptor, prompt="slow", cwd=tmp_path))
        for _ in range(100):
            if adapter._process is not None:
                break
            await asyncio.sleep(0.01)
        adapter.cancel()
        try:
            await asyncio.wait_for(task, timeout=3.0)
        except Exception:  # noqa: BLE001, S110 - cancelled child worker may raise
            pass
    asyncio.run(scenario())
    time.sleep(1.0)
    assert not marker.exists()
    assert adapter._process is None and adapter._reader is None


def test_grounded_action_events_ignores_inbox_read_and_identical_short_body_without_nonce():
    fetched = [
        {"message_id": "m1", "content": "ready", "proof": {"fetch_nonce": "nonce-one"}},
        {"message_id": "m2", "content": "ready", "proof": {"fetch_nonce": "nonce-two"}},
    ]
    events = [
        {
            "session_id": "s", "turn_id": "t1", "tool_call_id": "tc-read",
            "tool_name": "routine_peer_read", "kind": "read", "title": "routine_peer_read",
            "outcome": "succeeded", "text": "ready",
        },
        {
            "session_id": "s", "turn_id": "t1", "tool_call_id": "tc-other",
            "tool_name": "shell", "kind": "shell", "title": "Booking status",
            "outcome": "succeeded", "text": "Booking status: ready for pickup.",
        },
    ]
    reports = grounded_action_events(events, fetched)
    assert len(reports) == 2
    assert all(report["input_message_ids"] == [] for report in reports)
    assert {report["tool_call_id"] for report in reports} == {"tc-read", "tc-other"}


def test_grounded_action_events_links_on_exact_nonce_and_bind_turn_drops_old_pending(tmp_path):
    from pdo_local_runtime.host_tools import HostToolBackend

    fetched = [{"message_id": "m1", "content": "ready", "proof": {"fetch_nonce": "nonce-one"}}]
    reports = grounded_action_events(
        [{
            "session_id": "s", "turn_id": "t1", "tool_call_id": "tc-use",
            "tool_name": "file_write", "kind": "file_write", "title": "write",
            "outcome": "succeeded", "text": "wrote result using nonce-one",
        }],
        fetched,
    )
    assert reports[0]["input_message_ids"] == ["m1"]
    # Per-turn proof isolation: a second bind_turn clears old native nonce rows.
    backend = HostToolBackend.__new__(HostToolBackend)
    backend._bound_turn_id = "turn-1"
    backend._live_pending = {
        "m1": {"message_id": "m1", "fetch_nonce": "nonce-one", "session_id": "s", "turn_id": "turn-1", "_bound_turn": "turn-1"},
        "m2": {"message_id": "m2", "fetch_nonce": "nonce-two", "session_id": "", "turn_id": "default"},
    }
    backend.bind_turn(session_id="s", turn_id="turn-2")
    assert set(backend._live_pending) == {"m2"}
    assert backend._live_pending["m2"]["turn_id"] == "turn-2"
