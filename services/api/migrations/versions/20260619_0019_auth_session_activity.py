"""auth session idle tracking via last_activity_at

Revision ID: 20260619_0019
Revises: 20260617_0018
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260619_0019"
down_revision = "20260617_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "auth_sessions",
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        sa.text(
            "UPDATE auth_sessions SET last_activity_at = COALESCE(updated_at, created_at) "
            "WHERE last_activity_at IS NULL"
        )
    )


def downgrade() -> None:
    op.drop_column("auth_sessions", "last_activity_at")
