"""project knowledge bases and donor-style folders/entries

Revision ID: 20261210_0060
Revises: 20261210_0059
Create Date: 2026-12-10
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261210_0060"
down_revision = "20261210_0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "organization_knowledge_bases",
        sa.Column("project_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_organization_knowledge_bases_organization_project",
        "organization_knowledge_bases",
        "projects",
        ["organization_id", "project_id"],
        ["organization_id", "id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_organization_knowledge_bases_project_updated",
        "organization_knowledge_bases",
        ["organization_id", "project_id", "updated_at"],
    )

    op.create_table(
        "organization_knowledge_base_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("knowledge_base_id", sa.Uuid(), nullable=False),
        sa.Column("parent_path", sa.String(length=1024), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("slug", sa.String(length=160), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("visibility", sa.String(length=32), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('folder', 'entry')",
            name="ck_organization_knowledge_base_entries_kind",
        ),
        sa.CheckConstraint(
            "visibility IN ('private', 'organization')",
            name="ck_organization_knowledge_base_entries_visibility",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_organization_knowledge_base_entries_organization",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_organization_knowledge_base_entries_organization_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id"],
            ["organization_knowledge_bases.id"],
            name="fk_organization_knowledge_base_entries_knowledge_base",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_organization_knowledge_base_entries_created_by_user",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_organization_knowledge_base_entries"),
        sa.UniqueConstraint(
            "knowledge_base_id",
            "parent_path",
            "kind",
            "slug",
            name="uq_organization_knowledge_base_entries_kb_path_kind_slug",
        ),
    )
    op.create_index(
        "ix_organization_knowledge_base_entries_kb_parent",
        "organization_knowledge_base_entries",
        ["knowledge_base_id", "parent_path", "kind"],
    )
    op.create_index(
        "ix_organization_knowledge_base_entries_project_updated",
        "organization_knowledge_base_entries",
        ["organization_id", "project_id", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_organization_knowledge_base_entries_project_updated",
        table_name="organization_knowledge_base_entries",
    )
    op.drop_index(
        "ix_organization_knowledge_base_entries_kb_parent",
        table_name="organization_knowledge_base_entries",
    )
    op.drop_table("organization_knowledge_base_entries")
    op.drop_index(
        "ix_organization_knowledge_bases_project_updated",
        table_name="organization_knowledge_bases",
    )
    op.drop_constraint(
        "fk_organization_knowledge_bases_organization_project",
        "organization_knowledge_bases",
        type_="foreignkey",
    )
    op.drop_column("organization_knowledge_bases", "project_id")
