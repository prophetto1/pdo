from __future__ import annotations

import time

from tests.postgres_support import postgres_database_config


def _bootstrap_identity(engine):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    identity = SqlAlchemyIdentityStore(engine)
    user = identity.create_user(email="authority-stores@example.com", display_name="Authority")
    workspace = identity.create_organization(name="Authority WS", created_by_user_id=user["id"])
    project = identity.create_project(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        name="Authority project",
    )
    chat_session = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="Authority session",
        mode="scratch",
    )
    return user, workspace, chat_session


def test_factories_return_db_authorities(tmp_path):
    from app.stores.agent_queue import SqlAlchemyAgentQueueStore
    from app.stores.factory import (
        create_agent_queue_store,
        create_hat_store,
        create_runtime_state_store,
        create_schedule_store,
        create_session_store,
        create_summary_store,
    )
    from app.stores.hats import SqlAlchemyHatStore
    from app.stores.runtime_state import SqlAlchemyRuntimeStateStore
    from app.stores.schedules import SqlAlchemyScheduleStore
    from app.stores.sessions import SqlAlchemySessionStore
    from app.stores.summaries import SqlAlchemySummaryStore

    config = postgres_database_config()

    assert isinstance(create_summary_store(config, str(tmp_path / "summaries.json")), SqlAlchemySummaryStore)
    assert isinstance(create_schedule_store(config, str(tmp_path / "schedules.json")), SqlAlchemyScheduleStore)
    assert isinstance(create_session_store(config, str(tmp_path / "sessions.json")), SqlAlchemySessionStore)
    assert isinstance(create_hat_store(config, str(tmp_path / "hats.json")), SqlAlchemyHatStore)
    assert isinstance(create_agent_queue_store(config, str(tmp_path / "codex_queue.jsonl")), SqlAlchemyAgentQueueStore)
    assert isinstance(create_runtime_state_store(config), SqlAlchemyRuntimeStateStore)


def test_summary_schedule_and_session_stores_persist_to_db(postgres_db):
    from app.stores.schedules import SqlAlchemyScheduleStore
    from app.stores.sessions import SqlAlchemySessionStore
    from app.stores.summaries import SqlAlchemySummaryStore

    _user, workspace, chat_session = _bootstrap_identity(postgres_db)

    summaries = SqlAlchemySummaryStore(postgres_db)
    written = summaries.write(chat_session["id"], "general", "Keep it honest.", "codex")

    assert written is not None
    assert summaries.get(chat_session["id"], "general")["text"] == "Keep it honest."
    assert summaries.get_all(chat_session["id"])["general"]["author"] == "codex"
    assert summaries.delete(chat_session["id"], "general") is True

    schedules = SqlAlchemyScheduleStore(postgres_db)
    schedule = schedules.create(
        "Check blockers",
        ["codex"],
        send_at=time.time() - 1,
        chat_session_id=chat_session["id"],
        organization_id=workspace["id"],
    )

    assert schedules.run_due(chat_session["id"])[0]["id"] == schedule["id"]
    marked = schedules.mark_run(schedule["id"])
    assert marked is not None and marked["last_run"] is not None
    toggled = schedules.toggle(schedule["id"])
    assert toggled is not None and toggled["active"] is False
    deleted = schedules.delete(schedule["id"])
    assert deleted is not None and deleted["id"] == schedule["id"]

    sessions = SqlAlchemySessionStore(postgres_db, organization_id=workspace["id"], chat_session_id=chat_session["id"])
    template = sessions.save_custom_template(
        {
            "id": "review-loop",
            "name": "Review loop",
            "roles": ["reviewer"],
            "phases": [{"name": "review", "participants": ["reviewer"], "is_output": True}],
        }
    )
    run = sessions.create("review-loop", "general", {"reviewer": "codex"}, "jon", goal="Review the plan")

    assert template["is_custom"] is True
    assert run is not None
    assert sessions.get_active("general")["id"] == run["id"]
    assert sessions.advance_turn(run["id"], message_id=12)["current_turn"] == 1
    assert sessions.set_waiting(run["id"], "codex")["state"] == "waiting"
    assert sessions.pause(run["id"])["state"] == "paused"
    assert sessions.resume(run["id"])["state"] == "active"
    assert sessions.complete(run["id"], output_message_id=13)["state"] == "complete"
    assert sessions.delete_custom_template("review-loop") is True


def test_hat_queue_and_runtime_state_stores_persist_to_db(postgres_db):
    from app.stores.agent_queue import SqlAlchemyAgentQueueStore
    from app.stores.hats import SqlAlchemyHatStore
    from app.stores.runtime_state import SqlAlchemyRuntimeStateStore

    user, workspace, chat_session = _bootstrap_identity(postgres_db)

    hats = SqlAlchemyHatStore(postgres_db)
    hat = hats.set(
        chat_session["id"],
        workspace["id"],
        "codex",
        "<svg viewBox='0 0 1 1'></svg>",
        updated_by_user_id=user["id"],
    )
    assert hat == {"agent_name": "codex", "svg": "<svg viewBox='0 0 1 1'></svg>"}
    assert hats.list_all(chat_session["id"])["codex"].startswith("<svg")
    assert hats.delete(chat_session["id"], "codex") is True

    queue = SqlAlchemyAgentQueueStore(postgres_db)
    item = queue.enqueue(
        workspace["id"],
        chat_session["id"],
        "codex",
        {"type": "mention", "text": "please review"},
    )
    replay = queue.pending_or_active(
        "codex",
        organization_id=workspace["id"],
        chat_session_id=chat_session["id"],
    )

    assert replay[0]["id"] == item["id"]
    assert replay[0]["status"] == "pending"
    assert queue.mark_delivered_exact(
        item["id"],
        agent_name="codex",
        organization_id=workspace["id"],
        chat_session_id=chat_session["id"],
    ) is True
    assert queue.ack(
        item["id"],
        agent_name="other-agent",
        organization_id=workspace["id"],
        chat_session_id=chat_session["id"],
    ) is False
    assert queue.ack(
        item["id"],
        agent_name="codex",
        organization_id=workspace["id"],
        chat_session_id=chat_session["id"],
    ) is True
    assert (
        queue.pending_or_active(
            "codex",
            organization_id=workspace["id"],
            chat_session_id=chat_session["id"],
        )
        == []
    )

    runtime = SqlAlchemyRuntimeStateStore(postgres_db)
    runtime.set_role("codex", "reviewer")
    runtime.set_cursor("codex", "general", 42)
    runtime.set_rename("codex", "analyst")

    assert runtime.get_role("codex") == "reviewer"
    assert runtime.all_roles() == {"codex": "reviewer"}
    assert runtime.get_cursor("codex", "general") == 42
    assert runtime.resolve_name("codex") == "analyst"
