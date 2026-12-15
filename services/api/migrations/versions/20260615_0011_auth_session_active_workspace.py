"""auth_session_active_workspace

Revision ID: 20260615_0011
Revises: 20260614_0010
Create Date: 2026-06-15
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260615_0011"
down_revision = "20260614_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "auth_sessions",
        sa.Column("active_workspace_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_auth_sessions_active_workspace_id_workspaces",
        "auth_sessions",
        "workspaces",
        ["active_workspace_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_auth_sessions_active_workspace_id",
        "auth_sessions",
        ["active_workspace_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_auth_sessions_active_workspace_id", table_name="auth_sessions")
    op.drop_constraint(
        "fk_auth_sessions_active_workspace_id_workspaces",
        "auth_sessions",
        type_="foreignkey",
    )
    op.drop_column("auth_sessions", "active_workspace_id")
