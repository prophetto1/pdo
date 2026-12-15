from __future__ import annotations

import io
import json

from pdo_local_runtime.mcp_proxy import ALLOWED_TOOLS, McpProxy


def test_mcp_proxy_initialize_lists_exact_four_tools_and_dispatches_host_only() -> None:
    calls = []

    def call_host(name, arguments):
        calls.append((name, arguments))
        return {"status": "fetched", "items": []}

    proxy = McpProxy(call_host=call_host)
    initialized = proxy.handle({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
    })
    assert initialized["result"]["protocolVersion"] == "2024-11-05"
    assert initialized["result"]["capabilities"]["tools"]["listChanged"] is False

    listed = proxy.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [tool["name"] for tool in listed["result"]["tools"]]
    assert len(names) == 4 and set(names) == set(ALLOWED_TOOLS)
    assert "routine_confirm_receipt" not in names

    response = proxy.handle({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "routine_peer_read", "arguments": {"limit": 10}},
    })
    assert calls == [("routine_peer_read", {"limit": 10})]
    assert response["result"]["isError"] is False
    assert json.loads(response["result"]["content"][0]["text"]) == {"status": "fetched", "items": []}

    denied = proxy.handle({
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "routine_confirm_receipt", "arguments": {}},
    })
    assert "error" in denied and calls == [("routine_peer_read", {"limit": 10})]


def test_mcp_proxy_never_exposes_cloud_credentials_and_stdio_roundtrip() -> None:
    captured = {}

    def call_host(name, arguments):
        captured["called"] = (name, arguments)
        return {"ok": True}

    proxy = McpProxy(call_host=call_host)
    stdin = io.StringIO("\n".join([
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "routine_report_action", "arguments": {"action_id": "a1", "kind": "file_write", "outcome": "failed", "failure_reason": "x"}}}),
    ]) + "\n")
    stdout = io.StringIO()
    proxy.serve_stdio(stdin, stdout)
    lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1 and lines[0]["id"] == 1
    assert captured["called"][0] == "routine_report_action"
    # Proxy response carries only tool result; no host/cloud credential exists in proxy state.
    assert "access_token" not in stdout.getvalue()
    assert "Authorization" not in stdout.getvalue()
