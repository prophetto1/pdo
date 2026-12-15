"""add chat session recent ordering indexes

Revision ID: 20260629_0026
Revises: 20260629_0025
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260629_0026"
down_revision = "20260629_0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_chat_sessions_workspace_updated_recent",
        "chat_sessions",
        ["workspace_id", "updated_at", "session_hash"],
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.create_index(
        "ix_chat_sessions_workspace_archived_recent",
        "chat_sessions",
        ["workspace_id", "archived_at", "session_hash"],
        postgresql_where=sa.text("archived_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_chat_sessions_workspace_archived_recent",
        table_name="chat_sessions",
    )
    op.drop_index(
        "ix_chat_sessions_workspace_updated_recent",
        table_name="chat_sessions",
    )
