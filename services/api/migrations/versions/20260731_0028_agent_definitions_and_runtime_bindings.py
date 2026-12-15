"""agent definitions (builder) and runtime process bindings (invoker)

Revision ID: 20260731_0028
Revises: 20260630_0027
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260731_0028"
down_revision = "20260630_0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_definitions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("public_id", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("label", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("cli_base", sa.String(length=80), nullable=False),
        sa.Column("launch_profile_id", sa.String(length=120), nullable=False),
        sa.Column("transport", sa.String(length=32), nullable=False, server_default="console"),
        sa.Column("lifecycle_state", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.UniqueConstraint("workspace_id", "public_id", name="uq_agent_definitions_workspace_public"),
        sa.UniqueConstraint("workspace_id", "name", name="uq_agent_definitions_workspace_name"),
    )
    op.create_index("ix_agent_definitions_workspace_id", "agent_definitions", ["workspace_id"])
    op.create_index("ix_agent_definitions_lifecycle_state", "agent_definitions", ["lifecycle_state"])

    op.create_table(
        "agent_runtime_bindings",
        sa.Column("instance_name", sa.String(length=120), primary_key=True, nullable=False),
        sa.Column(
            "definition_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agent_definitions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "chat_session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_sessions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        # Durable identity is definition_id / instance_name.
        # process_id = wrapper/CLI bridge PID (ephemeral).
        # vscode_pid = host VS Code-family editor PID when launched from IDE (ephemeral).
        sa.Column("process_id", sa.Integer(), nullable=True),
        sa.Column("vscode_pid", sa.Integer(), nullable=True),
        sa.Column("health_port", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )
    op.create_index(
        "ix_agent_runtime_bindings_chat_session_id",
        "agent_runtime_bindings",
        ["chat_session_id"],
    )
    op.create_index(
        "ix_agent_runtime_bindings_process_id",
        "agent_runtime_bindings",
        ["process_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_agent_runtime_bindings_process_id", table_name="agent_runtime_bindings")
    op.drop_index("ix_agent_runtime_bindings_chat_session_id", table_name="agent_runtime_bindings")
    op.drop_table("agent_runtime_bindings")
    op.drop_index("ix_agent_definitions_lifecycle_state", table_name="agent_definitions")
    op.drop_index("ix_agent_definitions_workspace_id", table_name="agent_definitions")
    op.drop_table("agent_definitions")
