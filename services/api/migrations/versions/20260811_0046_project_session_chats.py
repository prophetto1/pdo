"""add project sessions and child chat membership

Revision ID: 20260811_0046
Revises: 20260811_0045
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260811_0046"
down_revision = "20260811_0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_hash", sa.String(length=80), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            ondelete="CASCADE",
            name="fk_project_sessions_project_scope",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
            name="fk_project_sessions_created_by_user",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_sessions"),
        sa.UniqueConstraint("session_hash", name="uq_project_sessions_session_hash"),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "session_hash",
            name="uq_project_sessions_scope_hash",
        ),
    )
    op.create_index(
        "ix_project_sessions_project_updated",
        "project_sessions",
        ["organization_id", "project_id", "updated_at"],
    )
    op.create_table(
        "project_session_chats",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_session_id", sa.Uuid(), nullable=False),
        sa.Column("chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("chat_hash", sa.String(length=80), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("is_main", sa.Boolean(), nullable=False),
        sa.Column("is_open", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("position >= 0", name="ck_project_session_chats_position"),
        sa.ForeignKeyConstraint(
            ["project_session_id"],
            ["project_sessions.id"],
            ondelete="CASCADE",
            name="fk_project_session_chats_project_session",
        ),
        sa.ForeignKeyConstraint(
            ["chat_session_id"],
            ["chat_sessions.id"],
            ondelete="CASCADE",
            name="fk_project_session_chats_chat_session",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_session_chats"),
        sa.UniqueConstraint(
            "chat_session_id", name="uq_project_session_chats_chat_session"
        ),
        sa.UniqueConstraint("chat_hash", name="uq_project_session_chats_chat_hash"),
        sa.UniqueConstraint(
            "project_session_id",
            "position",
            name="uq_project_session_chats_position",
        ),
        sa.UniqueConstraint(
            "project_session_id",
            "chat_hash",
            name="uq_project_session_chats_hash",
        ),
    )
    op.create_index(
        "uq_project_session_chats_main",
        "project_session_chats",
        ["project_session_id"],
        unique=True,
        postgresql_where=sa.text("is_main"),
    )
    op.create_index(
        "ix_project_session_chats_open",
        "project_session_chats",
        ["project_session_id", "is_open", "position"],
    )

    connection = op.get_bind()
    connection.execute(
        sa.text(
            """
            INSERT INTO project_sessions (
                id, session_hash, organization_id, project_id,
                created_by_user_id, status, created_at, updated_at, archived_at
            )
            SELECT
                id, session_hash, organization_id, project_id,
                created_by_user_id,
                CASE WHEN archived_at IS NULL THEN 'active' ELSE 'archived' END,
                created_at, updated_at, archived_at
            FROM chat_sessions
            """
        )
    )
    op.add_column(
        "auth_sessions",
        sa.Column("active_project_session_chat_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_auth_sessions_active_project_session_chat",
        "auth_sessions",
        "project_session_chats",
        ["active_project_session_chat_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_auth_sessions_active_project_session_chat_id",
        "auth_sessions",
        ["active_project_session_chat_id"],
    )
    connection.execute(
        sa.text(
            """
            INSERT INTO project_session_chats (
                id, project_session_id, chat_session_id, chat_hash,
                position, is_main, is_open, created_at, updated_at
            )
            SELECT
                id, id, id, 'chat_' || replace(id::text, '-', ''),
                0, true, true, created_at, updated_at
            FROM chat_sessions
            """
        )
    )
    connection.execute(
        sa.text(
            """
            UPDATE auth_sessions AS auth
            SET active_project_session_chat_id = membership.id
            FROM project_session_chats AS membership
            WHERE membership.chat_session_id = auth.active_chat_session_id
            """
        )
    )
    connection.execute(
        sa.text(
            """
            UPDATE chat_sessions
            SET title = 'New Conversation'
            WHERE title IS NULL OR btrim(title) = ''
            """
        )
    )


def downgrade() -> None:
    op.drop_index(
        "ix_auth_sessions_active_project_session_chat_id",
        table_name="auth_sessions",
    )
    op.drop_constraint(
        "fk_auth_sessions_active_project_session_chat",
        "auth_sessions",
        type_="foreignkey",
    )
    op.drop_column("auth_sessions", "active_project_session_chat_id")
    op.drop_index("ix_project_session_chats_open", table_name="project_session_chats")
    op.drop_index("uq_project_session_chats_main", table_name="project_session_chats")
    op.drop_table("project_session_chats")
    op.drop_index("ix_project_sessions_project_updated", table_name="project_sessions")
    op.drop_table("project_sessions")
