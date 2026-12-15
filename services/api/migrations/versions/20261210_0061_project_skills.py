"""project-private skills, versions, and agent installations

Revision ID: 20261210_0061
Revises: 20261210_0060
Create Date: 2026-12-10
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261210_0061"
down_revision = "20261210_0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_skills",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=160), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=80), nullable=False),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("latest_version_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'archived')",
            name="ck_project_skills_status",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_project_skills_organization",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_skills_organization_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_project_skills_created_by_user",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_skills"),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "slug",
            name="uq_project_skills_organization_project_slug",
        ),
    )
    op.create_index(
        "ix_project_skills_project_status_updated",
        "project_skills",
        ["organization_id", "project_id", "status", "updated_at"],
    )
    op.create_index(
        "ix_project_skills_project_category",
        "project_skills",
        ["organization_id", "project_id", "category"],
    )

    op.create_table(
        "project_skill_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("project_skill_id", sa.Uuid(), nullable=False),
        sa.Column("version_seq", sa.Integer(), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("package_type", sa.String(length=32), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("frontmatter", sa.JSON(), nullable=False),
        sa.Column("changelog", sa.Text(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_project_skill_versions_organization",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_skill_id"],
            ["project_skills.id"],
            name="fk_project_skill_versions_project_skill",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_project_skill_versions_created_by_user",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_skill_versions"),
        sa.UniqueConstraint(
            "project_skill_id",
            "version",
            name="uq_project_skill_versions_skill_version",
        ),
        sa.UniqueConstraint(
            "project_skill_id",
            "version_seq",
            name="uq_project_skill_versions_skill_seq",
        ),
    )
    op.create_index(
        "ix_project_skill_versions_skill_seq",
        "project_skill_versions",
        ["project_skill_id", "version_seq"],
    )

    op.create_table(
        "project_skill_installations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("project_skill_id", sa.Uuid(), nullable=False),
        sa.Column("skill_version_id", sa.Uuid(), nullable=True),
        sa.Column("agent_definition_id", sa.Uuid(), nullable=False),
        sa.Column("agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("installed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("installed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('installed', 'error')",
            name="ck_project_skill_installations_state",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_project_skill_installations_organization",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_skill_installations_organization_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_skill_id"],
            ["project_skills.id"],
            name="fk_project_skill_installations_project_skill",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["skill_version_id"],
            ["project_skill_versions.id"],
            name="fk_project_skill_installations_skill_version",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["agent_definition_id"],
            ["agent_definitions.id"],
            name="fk_project_skill_installations_agent_definition",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["installed_by_user_id"],
            ["users.id"],
            name="fk_project_skill_installations_installed_by_user",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_skill_installations"),
        sa.UniqueConstraint(
            "project_skill_id",
            "agent_definition_id",
            name="uq_project_skill_installations_skill_agent",
        ),
    )
    op.create_index(
        "ix_project_skill_installations_project_skill",
        "project_skill_installations",
        ["organization_id", "project_id", "project_skill_id"],
    )
    op.create_index(
        "ix_project_skill_installations_project_agent",
        "project_skill_installations",
        ["organization_id", "project_id", "agent_definition_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_project_skill_installations_project_agent",
        table_name="project_skill_installations",
    )
    op.drop_index(
        "ix_project_skill_installations_project_skill",
        table_name="project_skill_installations",
    )
    op.drop_table("project_skill_installations")
    op.drop_index(
        "ix_project_skill_versions_skill_seq",
        table_name="project_skill_versions",
    )
    op.drop_table("project_skill_versions")
    op.drop_index(
        "ix_project_skills_project_category",
        table_name="project_skills",
    )
    op.drop_index(
        "ix_project_skills_project_status_updated",
        table_name="project_skills",
    )
    op.drop_table("project_skills")
