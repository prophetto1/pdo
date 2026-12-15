"""Deterministic ACP stdio harness for the Phase 3 real API fixture (synthetic inference only)."""

from __future__ import annotations

import json
import sys
import time

from pdo_local_runtime.host_pipe import call_host_pipe


def main() -> int:
    role = sys.argv[1] if len(sys.argv) > 1 else "alpha"
    beta_agent = sys.argv[2] if len(sys.argv) > 2 else ""
    marker_path = sys.argv[3] if len(sys.argv) > 3 else ""
    descriptor = ""
    session_id = "fake-session"
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        method = message.get("method")
        request_id = message.get("id")
        if method == "initialize":
            print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": {"protocolVersion": 1, "agentInfo": {"name": "pdo-fixture-acp", "version": "1"}, "capabilities": {}}}), flush=True)
        elif method == "session/new":
            servers = message.get("params", {}).get("mcpServers", [])
            for server in servers:
                args = server.get("args", [])
                if "--session-file" in args:
                    descriptor = args[args.index("--session-file") + 1]
            print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": {"sessionId": session_id}}), flush=True)
        elif method == "session/prompt":
            if role == "alpha":
                call_host_pipe(descriptor, "routine_peer_send", {"recipient_agent_public_id": beta_agent, "content": "alpha-value-42"})
                print(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message", "content": [{"type": "text", "text": "alpha sent alpha-value-42"}]}}}), flush=True)
            else:
                messages = []
                for _ in range(150):
                    fetched = call_host_pipe(descriptor, "routine_peer_read", {"limit": 10})
                    messages = fetched.get("messages", [])
                    if messages:
                        break
                    time.sleep(0.2)
                if marker_path and not __import__("os").path.exists(marker_path):
                    __import__("pathlib").Path(marker_path).write_text("fetched", encoding="utf-8")
                    time.sleep(60)
                content = messages[0]["content"]
                nonce = messages[0]["proof"]["fetch_nonce"]
                print(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "tool_call", "toolCallId": "tc-fixture-inbox", "toolName": "routine_peer_read", "kind": "mcp_tool", "status": "completed", "content": [{"type": "text", "text": f"read {content} {nonce}"}]}}}), flush=True)
                print(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "tool_call", "toolCallId": "tc-fixture-write", "toolName": "file_write", "kind": "file_write", "status": "completed", "content": [{"type": "text", "text": f"wrote artifact from {content} nonce {nonce}"}]}}}), flush=True)
                print(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message", "content": [{"type": "text", "text": "beta wrote artifact from alpha-value-42"}]}}}), flush=True)
            print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": {"stopReason": "end_turn"}}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
