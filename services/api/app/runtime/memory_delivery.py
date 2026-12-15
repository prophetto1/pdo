"""Original persisted room evidence, separate from synthesized agent prompts."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def original_room_source(message: Mapping[str, Any], *, chat_id: str,
                         sender_is_agent: bool) -> dict[str, str] | None:
    """Called by the owning persisted-message callback, never from request metadata."""
    message_id = message.get("id")
    text = message.get("text")
    sender = message.get("sender")
    message_type = message.get("type", "chat")
    if (sender_is_agent or message_type not in {"chat", "message"}
            or not isinstance(sender, str) or not sender.strip() or sender == "system"
            or not isinstance(text, str) or not text.strip()
            or type(message_id) is not int or message_id < 0 or not chat_id):
        return None
    return {"kind": "pdo-persisted-room-message-v1", "message_id": str(message_id),
            "chat_id": str(chat_id), "sender": sender, "message_type": message_type,
            "sender_kind": "user", "text": text}


def delivery_memory_source(payload: Mapping[str, Any], *, chat_id: str) -> dict[str, str] | None:
    """Fail closed for old, job, synthetic or malformed deliveries without evidence."""
    source = payload.get("memory_source")
    keys = {"kind", "message_id", "chat_id", "sender", "message_type", "sender_kind", "text"}
    if not isinstance(source, dict) or set(source) != keys:
        return None
    if any(not isinstance(value, str) or not value.strip() for value in source.values()):
        return None
    if (source["kind"] != "pdo-persisted-room-message-v1"
            or source["chat_id"] != str(chat_id) or source["sender_kind"] != "user"
            or source["message_type"] not in {"chat", "message"}
            or not source["message_id"].isdigit() or len(source["text"]) > 256_000):
        return None
    return dict(source)


def memory_source_id(source: Mapping[str, str]) -> str:
    return "room-message:" + source["chat_id"] + ":" + source["message_id"]
