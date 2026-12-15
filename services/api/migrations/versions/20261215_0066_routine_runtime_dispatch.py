"""routine runtime dispatch cutover and required-input lifecycle fields

Revision ID: 20261215_0066
Revises: 20261214_0065
Create Date: 2026-12-15
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261215_0066"
down_revision = "20261214_0065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_routines",
        sa.Column("runtime_dispatch_mode", sa.String(length=16), nullable=False, server_default="legacy_room"),
    )
    op.create_check_constraint(
        "ck_project_routines_runtime_dispatch_mode",
        "project_routines",
        "runtime_dispatch_mode IN ('legacy_room', 'cloud_inbox')",
    )
    op.add_column("project_routine_stage_attempts", sa.Column("started_at", sa.Float(), nullable=True))
    op.add_column("project_routine_stage_attempts", sa.Column("eligible_expires_at", sa.Float(), nullable=True))
    op.add_column("project_routine_stage_attempts", sa.Column("required_input_deadline_at", sa.Float(), nullable=True))
    op.create_index(
        "ix_stage_attempts_cloud_deadlines",
        "project_routine_stage_attempts",
        ["status", "eligible_expires_at", "required_input_deadline_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_stage_attempts_cloud_deadlines", table_name="project_routine_stage_attempts")
    op.drop_column("project_routine_stage_attempts", "required_input_deadline_at")
    op.drop_column("project_routine_stage_attempts", "eligible_expires_at")
    op.drop_column("project_routine_stage_attempts", "started_at")
    op.drop_constraint("ck_project_routines_runtime_dispatch_mode", "project_routines", type_="check")
    op.drop_column("project_routines", "runtime_dispatch_mode")
