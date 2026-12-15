"""Synchronous governed-runtime client for the PDO agent room socket."""

from __future__ import annotations

import json
from collections import OrderedDict
import os
import time
from collections.abc import Callable
from ipaddress import ip_address
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import uuid4

from websockets.sync.client import connect


PROTOCOL_VERSION = "pdo.agent-room.v1"


def _agent_room_socket_uri(server_port: int, runtime_session_id: str) -> str:
    origin = os.environ.get("PDO_SERVER_URL", "").strip()
    if not origin:
        origin = f"http://127.0.0.1:{int(server_port)}"
    parsed = urlsplit(origin)
    hostname = str(parsed.hostname or "").casefold()
    try:
        loopback = hostname == "localhost" or ip_address(hostname).is_loopback
        parsed_port = parsed.port
    except ValueError as exc:
        raise RuntimeError("PDO_SERVER_URL must be a loopback HTTP origin") from exc
    if (
        parsed.scheme.casefold() != "http"
        or not loopback
        or parsed_port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError("PDO_SERVER_URL must be a loopback HTTP origin")
    return (
        f"ws://{parsed.netloc}/ws/agents"
        f"?runtime_session_id={quote(runtime_session_id, safe='')}"
    )


def _runtime_frame(event_type: str, **fields: Any) -> dict[str, Any]:
    return {
        "protocol": PROTOCOL_VERSION,
        "type": event_type,
        "event_id": str(uuid4()),
        **fields,
    }


def run_agent_room_socket(
    server_port: int,
    on_message: Callable[[dict[str, Any]], Any],
) -> None:
    runtime_session_id = os.environ.get("PDO_RUNTIME_SESSION_ID", "").strip()
    connection_token = os.environ.get("PDO_RUNTIME_CONNECTION_TOKEN", "").strip()
    governed_actor = os.environ.get("PDO_ACTOR_ID", "").strip()
    if not runtime_session_id or not connection_token:
        raise RuntimeError(
            "PDO_RUNTIME_SESSION_ID and PDO_RUNTIME_CONNECTION_TOKEN are required"
        )
    uri = _agent_room_socket_uri(server_port, runtime_session_id)
    headers = {"Authorization": f"Bearer {connection_token}"}

    completed: OrderedDict[str, None] = OrderedDict()
    while True:
        try:
            with connect(uri, additional_headers=headers, open_timeout=15) as websocket:
                bound_agent = None
                while True:
                    try:
                        raw = websocket.recv(timeout=10)
                    except TimeoutError:
                        websocket.send(
                            json.dumps(
                                _runtime_frame(
                                    "runtime.ping",
                                    runtime_session_id=runtime_session_id,
                                )
                            )
                        )
                        continue
                    event = json.loads(raw)
                    if not isinstance(event, dict):
                        continue
                    event_type = str(event.get("type") or "")
                    if event_type == "runtime.ready":
                        bound_agent = (governed_actor if governed_actor and event.get("protocol") == PROTOCOL_VERSION
                                       and event.get("runtime_session_id") == runtime_session_id
                                       and event.get("agent_id") == governed_actor else None)
                    if event_type == "room.message":
                        completed_id = str(event.get("delivery_id") or "")
                        if not completed_id:
                            raise RuntimeError("room delivery identity is missing")
                        if completed_id in completed:
                            completed.move_to_end(completed_id)
                            websocket.send(json.dumps(_runtime_frame("room.ack", delivery_id=completed_id)))
                            continue
                        message = event.get("message")
                        if not isinstance(message, dict):
                            message = {}
                        message.pop("_validated_file_tool", None)
                        if "tool_request" in event:
                            from app.schemas.tool_results import RuntimeToolRequest
                            try:
                                request = RuntimeToolRequest.model_validate(event["tool_request"])
                            except ValueError:
                                continue
                            if (event.get("protocol") != "pdo.agent-room.v1" or event.get("event_id") != completed_id
                                    or request.delivery_id != completed_id or request.runtime_session_id != runtime_session_id
                                    or event.get("runtime_session_id") != runtime_session_id
                                    or not bound_agent or request.agent_public_id != bound_agent or event.get("agent_id") != bound_agent):
                                continue
                            message["_validated_file_tool"] = (request.delivery_id, request.tool_call_id)
                        message.setdefault("channel", event.get("channel") or "general")
                        # The authenticated delivery envelope owns provenance.
                        message["queue_id"] = event.get("delivery_id")
                        response = on_message(message)
                        if isinstance(response, str) and response.strip():
                            _send_reply(
                                websocket,
                                {"text": response.strip(), "channel": message["channel"]},
                                delivery_id=message.get("queue_id"),
                            )
                        elif isinstance(response, dict) and response.get("text"):
                            _send_reply(
                                websocket,
                                response,
                                delivery_id=message.get("queue_id"),
                            )
                        # Completion is after callback/reply success, before ACK.
                        completed[completed_id] = None
                        completed.move_to_end(completed_id)
                        while len(completed) > 2048:
                            completed.popitem(last=False)
                        websocket.send(
                            json.dumps(
                                _runtime_frame(
                                    "room.ack",
                                    delivery_id=event.get("delivery_id"),
                                )
                            )
                        )
                    elif event_type == "runtime.error":
                        raise RuntimeError(
                            f"agent room error {event.get('code')}: {event.get('message')}"
                        )
        except Exception as exc:
            print(f"  agent room socket reconnecting: {exc}", flush=True)
            time.sleep(2)


def _send_reply(websocket: Any, reply: dict[str, Any], *, delivery_id: str | None = None) -> None:
    text = str(reply.get("text") or "").strip()
    if not text:
        return
    frame = _runtime_frame(
        "room.reply",
        text=text,
        channel=str(reply.get("channel") or "general"),
        job_id=reply.get("job_id"),
    )
    if delivery_id:
        frame["delivery_id"] = str(delivery_id)
    websocket.send(json.dumps(frame))
