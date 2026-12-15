"""MCP scoped message-store isolation (ADR-001 Phase 1 Task 8)."""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.stores.jobs import JobStore
from app.stores.locked import LockedStore
from app.stores.messages_db import SqlAlchemyMessageStore
from app.stores.rules import RuleStore
from app.stores.summaries import SummaryStore
from tests.postgres_support import bootstrap_chat_session, bootstrap_chat_session_pair


def configure_bridge(tmp_path, postgres_db):
    from app.mcp import bridge as mcp_bridge

    bridge = importlib.reload(mcp_bridge)
    bridge.store = SqlAlchemyMessageStore(postgres_db)
    bridge.rules = RuleStore(str(tmp_path / "rules.json"))
    bridge.jobs = JobStore(str(tmp_path / "jobs.json"))
    bridge.locked = LockedStore(str(tmp_path / "locked.json"))
    bridge.summaries = SummaryStore(str(tmp_path / "summaries.json"))
    bridge.room_settings = {"channels": ["general"]}
    bridge.registry = None
    bridge.router = None
    bridge.agents = None
    bridge.config = {"images": {"upload_dir": str(tmp_path / "uploads")}}
    return bridge


class _McpScopeIdentity:
    def __init__(self, chat_session_id: str):
        self.chat_session_id = chat_session_id

    def validate_session(self, token: str):
        return {"user_id": "mcp-user"} if token == "mcp-session-token" else None

    def get_organization_by_public_id(self, organization_public_id: str):
        if organization_public_id == "mcp-organization":
            return {"id": "mcp-organization-id", "public_id": organization_public_id, "status": "active"}
        return None

    def get_membership(self, *, organization_id: str, user_id: str):
        if organization_id == "mcp-organization-id" and user_id == "mcp-user":
            return {"role": "owner", "status": "active"}
        return None

    def get_project_by_public_id(self, *, organization_id: str, project_public_id: str):
        if organization_id == "mcp-organization-id" and project_public_id == "mcp-project":
            return {"id": "mcp-project-id", "project_public_id": project_public_id, "status": "active"}
        return None

    def get_project_membership(self, *, organization_id: str, project_id: str, user_id: str):
        if (organization_id, project_id, user_id) == (
            "mcp-organization-id",
            "mcp-project-id",
            "mcp-user",
        ):
            return {"role": "owner", "status": "active"}
        return None

    def get_chat_session_by_hash(self, *, organization_id: str, session_hash: str):
        if organization_id == "mcp-organization-id" and session_hash == "mcp-session":
            return {
                "id": self.chat_session_id,
                "session_hash": session_hash,
                "project_id": "mcp-project-id",
                "status": "active",
            }
        return None


def mcp_scope_context(chat_session_id: str):
    identity_store = _McpScopeIdentity(chat_session_id)
    request = SimpleNamespace(
        headers={
            "x-session-token": "mcp-session-token",
            "x-pdo-organization-public-id": "mcp-organization",
            "x-pdo-project-public-id": "mcp-project",
            "x-pdo-session-hash": "mcp-session",
        },
        query_params={},
        app=SimpleNamespace(state=SimpleNamespace(identity_store=identity_store)),
    )
    return SimpleNamespace(request_context=SimpleNamespace(request=request))


def raw_mcp_scope_context(chat_session_id: str):
    request = SimpleNamespace(
        headers={"x-untrusted-chat-session-id": chat_session_id},
        query_params={},
    )
    return SimpleNamespace(request_context=SimpleNamespace(request=request))


def parse_messages(raw: str) -> list[dict]:
    return json.loads(raw)


def test_mcp_tools_require_board_session_scope(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)

    assert "board session scope is required" in bridge.chat_send(
        sender="codex", message="hello", ctx=None
    )
    assert "board session scope is required" in bridge.chat_read(sender="codex", ctx=None)
    assert "board session scope is required" in bridge.chat_resync(sender="codex", ctx=None)
    assert "board session scope is required" in bridge.chat_join(name="codex", ctx=None)
    assert "board session scope is required" in bridge.chat_pins(action="list", sender="codex", ctx=None)


def test_mcp_raw_internal_chat_session_id_does_not_bind_scope(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)
    chat_session_id = bootstrap_chat_session(postgres_db)

    result = bridge.chat_read(
        sender="codex",
        ctx=raw_mcp_scope_context(chat_session_id),
    )

    assert "board session scope is required" in result


def test_chat_send_and_read_isolate_sessions(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)
    session_a, session_b = bootstrap_chat_session_pair(postgres_db)
    ctx_a = mcp_scope_context(session_a)
    ctx_b = mcp_scope_context(session_b)

    bridge.store.add(session_a, "user", "only in A")
    bridge.store.add(session_b, "user", "only in B")

    msgs_a = parse_messages(bridge.chat_read(sender="codex", limit=50, ctx=ctx_a))
    msgs_b = parse_messages(bridge.chat_read(sender="codex", limit=50, ctx=ctx_b))

    assert [m["text"] for m in msgs_a] == ["only in A"]
    assert [m["text"] for m in msgs_b] == ["only in B"]


def test_chat_propose_job_writes_to_scoped_session(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)
    session_a, session_b = bootstrap_chat_session_pair(postgres_db)
    ctx_a = mcp_scope_context(session_a)
    result = bridge.chat_propose_job(
        sender="codex",
        title="Scoped proposal",
        body="Should not leak",
        ctx=ctx_a,
    )
    assert "Proposed job" in result

    msgs_a = parse_messages(bridge.chat_read(sender="codex", limit=10, ctx=ctx_a))

    assert len(msgs_a) == 1
    assert msgs_a[0]["type"] == "job_proposal"
    assert bridge.store.get_recent(session_b, 10) == []


def test_chat_resync_returns_only_session_messages(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)
    session_a, session_b = bootstrap_chat_session_pair(postgres_db)
    ctx_a = mcp_scope_context(session_a)
    ctx_b = mcp_scope_context(session_b)

    bridge.store.add(session_a, "user", "resync A")
    bridge.store.add(session_b, "user", "resync B")

    resync_a = parse_messages(bridge.chat_resync(sender="codex", limit=10, ctx=ctx_a))
    resync_b = parse_messages(bridge.chat_resync(sender="codex", limit=10, ctx=ctx_b))

    assert [m["text"] for m in resync_a] == ["resync A"]
    assert [m["text"] for m in resync_b] == ["resync B"]


def test_chat_join_posts_scoped_join_message(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)
    session_a, session_b = bootstrap_chat_session_pair(postgres_db)
    ctx_a = mcp_scope_context(session_a)
    joined = bridge.chat_join(name="codex", channel="general", ctx=ctx_a)
    assert "Joined" in joined

    msgs_a = parse_messages(bridge.chat_read(sender="codex", limit=10, ctx=ctx_a))

    assert len(msgs_a) == 1
    assert msgs_a[0]["type"] == "join"
    assert bridge.store.get_recent(session_b, 10) == []


def test_chat_summary_write_posts_scoped_timeline_message(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)
    session_a, session_b = bootstrap_chat_session_pair(postgres_db)
    ctx_a = mcp_scope_context(session_a)
    bridge.store.add(session_a, "user", "context before summary")

    write_result = bridge.chat_summary(
        action="write",
        sender="codex",
        text="Scoped channel summary.",
        channel="general",
        ctx=ctx_a,
    )
    assert "Summary for #general updated" in write_result

    msgs_a = parse_messages(bridge.chat_read(sender="codex", limit=10, ctx=ctx_a))

    summary_msgs_a = [m for m in msgs_a if m.get("type") == "summary"]
    assert len(summary_msgs_a) == 1
    assert summary_msgs_a[0]["text"] == "Scoped channel summary."
    assert bridge.store.get_recent(session_b, 10) == []


def test_chat_decision_alias_inherits_scoped_rules_propose(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)
    session_a, session_b = bootstrap_chat_session_pair(postgres_db)
    ctx_a = mcp_scope_context(session_a)
    created = json.loads(
        bridge.chat_decision(
            action="propose",
            sender="codex",
            decision="Decision alias stays scoped.",
            ctx=ctx_a,
        )
    )
    assert created["text"] == "Decision alias stays scoped."

    msgs_a = parse_messages(bridge.chat_read(sender="codex", limit=10, ctx=ctx_a))

    assert len(msgs_a) == 1
    assert msgs_a[0]["type"] == "rule_proposal"
    assert bridge.store.get_recent(session_b, 10) == []


def test_chat_claim_does_not_touch_message_store(tmp_path, postgres_db):
    from app.mcp import bridge as mcp_bridge

    bridge = configure_bridge(tmp_path, postgres_db)
    session_a = bootstrap_chat_session(postgres_db)
    ctx_a = mcp_scope_context(session_a)

    class FakeRegistry:
        def resolve_name(self, provided: str) -> str:
            return provided

        def is_registered(self, name: str) -> bool:
            return False

        def is_agent_family(self, name: str) -> bool:
            return False

        def claim(self, sender: str, target_name: str | None = None):
            return {"name": sender, "label": "test", "base": sender}

    bridge.registry = FakeRegistry()

    before = bridge.store.get_recent(session_a, 50)
    claim_result = bridge.chat_claim(sender="codex", ctx=ctx_a)
    after = bridge.store.get_recent(session_a, 50)

    assert json.loads(claim_result)["confirmed_name"] == "codex"
    assert before == after == []

    source = inspect.getsource(mcp_bridge.chat_claim)
    tree = ast.parse(source)
    store_refs = [
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "store"
    ]
    assert store_refs == []
