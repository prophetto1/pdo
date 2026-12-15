"""false-authority remediation persistence tables

Revision ID: 20260629_0024
Revises: 20260622_0023
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260629_0024"
down_revision = "20260622_0023"
branch_labels = None
depends_on = None


JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "user_appearance_settings",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("selected_theme", sa.String(length=120), nullable=False, server_default="night"),
        sa.Column("fonts", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("type_overrides", JSONB, nullable=False, server_default=sa.text("'{\"roles\": {}}'::jsonb")),
        sa.Column("custom_themes", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("app_shell_layout", sa.String(length=32), nullable=False, server_default="floating"),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )

    op.create_table(
        "chat_room_settings",
        sa.Column("chat_session_id", sa.Uuid(), sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False, server_default="noname"),
        sa.Column("channels", JSONB, nullable=False, server_default=sa.text("'[\"general\"]'::jsonb")),
        sa.Column("history_limit", sa.String(length=32), nullable=False, server_default="all"),
        sa.Column("custom_roles", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_chat_room_settings_workspace_id", "chat_room_settings", ["workspace_id"])

    op.create_table(
        "chat_router_settings",
        sa.Column("chat_session_id", sa.Uuid(), sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("max_agent_hops", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("default_mention", sa.String(length=120), nullable=False, server_default="none"),
        sa.Column("rules_refresh_interval", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_chat_router_settings_workspace_id", "chat_router_settings", ["workspace_id"])

    op.create_table(
        "chat_summaries",
        sa.Column("chat_session_id", sa.Uuid(), sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("channel", sa.String(length=80), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("uid", sa.String(length=80), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("author", sa.String(length=120), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_chat_summaries_workspace_id", "chat_summaries", ["workspace_id"])

    op.create_table(
        "chat_schedules",
        sa.Column("id", sa.String(length=80), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chat_session_id", sa.Uuid(), sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("targets", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("channel", sa.String(length=80), nullable=False, server_default="general"),
        sa.Column("interval_seconds", sa.Integer(), nullable=False, server_default="86400"),
        sa.Column("daily_at", sa.String(length=8), nullable=True),
        sa.Column("next_run", sa.Float(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("last_run", sa.Float(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("one_shot", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_by", sa.String(length=120), nullable=False, server_default="user"),
    )
    op.create_index("ix_chat_schedules_chat_session_id", "chat_schedules", ["chat_session_id"])
    op.create_index("ix_chat_schedules_workspace_next_run", "chat_schedules", ["workspace_id", "next_run"])

    op.create_table(
        "session_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chat_session_id", sa.Uuid(), sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("template_id", sa.String(length=120), nullable=False),
        sa.Column("template_name", sa.String(length=200), nullable=False),
        sa.Column("channel", sa.String(length=80), nullable=False, server_default="general"),
        sa.Column("cast_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("state", sa.String(length=40), nullable=False, server_default="active"),
        sa.Column("current_phase", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("current_turn", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_by", sa.String(length=120), nullable=False),
        sa.Column("started_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.Column("last_message_id", sa.Integer(), nullable=True),
        sa.Column("output_message_id", sa.Integer(), nullable=True),
        sa.Column("goal", sa.Text(), nullable=False, server_default=""),
        sa.Column("waiting_on", sa.String(length=120), nullable=True),
        sa.Column("interrupt_reason", sa.Text(), nullable=True),
    )
    op.create_index("ix_session_runs_chat_session_id", "session_runs", ["chat_session_id"])
    op.create_index("ix_session_runs_workspace_state", "session_runs", ["workspace_id", "state"])

    op.create_table(
        "session_custom_templates",
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("template_id", sa.String(length=120), primary_key=True),
        sa.Column("body", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )

    op.create_table(
        "agent_hats",
        sa.Column("chat_session_id", sa.Uuid(), sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("agent_name", sa.String(length=120), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("svg", sa.Text(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_agent_hats_workspace_id", "agent_hats", ["workspace_id"])

    op.create_table(
        "agent_runtime_queue_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chat_session_id", sa.Uuid(), sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("agent_name", sa.String(length=120), nullable=False),
        sa.Column("channel", sa.String(length=80), nullable=False, server_default="general"),
        sa.Column("payload", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("delivered_at", sa.Float(), nullable=True),
        sa.Column("acked_at", sa.Float(), nullable=True),
    )
    op.create_index(
        "ix_agent_runtime_queue_agent_status",
        "agent_runtime_queue_items",
        ["agent_name", "status", "created_at"],
    )

    op.create_table(
        "agent_runtime_roles",
        sa.Column("agent_name", sa.String(length=120), primary_key=True),
        sa.Column("role", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )

    op.create_table(
        "mcp_agent_cursors",
        sa.Column("agent_name", sa.String(length=120), primary_key=True),
        sa.Column("channel_name", sa.String(length=120), primary_key=True),
        sa.Column("last_message_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )

    op.create_table(
        "agent_runtime_renames",
        sa.Column("old_name", sa.String(length=120), primary_key=True),
        sa.Column("new_name", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("agent_runtime_renames")
    op.drop_table("mcp_agent_cursors")
    op.drop_table("agent_runtime_roles")
    op.drop_index("ix_agent_runtime_queue_agent_status", table_name="agent_runtime_queue_items")
    op.drop_table("agent_runtime_queue_items")
    op.drop_index("ix_agent_hats_workspace_id", table_name="agent_hats")
    op.drop_table("agent_hats")
    op.drop_table("session_custom_templates")
    op.drop_index("ix_session_runs_workspace_state", table_name="session_runs")
    op.drop_index("ix_session_runs_chat_session_id", table_name="session_runs")
    op.drop_table("session_runs")
    op.drop_index("ix_chat_schedules_workspace_next_run", table_name="chat_schedules")
    op.drop_index("ix_chat_schedules_chat_session_id", table_name="chat_schedules")
    op.drop_table("chat_schedules")
    op.drop_index("ix_chat_summaries_workspace_id", table_name="chat_summaries")
    op.drop_table("chat_summaries")
    op.drop_index("ix_chat_router_settings_workspace_id", table_name="chat_router_settings")
    op.drop_table("chat_router_settings")
    op.drop_index("ix_chat_room_settings_workspace_id", table_name="chat_room_settings")
    op.drop_table("chat_room_settings")
    op.drop_table("user_appearance_settings")
