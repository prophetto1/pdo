"""Scoped SqlAlchemy message store tests (ADR-001 Phase 1 Task 2)."""

from __future__ import annotations

import threading

from app.stores.identity_db import SqlAlchemyIdentityStore
from app.stores.messages_db import SqlAlchemyMessageStore


def _session_bundle(postgres_db):
    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(email="writer@example.com", display_name="Writer")
    workspace = identity.create_organization(name="Acme", created_by_user_id=user["id"])
    project = identity.create_project(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        name="Messages project",
    )
    session_a = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="A",
        mode="scratch",
    )
    session_b = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="B",
        mode="scratch",
    )
    store = SqlAlchemyMessageStore(postgres_db, agent_names=frozenset({"agent-a"}))
    return store, session_a["id"], session_b["id"]


def test_messages_isolated_between_sessions(postgres_db):
    store, session_a, session_b = _session_bundle(postgres_db)

    store.add(session_a, "user", "hello a")
    store.add(session_b, "user", "hello b")

    recent_a = store.get_recent(session_a, count=10)
    recent_b = store.get_recent(session_b, count=10)

    assert [m["text"] for m in recent_a] == ["hello a"]
    assert [m["text"] for m in recent_b] == ["hello b"]


def test_projected_id_equals_sequence(postgres_db):
    store, session_a, _session_b = _session_bundle(postgres_db)

    first = store.add(session_a, "user", "one")
    second = store.add(session_a, "user", "two")

    assert first["id"] == 0
    assert second["id"] == 1
    assert store.get_by_sequence(session_a, first["id"])["text"] == "one"


def test_pin_crud_scoped_per_session(postgres_db):
    store, session_a, session_b = _session_bundle(postgres_db)

    msg_a = store.add(session_a, "user", "pin me")
    msg_b = store.add(session_b, "user", "other")

    assert store.add_todo(session_a, msg_a["id"]) is True
    assert store.get_todo_status(session_a, msg_a["id"]) == "todo"
    assert store.get_todos(session_a) == {msg_a["id"]: "todo"}

    assert store.add_todo(session_b, msg_b["id"]) is True
    assert store.get_todos(session_b) == {msg_b["id"]: "todo"}
    assert store.get_todos(session_a) == {msg_a["id"]: "todo"}

    assert store.complete_todo(session_a, msg_a["id"]) is True
    assert store.get_todo_status(session_a, msg_a["id"]) == "done"

    assert store.reopen_todo(session_a, msg_a["id"]) is True
    assert store.get_todo_status(session_a, msg_a["id"]) == "todo"

    assert store.remove_todo(session_a, msg_a["id"]) is True
    assert store.get_todo_status(session_a, msg_a["id"]) is None

    pinned = store.get_todo_messages(session_a, status="todo")
    assert pinned == []


def test_get_since_filters_within_session(postgres_db):
    store, session_a, _session_b = _session_bundle(postgres_db)

    store.add(session_a, "user", "m0")
    store.add(session_a, "user", "m1")
    store.add(session_a, "user", "m2")

    since = store.get_since(session_a, since_id=0)
    assert [m["text"] for m in since] == ["m1", "m2"]


def test_get_by_sequence_wrong_session_returns_none(postgres_db):
    store, session_a, session_b = _session_bundle(postgres_db)

    msg = store.add(session_a, "user", "only in a")
    assert store.get_by_sequence(session_b, msg["id"]) is None


def test_update_message_atomic_decision_race(postgres_db):
    store, session_a, _session_b = _session_bundle(postgres_db)

    msg = store.add(
        session_a,
        "agent-a",
        "Approve?",
        msg_type="decision",
        metadata={"status": "pending"},
    )

    barrier = threading.Barrier(2)
    results: list[dict | None] = []

    def _approve(current: dict) -> dict | None:
        if current.get("metadata", {}).get("status") == "approved":
            return None
        return {"metadata": {**current.get("metadata", {}), "status": "approved"}}

    def first_resolver():
        barrier.wait()
        results.append(
            store.update_message_atomic(
                session_a,
                msg["id"],
                _approve,
                expected_type="decision",
            )
        )

    def second_resolver():
        barrier.wait()
        results.append(
            store.update_message_atomic(
                session_a,
                msg["id"],
                _approve,
                expected_type="decision",
            )
        )

    t1 = threading.Thread(target=first_resolver)
    t2 = threading.Thread(target=second_resolver)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    successful = [item for item in results if item is not None]
    assert len(successful) == 1
    assert successful[0]["metadata"]["status"] == "approved"

    final = store.get_by_sequence(session_a, msg["id"])
    assert final is not None
    assert final["metadata"]["status"] == "approved"
