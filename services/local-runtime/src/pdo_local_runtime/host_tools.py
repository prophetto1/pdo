"""Host-side MCP tool dispatch, fetch proofs and native receipt verification."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pdo_local_runtime.api_client import RestRuntimeApi, RuntimeApiError
from pdo_local_runtime.rest_state import RestRuntimeState


class HostToolError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = str(code)
        super().__init__(self.code)


@dataclass(frozen=True, slots=True)
class NativeTurnEvidence:
    session_id: str
    turn_id: str
    tool_call_id: str
    outcome: str
    text: str
    tool_name: str = ""


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def verify_receipt_proofs(
    pending: list[dict[str, Any]],
    evidence: list[NativeTurnEvidence],
    *,
    expected_session_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Match per-message fetch proof only against same native turn evidence.

    Each pending item includes message_id, content_sha256, fetch_attempt_id,
    fetch_nonce (in-memory only), recipient, session/turn/tool call binding.
    Evidence outside the expected session/turn/attempt/fence is rejected.
    Returns (confirmed, rejected) lists with message_id, basis, tool_call_id.
    """
    confirmed: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for item in pending:
        matched = None
        for event in evidence:
            if event.session_id != expected_session_id:
                rejected.append({"message_id": item["message_id"], "reason": "wrong_session"})
                continue
            if event.turn_id != item.get("turn_id"):
                rejected.append({"message_id": item["message_id"], "reason": "wrong_turn"})
                continue
            if item.get("tool_call_id") and event.tool_call_id != item.get("tool_call_id"):
                rejected.append({"message_id": item["message_id"], "reason": "wrong_tool_call"})
                continue
            if event.outcome not in {"completed", "succeeded", "ok"}:
                rejected.append({"message_id": item["message_id"], "reason": "tool_not_completed"})
                continue
            text = event.text or ""
            # Same-turn nonce must be the exact per-message fresh nonce.
            if item.get("fetch_nonce") and item["fetch_nonce"] in text:
                matched = {"message_id": item["message_id"], "basis": "same_turn_nonce", "tool_call_id": event.tool_call_id, "proof_digest": sha256_text(item["fetch_nonce"])}
                break
            # Complete payload content proof is scoped to the exact inbox MCP tool call,
            # not arbitrary product tool text that happens to contain the same body.
            inbox_tool = event.tool_name in {"routine_peer_read", "pdo_inbox"}
            if inbox_tool and item.get("content") and item["content"] in text and sha256_text(item["content"]) == item.get("content_sha256"):
                matched = {"message_id": item["message_id"], "basis": "native_result_content", "tool_call_id": event.tool_call_id, "proof_digest": item["content_sha256"]}
                break
            # Wrong/shared/foreign nonce never confirms.
        if matched is not None:
            confirmed.append(matched)
        elif not any(entry["message_id"] == item["message_id"] for entry in rejected):
            rejected.append({"message_id": item["message_id"], "reason": "proof_not_observed"})
    return confirmed, rejected


class HostToolBackend:
    """Synchronous MCP tool implementation bound to one active REST attempt."""

    def __init__(
        self,
        *,
        api: RestRuntimeApi,
        state: RestRuntimeState,
        access_token: str,
        runtime_registration_public_id: str,
        runtime_registration_id: str,
        agent_public_id: str,
        run_id: str,
        attempt_id: str,
        fence: int,
        stage_key: str,
        run_stage_id: str,
        refresh_token: Callable[[], str] | None = None,
        staging_dir: Path | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.api = api
        self.state = state
        self.access_token = access_token
        self.registration_public_id = runtime_registration_public_id
        self.registration_id = runtime_registration_id
        self.agent_public_id = agent_public_id
        self.run_id = run_id
        self.attempt_id = attempt_id
        self.fence = int(fence)
        self.stage_key = stage_key
        self.run_stage_id = str(run_stage_id)
        self._refresh_token = refresh_token
        self._staging_dir = staging_dir
        self._is_cancelled = is_cancelled
        if self._staging_dir is not None:
            self._staging_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._live_pending: dict[str, dict[str, Any]] = {}
        self._fetched_history: dict[str, dict[str, Any]] = {}
        self._bound_turn_id: str | None = None
        self._sequence = 0

    def _scope(self) -> dict[str, str]:
        return {
            "runtime_registration_public_id": self.registration_public_id,
            "agent_public_id": self.agent_public_id,
            "run_id": self.run_id,
        }

    def _ensure_active(self) -> None:
        if self._is_cancelled is not None and self._is_cancelled():
            raise HostToolError("attempt_cancelled")

    def _invoke(self, call: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
        self._ensure_active()
        try:
            return call(self.access_token)
        except RuntimeApiError as error:
            if error.status != 401 or self._refresh_token is None:
                raise
            self.access_token = self._refresh_token()
            return call(self.access_token)

    def _staged_path(self, operation: str, key: str) -> Path | None:
        if self._staging_dir is None:
            return None
        return self._staging_dir / f"{self.attempt_id}-{operation}-{key}.json"

    def _persist_mutation(self, *, operation: str, request_hash: str, payload: dict[str, Any]) -> tuple[str, Path | None]:
        """Reuse pending key for identical retried payload; otherwise persist new key+staged body."""
        for existing in self.state.list_operations(state="pending"):
            if (
                existing.scope_kind == "attempt" and existing.scope_key == self.attempt_id
                and existing.operation == operation and existing.request_sha256 == request_hash
            ):
                path = self._staged_path(operation, existing.idempotency_key)
                if path is None or path.exists():
                    return existing.idempotency_key, path
        key = str(uuid.uuid4())
        path = self._staged_path(operation, key)
        if path is not None:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
        self.state.begin_operation(
            scope_kind="attempt", scope_key=self.attempt_id, operation=operation,
            idempotency_key=key, attempt_id=self.attempt_id, fence=self.fence,
            request_sha256=request_hash, payload_ref=path.name if path is not None else None,
        )
        return key, path

    def _complete_mutation(self, *, operation: str, key: str, path: Path | None, response: dict[str, Any]) -> None:
        self.state.complete_operation(
            scope_kind="attempt", scope_key=self.attempt_id, operation=operation,
            idempotency_key=key, response=response,
        )
        if path is not None:
            try:
                os.unlink(path)
            except OSError:
                pass

    def read_inbox(self, *, after_cursor: str | None = None, limit: int = 50) -> dict[str, Any]:
        self._ensure_active()
        cursor_id, _ = self.state.rest_cursor(**self._scope())
        effective_cursor = after_cursor if after_cursor is not None else cursor_id
        request_hash = sha256_text(json.dumps({"attempt": self.attempt_id, "fence": self.fence, "cursor": effective_cursor or "", "limit": int(limit)}, sort_keys=True))
        operation_key, staged = self._persist_mutation(operation="inbox_read", request_hash=request_hash, payload={"after_cursor": effective_cursor, "limit": int(limit)})
        response = self._invoke(lambda token: self.api.inbox_read(
            attempt_id=self.attempt_id, fence=self.fence, access_token=token,
            idempotency_key=operation_key, after_cursor=effective_cursor, limit=int(limit),
        ))
        self._complete_mutation(operation="inbox_read", key=operation_key, path=staged, response=response)
        messages = response.get("messages") or []
        result_messages: list[dict[str, Any]] = []
        for message in messages:
            if not isinstance(message, dict):
                continue
            message_id = str(message.get("message_id") or "")
            content = str(message.get("content") or "")
            inbox_sequence = int(message.get("inbox_sequence") or 0)
            if not message_id or inbox_sequence <= 0:
                continue
            fetch_attempt_id = str(uuid.uuid4())
            fetch_nonce = secrets.token_urlsafe(32)
            nonce_hash = sha256_text(fetch_nonce)
            content_hash = sha256_text(content)
            self.state.add_pending_message(
                **self._scope(), message_id=message_id, inbox_sequence=inbox_sequence,
                content_sha256=content_hash, fetch_attempt_id=fetch_attempt_id,
                fetch_nonce_hash=nonce_hash,
            )
            item = {
                **self._scope(), "message_id": message_id, "content": content,
                "content_sha256": content_hash, "inbox_sequence": inbox_sequence,
                "fetch_attempt_id": fetch_attempt_id, "fetch_nonce": fetch_nonce,
                "attempt_id": self.attempt_id, "fence": self.fence,
                "stage_key": self.stage_key, "session_id": "",
                "turn_id": f"turn-{self.attempt_id}", "tool_call_id": "",
            }
            self._live_pending[message_id] = item
            self._fetched_history[message_id] = dict(item)
            result_messages.append({
                "message_id": message_id,
                "inbox_sequence": inbox_sequence,
                "content": content,
                "proof": {
                    "fetch_attempt_id": fetch_attempt_id,
                    "fetch_nonce": fetch_nonce,
                    "content_sha256": content_hash,
                },
            })
        return {"cursor": response.get("cursor") or effective_cursor, "messages": result_messages}

    def bind_turn(self, *, session_id: str, turn_id: str) -> None:
        # Receipt proof is turn-local. On a continuation turn, drop nonces from
        # earlier/discarded turns while durable cloud receipts, inbox cursor and
        # unresolved message metadata remain in state.
        # Receipt proof is turn-local. Drop only rows already bound to an earlier
        # turn; reads fetched during the new turn (still unbound) must survive.
        if self._bound_turn_id is not None and str(turn_id) != self._bound_turn_id:
            self._live_pending = {
                message_id: item
                for message_id, item in self._live_pending.items()
                if item.get("_bound_turn") != self._bound_turn_id
            }
        for item in self._live_pending.values():
            item["session_id"] = session_id
            item["turn_id"] = turn_id
            item["_bound_turn"] = str(turn_id)
        self._bound_turn_id = str(turn_id)

    def bind_tool_call(self, *, session_id: str, turn_id: str, tool_call_id: str, message_ids: list[str] | None = None) -> None:
        for message_id, item in self._live_pending.items():
            if message_ids is not None and message_id not in message_ids:
                continue
            item["session_id"] = session_id
            item["turn_id"] = turn_id
            item["tool_call_id"] = tool_call_id

    def send_message(self, *, recipient_agent_public_id: str, content: str, ams_message_id: str | None = None, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        self._ensure_active()
        payload = {
            "recipient_agent_public_id": recipient_agent_public_id, "content": content,
            "ams_message_id": ams_message_id, "metadata": metadata or {},
        }
        request_hash = sha256_text(json.dumps(payload, sort_keys=True))
        key, staged = self._persist_mutation(operation="message", request_hash=request_hash, payload=payload)
        response = self._invoke(lambda token: self.api.send_message(
            attempt_id=self.attempt_id, fence=self.fence, access_token=token,
            idempotency_key=key, recipient_agent_public_id=recipient_agent_public_id,
            content=content, ams_message_id=ams_message_id, metadata=metadata,
        ))
        self._complete_mutation(operation="message", key=key, path=staged, response=response)
        return {"message_id": response.get("message_id"), "status": response.get("status", "sent")}

    def report_action(self, arguments: dict[str, Any], *, provenance: str = "reported_agent", tool_call_id: str | None = None) -> dict[str, Any]:
        del provenance
        self._ensure_active()
        action_id = str(arguments.get("action_id") or f"action-{uuid.uuid4()}")
        kind = str(arguments.get("kind") or "unknown")
        outcome = str(arguments.get("outcome") or "failed")
        input_ids = [str(value) for value in (arguments.get("input_message_ids") or [])]
        evidence = dict(arguments.get("evidence") or {}) if isinstance(arguments.get("evidence"), dict) else {}
        result_ref = arguments.get("result_ref")
        failure_reason = arguments.get("failure_reason")
        if outcome == "succeeded" and not result_ref:
            result_ref = f"reported-agent:{action_id}"
        if outcome in {"failed", "denied", "cancelled"} and not failure_reason:
            failure_reason = f"reported_tool_{outcome}"
        call_tool_id = tool_call_id or arguments.get("tool_call_id")
        payload = {
            "action_id": action_id, "kind": kind, "outcome": outcome,
            "tool_call_id": call_tool_id, "result_ref": result_ref, "failure_reason": failure_reason,
            "input_message_ids": input_ids, "evidence": evidence,
        }
        request_hash = sha256_text(json.dumps(payload, sort_keys=True))
        key, staged = self._persist_mutation(operation="action", request_hash=request_hash, payload=payload)
        response = self._invoke(lambda token: self.api.report_action(
            attempt_id=self.attempt_id, fence=self.fence, access_token=token,
            idempotency_key=key, action_id=action_id, kind=kind,
            tool_call_id=call_tool_id, outcome=outcome, result_ref=result_ref,
            failure_reason=failure_reason, input_message_ids=input_ids,
            provenance="reported_agent", evidence=evidence,
        ))
        self._complete_mutation(operation="action", key=key, path=staged, response=response)
        return {"action_id": response.get("action_id", action_id), "outcome": response.get("outcome", outcome)}

    def report_verified_action(self, report: dict[str, Any], *, session_id: str, turn_id: str) -> dict[str, Any]:
        """Report a host-observed native harness tool event with verified provenance."""
        action_id = str(report.get("action_id") or f"action-{uuid.uuid4()}")
        kind = str(report.get("kind") or "tool")
        outcome = str(report.get("outcome") or "failed")
        input_ids = [str(value) for value in (report.get("input_message_ids") or [])]
        tool_call_id = str(report.get("tool_call_id") or "")
        if outcome == "succeeded":
            result_ref = str(report.get("result_ref") or f"host-observed:{session_id}:{turn_id}:{tool_call_id}")
            failure_reason = None
        else:
            result_ref = None
            failure_reason = str(report.get("failure_reason") or f"native_tool_{outcome}")
        evidence = {**dict(report.get("evidence") or {}), "context_message_ids": report.get("context_message_ids", []), "context_provenance": report.get("context_provenance", "turn_context")}
        payload = {"action_id": action_id, "kind": kind, "outcome": outcome, "tool_call_id": tool_call_id, "result_ref": result_ref, "failure_reason": failure_reason, "input_message_ids": input_ids, "evidence": evidence}
        request_hash = sha256_text(json.dumps({**payload, "session": session_id, "turn": turn_id}, sort_keys=True))
        key, staged = self._persist_mutation(operation="action", request_hash=request_hash, payload=payload)
        response = self._invoke(lambda token: self.api.report_action(
            attempt_id=self.attempt_id, fence=self.fence, access_token=token,
            idempotency_key=key, action_id=action_id, kind=kind,
            tool_call_id=tool_call_id or None, outcome=outcome,
            result_ref=result_ref, failure_reason=failure_reason,
            input_message_ids=input_ids, provenance="verified_host_product", evidence=evidence,
        ))
        self._complete_mutation(operation="action", key=key, path=staged, response=response)
        return {"action_id": response.get("action_id", action_id), "outcome": response.get("outcome", outcome)}

    def fetched_messages(self) -> list[dict[str, Any]]:
        return [
            {
                "message_id": item["message_id"],
                "content": item["content"],
                "proof": {"fetch_nonce": item["fetch_nonce"], "fetch_attempt_id": item["fetch_attempt_id"], "content_sha256": item["content_sha256"]},
            }
            for item in self._fetched_history.values()
        ]

    def handle(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name in {"routine_peer_read", "pdo_inbox"}:
            return self.read_inbox(after_cursor=arguments.get("after_cursor"), limit=int(arguments.get("limit", 50)))
        if name == "routine_peer_send":
            return self.send_message(
                recipient_agent_public_id=str(arguments.get("recipient_agent_public_id") or ""),
                content=str(arguments.get("content") or ""),
                ams_message_id=arguments.get("ams_message_id"),
                metadata=arguments.get("metadata"),
            )
        if name == "routine_report_action":
            return self.report_action(arguments)
        raise HostToolError("unknown_tool")

    def confirm_receipts(self, evidence: list[NativeTurnEvidence], *, session_id: str) -> dict[str, Any]:
        pending = [dict(item) for item in self._live_pending.values()]
        confirmed, rejected = verify_receipt_proofs(pending, evidence, expected_session_id=session_id)
        confirmed_ids: list[str] = []
        for item in confirmed:
            message_id = item["message_id"]
            live = self._live_pending.get(message_id)
            if live is None:
                continue
            receipt_context = {
                    "runtime_registration_public_id": self.registration_public_id,
                    "agent_public_id": self.agent_public_id,
                    "run_id": self.run_id,
                    "attempt_id": self.attempt_id,
                    "run_stage_id": self.run_stage_id,
                    "fence": self.fence,
                    "stage_key": self.stage_key,
                    "content_sha256": live["content_sha256"],
                    "fetch_attempt_id": live["fetch_attempt_id"],
                    "native_proof_digest": item["proof_digest"],
                    "native_basis": item["basis"],
                    "native_session_id": live.get("session_id", ""),
                    "native_turn_id": live.get("turn_id", ""),
                    "tool_call_id": item["tool_call_id"],
                }
            payload = {
                "message_id": message_id, "basis": "turn_evidence", "proof_ref": item["proof_digest"],
                "context": receipt_context, "recipient_agent_public_id": self.agent_public_id,
            }
            request_hash = sha256_text(json.dumps(payload, sort_keys=True))
            key, staged = self._persist_mutation(operation="receipt", request_hash=request_hash, payload=payload)
            self._invoke(lambda token, op_key=key, msg_id=message_id, digest=item["proof_digest"], ctx=receipt_context: self.api.confirm_receipt(
                attempt_id=self.attempt_id, fence=self.fence, access_token=token,
                idempotency_key=op_key, message_id=msg_id, basis="turn_evidence",
                proof_ref=digest, context=ctx,
                recipient_agent_public_id=self.agent_public_id,
            ))
            self.state.complete_operation(scope_kind="attempt", scope_key=self.attempt_id, operation="receipt", idempotency_key=key, response={"status": "confirmed"})
            if staged is not None:
                try:
                    os.unlink(staged)
                except OSError:
                    pass
            self.state.confirm_pending_message(**self._scope(), message_id=message_id)
            self.state.advance_cursor_contiguous(**self._scope())
            confirmed_ids.append(message_id)
        return {"confirmed": confirmed_ids, "rejected": rejected}
