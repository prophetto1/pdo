"""durable repository actor runtime sessions

Revision ID: 20260804_0032
Revises: 20260804_0031
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260804_0032"
down_revision = "20260804_0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_repository_attachments_id_workspace_repository_chat",
        "repository_attachments",
        ["id", "workspace_id", "repository_id", "chat_session_id"],
    )
    op.create_table(
        "agent_runtime_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=64), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("repository_attachment_id", sa.Uuid(), nullable=False),
        sa.Column("chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.String(length=160), nullable=False),
        sa.Column("actor_slot", sa.String(length=160), nullable=True),
        sa.Column("actor_role", sa.String(length=80), nullable=True),
        sa.Column("harness_profile_id", sa.String(length=160), nullable=False),
        sa.Column("model_profile_id", sa.String(length=200), nullable=True),
        sa.Column("provider_base", sa.String(length=80), nullable=False),
        sa.Column("wrapper_pid", sa.Integer(), nullable=True),
        sa.Column("runtime_instance_name", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("failure_code", sa.String(length=120), nullable=True),
        sa.Column("failure_detail", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('resolving', 'launching', 'online', 'stopping', 'stopped', 'failed', 'stop_failed')",
            name="ck_agent_runtime_sessions_status",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            [
                "repository_attachment_id",
                "workspace_id",
                "repository_id",
                "chat_session_id",
            ],
            [
                "repository_attachments.id",
                "repository_attachments.workspace_id",
                "repository_attachments.repository_id",
                "repository_attachments.chat_session_id",
            ],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_agent_runtime_sessions_public_id"),
    )
    op.create_index(
        "ix_agent_runtime_sessions_room_created",
        "agent_runtime_sessions",
        ["workspace_id", "chat_session_id", "created_at"],
    )
    op.create_index(
        "uq_agent_runtime_sessions_active_workspace_actor",
        "agent_runtime_sessions",
        ["workspace_id", "actor_id"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('resolving', 'launching', 'online', 'stopping', 'stop_failed')"
        ),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_agent_runtime_sessions_active_workspace_actor",
        table_name="agent_runtime_sessions",
    )
    op.drop_index(
        "ix_agent_runtime_sessions_room_created",
        table_name="agent_runtime_sessions",
    )
    op.drop_table("agent_runtime_sessions")
    op.drop_constraint(
        "uq_repository_attachments_id_workspace_repository_chat",
        "repository_attachments",
        type_="unique",
    )
