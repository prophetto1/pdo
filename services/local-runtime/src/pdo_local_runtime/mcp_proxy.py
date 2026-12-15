"""Host-local stdio MCP proxy for the active runtime attempt.

The harness child sees only these MCP tools and a per-launch local session
configuration; it never receives cloud credentials. Tool calls are forwarded to
the host daemon through the injected backend callable (named-pipe transport in
the daemon integration).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, TextIO

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "pdo-local-runtime"
SERVER_VERSION = "0.1.0"
ALLOWED_TOOLS = ("routine_peer_read", "routine_peer_send", "routine_report_action", "pdo_inbox")
_INTERNAL_TOOLS = frozenset({"routine_confirm_receipt"})


class McpProxyError(RuntimeError):
    def __init__(self, code: int, message: str) -> None:
        self.code = int(code)
        super().__init__(message)


def _tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "routine_peer_read",
            "description": "Read peer messages for the active stage attempt; returns fetched messages and per-message proof metadata.",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "after_cursor": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
            },
        },
        {
            "name": "pdo_inbox",
            "description": "Convenience view of the active run inbox; same fetch semantics as routine_peer_read.",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "after_cursor": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
            },
        },
        {
            "name": "routine_peer_send",
            "description": "Send an addressed peer message within the active run.",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["recipient_agent_public_id", "content"],
                "properties": {
                    "recipient_agent_public_id": {"type": "string"},
                    "content": {"type": "string"},
                    "ams_message_id": {"type": "string"},
                    "metadata": {"type": "object"},
                },
            },
        },
        {
            "name": "routine_report_action",
            "description": "Report an agent-observed action record; provenance is always reported_agent.",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action_id", "kind", "outcome"],
                "properties": {
                    "action_id": {"type": "string"},
                    "kind": {"type": "string"},
                    "outcome": {"type": "string", "enum": ["succeeded", "failed", "denied", "cancelled"]},
                    "tool_call_id": {"type": "string"},
                    "result_ref": {"type": "string"},
                    "failure_reason": {"type": "string"},
                    "input_message_ids": {"type": "array", "items": {"type": "string"}},
                    "evidence": {"type": "object"},
                },
            },
        },
    ]


class McpProxy:
    def __init__(self, *, call_host: Callable[[str, dict[str, Any]], Any]) -> None:
        self._call_host = call_host

    def handle(self, message: Mapping[str, Any]) -> dict[str, Any] | None:
        if not isinstance(message, Mapping):
            return self._error(None, -32600, "invalid request")
        request_id = message.get("id")
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return self._error(request_id, -32600, "invalid request")
        if method == "notifications/initialized" or str(method).startswith("notifications/"):
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "capabilities": {"tools": {"listChanged": False}},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": _tool_definitions()}}
        if method == "tools/call":
            params = message.get("params")
            if not isinstance(params, Mapping):
                return self._error(request_id, -32602, "invalid params")
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(name, str) or name in _INTERNAL_TOOLS or name not in ALLOWED_TOOLS:
                return self._error(request_id, -32602, "unknown tool")
            if not isinstance(arguments, Mapping):
                return self._error(request_id, -32602, "invalid tool arguments")
            try:
                result = self._call_host(name, dict(arguments))
            except Exception as error:  # noqa: BLE001 - host error text is already sanitized at boundary
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": str(error) or "tool call failed"}],
                    },
                }
            if isinstance(result, Mapping):
                payload = json.dumps(dict(result), separators=(",", ":"))
            else:
                payload = str(result)
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"isError": False, "content": [{"type": "text", "text": payload}]},
            }
        return self._error(request_id, -32601, "method not found")

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    def serve_stdio(self, stdin: TextIO, stdout: TextIO) -> None:
        for line in stdin:
            text = line.strip()
            if not text:
                continue
            try:
                message = json.loads(text)
            except ValueError:
                response = self._error(None, -32700, "parse error")
            else:
                response = self.handle(message)
            if response is not None:
                stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
                stdout.flush()
