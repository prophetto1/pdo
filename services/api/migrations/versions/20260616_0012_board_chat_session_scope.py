"""board_chat_session_scope

Revision ID: 20260616_0012
Revises: 20260615_0011
Create Date: 2026-06-16
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from alembic import op
import sqlalchemy as sa


revision = "20260616_0012"
down_revision = "20260615_0011"
branch_labels = None
depends_on = None

LEGACY_USER_EMAIL = "legacy-runtime@pdo.local"
LEGACY_WORKSPACE_PUBLIC_ID = "local"
LEGACY_SESSION_HASH = "legacy_global_runtime"
LEGACY_CHAT_SESSION_ID = uuid.UUID("ffffffff-ffff-4fff-bfff-fffffffffff1")


def _now() -> datetime:
    return datetime.now(UTC)


def _table_exists(connection, table_name: str) -> bool:
    inspector = sa.inspect(connection)
    return table_name in inspector.get_table_names()


def _ensure_legacy_chat_session(connection) -> uuid.UUID:
    existing = connection.execute(
        sa.text("SELECT id FROM chat_sessions WHERE session_hash = :hash"),
        {"hash": LEGACY_SESSION_HASH},
    ).fetchone()
    if existing is not None:
        return uuid.UUID(str(existing[0]))

    workspace = connection.execute(
        sa.text("SELECT id FROM workspaces WHERE public_id = :public_id"),
        {"public_id": LEGACY_WORKSPACE_PUBLIC_ID},
    ).fetchone()
    if workspace is None:
        workspace = connection.execute(sa.text("SELECT id FROM workspaces LIMIT 1")).fetchone()
    if workspace is None:
        user = connection.execute(
            sa.text("SELECT id FROM users WHERE email_normalized = :email"),
            {"email": LEGACY_USER_EMAIL},
        ).fetchone()
        if user is None:
            user_id = uuid.uuid4()
            now = _now()
            connection.execute(
                sa.text(
                    """
                    INSERT INTO users (id, email_normalized, display_name, status, created_at, updated_at)
                    VALUES (:id, :email, :name, 'active', :created_at, :updated_at)
                    """
                ),
                {
                    "id": str(user_id),
                    "email": LEGACY_USER_EMAIL,
                    "name": "Legacy Runtime",
                    "created_at": now,
                    "updated_at": now,
                },
            )
        else:
            user_id = uuid.UUID(str(user[0]))
        workspace_id = uuid.uuid4()
        now = _now()
        connection.execute(
            sa.text(
                """
                INSERT INTO workspaces (
                    id, public_id, name, tier, created_by_user_id, status, created_at, updated_at
                )
                VALUES (:id, :public_id, :name, 'free', :user_id, 'active', :created_at, :updated_at)
                """
            ),
            {
                "id": str(workspace_id),
                "public_id": LEGACY_WORKSPACE_PUBLIC_ID,
                "name": "Legacy runtime",
                "user_id": str(user_id),
                "created_at": now,
                "updated_at": now,
            },
        )
    else:
        workspace_id = uuid.UUID(str(workspace[0]))
        user = connection.execute(
            sa.text("SELECT created_by_user_id FROM workspaces WHERE id = :id"),
            {"id": str(workspace_id)},
        ).fetchone()
        user_id = uuid.UUID(str(user[0]))

    now = _now()
    connection.execute(
        sa.text(
            """
            INSERT INTO chat_sessions (
                id, session_hash, workspace_id, created_by_user_id, title, mode, status,
                created_at, updated_at
            )
            VALUES (
                :id, :hash, :workspace_id, :user_id, :title, 'scratch', 'active',
                :created_at, :updated_at
            )
            """
        ),
        {
            "id": str(LEGACY_CHAT_SESSION_ID),
            "hash": LEGACY_SESSION_HASH,
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "title": "Legacy global runtime",
            "created_at": now,
            "updated_at": now,
        },
    )
    return LEGACY_CHAT_SESSION_ID


def upgrade() -> None:
    connection = op.get_bind()
    legacy_id = None
    if _table_exists(connection, "chat_sessions"):
        legacy_id = _ensure_legacy_chat_session(connection)
    legacy_value = str(legacy_id or LEGACY_CHAT_SESSION_ID)

    op.add_column(
        "board_workflows",
        sa.Column("chat_session_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "board_rules",
        sa.Column("chat_session_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "routing_decisions",
        sa.Column("chat_session_id", sa.Uuid(), nullable=True),
    )

    connection.execute(
        sa.text(
            "UPDATE board_workflows SET chat_session_id = :legacy_id WHERE chat_session_id IS NULL"
        ),
        {"legacy_id": legacy_value},
    )
    connection.execute(
        sa.text("UPDATE board_rules SET chat_session_id = :legacy_id WHERE chat_session_id IS NULL"),
        {"legacy_id": legacy_value},
    )
    connection.execute(
        sa.text(
            "UPDATE routing_decisions SET chat_session_id = :legacy_id WHERE chat_session_id IS NULL"
        ),
        {"legacy_id": legacy_value},
    )

    op.alter_column("board_workflows", "chat_session_id", nullable=False)
    op.alter_column("board_rules", "chat_session_id", nullable=False)
    op.alter_column("routing_decisions", "chat_session_id", nullable=False)

    op.create_foreign_key(
        "fk_board_workflows_chat_session_id_chat_sessions",
        "board_workflows",
        "chat_sessions",
        ["chat_session_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_board_rules_chat_session_id_chat_sessions",
        "board_rules",
        "chat_sessions",
        ["chat_session_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_routing_decisions_chat_session_id_chat_sessions",
        "routing_decisions",
        "chat_sessions",
        ["chat_session_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_board_workflows_chat_session_status",
        "board_workflows",
        ["chat_session_id", "status"],
    )
    op.create_index("ix_board_rules_chat_session_id", "board_rules", ["chat_session_id"])
    op.create_index(
        "ix_routing_decisions_chat_session_created_at",
        "routing_decisions",
        ["chat_session_id", "created_at"],
    )

    op.add_column(
        "board_rule_state",
        sa.Column("chat_session_id", sa.Uuid(), nullable=True),
    )
    connection.execute(
        sa.text(
            "UPDATE board_rule_state SET chat_session_id = :legacy_id WHERE chat_session_id IS NULL"
        ),
        {"legacy_id": legacy_value},
    )
    op.alter_column("board_rule_state", "chat_session_id", nullable=False)

    op.create_table(
        "board_rule_state_scoped",
        sa.Column("chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(length=40), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("agent_sync", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chat_session_id"],
            ["chat_sessions.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("chat_session_id", "key"),
    )
    op.execute(
        """
        INSERT INTO board_rule_state_scoped (chat_session_id, key, epoch, agent_sync)
        SELECT chat_session_id, key, epoch, agent_sync FROM board_rule_state
        """
    )
    op.drop_table("board_rule_state")
    op.rename_table("board_rule_state_scoped", "board_rule_state")


def downgrade() -> None:
    op.create_table(
        "board_rule_state_legacy",
        sa.Column("key", sa.String(length=40), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("agent_sync", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    op.execute(
        f"""
        INSERT INTO board_rule_state_legacy (key, epoch, agent_sync)
        SELECT key, epoch, agent_sync
        FROM board_rule_state
        WHERE chat_session_id = '{LEGACY_CHAT_SESSION_ID}'
        """
    )
    op.drop_table("board_rule_state")
    op.rename_table("board_rule_state_legacy", "board_rule_state")

    op.drop_index("ix_routing_decisions_chat_session_created_at", table_name="routing_decisions")
    op.drop_index("ix_board_rules_chat_session_id", table_name="board_rules")
    op.drop_index("ix_board_workflows_chat_session_status", table_name="board_workflows")

    op.drop_constraint(
        "fk_routing_decisions_chat_session_id_chat_sessions",
        "routing_decisions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_board_rules_chat_session_id_chat_sessions",
        "board_rules",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_board_workflows_chat_session_id_chat_sessions",
        "board_workflows",
        type_="foreignkey",
    )

    op.drop_column("routing_decisions", "chat_session_id")
    op.drop_column("board_rules", "chat_session_id")
    op.drop_column("board_workflows", "chat_session_id")
