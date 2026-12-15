"""ACP harness base, clean environment, MCP descriptor and native action capture."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pdo_local_runtime.host_tools import NativeTurnEvidence

ROUTINE_ALLOWED_TOOLS = frozenset({"routine_peer_read", "pdo_inbox", "routine_peer_send", "routine_report_action"})
_SENSITIVE_ENV_MARKERS = ("PDO", "LOCAL_RUNTIME", "ENROLLMENT", "SESSION_TOKEN", "EVENT_ID", "PROOF_NONCE")
_SAFE_ENV_NAMES = {
    "PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP", "TMP",
    "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "OS", "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE", "SYSTEMDRIVE", "USERNAME", "USERDOMAIN", "LANG",
}


class HarnessUnavailableError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class HarnessRunResult:
    session_id: str
    turn_id: str
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    final_text: str = ""
    stop_reason: str = "end_turn"
    raw_update_count: int = 0

    def native_evidence(self) -> list[NativeTurnEvidence]:
        evidence: list[NativeTurnEvidence] = []
        for event in self.tool_events:
            evidence.append(
                NativeTurnEvidence(
                    session_id=event["session_id"],
                    turn_id=event["turn_id"],
                    tool_call_id=event["tool_call_id"],
                    outcome=event["outcome"],
                    text=str(event.get("text") or ""),
                    tool_name=str(event.get("tool_name") or ""),
                )
            )
        if self.final_text:
            evidence.append(
                NativeTurnEvidence(
                    session_id=self.session_id,
                    turn_id=self.turn_id,
                    tool_call_id="__turn_result__",
                    outcome="completed",
                    text=self.final_text,
                )
            )
        return evidence


def clean_child_env(source: dict[str, str] | None = None, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    env_source = dict(os.environ if source is None else source)
    cleaned: dict[str, str] = {}
    for key, value in env_source.items():
        upper = key.upper()
        if any(marker in upper for marker in _SENSITIVE_ENV_MARKERS):
            continue
        if upper in _SAFE_ENV_NAMES or upper.startswith("LC_"):
            cleaned[key] = value
    if extra:
        for key, value in extra.items():
            upper = key.upper()
            if any(marker in upper for marker in _SENSITIVE_ENV_MARKERS):
                continue
            cleaned[key] = value
    return cleaned


def mcp_server_descriptor(descriptor_path: str | Path, *, executable: str | None = None) -> dict[str, Any]:
    command = executable or sys.executable
    return {
        "name": "pdo-local-runtime",
        "command": command,
        "args": ["-m", "pdo_local_runtime.cli", "mcp-proxy", "--session-file", str(descriptor_path)],
        "env": [],
    }


def resolve_executable(env_name: str, candidates: Sequence[str]) -> str:
    override = os.environ.get(env_name, "").strip()
    if override:
        path = Path(override)
        if path.is_file():
            return str(path)
        resolved = shutil.which(override)
        if resolved:
            return resolved
        raise HarnessUnavailableError(f"{env_name.lower()}_unavailable")
    for candidate in candidates:
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    raise HarnessUnavailableError(f"{env_name.lower()}_unavailable")


class AcpHarnessAdapter:
    """Minimal bounded ACP stdio client for installed Codex/Hermes harnesses."""

    harness_kind = "generic"
    startup_timeout = 20.0
    prompt_timeout = 600.0

    def __init__(
        self,
        *,
        command: str,
        args: Sequence[str] = (),
        startup_timeout: float | None = None,
        prompt_timeout: float | None = None,
        environment: dict[str, str] | None = None,
        mcp_executable: str | None = None,
        permission_policy: Callable[[dict[str, Any]], str | None] | None = None,
    ) -> None:
        self.command = command
        self.args = list(args)
        self.startup_timeout = float(self.startup_timeout if startup_timeout is None else startup_timeout)
        self.prompt_timeout = float(self.prompt_timeout if prompt_timeout is None else prompt_timeout)
        self.environment = clean_child_env(environment)
        self.mcp_executable = mcp_executable
        self._permission_policy = permission_policy
        self._request_id = 0
        self._session_id: str | None = None
        self._process: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._reader: threading.Thread | None = None

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def _reader_loop(self, stream: Any) -> None:
        try:
            for line in stream:
                self._lines.put(line)
        finally:
            self._lines.put(None)

    def _send(self, document: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise HarnessUnavailableError("acp_not_started")
        process.stdin.write(json.dumps(document, separators=(",", ":")) + "\n")
        process.stdin.flush()

    def _read(self, timeout: float) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("acp_timeout")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError("acp_timeout") from None
            if line is None:
                return None
            text = line.strip()
            if not text:
                continue
            try:
                value = json.loads(text)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value

    def _start(self, descriptor_path: str | Path, cwd: str) -> None:
        # Each ACP child owns a fresh read channel; a closed child's queued EOF
        # must never leak into the next stage/process on a reused adapter.
        self._lines = queue.Queue()
        self._reader = None
        self._process = subprocess.Popen(
            [self.command, *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=cwd,
            env=self.environment,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._reader_loop, args=(self._process.stdout,), daemon=True)
        self._reader.start()
        self._send({
            "jsonrpc": "2.0", "id": self._next_id(), "method": "initialize",
            "params": {"protocolVersion": 1, "clientCapabilities": {}, "clientInfo": {"name": "pdo-local-runtime", "version": "0.1.0"}},
        })
        response = self._read(self.startup_timeout)
        if response is None or "result" not in response:
            raise HarnessUnavailableError("acp_initialize_failed")
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        session_id_request = self._next_id()
        self._send({
            "jsonrpc": "2.0", "id": session_id_request, "method": "session/new",
            "params": {"cwd": cwd, "mcpServers": [mcp_server_descriptor(descriptor_path, executable=self.mcp_executable)]},
        })

    def _ensure_started(self, descriptor_path: str | Path, cwd: str) -> str:
        self._start(descriptor_path, cwd)
        response = self._read(self.startup_timeout)
        if response is None or not isinstance(response.get("result"), dict):
            raise HarnessUnavailableError("acp_session_failed")
        session_id = str(response["result"].get("sessionId") or "")
        if not session_id:
            raise HarnessUnavailableError("acp_session_failed")
        self._session_id = session_id
        return session_id

    def run_stage(self, *, descriptor_path: str | Path, prompt: str, cwd: str | Path) -> HarnessRunResult:
        tool_events: dict[str, dict[str, Any]] = {}
        final_text = ""
        stop_reason = "end_turn"
        raw_updates = 0
        try:
            session_id = self._ensure_started(descriptor_path, str(cwd))
            turn_id = f"turn-{self._next_id()}"
            prompt_request = self._next_id()
            self._send({
                "jsonrpc": "2.0", "id": prompt_request, "method": "session/prompt",
                "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": prompt}]},
            })
            deadline = time.monotonic() + self.prompt_timeout
            while True:
                response = self._read(max(0.1, deadline - time.monotonic()))
                if response is None:
                    raise HarnessUnavailableError("acp_stream_closed")
                if "id" in response and response.get("id") == prompt_request:
                    if "error" in response:
                        raise HarnessUnavailableError("acp_prompt_failed")
                    result = response.get("result") or {}
                    stop_reason = str(result.get("stopReason") or "end_turn")
                    break
                method = response.get("method")
                params = response.get("params") or {}
                if method and "id" in response and "result" not in response and "error" not in response:
                    self._answer_inbound_request(response, tool_events)
                    continue
                if method == "session/update" and isinstance(params, dict):
                    raw_updates += 1
                    update = params.get("update") or {}
                    if not isinstance(update, dict):
                        continue
                    kind = str(update.get("sessionUpdate") or "")
                    if kind in {"tool_call", "tool_call_update"}:
                        call_id = str(update.get("toolCallId") or "")
                        if not call_id:
                            continue
                        raw_title = str(update.get("title") or "")
                        explicit_name = str(update.get("toolName") or update.get("name") or "")
                        derived_name = ""
                        if "__" in raw_title:
                            derived_name = raw_title.rsplit("__", 1)[-1]
                        elif "." in raw_title:
                            derived_name = raw_title.rsplit(".", 1)[-1]
                        if derived_name not in ROUTINE_ALLOWED_TOOLS:
                            derived_name = ""
                        existing = tool_events.get(call_id, {
                            "session_id": session_id, "turn_id": turn_id,
                            "tool_call_id": call_id, "kind": str(update.get("kind") or "other"),
                            "title": raw_title,
                            "tool_name": explicit_name or derived_name,
                            "status": "in_progress", "outcome": "failed", "text": "",
                        })
                        status = str(update.get("status") or existing["status"])
                        existing["status"] = status
                        existing["outcome"] = _map_status(status)
                        content = update.get("content")
                        if content is not None:
                            existing["text"] = _flatten_text(content)
                        elif update.get("rawOutput") is not None:
                            existing["text"] = _flatten_text(update.get("rawOutput"))
                        tool_events[call_id] = existing
                    elif kind == "agent_message" or kind == "agent_message_chunk":
                        content = update.get("content")
                        if content is not None:
                            final_text += _flatten_text(content)
        finally:
            self.close()
        if stop_reason.strip().lower() in {"cancelled", "canceled", "failed", "error", "refused"}:
            raise HarnessUnavailableError("acp_prompt_failed")
        for event in tool_events.values():
            if event["status"] in {"pending", "in_progress"}:
                event["outcome"] = "cancelled"
                event["status"] = "failed"
        return HarnessRunResult(
            session_id=session_id,
            turn_id=turn_id,
            tool_events=list(tool_events.values()),
            final_text=final_text,
            stop_reason=stop_reason,
            raw_update_count=raw_updates,
        )

    def _answer_inbound_request(self, request: dict[str, Any], tool_events: dict[str, dict[str, Any]]) -> None:
        """Route harness inbound JSON-RPC requests to bounded governed outcomes."""
        method = str(request.get("method") or "")
        request_id = request.get("id")
        if method == "session/request_permission":
            params = request.get("params") or {}
            options = params.get("options") if isinstance(params, dict) else None
            option_ids = {str(item.get("optionId")) for item in options if isinstance(item, dict) and item.get("optionId") is not None} if isinstance(options, list) else set()
            chosen: str | None = None
            if isinstance(params, dict):
                if self._permission_policy is not None:
                    try:
                        candidate = self._permission_policy(dict(params))
                    except Exception:  # noqa: BLE001 - policy failures fail closed
                        candidate = None
                    if isinstance(candidate, str) and candidate in option_ids:
                        chosen = candidate
                else:
                    # Governed daemon policy: authorize only the daemon's approved
                    # routine MCP capability, correlated by exact toolCallId to an
                    # observed native tool_call event/title. Shell/write remain governed.
                    tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
                    call_id = str(tool_call.get("toolCallId") or "")
                    observed = tool_events.get(call_id)
                    if observed is not None and str(observed.get("tool_name") or "") in ROUTINE_ALLOWED_TOOLS:
                        allow_ids = [
                            str(item.get("optionId"))
                            for item in (options or [])
                            if isinstance(item, dict) and item.get("optionId") is not None and str(item.get("kind") or "") in {"allow_once", "allow_always"}
                        ]
                        preferred = [oid for oid in allow_ids if oid in option_ids]
                        if preferred:
                            chosen = preferred[0]
            result: dict[str, Any] = (
                {"outcome": {"outcome": "selected", "optionId": chosen}}
                if chosen is not None
                else {"outcome": {"outcome": "cancelled"}}
            )
            self._send({"jsonrpc": "2.0", "id": request_id, "result": result})
            return
        self._send({
            "jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32601, "message": "method not supported by governed host"},
        })

    def cancel_session(self) -> bool:
        """Request controlled native ACP session cancellation (no client termination)."""
        process = self._process
        session_id = self._session_id
        if process is None or process.poll() is not None or not session_id or process.stdin is None:
            return False
        try:
            process.stdin.write(json.dumps({
                "jsonrpc": "2.0", "method": "session/cancel",
                "params": {"sessionId": session_id},
            }, separators=(",", ":")) + "\n")
            process.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def cancel(self) -> None:
        """Synchronously terminate the exact owned child (safe from another thread)."""
        process = self._process
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass

    def close(self) -> None:
        self._session_id = None
        process = self._process
        self._process = None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except OSError:
            pass
        try:
            process.terminate()
            process.wait(timeout=2.0)
        except Exception:  # noqa: BLE001 - best effort cleanup
            try:
                process.kill()
            except OSError:
                pass
        reader = self._reader
        if reader is not None and reader.is_alive():
            reader.join(timeout=1.0)
        self._reader = None
        while True:
            try:
                self._lines.get_nowait()
            except queue.Empty:
                break


def _map_status(status: str) -> str:
    value = status.strip().lower()
    if value in {"completed", "succeeded", "success", "ok"}:
        return "succeeded"
    if value in {"failed", "error"}:
        return "failed"
    if value in {"denied", "rejected", "cancelled", "canceled"}:
        return "denied" if value in {"denied", "rejected"} else "cancelled"
    return "failed"


def _flatten_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(part for part in (_flatten_text(item) for item in value) if part)
    if isinstance(value, dict):
        if isinstance(value.get("text"), str):
            return value["text"]
        if isinstance(value.get("content"), (str, list, dict)):
            return _flatten_text(value["content"])
    return ""


def grounded_action_events(
    events: list[dict[str, Any]],
    fetched_messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Map observed native tool events to grounded_host action reports.

    input_message_ids is populated only if the same native tool event text
    actually carries a fetched message body or its per-message nonce. Mere
    turn-context availability is never equated with grounded use.
    """
    reports: list[dict[str, Any]] = []
    for event in events:
        text = str(event.get("text") or "")
        tool_name = str(event.get("tool_name") or "")
        title = str(event.get("title") or "")
        # Routine inbox MCP calls stay in ordinary History as tool activity, but
        # retrieving a message is not evidence of acting on peer input.
        if event.get("tool_call_id", "").startswith("routine_"):
            continue
        inbox_tool = tool_name in {"routine_peer_read", "pdo_inbox"} or any(
            name in title for name in ("routine_peer_read", "pdo_inbox")
        )
        grounded: list[str] = []
        if not inbox_tool:
            for message in fetched_messages:
                nonce = (message.get("proof") or {}).get("fetch_nonce")
                if (nonce and nonce in text) or (
                    str(message.get("message_id") or "") and str(message.get("message_id")) in text
                ):
                    grounded.append(str(message["message_id"]))
        reports.append({
            "action_id": f"{event.get('session_id')}:{event.get('tool_call_id')}",
            "kind": event.get("kind") or "other",
            "title": event.get("title") or "",
            "tool_call_id": event.get("tool_call_id"),
            "outcome": event.get("outcome") or "failed",
            "input_message_ids": grounded,
            "evidence": {"session_id": event.get("session_id"), "turn_id": event.get("turn_id"), "native_title": event.get("title") or ""},
            "context_message_ids": [str(m["message_id"]) for m in fetched_messages],
            "context_provenance": "turn_context",
        })
    return reports
