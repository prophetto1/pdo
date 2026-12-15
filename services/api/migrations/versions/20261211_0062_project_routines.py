"""project routines and durable routine runs

Revision ID: 20261211_0062
Revises: 20261210_0061
Create Date: 2026-12-11
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261211_0062"
down_revision = "20261210_0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_routines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("target_chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("agent_definition_id", sa.Uuid(), nullable=True),
        sa.Column("agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("agent_name", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("schedule_kind", sa.String(length=16), nullable=False),
        sa.Column("interval_minutes", sa.Integer(), nullable=True),
        sa.Column("hour", sa.Integer(), nullable=True),
        sa.Column("minute", sa.Integer(), nullable=True),
        sa.Column("days", postgresql.JSONB(), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("next_run_at", sa.Float(), nullable=True),
        sa.Column("last_run_at", sa.Float(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False),
        sa.Column("last_error_at", sa.Float(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'cancelled')",
            name="ck_project_routines_status",
        ),
        sa.CheckConstraint(
            "schedule_kind IN ('interval', 'daily')",
            name="ck_project_routines_schedule_kind",
        ),
        sa.CheckConstraint(
            "(schedule_kind = 'interval' AND interval_minutes BETWEEN 1 AND 1440 "
            "AND hour IS NULL AND minute IS NULL) OR "
            "(schedule_kind = 'daily' AND interval_minutes IS NULL "
            "AND hour BETWEEN 0 AND 23 AND minute BETWEEN 0 AND 59)",
            name="ck_project_routines_schedule_fields",
        ),
        sa.CheckConstraint("jsonb_typeof(days) = 'array'", name="ck_project_routines_days"),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_routines_project",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["target_chat_session_id", "organization_id", "project_id"],
            [
                "chat_sessions.id",
                "chat_sessions.organization_id",
                "chat_sessions.project_id",
            ],
            name="fk_project_routines_target_room",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["agent_definition_id"],
            ["agent_definitions.id"],
            name="fk_project_routines_agent_definition",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_project_routines_created_by_user",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routines"),
        sa.UniqueConstraint(
            "id",
            "organization_id",
            "project_id",
            name="uq_project_routines_scope_id",
        ),
    )
    op.create_index(
        "ix_project_routines_due",
        "project_routines",
        ["organization_id", "project_id", "status", "next_run_at"],
    )
    op.create_index(
        "ix_project_routines_target_room",
        "project_routines",
        ["organization_id", "project_id", "target_chat_session_id"],
    )

    op.create_table(
        "project_routine_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("routine_id", sa.Uuid(), nullable=False),
        sa.Column("scheduled_for", sa.Float(), nullable=True),
        sa.Column("request_key", sa.String(length=80), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("waiting_reason", sa.String(length=80), nullable=False),
        sa.Column("trigger", sa.String(length=16), nullable=False),
        sa.Column("agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("agent_name", sa.String(length=120), nullable=False),
        sa.Column("target_chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("channel", sa.String(length=80), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("error_code", sa.String(length=80), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("dispatched_at", sa.Float(), nullable=True),
        sa.Column("delivered_at", sa.Float(), nullable=True),
        sa.Column("completed_at", sa.Float(), nullable=True),
        sa.Column("expires_at", sa.Float(), nullable=True),
        sa.Column("reply_message_sequence", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'completed', 'failed', 'cancelled')",
            name="ck_project_routine_runs_status",
        ),
        sa.CheckConstraint(
            "trigger IN ('schedule', 'manual')",
            name="ck_project_routine_runs_trigger",
        ),
        sa.ForeignKeyConstraint(
            ["routine_id", "organization_id", "project_id"],
            [
                "project_routines.id",
                "project_routines.organization_id",
                "project_routines.project_id",
            ],
            name="fk_project_routine_runs_routine",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["target_chat_session_id", "organization_id", "project_id"],
            [
                "chat_sessions.id",
                "chat_sessions.organization_id",
                "chat_sessions.project_id",
            ],
            name="fk_project_routine_runs_target_room",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_routine_runs"),
        sa.UniqueConstraint(
            "routine_id",
            "scheduled_for",
            name="uq_project_routine_runs_occurrence",
        ),
        sa.UniqueConstraint(
            "routine_id",
            "request_key",
            name="uq_project_routine_runs_request_key",
        ),
    )
    op.create_index(
        "ix_project_routine_runs_routine_created",
        "project_routine_runs",
        ["routine_id", "created_at"],
    )
    op.create_index(
        "ix_project_routine_runs_status_expires",
        "project_routine_runs",
        ["status", "expires_at"],
    )
    op.create_index(
        "ix_project_routine_runs_room_created",
        "project_routine_runs",
        ["organization_id", "project_id", "target_chat_session_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_project_routine_runs_room_created",
        table_name="project_routine_runs",
    )
    op.drop_index(
        "ix_project_routine_runs_status_expires",
        table_name="project_routine_runs",
    )
    op.drop_index(
        "ix_project_routine_runs_routine_created",
        table_name="project_routine_runs",
    )
    op.drop_table("project_routine_runs")
    op.drop_index("ix_project_routines_target_room", table_name="project_routines")
    op.drop_index("ix_project_routines_due", table_name="project_routines")
    op.drop_table("project_routines")
