"""Phase 2: scoped board store isolation.

Session A and B each own jobs/rules/locked rows; cross-session reads fail closed.
"""

from __future__ import annotations

import pytest


@pytest.fixture()
def scoped_world(tmp_path, postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from app.stores.jobs_db import SqlAlchemyJobStore
    from app.stores.locked import LockedStore
    from app.stores.rules_db import SqlAlchemyRuleStore

    identity = SqlAlchemyIdentityStore(postgres_db)
    user = identity.create_user(email="owner@example.com", display_name="Owner")
    workspace = identity.create_organization(name="Acme", created_by_user_id=user["id"])
    identity.add_membership(organization_id=workspace["id"], user_id=user["id"], role="owner")
    project = identity.create_project(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        name="Scoped project",
    )
    session_a = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="Session A",
        mode="scratch",
    )
    session_b = identity.create_chat_session(
        organization_id=workspace["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="Session B",
        mode="scratch",
    )
    jobs = SqlAlchemyJobStore(postgres_db)
    rules = SqlAlchemyRuleStore(postgres_db)
    locked = LockedStore(str(tmp_path / "locked.json"))
    return {
        "session_a": session_a["id"],
        "session_b": session_b["id"],
        "jobs": jobs,
        "rules": rules,
        "locked": locked,
    }


def test_jobs_are_isolated_per_chat_session(scoped_world):
    jobs = scoped_world["jobs"]
    session_a = scoped_world["session_a"]
    session_b = scoped_world["session_b"]

    job_a = jobs.create(session_a, "A task", "job", "general", "owner")
    job_b = jobs.create(session_b, "B task", "job", "general", "owner")

    assert [item["title"] for item in jobs.list_all(session_a)] == ["A task"]
    assert [item["title"] for item in jobs.list_all(session_b)] == ["B task"]
    assert jobs.get(session_a, job_b["id"]) is None
    assert jobs.get(session_b, job_a["id"]) is None


def test_rules_are_isolated_per_chat_session(scoped_world):
    rules = scoped_world["rules"]
    session_a = scoped_world["session_a"]
    session_b = scoped_world["session_b"]

    rule_a = rules.propose(session_a, "Always test scope", "owner")
    rule_b = rules.propose(session_b, "Never leak scope", "owner")
    rules.activate(session_a, rule_a["id"])
    rules.activate(session_b, rule_b["id"])

    assert len(rules.list_all(session_a)) == 1
    assert len(rules.list_all(session_b)) == 1
    assert rules.get(session_a, rule_b["id"]) is None
    assert rules.get(session_b, rule_a["id"]) is None
    assert rules.active_list(session_a)["rules"] == ["Always test scope"]
    assert rules.active_list(session_b)["rules"] == ["Never leak scope"]


def test_locked_items_are_isolated_per_chat_session(scoped_world):
    locked = scoped_world["locked"]
    session_a = scoped_world["session_a"]
    session_b = scoped_world["session_b"]

    item_a = locked.create(session_a, "Hold A", "owner")
    item_b = locked.create(session_b, "Hold B", "owner")

    assert [item["text"] for item in locked.list_all(session_a)] == ["Hold A"]
    assert [item["text"] for item in locked.list_all(session_b)] == ["Hold B"]
    assert locked.get(session_a, item_b["id"]) is None
    assert locked.get(session_b, item_a["id"]) is None
