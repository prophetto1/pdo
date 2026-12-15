"""Interpret persisted runtime room scope without acquiring authority or doing I/O."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


class RuntimeChatScopeError(ValueError):
    def __init__(self, code: str = "runtime.chat_mapping_invalid") -> None:
        super().__init__(code)
        self.code = code


def delivery_chat_session_id(runtime: Mapping[str, Any]) -> str:
    catalog = runtime.get("project_session_id")
    selected = runtime.get("selected_chat_session_id")
    if (catalog is None) != (selected is None):
        raise RuntimeChatScopeError()
    return str(selected if selected is not None else runtime["chat_session_id"])


@dataclass(frozen=True)
class RuntimeRoomScope:
    attachment_chat_session_id: str
    project_session_id: str | None
    delivery_chat_session_id: str
    session_hash: str
    chat_hash: str | None
    is_main: bool | None

    @property
    def scope_kind(self) -> str:
        return "legacy_unknown" if self.is_main is None else ("main" if self.is_main else "child")
