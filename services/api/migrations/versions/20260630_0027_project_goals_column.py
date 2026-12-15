"""rename project objectives to goals

Revision ID: 20260630_0027
Revises: 20260629_0026
"""

from __future__ import annotations

from alembic import op


revision = "20260630_0027"
down_revision = "20260629_0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("workspace_projects", "objectives", new_column_name="goals")


def downgrade() -> None:
    op.alter_column("workspace_projects", "goals", new_column_name="objectives")
