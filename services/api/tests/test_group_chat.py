"""Shared PDO main chat, synthetic identities and two registered actors only."""
import asyncio
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlencode
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import main
from app.group_chat import person_key
from app.schemas.chat_submissions import SubmissionError
from app.stores.agent_definitions_db import AgentDefinition
from app.stores.identity_db import AuthSession, OrganizationMembership, ProjectMembership, User
from app.stores.runtime_invocations_db import SqlAlchemyRuntimeInvocationStore
from app.stores.session_chats_db import SqlAlchemySessionChatStore
from tests.chat_submission_test_fixtures import SubmissionFixture
from tests.selected_chat_test_fixtures import runtime_arguments, seed_scope


@pytest.fixture
def team(postgres_db):
    f = SubmissionFixture(postgres_db)
    u = uuid.uuid4()
    with Session(postgres_db) as db:
        db.add(User(id=u, email_normalized="editor@example.invalid", display_name="Pat"))
        db.flush()
        db.add(OrganizationMembership(organization_id=f.scope.organization_id, user_id=u, role="member"))
        db.add(ProjectMembership(organization_id=f.scope.organization_id, project_id=f.scope.project_id,
                                 user_id=u, role="editor", created_by_user_id=f.scope.user_id))
        db.add(AgentDefinition(organization_id=f.scope.organization_id, project_id=f.scope.project_id,
                               public_id="agent-marker", name="marker", label="Marker", cli_base="codex",
                               launch_profile_id="codex", lifecycle_state="published"))
        db.commit()
    f.editor = replace(f.scope, user_id=u)
    runtimes = SqlAlchemyRuntimeInvocationStore(postgres_db)
    second = runtimes.create_resolving(**runtime_arguments(f.data, actor="agent-marker"))
    f.second = runtimes.mark_launching(second["public_id"], actor_slot=None, actor_role=None,
                                       provider_base="codex", wrapper_pid=None)
    f.snapshot = replace(f.snapshot, online_actor_ids=frozenset({"agent-fixture", "agent-marker"}))
    return f


def change_editor(f, **change):
    with Session(f.engine) as db:
        db.execute(update(ProjectMembership).where(
            ProjectMembership.user_id == f.editor.user_id,
            ProjectMembership.project_id == f.scope.project_id,
        ).values(**change))
        db.commit()


def test_roster_and_shared_history(team):
    f = team
    rows = f.messages.group_participants(scope=f.editor, snapshot=f.snapshot)
    assert len(rows) == 4
    assert {r["mention"] for r in rows if r["kind"] == "agent"} == {"worker", "marker"}
    actor = person_key(f.main_chat_id, f.editor.user_id)
    assert dict(key=actor, kind="person", label="Pat", role="editor") in rows
    assert str(f.editor.user_id) not in str(rows) and "editor@example.invalid" not in str(rows)
    assert actor != person_key(uuid.uuid4(), f.editor.user_id)
    req = f.request(text="@worker @MARKER @marker compare")
    result = f.submit(req)
    assert f.submit(req).replayed
    assert result.projected_message["queued_agent_ids"] == ["agent-fixture", "agent-marker"]
    reply = f.submit(f.request(text="Pat here", reply_to=result.projected_message["id"]), scope=f.editor)
    assert reply.projected_message["author"] == dict(kind="person", key=actor)
    assert f.message_count() == f.receipt_count() == f.queue_count() == 2
    saved = f.messages.list_messages(f.main_chat_id)
    assert saved[0]["queued_agent_ids"] == result.projected_message["queued_agent_ids"]
    assert saved[1]["author"] == reply.projected_message["author"] and saved[1]["reply_to"] == saved[0]["id"]


def test_addressing_respects_presence_and_boundaries(team):
    f = team
    assert not f.submit(f.request(text="Ask Pat at someone@marker.test.")).receipt["deliveries"]
    partial = replace(f.snapshot, online_actor_ids=frozenset({"agent-fixture"}))
    rows = f.messages.group_participants(scope=f.scope, snapshot=partial)
    offline = next(r for r in rows if r["key"] == "agent-marker")
    assert offline["state"] == "offline" and "mention" not in offline
    for address in ("@marker", "@worker @typo"):
        with pytest.raises(SubmissionError, match="recipient_unavailable"):
            f.submit(f.request(text=address + " check"), routing_snapshot=partial)
    assert f.queue_count() == 0 and f.message_count() == 1
    assert f.submit(f.request(text="@all read"), routing_snapshot=partial).projected_message[
        "queued_agent_ids"] == ["agent-fixture"]
    for default, targets in (("all", ["agent-fixture", "agent-marker"]), ("marker", ["agent-marker"])):
        outcome = f.submit(f.request(text="A normal turn"), routing_snapshot=replace(partial, default_mention=default))
        assert outcome.projected_message["queued_agent_ids"] == targets
    with pytest.raises(SubmissionError, match="recipient_unavailable"):
        f.router.plan_human_targets("@shared review", snapshot=f.snapshot,
            eligible_aliases={"shared": ("agent-fixture", "agent-marker")})


def test_replaced_runtime_cannot_make_a_new_session_addressable(team):
    f = team
    stale = replace(f.snapshot, online_instances=frozenset({
        ("agent-fixture", f.runtime["public_id"]), ("agent-marker", "former-session")}))
    rows = f.messages.group_participants(scope=f.scope, snapshot=stale)
    assert {r["mention"] for r in rows if "mention" in r} == {"worker"}
    with pytest.raises(SubmissionError, match="recipient_unavailable"):
        f.submit(f.request(text="@marker review"), routing_snapshot=stale)
    assert f.queue_count() == 0
    assert f.submit(f.request(text="@worker check"), routing_snapshot=stale).projected_message[
        "queued_agent_ids"] == ["agent-fixture"]


def test_project_isolation_and_same_display_name(team):
    f = team
    other = SubmissionFixture(f.engine, scope_data=seed_scope(f.engine, same_organization_as=f.data),
                              recipient=False)
    rows = other.messages.group_participants(scope=other.scope, snapshot=f.snapshot)
    assert len(rows) == 1 and rows[0]["role"] == "owner"
    with Session(f.engine) as db:
        db.execute(update(User).where(User.id == f.editor.user_id).values(display_name=rows[0]["label"]))
        db.commit()
    a = f.submit(f.request(text="One")).projected_message
    b = f.submit(f.request(text="Two"), scope=f.editor).projected_message
    assert a["sender"] == b["sender"] and a["author"] != b["author"]
    assert not f.messages.list_messages(other.main_chat_id)
    with room(f) as (client, connect):
        assert client.post("/api/send", params=other.origin.origin(), headers={"Authorization": "Bearer worker"},
                           json={"text": "Wrong room"}).status_code == 403
        ws, _ = connect(f.editor.user_id)
        ws.send_json(dict(type="thread.participants.request", request_id="other", **other.origin.origin()))
        assert ws.receive()["code"] == 4004


def test_viewer_and_removed_member(team):
    f = team
    change_editor(f, role="viewer")
    assert f.messages.group_participants(scope=f.editor, snapshot=f.snapshot)
    with pytest.raises(SubmissionError, match="write_denied"):
        f.submit(f.request(), scope=f.editor)
    assert f.message_count() == f.queue_count() == 0
    change_editor(f, status="disabled")
    with pytest.raises(SubmissionError, match="scope_not_found"):
        f.messages.group_participants(scope=f.editor, snapshot=f.snapshot)


@contextmanager
def room(f):
    app = FastAPI()
    app.add_api_websocket_route("/ws", main.websocket_endpoint)
    app.add_api_route("/api/send", main.api_send, methods=["POST"])
    app.state.identity_store = f.identity
    app.state.session_chat_store = SqlAlchemySessionChatStore(f.engine)
    app.state.chat_submission_schema_ready = True
    app.state.chat_submission_stopping = False
    app.state.chat_submission_recovery = Mock()
    entries = {
        name: dict(name=name, actor_id=actor, runtime_session_id=runtime["public_id"],
                   organization_id=str(f.scope.organization_id), project_id=str(f.scope.project_id),
                   chat_session_id=f.main_chat_id)
        for name, actor, runtime in (("worker", "agent-fixture", f.runtime), ("marker", "agent-marker", f.second))
    }
    registry = Mock()
    registry.get_agent_config.return_value = {}
    registry.get_all.return_value = entries
    registry.get_all_names.return_value = list(entries)
    registry.is_instance_online.return_value = True
    registry.resolve_token.side_effect = lambda key: entries.get(key)
    board = SimpleNamespace(list_all=lambda *_: [])
    with ExitStack() as stack:
        for name, value in dict(app=app, store=f.messages, agent_queue_store=f.queue, registry=registry,
                router=f.router, config={"chat_submission": {"enabled": True}},
                room_settings={"channels": ["general"], "history_limit": "all"},
                rules=board, jobs=board, locked=board, schedules=board, agent_hats={},
                _room_agent_status=lambda *_: {}, _reconcile_pdo_chat_bundle=lambda *_: None,
                _close_disallowed_websocket_origin=AsyncMock(return_value=False)).items():
            stack.enter_context(patch.object(main, name, value))
        client = stack.enter_context(TestClient(app))
        stack.enter_context(patch.object(main, "_event_loop", client.portal.call(asyncio.get_running_loop)))
        f.messages.on_message(main._on_store_message)
        def connect(user, history=None):
            cookie = f.identity.issue_session(user_id=user)["token"]
            client.cookies.set("pdo_session", cookie)
            ws = stack.enter_context(client.websocket_connect("/ws?" + urlencode(f.origin.origin())))
            ready = ws.receive_json()["data"]
            while True:
                frame = ws.receive_json()
                if frame["type"] == "history_batch" and history is not None:
                    history.extend(frame["messages"])
                if frame["type"] == "status":
                    break
            return ws, ready["group_chat"]
        yield client, connect


def test_presence_does_not_keep_unattended_sessions_alive(team):
    f = team
    with room(f) as (_, connect):
        ws, _ = connect(f.editor.user_id)
        baseline = datetime.now(timezone.utc) - timedelta(hours=2)
        with Session(f.engine) as db:
            db.execute(update(AuthSession).where(AuthSession.user_id == f.editor.user_id)
                       .values(last_activity_at=baseline))
            db.commit()
        ws.send_json(dict(type="thread.participants.request", request_id="refresh", **f.origin.origin()))
        assert ws.receive_json()["type"] == "thread.participants"
        with Session(f.engine) as db:
            assert db.scalar(select(AuthSession.last_activity_at).where(AuthSession.user_id == f.editor.user_id)) == baseline
            db.execute(update(AuthSession).where(AuthSession.user_id == f.editor.user_id)
                       .values(last_activity_at=baseline - timedelta(days=1)))
            db.commit()
        ws.send_json(dict(type="thread.participants.request", request_id="again", **f.origin.origin()))
        assert ws.receive()["code"] == 4003


def test_transient_failure_closes_socket_and_replays_history(team):
    f = team
    with room(f) as (_, connect):
        ws, _ = connect(f.scope.user_id)
        with patch.object(f.messages, "live_room_member", side_effect=OperationalError(None, None, Exception())):
            ws.send_json(f.request(text="Read after reconnect").model_dump(mode="json"))
            assert ws.receive_json()["type"] == "message.submit.accepted"
            assert ws.receive()["code"] == 1013
        history = []
        connect(f.scope.user_id, history)
        assert [m["text"] for m in history] == ["Read after reconnect"]


def test_two_browsers_registered_agents_and_revocation(team):
    f = team
    with room(f) as (client, connect):
        owner, a = connect(f.scope.user_id)
        other, b = connect(f.editor.user_id)
        assert a["can_post"] and b["can_post"] and a["self_key"] != b["self_key"]
        origin = f.origin.origin()
        other.send_json(dict(type="thread.participants.request", request_id="test-1", **origin))
        roster = other.receive_json()
        assert roster["type"] == "thread.participants" and len(roster["items"]) == 4
        req = f.request(text="@worker @marker please review").model_dump(mode="json")
        owner.send_json(req)
        receipt = owner.receive_json()
        assert len(receipt["deliveries"]) == 2
        first = owner.receive_json()
        assert first == other.receive_json() and first["data"]["author"]["key"] == a["self_key"]
        owner.send_json({"type": "message", "sender": "system", "text": "@unknown look",
                         "attachments": [{"name": "fixture.txt"}]})
        assert owner.receive_json()["type"] == "thread.mention_requires_submission"
        owner.send_json(req)
        assert owner.receive_json() == receipt
        other.send_json(f.request(text="My answer", reply_to=first["data"]["id"]).model_dump(mode="json"))
        assert other.receive_json()["type"] == "message.submit.accepted"
        second = owner.receive_json()
        assert second == other.receive_json() and second["data"]["author"]["key"] == b["self_key"]
        for name in ("worker", "marker"):
            response = client.post("/api/send", params=origin, headers={"Authorization": "Bearer " + name},
                                   json={"sender": "system", "text": "Review from " + name})
            assert response.status_code == 200 and response.json()["sender"] == name
            frame = owner.receive_json()
            assert frame == other.receive_json()
            assert frame["data"]["author"]["kind"] == "agent" and frame["data"]["sender"] == name
            assert frame["data"]["author"]["key"] == ("agent-fixture" if name == "worker" else "agent-marker")
        assert f.message_count() == 4 and f.queue_count() == 2
        history = []
        reopened, identity = connect(f.scope.user_id, history)
        assert identity == a
        assert [msg["author"]["key"] for msg in history] == [
            a["self_key"], b["self_key"], "agent-fixture", "agent-marker"]
        assert history[0]["queued_agent_ids"] == ["agent-fixture", "agent-marker"]
        reopened.close()
        change_editor(f, role="viewer")
        other.send_json(f.request().model_dump(mode="json"))
        assert "write_denied" in str(other.receive_json())
        other.send_json({"type": "message", "sender": "system", "text": "/help"})
        assert other.receive_json()["type"] == "thread.write_denied"
        change_editor(f, status="disabled")
        owner.send_json(f.request(text="Private to current team").model_dump(mode="json"))
        assert owner.receive_json()["type"] == "message.submit.accepted"
        assert owner.receive_json()["type"] == "message"
        assert other.receive()["code"] == 4004
