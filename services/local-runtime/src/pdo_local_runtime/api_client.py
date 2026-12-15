"""REST + SSE runtime protocol client for the Phase 3 local host."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


class RuntimeApiError(RuntimeError):
    def __init__(
        self, status: int, code: str, message: str, *, retryable: bool = False, details: dict[str, Any] | None = None
    ) -> None:
        self.status = int(status)
        self.code = str(code)
        self.retryable = bool(retryable)
        self.details = dict(details or {})
        super().__init__(f"{self.code}: {message}")


def default_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    request = urllib.request.Request(url=url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30.0) as response:
            return int(response.status), response.read(2_000_000)
    except urllib.error.HTTPError as error:
        return int(error.code), error.read(2_000_000) if error.fp is not None else b""
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RuntimeApiError(0, "network_error", "runtime API is unavailable", retryable=True) from None


def _parse_error(status: int, raw: bytes) -> RuntimeApiError:
    try:
        payload = json.loads(raw.decode("utf-8"))
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        code = str(error.get("code") or f"http_{status}")
        message = str(error.get("message") or "runtime request failed")
        retryable = bool(error.get("retryable", False))
        details = error.get("details")
        if not isinstance(details, dict):
            details = {}
    except (UnicodeDecodeError, ValueError):
        code, message, retryable, details = f"http_{status}", "runtime request failed", status >= 500, {}
    return RuntimeApiError(status, code, message, retryable=retryable, details=details)


class RestRuntimeApi:
    def __init__(self, *, base_url: str, transport: Transport = default_transport) -> None:
        self.base_url = str(base_url).rstrip("/")
        self._transport = transport

    def _call(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        bearer: str | None = None,
        idempotency_key: str | None = None,
        allow_statuses: tuple[int, ...] = (200, 201, 204),
    ) -> tuple[int, Any]:
        headers: dict[str, str] = {}
        encoded = None
        if body is not None:
            encoded = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        status, raw = self._transport(method, f"{self.base_url}{path}", headers, encoded)
        if status not in allow_statuses:
            raise _parse_error(status, raw)
        if status == 204 or not raw:
            return status, None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise RuntimeApiError(status, "invalid_response", "runtime API response is invalid") from None
        return status, payload

    def register_runtime(
        self,
        *,
        host_credential: str,
        organization_public_id: str,
        project_public_id: str,
        agent_public_id: str,
        room_session_id: str,
        harness_profile_id: str,
        model_profile_id: str | None = None,
        idempotency_key: str,
        capabilities: list[str] | None = None,
    ) -> dict[str, Any]:
        _, payload = self._call(
            "POST",
            "/api/runtime/v1/hosts/runtime-registrations",
            bearer=host_credential,
            idempotency_key=idempotency_key,
            body={
                "organization_public_id": organization_public_id,
                "project_public_id": project_public_id,
                "agent_public_id": agent_public_id,
                "room_session_id": room_session_id,
                "harness_profile_id": harness_profile_id,
                "model_profile_id": model_profile_id,
                "capabilities": capabilities,
            },
        )
        return dict(payload)

    def refresh_registration(self, *, registration_id: str, refresh_token: str, idempotency_key: str) -> dict[str, Any]:
        _, payload = self._call(
            "POST",
            f"/api/runtime/v1/runtime-registrations/{urllib.parse.quote(registration_id)}/refresh",
            idempotency_key=idempotency_key,
            body={"refresh_token": refresh_token},
        )
        return dict(payload)

    def deregister(self, *, registration_id: str, access_token: str) -> None:
        self._call(
            "DELETE",
            f"/api/runtime/v1/runtime-registrations/{urllib.parse.quote(registration_id)}",
            bearer=access_token,
            allow_statuses=(200, 204),
        )

    def claim(
        self,
        *,
        registration_id: str,
        access_token: str,
        idempotency_key: str,
        lease_seconds: int = 120,
    ) -> dict[str, Any] | None:
        status, payload = self._call(
            "POST",
            f"/api/runtime/v1/runtime-registrations/{urllib.parse.quote(registration_id)}/stage-attempts/claim",
            bearer=access_token,
            idempotency_key=idempotency_key,
            body={"lease_seconds": lease_seconds},
            allow_statuses=(200, 204),
        )
        return None if status == 204 else dict(payload)

    def heartbeat(self, *, attempt_id: str, fence: int, access_token: str, idempotency_key: str) -> dict[str, Any]:
        _, payload = self._call(
            "POST",
            f"/api/runtime/v1/stage-attempts/{urllib.parse.quote(attempt_id)}/heartbeat",
            bearer=access_token,
            idempotency_key=idempotency_key,
            body={"fence": int(fence)},
        )
        return dict(payload)

    def inbox_read(
        self,
        *,
        attempt_id: str,
        fence: int,
        access_token: str,
        idempotency_key: str,
        after_cursor: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"fence": int(fence), "limit": int(limit)}
        if after_cursor is not None:
            body["after_cursor"] = after_cursor
        _, payload = self._call(
            "POST",
            f"/api/runtime/v1/stage-attempts/{urllib.parse.quote(attempt_id)}/inbox/read",
            bearer=access_token,
            idempotency_key=idempotency_key,
            body=body,
        )
        return dict(payload)

    def send_message(
        self,
        *,
        attempt_id: str,
        fence: int,
        access_token: str,
        idempotency_key: str,
        recipient_agent_public_id: str,
        content: str,
        ams_message_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "fence": int(fence),
            "recipient_agent_public_id": recipient_agent_public_id,
            "content": content,
        }
        if ams_message_id is not None:
            body["ams_message_id"] = ams_message_id
        if metadata is not None:
            body["metadata"] = metadata
        _, payload = self._call(
            "POST",
            f"/api/runtime/v1/stage-attempts/{urllib.parse.quote(attempt_id)}/messages",
            bearer=access_token,
            idempotency_key=idempotency_key,
            body=body,
        )
        return dict(payload)

    def confirm_receipt(
        self,
        *,
        attempt_id: str,
        fence: int,
        access_token: str,
        idempotency_key: str,
        message_id: str,
        basis: str,
        proof_ref: str,
        context: dict[str, Any],
        recipient_agent_public_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "fence": int(fence),
            "message_id": message_id,
            "basis": basis,
            "proof_ref": proof_ref,
            "context": context,
        }
        if recipient_agent_public_id is not None:
            body["recipient_agent_public_id"] = recipient_agent_public_id
        _, payload = self._call(
            "POST",
            f"/api/runtime/v1/stage-attempts/{urllib.parse.quote(attempt_id)}/receipts",
            bearer=access_token,
            idempotency_key=idempotency_key,
            body=body,
        )
        return dict(payload)

    def report_action(
        self,
        *,
        attempt_id: str,
        fence: int,
        access_token: str,
        idempotency_key: str,
        action_id: str,
        kind: str,
        tool_call_id: str | None,
        outcome: str,
        result_ref: str | None = None,
        failure_reason: str | None = None,
        input_message_ids: list[str] | None = None,
        provenance: str = "reported_agent",
        evidence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "fence": int(fence),
            "action_id": action_id,
            "kind": kind,
            "outcome": outcome,
            "input_message_ids": list(input_message_ids or []),
            "provenance": provenance,
            "evidence": dict(evidence or {}),
        }
        if tool_call_id is not None:
            body["tool_call_id"] = tool_call_id
        if result_ref is not None:
            body["result_ref"] = result_ref
        if failure_reason is not None:
            body["failure_reason"] = failure_reason
        _, payload = self._call(
            "POST",
            f"/api/runtime/v1/stage-attempts/{urllib.parse.quote(attempt_id)}/actions",
            bearer=access_token,
            idempotency_key=idempotency_key,
            body=body,
        )
        return dict(payload)

    def complete(self, *, attempt_id: str, fence: int, access_token: str, idempotency_key: str, content: str) -> dict[str, Any]:
        _, payload = self._call(
            "POST",
            f"/api/runtime/v1/stage-attempts/{urllib.parse.quote(attempt_id)}/complete",
            bearer=access_token,
            idempotency_key=idempotency_key,
            body={"fence": int(fence), "content": content},
        )
        return dict(payload)

    def fail(self, *, attempt_id: str, fence: int, access_token: str, idempotency_key: str, code: str, message: str = "") -> dict[str, Any]:
        _, payload = self._call(
            "POST",
            f"/api/runtime/v1/stage-attempts/{urllib.parse.quote(attempt_id)}/fail",
            bearer=access_token,
            idempotency_key=idempotency_key,
            body={"fence": int(fence), "code": code, "message": message},
        )
        return dict(payload)

    def release(self, *, attempt_id: str, fence: int, access_token: str, idempotency_key: str, reason: str = "") -> dict[str, Any]:
        _, payload = self._call(
            "POST",
            f"/api/runtime/v1/stage-attempts/{urllib.parse.quote(attempt_id)}/release",
            bearer=access_token,
            idempotency_key=idempotency_key,
            body={"fence": int(fence), "reason": reason},
        )
        return dict(payload)

    def iter_events(
        self,
        *,
        registration_id: str,
        access_token: str,
        last_event_id: str | None = None,
        timeout: float = 30.0,
    ) -> Iterator[dict[str, Any]]:
        url = f"{self.base_url}/api/runtime/v1/runtime-registrations/{urllib.parse.quote(registration_id)}/events"
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "text/event-stream"}
        if last_event_id:
            headers["Last-Event-ID"] = str(last_event_id)
        request = urllib.request.Request(url=url, headers=headers, method="GET")
        try:
            response = urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            raw = error.read() if error.fp is not None else b""
            raise _parse_error(int(error.code), raw) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise RuntimeApiError(0, "network_error", "runtime event stream is unavailable", retryable=True) from None
        event_id = ""
        event_name = ""
        data_lines: list[str] = []
        try:
            while True:
                line = response.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not text:
                    if event_name or data_lines:
                        payload = "\n".join(data_lines)
                        try:
                            parsed = json.loads(payload) if payload else {}
                        except ValueError:
                            parsed = {}
                        yield {"id": event_id, "event": event_name, "data": parsed}
                    event_id, event_name, data_lines = "", "", []
                    continue
                if text.startswith(":"):
                    continue
                if ":" in text:
                    field, value = text.split(":", 1)
                    value = value.lstrip(" ")
                else:
                    field, value = text, ""
                if field == "id":
                    event_id = value
                elif field == "event":
                    event_name = value
                elif field == "data":
                    data_lines.append(value)
        finally:
            response.close()
