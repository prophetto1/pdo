"""add durable project folder lifecycle claims

Revision ID: 20260825_0053
Revises: 20260824_0052
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260825_0053"
down_revision = "20260824_0052"
branch_labels = None
depends_on = None


LIVE_STATES_SQL = "state IN ('pending', 'executing', 'failed_recoverable')"


def upgrade() -> None:
    op.create_table(
        "project_folder_lifecycle_claims",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=48), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("claimed_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(length=24), nullable=False),
        sa.Column("command_endpoint", sa.String(length=200), nullable=False),
        sa.Column("root_object_identity", sa.String(length=160), nullable=False),
        sa.Column(
            "source_pdo_organization_public_id",
            sa.String(length=80),
            nullable=True,
        ),
        sa.Column(
            "source_pdo_project_public_id",
            sa.String(length=80),
            nullable=True,
        ),
        sa.Column(
            "state",
            sa.String(length=32),
            nullable=False,
            server_default="pending",
        ),
        sa.Column(
            "attempt_version",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column("lease_id", sa.String(length=48), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=120), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'executing', 'failed_recoverable', 'active', 'cancelled')",
            name="ck_project_folder_lifecycle_claims_state",
        ),
        sa.CheckConstraint(
            "operation IN ('create', 'adopt')",
            name="ck_project_folder_lifecycle_claims_operation",
        ),
        sa.CheckConstraint(
            "(operation = 'create' AND source_pdo_organization_public_id IS NULL "
            "AND source_pdo_project_public_id IS NULL) OR "
            "(operation = 'adopt' AND source_pdo_organization_public_id IS NOT NULL "
            "AND source_pdo_project_public_id IS NOT NULL)",
            name="ck_project_folder_lifecycle_claims_source_identity",
        ),
        sa.CheckConstraint(
            "(state = 'executing' AND lease_id IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (state <> 'executing' AND lease_id IS NULL AND lease_expires_at IS NULL)",
            name="ck_project_folder_lifecycle_claims_lease",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "organization_id"],
            ["projects.id", "projects.organization_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id", "organization_id"],
            ["platform_repositories.id", "platform_repositories.organization_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["claimed_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "public_id",
            name="uq_project_folder_lifecycle_claims_public_id",
        ),
    )
    op.create_index(
        "uq_project_folder_lifecycle_claims_live_repository",
        "project_folder_lifecycle_claims",
        ["organization_id", "repository_id"],
        unique=True,
        postgresql_where=sa.text(LIVE_STATES_SQL),
    )
    op.create_index(
        "uq_project_folder_lifecycle_claims_live_project",
        "project_folder_lifecycle_claims",
        ["organization_id", "project_id"],
        unique=True,
        postgresql_where=sa.text(LIVE_STATES_SQL),
    )
    op.create_index(
        "ix_project_folder_lifecycle_claims_state_updated",
        "project_folder_lifecycle_claims",
        ["state", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_project_folder_lifecycle_claims_state_updated",
        table_name="project_folder_lifecycle_claims",
    )
    op.drop_index(
        "uq_project_folder_lifecycle_claims_live_project",
        table_name="project_folder_lifecycle_claims",
    )
    op.drop_index(
        "uq_project_folder_lifecycle_claims_live_repository",
        table_name="project_folder_lifecycle_claims",
    )
    op.drop_table("project_folder_lifecycle_claims")
