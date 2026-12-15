"""persist the active project and chat on the authenticated session

Revision ID: 20260809_0044
Revises: 20260809_0043
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260809_0044"
down_revision = "20260809_0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "auth_sessions",
        sa.Column("active_project_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "auth_sessions",
        sa.Column("active_chat_session_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_auth_sessions_active_project_id_projects",
        "auth_sessions",
        "projects",
        ["active_project_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_auth_sessions_active_chat_session_id_chat_sessions",
        "auth_sessions",
        "chat_sessions",
        ["active_chat_session_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_auth_sessions_active_project_id",
        "auth_sessions",
        ["active_project_id"],
    )
    op.create_index(
        "ix_auth_sessions_active_chat_session_id",
        "auth_sessions",
        ["active_chat_session_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_auth_sessions_active_chat_session_id", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_active_project_id", table_name="auth_sessions")
    op.drop_constraint(
        "fk_auth_sessions_active_chat_session_id_chat_sessions",
        "auth_sessions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_auth_sessions_active_project_id_projects",
        "auth_sessions",
        type_="foreignkey",
    )
    op.drop_column("auth_sessions", "active_chat_session_id")
    op.drop_column("auth_sessions", "active_project_id")
