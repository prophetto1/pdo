"""agent identity: provider/model + instruction and personal memory paths

Revision ID: 20260731_0029
Revises: 20260731_0028
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260731_0029"
down_revision = "20260731_0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_definitions",
        sa.Column("provider", sa.String(length=80), nullable=False, server_default="openai"),
    )
    op.add_column(
        "agent_definitions",
        sa.Column("model", sa.String(length=200), nullable=False, server_default=""),
    )
    op.add_column(
        "agent_definitions",
        sa.Column("instruction_path", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "agent_definitions",
        sa.Column("personal_db_path", sa.Text(), nullable=False, server_default=""),
    )
    # Keep cli_base/launch_profile for CLI invoke; model-call uses provider+model.


def downgrade() -> None:
    op.drop_column("agent_definitions", "personal_db_path")
    op.drop_column("agent_definitions", "instruction_path")
    op.drop_column("agent_definitions", "model")
    op.drop_column("agent_definitions", "provider")
