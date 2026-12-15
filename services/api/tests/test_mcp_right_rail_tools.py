import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402

from tests.postgres_support import bootstrap_chat_session, bootstrap_chat_session_pair

from app.stores.jobs import JobStore
from app.stores.rules import RuleStore
from app.stores.locked import LockedStore
from app.stores.messages_db import SqlAlchemyMessageStore


def configure_bridge(tmp_path, postgres_db):
    from app.mcp import bridge as mcp_bridge

    bridge = importlib.reload(mcp_bridge)
    bridge.store = SqlAlchemyMessageStore(postgres_db)
    bridge.rules = RuleStore(str(tmp_path / "rules.json"))
    bridge.jobs = JobStore(str(tmp_path / "jobs.json"))
    bridge.locked = LockedStore(str(tmp_path / "locked.json"))
    bridge.room_settings = {"channels": ["general"]}
    bridge.registry = None
    bridge.router = None
    bridge.agents = None
    bridge.config = {"images": {"upload_dir": str(tmp_path / "uploads")}}
    return bridge


def bridge_scope(tmp_path, postgres_db, session_id: str | None = None):
    bridge = configure_bridge(tmp_path, postgres_db)
    sid = session_id or bootstrap_chat_session(postgres_db)
    ctx = mcp_scope_context(sid)
    return bridge, ctx, sid


def configure_http_client(tmp_path, postgres_db):
    from app import main as app_module
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from fastapi.testclient import TestClient

    from tests.postgres_support import require_test_database_url

    app_module = importlib.reload(app_module)
    app_module.configure(
        {
            "server": {"port": 8840, "data_dir": str(tmp_path)},
            "database": {"mode": "postgres", "url": require_test_database_url()},
            "agents": {},
            "routing": {"default": "none", "max_agent_hops": 4},
            "images": {"upload_dir": str(tmp_path / "uploads"), "max_size_mb": 10},
            "mcp": {"http_port": 8841, "sse_port": 8842},
        },
        session_token="right-rail-test-token",
    )
    app_module.app.state.identity_store = SqlAlchemyIdentityStore(postgres_db)
    conftest.mint_test_session(app_module)
    client = TestClient(app_module.app)
    return app_module, client, conftest.session_headers(), conftest.board_scope_params()


def parse_result(raw):
    return json.loads(raw)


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


class FakeIdentityStore:
    def __init__(
        self,
        *,
        token: str,
        user_id: str,
        organization_public_id: str,
        organization_id: str,
        project_public_id: str,
        project_id: str,
        sessions_by_hash: dict[str, str],
    ):
        self.token = token
        self.user_id = user_id
        self.organization_public_id = organization_public_id
        self.organization_id = organization_id
        self.project_public_id = project_public_id
        self.project_id = project_id
        self.sessions_by_hash = sessions_by_hash

    def validate_session(self, token: str):
        if token == self.token:
            return {"user_id": self.user_id}
        return None

    def get_organization_by_public_id(self, organization_public_id: str):
        if organization_public_id == self.organization_public_id:
            return {
                "id": self.organization_id,
                "public_id": self.organization_public_id,
                "status": "active",
            }
        return None

    def get_membership(self, *, organization_id: str, user_id: str):
        if organization_id == self.organization_id and user_id == self.user_id:
            return {"role": "owner", "status": "active"}
        return None

    def get_project_by_public_id(self, *, organization_id: str, project_public_id: str):
        if (
            organization_id == self.organization_id
            and project_public_id == self.project_public_id
        ):
            return {
                "id": self.project_id,
                "project_public_id": self.project_public_id,
                "status": "active",
            }
        return None

    def get_project_membership(self, *, organization_id: str, project_id: str, user_id: str):
        if (
            organization_id == self.organization_id
            and project_id == self.project_id
            and user_id == self.user_id
        ):
            return {"role": "owner", "status": "active"}
        return None

    def get_chat_session_by_hash(self, *, organization_id: str, session_hash: str):
        if organization_id != self.organization_id:
            return None
        chat_session_id = self.sessions_by_hash.get(session_hash)
        if not chat_session_id:
            return None
        return {
            "id": chat_session_id,
            "session_hash": session_hash,
            "project_id": self.project_id,
            "status": "active",
        }


def mcp_workspace_scope_context(
    *,
    identity_store: FakeIdentityStore,
    session_token: str,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
):
    request = SimpleNamespace(
        headers={
            "x-session-token": session_token,
            "x-pdo-organization-public-id": organization_public_id,
            "x-pdo-project-public-id": project_public_id,
            "x-pdo-session-hash": session_hash,
        },
        query_params={},
        app=SimpleNamespace(state=SimpleNamespace(identity_store=identity_store)),
    )
    return SimpleNamespace(request_context=SimpleNamespace(request=request))


def test_manifest_exposes_right_rail_tools_without_artifacts(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)

    manifest = parse_result(bridge.chat_tool_manifest())
    categories = {entry["category"] for entry in manifest}
    tools = {entry["name"]: entry for entry in manifest}

    assert tools["chat_rules"]["category"] == "rules"
    assert tools["chat_jobs"]["category"] == "jobs"
    assert tools["chat_pins"]["category"] == "pins"
    assert tools["chat_locked"]["category"] == "locked"
    assert "artifacts" not in categories


def test_rules_tool_supports_full_read_write_lifecycle(tmp_path, postgres_db):
    bridge, ctx, _sid = bridge_scope(tmp_path, postgres_db)

    created = parse_result(
        bridge.chat_rules(
            action="propose",
            sender="codex",
            rule="Keep MCP parity for right rail tabs.",
            ctx=ctx,
        )
    )
    rule_id = created["id"]

    activated = parse_result(
        bridge.chat_rules(action="activate", sender="codex", rule_id=rule_id, ctx=ctx)
    )
    assert activated["status"] == "active"

    edited = parse_result(
        bridge.chat_rules(
            action="edit",
            sender="codex",
            rule_id=rule_id,
            rule="Keep MCP parity for every retained right rail tab.",
            ctx=ctx,
        )
    )
    assert edited["text"] == "Keep MCP parity for every retained right rail tab."

    all_rules = parse_result(bridge.chat_rules(action="list_all", sender="codex", ctx=ctx))
    assert [item["id"] for item in all_rules] == [rule_id]

    archived = parse_result(
        bridge.chat_rules(action="archive", sender="codex", rule_id=rule_id, ctx=ctx)
    )
    assert archived["status"] == "archived"

    deleted = parse_result(
        bridge.chat_rules(action="delete", sender="codex", rule_id=rule_id, ctx=ctx)
    )
    assert deleted["ok"] is True
    assert parse_result(bridge.chat_rules(action="list_all", sender="codex", ctx=ctx)) == []


def test_jobs_tool_supports_full_read_write_lifecycle(tmp_path, postgres_db):
    bridge, ctx, _sid = bridge_scope(tmp_path, postgres_db)

    created = parse_result(
        bridge.chat_jobs(
            action="create",
            sender="codex",
            title="Standardize right rail MCP",
            body="Make jobs readable and editable through MCP.",
            channel="general",
            ctx=ctx,
        )
    )
    job_id = created["id"]

    updated = parse_result(
        bridge.chat_jobs(
            action="update",
            sender="codex",
            job_id=job_id,
            title="Right rail MCP parity",
            status="done",
            assignee="claude",
            ctx=ctx,
        )
    )
    assert updated["title"] == "Right rail MCP parity"
    assert updated["status"] == "active"
    assert updated["archived"] is False
    assert updated["assignee"] == "claude"

    message = parse_result(
        bridge.chat_jobs(
            action="message",
            sender="codex",
            job_id=job_id,
            message="Job thread is reachable from MCP.",
            ctx=ctx,
        )
    )
    assert message["text"] == "Job thread is reachable from MCP."

    details = parse_result(
        bridge.chat_jobs(action="get", sender="codex", job_id=job_id, ctx=ctx)
    )
    assert details["id"] == job_id
    assert details["messages"][0]["text"] == "Job thread is reachable from MCP."

    archived = parse_result(
        bridge.chat_jobs(action="archive", sender="codex", job_id=job_id, ctx=ctx)
    )
    assert archived["status"] == "closed"
    assert archived["archived"] is True

    deleted = parse_result(
        bridge.chat_jobs(
            action="delete", sender="codex", job_id=job_id, permanent=True, ctx=ctx
        )
    )
    assert deleted["ok"] is True
    assert parse_result(bridge.chat_jobs(action="list", sender="codex", ctx=ctx)) == []


def test_jobs_tool_rejects_stale_version_and_preserves_first_update(tmp_path, postgres_db):
    bridge, ctx, _sid = bridge_scope(tmp_path, postgres_db)

    created = parse_result(
        bridge.chat_jobs(
            action="create",
            sender="codex",
            title="Protect MCP writers",
            channel="general",
            ctx=ctx,
        )
    )
    job_id = created["id"]
    assert created["version"] == 1

    first = parse_result(
        bridge.chat_jobs(
            action="update",
            sender="codex",
            job_id=job_id,
            status="active",
            version=created["version"],
            ctx=ctx,
        )
    )
    assert first["status"] == "active"
    assert first["version"] == 2

    stale = bridge.chat_jobs(
        action="update",
        sender="codex",
        job_id=job_id,
        title="Stale writer should not win",
        version=created["version"],
        ctx=ctx,
    )
    assert "version conflict" in stale
    assert "Refetch and retry" in stale

    details = parse_result(
        bridge.chat_jobs(action="get", sender="codex", job_id=job_id, ctx=ctx)
    )
    assert details["status"] == "active"
    assert details["title"] == "Protect MCP writers"
    assert details["version"] == first["version"]

    header = parse_result(bridge.chat_read(sender="codex", job_id=job_id, ctx=ctx))[0]
    assert header["type"] == "job_header"
    assert header["version"] == first["version"]


def test_jobs_tool_binds_mcp_request_chat_session_and_isolates_sessions(tmp_path, postgres_db):
    bridge = configure_bridge(tmp_path, postgres_db)
    session_a, session_b = bootstrap_chat_session_pair(postgres_db)
    ctx_a = mcp_scope_context(session_a)
    ctx_b = mcp_scope_context(session_b)

    created_a = parse_result(
        bridge.chat_jobs(
            action="create",
            sender="codex",
            title="Session A job",
            channel="newchat",
            ctx=ctx_a,
        )
    )
    created_b = parse_result(
        bridge.chat_jobs(
            action="create",
            sender="codex",
            title="Session B job",
            channel="newchat",
            ctx=ctx_b,
        )
    )

    listed_a = parse_result(bridge.chat_jobs(action="list", sender="codex", ctx=ctx_a))
    listed_b = parse_result(bridge.chat_jobs(action="list", sender="codex", ctx=ctx_b))

    assert [job["title"] for job in listed_a] == ["Session A job"]
    assert [job["title"] for job in listed_b] == ["Session B job"]
    assert created_a["chat_session_id"] == session_a
    assert created_b["chat_session_id"] == session_b

    header_a = parse_result(
        bridge.chat_read(sender="codex", job_id=created_a["id"], ctx=ctx_a)
    )[0]
    assert header_a["title"] == "Session A job"
    assert (
        bridge.chat_read(sender="codex", job_id=created_b["id"], ctx=ctx_a)
        == f"Error: job #{created_b['id']} not found."
    )
    assert (
        bridge.chat_jobs(
            action="message",
            sender="codex",
            job_id=created_b["id"],
            message="This must not cross sessions.",
            ctx=ctx_a,
        )
        == f"Error: job #{created_b['id']} not found."
    )


def test_jobs_tool_resolves_mcp_workspace_scope_and_isolates_sessions(tmp_path, postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    bridge = configure_bridge(tmp_path, postgres_db)
    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(email="mcp-scope@example.com", display_name="MCP")
    workspace = identity.create_organization(name="MCP WS", created_by_user_id=user["id"])
    project = identity.create_project(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        name="MCP project",
    )
    session_a = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="Resolved A",
        mode="scratch",
    )
    session_b = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="Resolved B",
        mode="scratch",
    )
    project = identity.get_project(
        organization_id=workspace["id"],
        project_id=session_a["project_id"],
    )
    assert project is not None
    token = "user-session-token"
    identity_store = FakeIdentityStore(
        token=token,
        user_id=user["id"],
        organization_public_id=workspace["public_id"],
        organization_id=workspace["id"],
        project_public_id=project["project_public_id"],
        project_id=project["id"],
        sessions_by_hash={
            session_a["session_hash"]: session_a["id"],
            session_b["session_hash"]: session_b["id"],
        },
    )
    ctx_a = mcp_workspace_scope_context(
        identity_store=identity_store,
        session_token=token,
        organization_public_id=workspace["public_id"],
        project_public_id=project["project_public_id"],
        session_hash=session_a["session_hash"],
    )
    ctx_b = mcp_workspace_scope_context(
        identity_store=identity_store,
        session_token=token,
        organization_public_id=workspace["public_id"],
        project_public_id=project["project_public_id"],
        session_hash=session_b["session_hash"],
    )

    created_a = parse_result(
        bridge.chat_jobs(
            action="create",
            sender="codex",
            title="Resolved session A job",
            ctx=ctx_a,
        )
    )
    created_b = parse_result(
        bridge.chat_jobs(
            action="create",
            sender="codex",
            title="Resolved session B job",
            ctx=ctx_b,
        )
    )

    listed_a = parse_result(bridge.chat_jobs(action="list", sender="codex", ctx=ctx_a))
    listed_b = parse_result(bridge.chat_jobs(action="list", sender="codex", ctx=ctx_b))

    assert [job["title"] for job in listed_a] == ["Resolved session A job"]
    assert [job["title"] for job in listed_b] == ["Resolved session B job"]
    assert created_a["chat_session_id"] == session_a["id"]
    assert created_b["chat_session_id"] == session_b["id"]


def test_pins_tool_supports_message_pin_lifecycle(tmp_path, postgres_db):
    bridge, ctx, sid = bridge_scope(tmp_path, postgres_db)
    msg = bridge.store.add(sid, "user", "Pin this coordination note.", channel="general")

    added = parse_result(
        bridge.chat_pins(action="add", sender="codex", message_id=msg["id"], ctx=ctx)
    )
    assert added["status"] == "todo"

    listed = parse_result(bridge.chat_pins(action="list", sender="codex", ctx=ctx))
    assert listed[0]["message"]["text"] == "Pin this coordination note."
    assert listed[0]["status"] == "todo"

    completed = parse_result(
        bridge.chat_pins(action="done", sender="codex", message_id=msg["id"], ctx=ctx)
    )
    assert completed["status"] == "done"

    reopened = parse_result(
        bridge.chat_pins(action="reopen", sender="codex", message_id=msg["id"], ctx=ctx)
    )
    assert reopened["status"] == "todo"

    removed = parse_result(
        bridge.chat_pins(action="remove", sender="codex", message_id=msg["id"], ctx=ctx)
    )
    assert removed["ok"] is True
    assert parse_result(bridge.chat_pins(action="list", sender="codex", ctx=ctx)) == []


def test_locked_tool_supports_full_read_write_lifecycle(tmp_path, postgres_db):
    bridge, ctx, _sid = bridge_scope(tmp_path, postgres_db)

    created = parse_result(
        bridge.chat_locked(
            action="create",
            sender="codex",
            text="Artifacts are not a retained right rail tab.",
            reason="No durable artifact feature is needed in the legacy runtime.",
            ctx=ctx,
        )
    )
    locked_id = created["id"]

    edited = parse_result(
        bridge.chat_locked(
            action="edit",
            sender="codex",
            locked_id=locked_id,
            text="Artifacts are not retained in the legacy right rail.",
            ctx=ctx,
        )
    )
    assert edited["text"] == "Artifacts are not retained in the legacy right rail."

    listed = parse_result(bridge.chat_locked(action="list", sender="codex", ctx=ctx))
    assert [item["id"] for item in listed] == [locked_id]

    archived = parse_result(
        bridge.chat_locked(action="archive", sender="codex", locked_id=locked_id, ctx=ctx)
    )
    assert archived["status"] == "archived"

    deleted = parse_result(
        bridge.chat_locked(action="delete", sender="codex", locked_id=locked_id, ctx=ctx)
    )
    assert deleted["ok"] is True
    assert parse_result(bridge.chat_locked(action="list", sender="codex", ctx=ctx)) == []


def test_right_rail_capabilities_endpoint_is_mcp_backed(tmp_path, postgres_db):
    _app_module, client, headers, _scope = configure_http_client(tmp_path, postgres_db)

    res = client.get(
        "/api/right-rail/capabilities",
        headers=headers,
    )
    assert res.status_code == 200
    tabs = res.json()["tabs"]
    assert [tab["id"] for tab in tabs] == ["rules", "jobs", "decisions", "pins"]
    assert {tab["id"]: tab["surface"] for tab in tabs} == {
        "rules": "board",
        "jobs": "dock",
        "decisions": "board",
        "pins": "board",
    }
    assert next(tab for tab in tabs if tab["id"] == "decisions")["category"] == "locked"
    assert "artifacts" not in {tab["id"] for tab in tabs}
    assert all(tab["tools"] for tab in tabs)


def test_browser_session_endpoint_is_not_exposed_and_right_rail_stays_protected(tmp_path, postgres_db):
    _app_module, client, headers, _scope = configure_http_client(tmp_path, postgres_db)

    session_res = client.get(
        "/api/session",
        headers=headers,
    )
    assert session_res.status_code == 404

    forbidden_res = client.get("/api/right-rail/capabilities")
    assert forbidden_res.status_code == 401  # Phase 0: unauthenticated = 401
    assert forbidden_res.json()["error"] == "unauthorized: a valid auth session is required"

    authed_res = client.get(
        "/api/right-rail/capabilities",
        headers=headers,
    )
    assert authed_res.status_code == 200


def test_jobs_http_api_round_trips_canonical_status_and_archived(tmp_path, postgres_db):
    _app_module, client, headers, scope = configure_http_client(tmp_path, postgres_db)

    created = client.post(
        "/api/jobs",
        headers=headers,
        params=scope,
        json={"title": "Canonical job status", "created_by": "user"},
    )
    assert created.status_code == 200
    job_id = created.json()["id"]
    assert created.json()["status"] == "todo"
    assert created.json()["archived"] is False
    assert created.json()["version"] == 1

    legacy_update = client.patch(
        f"/api/jobs/{job_id}",
        headers=headers,
        params=scope,
        json={"status": "done"},
    )
    assert legacy_update.status_code == 200
    assert legacy_update.json()["status"] == "active"
    assert legacy_update.json()["archived"] is False
    assert legacy_update.json()["version"] == 2

    stale_update = client.patch(
        f"/api/jobs/{job_id}",
        headers=headers,
        params=scope,
        json={"title": "Stale writer should not win", "version": 1},
    )
    assert stale_update.status_code == 409
    assert stale_update.json()["error"] == "version_conflict"
    assert stale_update.json()["actual"] == legacy_update.json()["version"]

    archived = client.patch(
        f"/api/jobs/{job_id}",
        headers=headers,
        params=scope,
        json={
            "status": "closed",
            "archived": True,
            "version": legacy_update.json()["version"],
        },
    )
    assert archived.status_code == 200
    assert archived.json()["status"] == "closed"
    assert archived.json()["archived"] is True
    assert archived.json()["title"] == "Canonical job status"

    listed = client.get("/api/jobs", headers=headers, params={**scope, "status": "archived"})
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [job_id]
    assert listed.json()[0]["archived"] is True


def test_locked_http_api_supports_ui_lifecycle(tmp_path, postgres_db):
    _app_module, client, headers, scope = configure_http_client(tmp_path, postgres_db)

    created = client.post(
        "/api/locked",
        headers=headers,
        params=scope,
        json={"text": "Keep Locked as an MCP-backed right rail tab.", "sender": "user"},
    )
    assert created.status_code == 200
    locked_id = created.json()["id"]

    edited = client.patch(
        f"/api/locked/{locked_id}",
        headers=headers,
        params=scope,
        json={"text": "Keep Locked MCP-backed.", "reason": "Compatibility contract"},
    )
    assert edited.status_code == 200
    assert edited.json()["text"] == "Keep Locked MCP-backed."

    archived = client.patch(
        f"/api/locked/{locked_id}",
        headers=headers,
        params=scope,
        json={"action": "archive"},
    )
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"

    listed = client.get("/api/locked", headers=headers, params=scope)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [locked_id]

    deleted = client.delete(f"/api/locked/{locked_id}", headers=headers, params=scope)
    assert deleted.status_code == 200
    assert deleted.json()["ok"] is True


def test_rules_http_api_supports_ui_lifecycle(tmp_path, postgres_db):
    _app_module, client, headers, scope = configure_http_client(tmp_path, postgres_db)

    created = client.post(
        "/api/rules",
        headers=headers,
        params=scope,
        json={
            "text": "Keep Board backed by MCP right rail capabilities.",
            "author": "user",
            "status": "draft",
        },
    )
    assert created.status_code == 200
    assert created.json()["status"] == "draft"
    rule_id = created.json()["id"]

    edited = client.patch(
        f"/api/rules/{rule_id}",
        headers=headers,
        params=scope,
        json={"text": "Keep Board wired to MCP right rail capabilities."},
    )
    assert edited.status_code == 200
    assert edited.json()["text"] == "Keep Board wired to MCP right rail capabilities."

    activated = client.patch(
        f"/api/rules/{rule_id}",
        headers=headers,
        params=scope,
        json={"action": "activate"},
    )
    assert activated.status_code == 200
    assert activated.json()["status"] == "active"

    active = client.get("/api/rules/active", headers=headers, params=scope)
    assert active.status_code == 200
    assert active.json()["rules"] == ["Keep Board wired to MCP right rail capabilities."]

    archived = client.patch(
        f"/api/rules/{rule_id}",
        headers=headers,
        params=scope,
        json={"action": "archive"},
    )
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"

    deleted = client.delete(f"/api/rules/{rule_id}", headers=headers, params=scope)
    assert deleted.status_code == 200
    assert deleted.json()["ok"] is True


def test_pins_http_api_supports_ui_lifecycle(tmp_path, postgres_db):
    app_module, client, headers, scope = configure_http_client(tmp_path, postgres_db)
    identity = app_module.app.state.identity_store
    workspace = identity.get_organization_by_public_id(scope["organization_public_id"])
    chat_session = identity.get_chat_session_by_hash(
        organization_id=workspace["id"],
        session_hash=scope["session_hash"],
    )
    msg = app_module.store.add(
        chat_session["id"], "user", "Pin this Board item.", channel="general"
    )

    created = client.post(
        "/api/pins",
        headers=headers,
        params=scope,
        json={"message_id": msg["id"]},
    )
    assert created.status_code == 200
    assert created.json()["status"] == "todo"

    listed = client.get("/api/pins", headers=headers, params=scope)
    assert listed.status_code == 200
    assert listed.json()[0]["message"]["text"] == "Pin this Board item."

    completed = client.patch(
        f"/api/pins/{msg['id']}",
        headers=headers,
        params=scope,
        json={"action": "done"},
    )
    assert completed.status_code == 200
    assert completed.json()["status"] == "done"

    reopened = client.patch(
        f"/api/pins/{msg['id']}",
        headers=headers,
        params=scope,
        json={"action": "reopen"},
    )
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "todo"

    deleted = client.delete(f"/api/pins/{msg['id']}", headers=headers, params=scope)
    assert deleted.status_code == 200
    assert deleted.json()["ok"] is True
    assert client.get("/api/pins", headers=headers, params=scope).json() == []
