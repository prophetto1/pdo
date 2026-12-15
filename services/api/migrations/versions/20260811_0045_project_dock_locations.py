"""persist project and host scoped dock locations

Revision ID: 20260811_0045
Revises: 20260809_0044
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260811_0045"
down_revision = "20260809_0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_dock_locations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("host_key", sa.String(length=160), nullable=False),
        sa.Column("feature", sa.String(length=32), nullable=False),
        sa.Column("location_kind", sa.String(length=32), nullable=False),
        sa.Column("project_relative_path", sa.Text(), nullable=True),
        sa.Column("canonical_root", sa.Text(), nullable=True),
        sa.Column("directory_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("selected_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("feature IN ('image')", name="ck_project_dock_locations_feature"),
        sa.CheckConstraint(
            "location_kind IN ('project_relative', 'external')",
            name="ck_project_dock_locations_kind",
        ),
        sa.CheckConstraint(
            "(location_kind = 'project_relative' AND project_relative_path IS NOT NULL "
            "AND canonical_root IS NULL) OR "
            "(location_kind = 'external' AND project_relative_path IS NULL "
            "AND canonical_root IS NOT NULL)",
            name="ck_project_dock_locations_shape",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "organization_id"],
            ["projects.id", "projects.organization_id"],
            ondelete="CASCADE",
            name="fk_project_dock_locations_project_scope",
        ),
        sa.ForeignKeyConstraint(
            ["selected_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
            name="fk_project_dock_locations_selected_by_user",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_dock_locations"),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "host_key",
            "feature",
            name="uq_project_dock_locations_scope",
        ),
    )
    op.create_index(
        "ix_project_dock_locations_project_host",
        "project_dock_locations",
        ["organization_id", "project_id", "host_key"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_project_dock_locations_project_host",
        table_name="project_dock_locations",
    )
    op.drop_table("project_dock_locations")
