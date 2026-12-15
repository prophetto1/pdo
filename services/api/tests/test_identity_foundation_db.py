"""Tests for the Phase 0 identity/workspace/chat data plane (Slice 1).

These exercise the SQLAlchemy models and the thin identity store against the
shared Postgres test database (tables provisioned by Alembic). They lock the
persistence contract now documented in DESIGN.md and AGENTS.md:

- seven foundation tables registered on the shared ``Base`` metadata,
- opaque, server-generated ``session_hash`` that is never derived from title,
- normalized-email uniqueness on ``users`` (locked S1 audit decision),
- a ``tier`` column on ``workspaces`` (locked S5 audit decision),
- membership-based linkage between users and workspaces.
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from sqlalchemy.exc import IntegrityError


def test_base_metadata_carries_all_foundation_tables():
    from app.stores.base import Base
    import app.stores.identity_db  # noqa: F401  (registers models on Base)

    expected = {
        "users",
        "auth_credentials",
        "auth_sessions",
        "organizations",
        "organization_memberships",
        "chat_sessions",
        "chat_messages",
    }
    assert expected.issubset(set(Base.metadata.tables))


def test_create_user_normalizes_email(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="Alice@Example.COM", display_name="Alice")

    assert user["email_normalized"] == "alice@example.com"
    assert user["display_name"] == "Alice"
    assert user["status"] == "active"
    # Internal id is exposed as a stable string, not a raw UUID object.
    assert isinstance(user["id"], str)
    uuid.UUID(user["id"])  # parses as a real UUID


def test_duplicate_normalized_email_is_rejected(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    store.create_user(email="dup@example.com", display_name="First")

    with pytest.raises(IntegrityError):
        store.create_user(email="DUP@example.com", display_name="Second")


def test_workspace_gets_opaque_public_id_and_tier(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="owner@example.com", display_name="Owner")

    ws = store.create_organization(name="Acme", created_by_user_id=user["id"])

    assert ws["public_id"]
    assert ws["public_id"] != ws["id"]  # public identifier is not the internal UUID
    assert not ws["public_id"].startswith("wsp_")
    assert len(ws["public_id"]) == 12
    assert ws["tier"] == "free"  # S5: tier column with a sane default


def test_explicit_organization_public_id_is_honored(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="owner2@example.com", display_name="Owner")

    ws = store.create_organization(name="Local", created_by_user_id=user["id"], public_id="local")

    assert ws["public_id"] == "local"


def test_membership_links_user_and_workspace(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="member@example.com", display_name="Member")
    ws = store.create_organization(name="Acme", created_by_user_id=user["id"])

    membership = store.add_membership(organization_id=ws["id"], user_id=user["id"], role="owner")

    assert membership["role"] == "owner"
    assert membership["organization_id"] == ws["id"]
    assert membership["user_id"] == user["id"]


def test_chat_session_hash_is_opaque_and_not_derived_from_title(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="PDO@example.com", display_name="PDO")
    ws = store.create_organization(name="Acme", created_by_user_id=user["id"])
    project = store.create_project(
        organization_id=ws["id"],
        created_by_user_id=user["id"],
        name="Chat project",
    )

    session = store.create_chat_session(
        organization_id=ws["id"],
        created_by_user_id=user["id"],
        project_id=project["id"],
        title="My First Chat",
        mode="scratch",
    )

    assert not session["session_hash"].startswith("sess_")
    assert "my-first-chat" not in session["session_hash"].lower()
    assert session["title"].lower() not in session["session_hash"].lower()
    assert session["mode"] == "scratch"
    assert session["status"] == "active"
    # created_by comes from auth-supplied id, never URL input.
    assert session["created_by_user_id"] == user["id"]


def test_chat_session_hashes_are_unique_per_session(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="multi@example.com", display_name="Multi")
    ws = store.create_organization(name="Acme", created_by_user_id=user["id"])
    project = store.create_project(
        organization_id=ws["id"],
        created_by_user_id=user["id"],
        name="Chat project",
    )

    first = store.create_chat_session(
        organization_id=ws["id"], created_by_user_id=user["id"], project_id=project["id"], title="A", mode="scratch"
    )
    second = store.create_chat_session(
        organization_id=ws["id"], created_by_user_id=user["id"], project_id=project["id"], title="A", mode="scratch"
    )

    assert first["session_hash"] != second["session_hash"]


def test_append_message_belongs_to_session(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="writer@example.com", display_name="Writer")
    ws = store.create_organization(name="Acme", created_by_user_id=user["id"])
    project = store.create_project(
        organization_id=ws["id"],
        created_by_user_id=user["id"],
        name="Chat project",
    )
    session = store.create_chat_session(
        organization_id=ws["id"], created_by_user_id=user["id"], project_id=project["id"], title="Chat", mode="scratch"
    )

    message = store.append_message(
        chat_session_id=session["id"],
        role="user",
        content="hello world",
        author_user_id=user["id"],
    )

    assert message["chat_session_id"] == session["id"]
    assert message["role"] == "user"
    assert message["content"] == "hello world"

    messages = store.list_messages(session["id"])
    assert [m["content"] for m in messages] == ["hello world"]


def test_auth_credential_stores_hash_only(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="cred@example.com", display_name="Cred")

    cred = store.add_password_credential(
        user_id=user["id"],
        email_normalized="cred@example.com",
        password_hash="$argon2id$v=19$fake$hash",
    )

    assert cred["provider"] == "password"
    assert cred["password_hash"].startswith("$argon2id$")
    # The store never accepts or echoes a plaintext password field.
    assert "password" not in {k for k in cred if k != "password_hash"}


def test_migration_file_chains_from_routing_decisions():
    """Guard the Alembic revision chain without needing a live Postgres."""
    import importlib.util
    from pathlib import Path

    migration_path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "20260611_0005_create_identity_foundation.py"
    )
    assert migration_path.exists()

    spec = importlib.util.spec_from_file_location("identity_migration", migration_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.revision == "20260611_0005"
    assert module.down_revision == "20260609_0004"
    assert callable(module.upgrade)
    assert callable(module.downgrade)


def test_chat_messages_get_monotonic_sequence(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="seq@example.com", display_name="Seq")
    ws = store.create_organization(name="Acme", created_by_user_id=user["id"])
    project = store.create_project(
        organization_id=ws["id"],
        created_by_user_id=user["id"],
        name="Chat project",
    )
    session = store.create_chat_session(
        organization_id=ws["id"], created_by_user_id=user["id"], project_id=project["id"], title="Chat", mode="scratch"
    )

    first = store.append_message(chat_session_id=session["id"], role="user", content="one")
    second = store.append_message(chat_session_id=session["id"], role="agent", content="two")

    assert first["sequence"] == 0
    assert second["sequence"] == 1
    # list_messages orders by the explicit sequence, not insertion timestamp (S6).
    assert [m["content"] for m in store.list_messages(session["id"])] == ["one", "two"]


def test_duplicate_sequence_in_session_is_rejected(postgres_db):
    from app.stores.identity_db import ChatMessage, SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="dupseq@example.com", display_name="Dup")
    ws = store.create_organization(name="Acme", created_by_user_id=user["id"])
    project = store.create_project(
        organization_id=ws["id"],
        created_by_user_id=user["id"],
        name="Chat project",
    )
    session = store.create_chat_session(
        organization_id=ws["id"], created_by_user_id=user["id"], project_id=project["id"], title="Chat", mode="scratch"
    )
    store.append_message(chat_session_id=session["id"], role="user", content="one")  # sequence 0

    # Force a second row into the same (session, sequence) slot: the DB must reject it.
    with store._sessions() as raw:  # noqa: SLF001  (white-box: prove the unique constraint)
        raw.add(
            ChatMessage(
                chat_session_id=uuid.UUID(session["id"]),
                sequence=0,
                role="user",
                content="dup",
            )
        )
        with pytest.raises(IntegrityError):
            raw.commit()


def test_identity_store_init_on_postgres_does_not_call_create_all(postgres_db):
    from app.stores.base import Base
    from app.stores.identity_db import SqlAlchemyIdentityStore

    with patch.object(Base.metadata, "create_all") as mock_create_all:
        SqlAlchemyIdentityStore(postgres_db)
        mock_create_all.assert_not_called()


def test_issue_session_pins_active_workspace(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="owner@example.com", display_name="Owner")
    workspace = store.create_organization(name="Acme", created_by_user_id=user["id"])
    issued = store.issue_session(user_id=user["id"], active_organization_id=workspace["id"])
    session = store.validate_session(issued["token"])
    assert session is not None
    assert session["active_organization_id"] == workspace["id"]


def test_chat_session_requires_explicit_project(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="projectless@example.invalid", display_name="Projectless")
    organization = store.create_organization(name="Empty project registry", created_by_user_id=user["id"])
    with pytest.raises(ValueError, match="project_id is required"):
        store.create_chat_session(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            title="A room needs a project",
            mode="scratch",
        )
    assert store.list_projects(organization_id=organization["id"]) == []


def test_get_chat_session_by_hash_is_organization_scoped(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    user = store.create_user(email="owner@example.com", display_name="Owner")
    ws_a = store.create_organization(name="A", created_by_user_id=user["id"])
    ws_b = store.create_organization(name="B", created_by_user_id=user["id"])
    project_a = store.create_project(
        organization_id=ws_a["id"], created_by_user_id=user["id"], name="A project"
    )
    session_a = store.create_chat_session(
        organization_id=ws_a["id"], created_by_user_id=user["id"], project_id=project_a["id"], title="A", mode="scratch"
    )
    assert (
        store.get_chat_session_by_hash(
            organization_id=ws_a["id"],
            session_hash=session_a["session_hash"],
        )["id"]
        == session_a["id"]
    )
    assert (
        store.get_chat_session_by_hash(
            organization_id=ws_b["id"],
            session_hash=session_a["session_hash"],
        )
        is None
    )


def test_recent_chat_sessions_require_active_project_membership(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    owner = store.create_user(email="recent-owner@example.com", display_name="Owner")
    member = store.create_user(email="recent-member@example.com", display_name="Member")
    workspace = store.create_organization(name="Acme", created_by_user_id=owner["id"])
    store.add_membership(
        organization_id=workspace["id"],
        user_id=owner["id"],
        role="owner",
    )
    store.add_membership(
        organization_id=workspace["id"],
        user_id=member["id"],
        role="member",
    )
    owner_project = store.create_project(
        organization_id=workspace["id"],
        created_by_user_id=owner["id"],
        name="Owner Project",
    )
    member_project = store.create_project(
        organization_id=workspace["id"],
        created_by_user_id=member["id"],
        name="Member Project",
    )
    owner_chat = store.create_chat_session(
        organization_id=workspace["id"],
        project_id=owner_project["id"],
        created_by_user_id=owner["id"],
        title="Owner only",
        mode="scratch",
    )
    member_chat = store.create_chat_session(
        organization_id=workspace["id"],
        project_id=member_project["id"],
        created_by_user_id=member["id"],
        title="Member only",
        mode="scratch",
    )

    owner_recent = store.list_recent_chat_sessions(
        organization_id=workspace["id"],
        user_id=owner["id"],
    )
    member_recent = store.list_recent_chat_sessions(
        organization_id=workspace["id"],
        user_id=member["id"],
    )

    assert [item["id"] for item in owner_recent["items"]] == [owner_chat["id"]]
    assert [item["id"] for item in member_recent["items"]] == [member_chat["id"]]


def test_chat_metadata_update_rechecks_project_membership_atomically(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    store = SqlAlchemyIdentityStore(postgres_db)
    owner = store.create_user(email="metadata-owner@example.com", display_name="Owner")
    outsider = store.create_user(
        email="metadata-outsider@example.com",
        display_name="Outsider",
    )
    organization = store.create_organization(
        name="Metadata",
        created_by_user_id=owner["id"],
    )
    store.add_membership(
        organization_id=organization["id"],
        user_id=outsider["id"],
        role="member",
    )
    project = store.create_project(
        organization_id=organization["id"],
        created_by_user_id=owner["id"],
        name="Owner Project",
    )
    chat = store.create_chat_session(
        organization_id=organization["id"],
        project_id=project["id"],
        created_by_user_id=owner["id"],
        title="Original",
        mode="scratch",
    )

    denied = store.update_chat_session_metadata_for_member(
        organization_id=organization["id"],
        project_id=project["id"],
        user_id=outsider["id"],
        session_hash=chat["session_hash"],
        title="Unauthorized",
        archived=True,
    )
    assert denied is None
    unchanged = store.get_chat_session_by_hash(
        organization_id=organization["id"],
        session_hash=chat["session_hash"],
    )
    assert unchanged["title"] == "Original"
    assert unchanged["archived_at"] is None

    updated = store.update_chat_session_metadata_for_member(
        organization_id=organization["id"],
        project_id=project["id"],
        user_id=owner["id"],
        session_hash=chat["session_hash"],
        title="Authorized",
        archived=True,
    )
    assert updated["title"] == "Authorized"
    assert updated["archived_at"] is not None

