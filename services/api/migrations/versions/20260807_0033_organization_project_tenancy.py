"""make organization and project the canonical tenancy roots

Revision ID: 20260807_0033
Revises: 20260804_0032
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260807_0033"
down_revision = "20260804_0032"
branch_labels = None
depends_on = None


TABLE_RENAMES = (
    ("workspaces", "organizations"),
    ("workspace_memberships", "organization_memberships"),
    ("workspace_projects", "projects"),
    ("workspace_knowledge_bases", "organization_knowledge_bases"),
    ("workspace_knowledge_base_documents", "organization_knowledge_base_documents"),
    ("workspace_library_upload_reservations", "organization_library_upload_reservations"),
    ("workspace_library_assets", "organization_library_assets"),
)


def _rename_tenancy_columns(*, old: str, new: str) -> None:
    """Rename the shared tenant FK on every table that currently carries it."""
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    for table_name in inspector.get_table_names():
        columns = {column["name"] for column in inspector.get_columns(table_name)}
        if old in columns:
            op.alter_column(table_name, old, new_column_name=new)


def upgrade() -> None:
    for old_name, new_name in TABLE_RENAMES:
        op.rename_table(old_name, new_name)

    _rename_tenancy_columns(old="workspace_id", new="organization_id")
    op.alter_column(
        "auth_sessions",
        "active_workspace_id",
        new_column_name="active_organization_id",
    )

    op.add_column("projects", sa.Column("project_public_id", sa.String(length=80), nullable=True))
    op.add_column(
        "projects",
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="100"),
    )
    op.add_column("projects", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        sa.text(
            """
            update projects
               set project_public_id = lower(substr(md5(id::text), 1, 16))
             where project_public_id is null
            """
        )
    )
    op.alter_column("projects", "project_public_id", nullable=False)
    op.create_unique_constraint(
        "uq_projects_organization_public",
        "projects",
        ["organization_id", "project_public_id"],
    )
    op.create_unique_constraint(
        "uq_projects_organization_id",
        "projects",
        ["organization_id", "id"],
    )
    op.create_index(
        "ix_projects_organization_public",
        "projects",
        ["organization_id", "project_public_id"],
    )

    op.create_table(
        "project_memberships",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "role in ('owner', 'editor', 'viewer')",
            name="ck_project_memberships_role",
        ),
        sa.CheckConstraint(
            "status in ('active', 'disabled')",
            name="ck_project_memberships_status",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_memberships_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_project_memberships_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_project_memberships_created_by",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_memberships"),
        sa.UniqueConstraint(
            "project_id",
            "user_id",
            name="uq_project_memberships_project_user",
        ),
    )
    op.create_index(
        "ix_project_memberships_user_status",
        "project_memberships",
        ["user_id", "status", "updated_at"],
    )
    op.create_index(
        "ix_project_memberships_project_status",
        "project_memberships",
        ["organization_id", "project_id", "status", "updated_at"],
    )

    op.execute(
        sa.text(
            """
            insert into project_memberships (
              id, organization_id, project_id, user_id, role, status,
              created_by_user_id, created_at, updated_at
            )
            select gen_random_uuid(), project.organization_id, project.id,
                   project.created_by_user_id, 'owner', 'active',
                   project.created_by_user_id, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
              from projects project
            on conflict (project_id, user_id) do nothing
            """
        )
    )
    op.execute(
        sa.text(
            """
            insert into project_memberships (
              id, organization_id, project_id, user_id, role, status,
              created_by_user_id, created_at, updated_at
            )
            select gen_random_uuid(), project.organization_id, project.id,
                   membership.user_id, 'editor', 'active',
                   project.created_by_user_id, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
              from projects project
              join organization_memberships membership
                on membership.organization_id = project.organization_id
               and membership.status = 'active'
             where membership.user_id <> project.created_by_user_id
            on conflict (project_id, user_id) do nothing
            """
        )
    )

    connection = op.get_bind()
    missing = connection.execute(
        sa.text(
            """
            select count(*)
              from projects project
             where project.project_public_id is null
                or not exists (
                    select 1
                      from project_memberships membership
                     where membership.project_id = project.id
                       and membership.status = 'active'
                       and membership.role = 'owner'
                )
            """
        )
    ).scalar_one()
    if missing:
        raise RuntimeError(
            f"Organization/project migration blocked: {missing} projects lack identity or owner access"
        )


def downgrade() -> None:
    op.drop_table("project_memberships")
    op.drop_index("ix_projects_organization_public", table_name="projects")
    op.drop_constraint("uq_projects_organization_id", "projects", type_="unique")
    op.drop_constraint("uq_projects_organization_public", "projects", type_="unique")
    op.drop_column("projects", "archived_at")
    op.drop_column("projects", "sort_order")
    op.drop_column("projects", "project_public_id")

    op.alter_column(
        "auth_sessions",
        "active_organization_id",
        new_column_name="active_workspace_id",
    )
    _rename_tenancy_columns(old="organization_id", new="workspace_id")

    for old_name, new_name in reversed(TABLE_RENAMES):
        op.rename_table(new_name, old_name)
