from __future__ import annotations

from typing import Any

from app.routine_completion import complete_routine_reply


class FakeStore:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def mark_run_completed_by_delivery(self, **kwargs: Any) -> dict[str, Any] | None:
        self.calls.append(kwargs)
        return {"id": kwargs["delivery_id"], "status": "completed"}


def test_completion_requires_exact_delivery_id_and_runtime_scope() -> None:
    store = FakeStore()
    runtime = {
        "organization_id": "org",
        "project_id": "project",
        "chat_session_id": "chat",
        "actor_id": "agent",
    }
    assert complete_routine_reply(
        routine_store=store,
        runtime=runtime,
        delivery_id=None,
        reply_sequence=7,
        now=1.0,
    ) is None
    assert store.calls == []
    assert complete_routine_reply(
        routine_store=store,
        runtime=runtime,
        delivery_id="run-1",
        reply_sequence=7,
        now=2.0,
    ) == {"id": "run-1", "status": "completed"}
    assert store.calls == [
        {
            "organization_id": "org",
            "project_id": "project",
            "delivery_id": "run-1",
            "reply_sequence": 7,
            "now": 2.0,
            "target_chat_session_id": "chat",
            "agent_public_id": "agent",
        }
    ]


def test_completion_is_a_noop_without_runtime_scope() -> None:
    store = FakeStore()
    assert complete_routine_reply(
        routine_store=store,
        runtime={},
        delivery_id="run-1",
        reply_sequence=1,
        now=1.0,
    ) is None
    assert store.calls == []
