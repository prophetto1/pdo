"""OAuth browser completion tickets + return_to on attempts.

Revision ID: 20260616_0014
Revises: 20260616_0013
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260616_0014"
down_revision = "20260616_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "auth_oauth_attempts",
        sa.Column("return_to", sa.Text(), nullable=True),
    )
    op.create_table(
        "auth_oauth_completions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("ticket_hash", sa.String(length=160), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ticket_hash"),
    )


def downgrade() -> None:
    op.drop_table("auth_oauth_completions")
    op.drop_column("auth_oauth_attempts", "return_to")
