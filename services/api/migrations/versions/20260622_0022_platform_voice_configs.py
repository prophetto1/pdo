"""create platform voice config table

Revision ID: 20260622_0022
Revises: 20260622_0021
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260622_0022"
down_revision = "20260622_0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_voice_configs",
        sa.Column("config_key", sa.String(length=80), nullable=False),
        sa.Column("schema_version", sa.String(length=80), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("config_key"),
    )
    op.create_index(
        "ix_platform_voice_configs_updated_at",
        "platform_voice_configs",
        ["updated_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_platform_voice_configs_updated_at", table_name="platform_voice_configs")
    op.drop_table("platform_voice_configs")
